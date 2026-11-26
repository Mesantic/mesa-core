# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""SPEC_117 S1F — the scaffold and the CLI emit the V2 shape.

Two things are tested:

  * `mesa new entity --keys` puts a confirmed foreign key in the raw stub's
    `SystemIds`, through the composer. A key the author typed and the tool
    dropped is the failure this option exists to prevent.
  * `mesa new metric --reads` writes the CTE shape, and the SQL it writes
    passes the checks that judge where the second entity sits.

The second one is the point. A scaffold that emits SQL the scorecard then
flags teaches the wrong shape, and the author has to fight the tool.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from mesa_core.cli import cli
from mesa_core.compiler.cross_entity import safe_alias
from mesa_core.project import load_project
from mesa_core.validate.metric_shape import analyze_metric_shape


def _run(*args, input_text: str | None = None):
    runner = CliRunner()
    return runner.invoke(cli, list(args), input=input_text)


# ── safe_alias ─────────────────────────────────────────────────────────────

class TestSafeAlias:
    @pytest.mark.parametrize("name", ["Order", "Group", "Table", "Select", "User"])
    def test_a_reserved_word_gets_a_legal_alias(self, name):
        alias = safe_alias(name)
        assert alias != name
        assert alias.startswith(name)

    def test_an_ordinary_name_is_unchanged(self):
        assert safe_alias("Customer") == "Customer"

    def test_empty_falls_back(self):
        assert safe_alias("") == "Related"


# ── mesa new entity --keys ─────────────────────────────────────────────────

class TestNewEntityKeys:
    def test_no_keys_emits_no_struct(self, tmp_path):
        cols = tmp_path / "cols.txt"
        cols.write_text("order_id\ntotal_price\n")
        result = _run("new", "entity", "Order", "--from-columns", str(cols),
                      "--models-dir", str(tmp_path / "models"))
        assert result.exit_code == 0, result.output
        raw = next((tmp_path / "models").rglob("OrderRaw.sql"))
        assert "SystemIds" not in raw.read_text()

    def test_a_confirmed_key_lands_in_system_ids(self, tmp_path):
        cols = tmp_path / "cols.txt"
        cols.write_text("order_id\ncustomer_id\n")
        result = _run("new", "entity", "Order", "--from-columns", str(cols),
                      "--models-dir", str(tmp_path / "models"),
                      "--keys", "CustomerKey=customer_id",
                      "--warehouse", "Snowflake")
        assert result.exit_code == 0, result.output
        raw = next((tmp_path / "models").rglob("OrderRaw.sql"))
        text = raw.read_text()
        assert "OBJECT_CONSTRUCT_KEEP_NULL('CustomerKey', customer_id)" in text
        assert "AS SystemIds" in text

    def test_the_key_is_never_hashed(self, tmp_path):
        cols = tmp_path / "cols.txt"
        cols.write_text("order_id\ncustomer_id\n")
        _run("new", "entity", "Order", "--from-columns", str(cols),
             "--models-dir", str(tmp_path / "models"),
             "--keys", "CustomerKey=customer_id")
        raw = next((tmp_path / "models").rglob("OrderRaw.sql"))
        struct_line = next(
            ln for ln in raw.read_text().splitlines() if "SystemIds" in ln)
        assert "SHA" not in struct_line.upper()

    def test_a_flat_warehouse_emits_a_column(self, tmp_path):
        cols = tmp_path / "cols.txt"
        cols.write_text("order_id\ncustomer_id\n")
        _run("new", "entity", "Order", "--from-columns", str(cols),
             "--models-dir", str(tmp_path / "models"),
             "--keys", "CustomerKey=customer_id", "--warehouse", "Synapse")
        raw = next((tmp_path / "models").rglob("OrderRaw.sql"))
        assert "customer_id AS SystemIds_CustomerKey" in raw.read_text()

    def test_a_malformed_key_is_a_usage_error(self, tmp_path):
        cols = tmp_path / "cols.txt"
        cols.write_text("order_id\n")
        result = _run("new", "entity", "Order", "--from-columns", str(cols),
                      "--models-dir", str(tmp_path / "models"),
                      "--keys", "CustomerKey")
        assert result.exit_code != 0
        assert "KEY=EXPR" in result.output


# ── mesa new metric --reads ────────────────────────────────────────────────

class TestNewMetricReads:
    def _scaffold(self, tmp_path: Path) -> Path:
        models = tmp_path / "models"
        for sub in ("raw_layer", "metric_layer", "view_layer", "wide_layer"):
            (models / sub).mkdir(parents=True)
        (models / "raw_layer" / "raw_customer.sql").write_text(
            "SELECT base64(from_hex(sha256(CAST(C.k AS VARCHAR)))) AS ID\n"
            "  , { 'CustomerKey': C.k } AS SystemIds\n"
            "FROM {{ source('demo', 'customer') }} AS C\n")
        (models / "raw_layer" / "raw_order.sql").write_text(
            "SELECT base64(from_hex(sha256(CAST(O.k AS VARCHAR)))) AS ID\n"
            "  , { 'CustomerKey': O.ck } AS SystemIds\n"
            "FROM {{ source('demo', 'orders') }} AS O\n")
        (models / "_sources.yml").write_text(
            "version: 2\nsources:\n  - name: demo\n    tables:\n"
            "      - name: customer\n      - name: orders\n")
        (tmp_path / "dbt_project.yml").write_text(
            "name: 'demo'\nversion: '1.0.0'\nconfig-version: 2\n"
            "model-paths: [\"models\"]\n")
        return models

    def test_an_own_only_metric_is_a_plain_select(self, tmp_path):
        models = self._scaffold(tmp_path)
        result = _run("new", "metric", "Order.TotalPrice",
                      "--models-dir", str(models))
        assert result.exit_code == 0, result.output
        text = next(models.rglob("totalprice.sql")).read_text()
        assert "WITH" not in text
        assert "raw_order" in text

    def test_a_reads_metric_writes_the_cte_shape(self, tmp_path):
        models = self._scaffold(tmp_path)
        result = _run("new", "metric", "Customer.TotalOrderCount",
                      "--reads", "Order", "--key", "CustomerKey",
                      "--agg", "COUNT(DISTINCT Order.ID)",
                      "--models-dir", str(models))
        assert result.exit_code == 0, result.output
        text = next(models.rglob("totalordercount.sql")).read_text()
        assert "WITH OrderByCustomer AS (" in text
        assert "LEFT JOIN OrderByCustomer" in text

    def test_the_written_metric_passes_the_shape_checks(self, tmp_path):
        """The point: a scaffold that emits SQL the scorecard flags teaches the
        wrong shape."""
        models = self._scaffold(tmp_path)
        _run("new", "metric", "Customer.TotalOrderCount",
             "--reads", "Order", "--key", "CustomerKey",
             "--agg", "COUNT(DISTINCT Order.ID)",
             "--models-dir", str(models))
        text = next(models.rglob("totalordercount.sql")).read_text()
        # The loader strips the doctrine header before the parser sees it, so
        # the test does too — otherwise the `--` lines are parsed as SQL.
        body = "\n".join(
            ln for ln in text.splitlines() if not ln.lstrip().startswith("--"))
        # The scaffold defaults to Snowflake, so the SQL carries Snowflake's
        # VARIANT read (`A.SystemIds:K::VARCHAR`). Parse it with the dialect it
        # was written for — DuckDB rejects that syntax.
        shape = analyze_metric_shape(
            body, "Customer", "Snowflake", ("Customer", "Order"))
        assert shape.parsed, shape.parse_error
        assert shape.other_entities_terminal == ()
        assert shape.system_ids_in_output == ()

    def test_a_reserved_word_entity_gets_a_legal_alias(self, tmp_path):
        """`Order` cannot be a bare alias — DuckDB rejects `AS Order`."""
        models = self._scaffold(tmp_path)
        _run("new", "metric", "Customer.TotalOrderCount",
             "--reads", "Order", "--key", "CustomerKey",
             "--agg", "COUNT(DISTINCT Order.ID)",
             "--models-dir", str(models))
        text = next(models.rglob("totalordercount.sql")).read_text()
        assert "AS OrderTbl" in text
        assert "AS Order\n" not in text

    def test_the_cte_name_is_stable_under_a_reserved_word_alias(self, tmp_path):
        """The author writes `OrderByCustomer`; the CTE must be named that,
        not `OrderTblByCustomer`."""
        models = self._scaffold(tmp_path)
        _run("new", "metric", "Customer.TotalOrderCount",
             "--reads", "Order", "--key", "CustomerKey",
             "--agg", "COUNT(DISTINCT Order.ID)",
             "--models-dir", str(models))
        text = next(models.rglob("totalordercount.sql")).read_text()
        assert "OrderByCustomer AS (" in text
        assert "OrderTblByCustomer" not in text

    def test_the_author_expression_follows_the_alias(self, tmp_path):
        models = self._scaffold(tmp_path)
        _run("new", "metric", "Customer.TotalOrderCount",
             "--reads", "Order", "--key", "CustomerKey",
             "--agg", "COUNT(DISTINCT Order.ID)",
             "--models-dir", str(models))
        text = next(models.rglob("totalordercount.sql")).read_text()
        assert "COUNT(DISTINCT OrderTbl.ID)" in text

    def test_a_filter_goes_inside_the_cte(self, tmp_path):
        models = self._scaffold(tmp_path)
        _run("new", "metric", "Order.IsFromSegment",
             "--reads", "Customer", "--key", "CustomerKey",
             "--agg", "COUNT(DISTINCT Customer.ID)",
             "--filter", "Customer.Segment = 'BUILDING'",
             "--models-dir", str(models))
        text = next(models.rglob("isfromsegment.sql")).read_text()
        cte_body = text.split(")\nSELECT", 1)[0]
        assert "Segment = 'BUILDING'" in cte_body
        terminal = text.split(")\nSELECT", 1)[1]
        # The predicate, not the substring — `IsFromSegment` contains `Segment`.
        assert "Segment = 'BUILDING'" not in terminal

    def test_reads_without_key_is_a_usage_error(self, tmp_path):
        models = self._scaffold(tmp_path)
        result = _run("new", "metric", "Customer.X", "--reads", "Order",
                      "--models-dir", str(models))
        assert result.exit_code != 0
        assert "--key" in result.output

    def test_a_bad_spec_is_a_usage_error(self, tmp_path):
        models = self._scaffold(tmp_path)
        result = _run("new", "metric", "NoDotHere", "--models-dir", str(models))
        assert result.exit_code != 0
        assert "Anchor" in result.output

    def test_it_refuses_to_overwrite(self, tmp_path):
        models = self._scaffold(tmp_path)
        _run("new", "metric", "Order.TotalPrice", "--models-dir", str(models))
        result = _run("new", "metric", "Order.TotalPrice",
                      "--models-dir", str(models))
        assert result.exit_code != 0
        assert "already exists" in result.output
