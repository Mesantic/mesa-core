# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# MESA(tm) and Mesantic(tm) are trademarks of Mesantic LLC.
# ------------------------------------------------------------------------
"""
cli.py — the ``mesa`` command-line interface (file-based, NO server).

SPEC_66 Slice 4. This CLI compiles locally from files on disk — it is the
dbt-Core-equivalent front door. It does NOT call a running server (that was the
old httpx client in the governance repo). No httpx, no fastapi, no DB.

Commands:
  mesa init <name>              scaffold a new four-tier project
  mesa new entity <name>        mechanical four-tier stub from a column list
  mesa build                    compile all layers -> target/
  mesa compile <entity>         compile one entity's metric+wide layers
  mesa validate                 run the validation brain; non-zero on violation
  mesa fmt                      run the formatter, rewrite authored files
  mesa lint                     formatter check-mode; non-zero on violation
  mesa learn                    the guided ~20-minute tutorial (SPEC_67)
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import click

from mesa_core import __version__
from mesa_core.warehouses import UnknownWarehouseError, normalize_warehouse


def _load(models_dir: str):
    from mesa_core.project import load_project

    proj = load_project(models_dir)
    if proj.load_errors:
        click.echo(click.style("Warnings loading project:", fg="yellow"), err=True)
        for err in proj.load_errors:
            click.echo(f"  - {err}", err=True)
    return proj


@click.group()
@click.version_option(__version__, "-V", "--version", prog_name="mesa",
                      message="%(prog)s %(version)s")
def cli() -> None:
    """MESA Core — compile + validate on-disk four-tier definitions locally.

    MESA enforces a strict four-tier architecture. Data flows one direction,
    and each tier has exactly one job:

    \b
      1. Raw Layer     business entities with hashed IDs (identity, no logic)
      2. Metric Layer  one file = one metric = one owner (all the logic)
      3. Wide Layer    pure assembly, no logic (auto-generated)
      4. View Layer    consumer-facing, BI-ready output

    \b
    Quick start:
      mesa init myproject                              # scaffold a project
      cd myproject
      mesa new entity Customer --from-columns cols.txt # stub an entity
      mesa validate                                    # check for violations
      mesa build                                       # compile to target/

    \b
    New to MESA? Learn the vocabulary hands-on in ~20 minutes:
      mesa learn

    Run 'mesa COMMAND --help' for detailed help and examples on any command.
    """


@cli.command()
@click.argument("name")
@click.option("--warehouse", default="Snowflake",
              help="Default warehouse dialect (Snowflake|BigQuery|Redshift|Synapse|AzureSQLDatabase|DuckDB).")
def init(name: str, warehouse: str) -> None:
    """Scaffold a new four-tier project in ./<name>.

    Creates a complete MESA project structure so you can start authoring
    entities right away.

    \b
    What gets created:
      - models/ directory (raw, metric, wide, view layers)
      - mesa_project.yml (project metadata)
      - sources.yml (source system registry)
      - .gitignore, README

    After running this, cd into the project directory and create your
    first entity with 'mesa new entity'.

    \b
    Examples:
      mesa init myproject
      mesa init analytics --warehouse BigQuery
      mesa init warehouse --warehouse Snowflake
    """
    from mesa_core.scaffold import scaffold_project

    # SPEC_103 Slice 1: validate the warehouse before scaffolding. A project
    # stamped with a name the compiler can't resolve fails later, at build time,
    # with a much less obvious error.
    try:
        warehouse = normalize_warehouse(warehouse)
    except UnknownWarehouseError as exc:
        click.echo(click.style(str(exc), fg="red"), err=True)
        sys.exit(2)

    root = Path(name)
    proj_yml = scaffold_project(name, root=root, warehouse=warehouse)
    click.echo(f"Created project '{name}' at {root}/ (project file: {proj_yml.name}).")
    click.echo(f"Next: cd {name} && mesa new entity <EntityName> --from-columns cols.txt")


@cli.group()
def new() -> None:
    """Scaffold new objects into an existing project.

    Run this from inside a project created by 'mesa init'. Today the only
    object type is 'entity' — it stamps all four tiers for one business
    concept from a column list.

    \b
    Examples:
      mesa new entity Customer --from-columns cols.txt
      mesa new entity Order --from-ddl order_schema.sql

    See 'mesa new entity --help' for the full column-source options.
    """


@new.command("entity")
@click.argument("entity")
@click.option("--from-columns", type=click.Path(exists=True, dir_okay=False),
              help="File with one column name per line.")
@click.option("--from-ddl", type=click.Path(exists=True, dir_okay=False),
              help="CREATE TABLE DDL file (column names extracted via sqlglot).")
@click.option("--from-duckdb", metavar="TABLE",
              help="Read column list from a local DuckDB table.")
@click.option("--duckdb-path", default=None, metavar="PATH",
              help="Path to the DuckDB database file (for --from-duckdb).")
@click.option("--models-dir", default="models", metavar="DIR",
              help="Models directory to scaffold into (default: models).")
@click.option("--keys", "keys", multiple=True, metavar="KEY=EXPR",
              help="A confirmed foreign key, as KEY=source_expression "
                   "(e.g. CustomerKey=customer_id). Repeatable. Lands in the "
                   "raw stub's SystemIds through the composer.")
@click.option("--warehouse", default="Snowflake", metavar="WAREHOUSE",
              help="Target warehouse (drives the SystemIds syntax).")
def new_entity(entity: str, from_columns, from_ddl, from_duckdb, duckdb_path,
               models_dir, keys, warehouse) -> None:
    """Stamp a mechanical four-tier stub for ONE entity from a column list.

    You provide the column list, MESA generates the structure. After
    scaffolding, fill in the grain, natural key logic, and mark which
    columns are enrichment vs system-STRUCT vs link-carrier.

    \b
    Creates all four layers for a new entity:
      - models/raw_layer/<Entity>Raw.sql       (with hashed ID)
      - models/metric_layer/<Entity>/          (empty, ready for metrics)
      - models/wide_layer/<Entity>Wide.sql     (assembly template)
      - models/view_layer/<Entity>View.sql     (consumer template)

    \b
    Three ways to provide columns:
      --from-columns   plain text file, one column per line
      --from-ddl       CREATE TABLE statement (parsed via sqlglot)
      --from-duckdb    pull schema from a local DuckDB table

    \b
    Examples:
      mesa new entity Customer --from-columns customer_cols.txt
      mesa new entity Order --from-ddl order_schema.sql
      mesa new entity Policy --from-duckdb my_policies --duckdb-path data.db

    \b
    Next steps after scaffolding:
      1. Edit <Entity>Raw.sql — fix the grain and hashed ID logic
      2. Run 'mesa validate' to catch violations
      3. Add metrics in models/metric_layer/<Entity>/
      4. Run 'mesa build' to compile
    """
    from mesa_core.scaffold import (
        scaffold_entity,
        _extract_columns_from_ddl,
        _columns_from_duckdb,
    )

    if from_columns:
        columns = [ln.strip() for ln in Path(from_columns).read_text().splitlines() if ln.strip()]
    elif from_ddl:
        columns = _extract_columns_from_ddl(Path(from_ddl).read_text())
    elif from_duckdb:
        columns = _columns_from_duckdb(from_duckdb, duckdb_path)
    else:
        raise click.UsageError(
            "provide one of --from-columns, --from-ddl, or --from-duckdb"
        )

    if not columns:
        raise click.UsageError("no columns extracted — check your input")

    # SPEC_117 S1F: parse the confirmed keys. A malformed pair is a usage
    # error, not a silent skip — a key the author typed and the tool dropped is
    # the failure this option exists to prevent.
    system_keys: dict[str, str] = {}
    for pair in keys:
        if "=" not in pair:
            raise click.UsageError(
                f"--keys expects KEY=EXPR, got {pair!r}. "
                f"Example: --keys CustomerKey=customer_id")
        name, expr = pair.split("=", 1)
        name, expr = name.strip(), expr.strip()
        if not name or not expr:
            raise click.UsageError(
                f"--keys expects KEY=EXPR, got {pair!r} — both sides are required.")
        system_keys[name] = expr

    result = scaffold_entity(
        entity, columns, models_dir=models_dir,
        system_keys=system_keys or None, warehouse=warehouse)
    click.echo(f"Scaffolded entity '{result.entity_name}' ({len(columns)} columns):")
    for f in result.files_created:
        click.echo(f"  {f}")
    if system_keys:
        click.echo(click.style(
            f"SystemIds carries {', '.join(system_keys)} — the keys are carried "
            f"as-is, never hashed.", fg="green"))
    click.echo(click.style(
        "Fill in the grain, natural key, and which columns are enrichment vs "
        "system-STRUCT vs link-carrier, then `mesa validate`.", fg="yellow"))
    click.echo(click.style(
        "Wide-layer stub created — remember to run `mesa compile "
        f"{result.entity_name}` (or `mesa build`) again once you've added its first "
        "metric file, and every time metrics change.", fg="yellow"))


@new.command("metric")
@click.argument("spec")
@click.option("--reads", metavar="ENTITY",
              help="The other entity this metric reads. Omit for an own-only metric.")
@click.option("--key", metavar="KEY",
              help="The system key both entities carry (required with --reads).")
@click.option("--agg", metavar="EXPR",
              help="The aggregate, written against the related entity "
                   "(e.g. \"COUNT(DISTINCT Order.ID)\"). Required with --reads.")
@click.option("--filter", "filter_", metavar="PREDICATE",
              help="A filter. It goes INSIDE the CTE, never in the terminal ON.")
@click.option("--warehouse", default="Snowflake", metavar="WAREHOUSE",
              help="Target warehouse (drives the key-read syntax).")
@click.option("--models-dir", default="models", metavar="DIR",
              help="Models directory.")
def new_metric(spec: str, reads, key, agg, filter_, warehouse, models_dir) -> None:
    """Write a metric file. With --reads, write the V2 CTE shape.

    \b
    SPEC is `<Anchor>.<MetricName>`, e.g. `Customer.TotalOrderCount`.

    \b
    Without --reads the metric reads only its own anchor's raw — the ordinary
    case, and the output is a plain two-column SELECT.

    \b
    With --reads the metric reads another entity through a CTE joined on a
    system key both entities carry. The SQL comes from mesa-core's composer, so
    the shape is the one the checks expect: the anchor's raw is the only thing
    in the terminal FROM, the filter lives inside the CTE, and the key never
    appears in the output.

    \b
    Examples:
      mesa new metric Customer.TotalOrderCount
      mesa new metric Customer.TotalOrderCount --reads Order \\
          --key CustomerKey --agg "COUNT(DISTINCT Order.ID)"
      mesa new metric Order.IsFromSegment --reads Customer \\
          --key CustomerKey --agg "COUNT(DISTINCT Customer.ID)" \\
          --filter "Customer.Segment = 'BUILDING'"
    """
    from mesa_core.compiler.cross_entity import (
        compose_child_aggregate_metric,
        compose_filtered_flag_metric,
        safe_alias,
    )

    if "." not in spec:
        raise click.UsageError(
            "SPEC must be <Anchor>.<MetricName>, e.g. Customer.TotalOrderCount")
    anchor, metric_name = spec.split(".", 1)
    anchor, metric_name = anchor.strip(), metric_name.strip()
    if not anchor or not metric_name:
        raise click.UsageError(
            "SPEC must be <Anchor>.<MetricName>, e.g. Customer.TotalOrderCount")

    if reads and not (key and agg):
        raise click.UsageError(
            "--reads needs --key and --agg. The key is the system key both "
            "entities carry; the aggregate is written against the related "
            "entity.")

    if reads:
        anchor_model = f"raw_{anchor.lower()}"
        related_model = f"raw_{reads.lower()}"
        # A reserved-word entity (`Order`) cannot be a bare alias — DuckDB
        # rejects `AS Order`. The author writes expressions against the entity
        # name, so they have to follow the alias the composer chose.
        anchor_alias = safe_alias(anchor)
        related_alias = safe_alias(reads)
        if related_alias != reads:
            agg = re.sub(rf"(?<![\w.]){re.escape(reads)}\.", f"{related_alias}.", agg)
            if filter_:
                filter_ = re.sub(rf"(?<![\w.]){re.escape(reads)}\.",
                                 f"{related_alias}.", filter_)
        try:
            if filter_:
                sql = compose_filtered_flag_metric(
                    anchor_model=anchor_model,
                    related_model=related_model,
                    anchor_alias=anchor_alias,
                    related_alias=related_alias,
                    anchor_key=key,
                    related_key=key,
                    metric_name=metric_name,
                    predicate=filter_,
                    dialect=warehouse,
                    key_type="VARCHAR",
                    anchor_entity=anchor,
                    related_entity=reads,
                )
            else:
                sql = compose_child_aggregate_metric(
                    anchor_model=anchor_model,
                    related_model=related_model,
                    anchor_alias=anchor_alias,
                    related_alias=related_alias,
                    anchor_key=key,
                    related_key=key,
                    metric_name=metric_name,
                    agg_expr=agg,
                    dialect=warehouse,
                    key_type="VARCHAR",
                    anchor_entity=anchor,
                    related_entity=reads,
                )
        except ValueError as exc:
            raise click.UsageError(str(exc)) from exc
    else:
        sql = (
            f"SELECT\n"
            f"  {anchor}.ID\n"
            f"  , <FILL IN the expression> AS {metric_name}\n"
            f"FROM {{{{ ref('raw_{anchor.lower()}') }}}} AS {anchor}\n"
        )

    target_dir = Path(models_dir) / "metric_layer" / f"{anchor}_Metrics"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{metric_name.lower()}.sql"
    if target.exists():
        raise click.UsageError(f"{target} already exists — refusing to overwrite")

    header = (
        f"-- METRIC: {metric_name}\n"
        f"-- Owner: <FILL IN>\n"
    )
    target.write_text(header + sql + "\n")

    click.echo(f"Wrote {target}")
    if reads:
        click.echo(click.style(
            f"Reads {reads} through a CTE joined on {key}. The anchor's raw is "
            f"the only thing in the terminal FROM.", fg="green"))
    click.echo("Next: fill in the Owner, then `mesa validate`.")


@cli.command()
@click.option("--models-dir", default="models", metavar="DIR", help="Models directory.")
@click.option("--check", "check_only", is_flag=True,
              help="CI drift mode: exit non-zero if any committed wide-layer file would change.")
def build(models_dir: str, check_only: bool) -> None:
    """Compile all four tiers into target/.

    Compiles every entity's metrics and wide tables, writing dialect-specific
    SQL to the target/ directory. This is the "dbt compile" equivalent — it
    validates that your models/ directory is internally consistent and
    produces warehouse-ready SQL.

    \b
    What gets compiled:
      - Metric Layer: one CTE per metric file, wrapped in a single SELECT
      - Wide Layer:   joins Raw + Metric STRUCTs for each entity
      - View Layer:   copied as-is (authored views are already final SQL)

    The target/ directory structure mirrors models/ but contains only
    compiled SQL ready for deployment (via dbt, Snowsight, or CI/CD).

    \b
    Examples:
      mesa build
      mesa build --models-dir custom_models/
      mesa build --check      # CI gate: fail if a wide file is stale

    Use 'mesa compile <Entity>' to compile just one entity and see the SQL.
    """
    from mesa_core import build as _build

    proj = _load(models_dir)

    if check_only:
        drifted = _build.check_wide_layer(proj, models_dir)
        if drifted:
            for name in drifted:
                click.echo(click.style(
                    f"DRIFT: models/wide_layer/{name}Wide.sql is out of date.",
                    fg="red"), err=True)
            click.echo(click.style(
                f"WIDE-LAYER DRIFT: {len(drifted)} entity(s) stale. Run 'mesa build' and commit.",
                fg="red", bold=True), err=True)
            sys.exit(1)
        click.echo(click.style("WIDE-LAYER CHECK PASSED — no drift.", fg="green"))
        return

    target_dir = Path(models_dir).resolve().parent / "target"
    try:
        result = _build.build(proj, target_dir=target_dir)
    except _build.RawEntityBoundaryError as exc:
        click.echo(click.style(str(exc), fg="red", bold=True), err=True)
        click.echo(click.style(
            "BUILD FAILED: raw-layer entity boundary. See MESA Rulebook, section 4.",
            fg="red", bold=True), err=True)
        sys.exit(1)

    for warning in result.type_inference_warnings:
        click.echo(click.style(warning, fg="yellow"), err=True)

    # SPEC_101 Slice 1: heuristic-sourced COMBINER_DEFAULTs — a nudge to pin the
    # default with an annotation, never a build failure.
    for warning in result.annotation_warnings:
        click.echo(click.style(warning, fg="yellow"), err=True)

    click.echo(f"Compiled {proj.name} ({len(proj.entities)} entities) -> {len(result.written)} files in {target_dir}/.")


@cli.command()
@click.argument("entity")
@click.option("--models-dir", default="models", metavar="DIR", help="Models directory.")
@click.option("--warehouse", default=None, metavar="WAREHOUSE", help="Override target warehouse (Snowflake, BigQuery, Redshift, DuckDB, Synapse, AzureSQLDatabase).")
@click.option("--out", default=None, metavar="PATH", help="Write output to a file instead of stdout.")
def compile(entity: str, models_dir: str, warehouse: str, out) -> None:
    """Compile one entity's metric + wide layers.

    Compiles a single entity and prints the resulting SQL to stdout (or a
    file with --out). Use this to inspect what SQL MESA generates from your
    metric files, or to see how semantic compilation produces different SQL
    for different warehouses.

    Unlike 'mesa build', this doesn't write to target/ — it's a dry-run for
    one entity, useful for debugging or learning how the compiler works.

    The --warehouse flag demonstrates MESA's "compile once, ship everywhere"
    capability: the same metric definitions produce BigQuery-flavored SQL,
    Snowflake-flavored SQL, etc.

    \b
    Examples:
      mesa compile Customer
      mesa compile Order --warehouse BigQuery
      mesa compile Policy --warehouse Snowflake --out policy_wide.sql
      mesa compile Customer --out - | less

    \b
    What you see:
      - Metric Layer SQL (all metrics as one CTE-wrapped SELECT)
      - Wide Layer SQL  (Raw + Metric assembly with STRUCTs)
    """
    from mesa_core import build as _build

    proj = _load(models_dir)
    target = next((e for e in proj.entities if e.entity_name == entity), None)
    if target is None:
        click.echo(f"Entity '{entity}' not found.", err=True)
        sys.exit(1)

    # Override warehouse if specified. SPEC_103 Slice 1: normalize through the
    # canonical module instead of a local if/elif ladder. The old ladder ended
    # with `target_warehouse = warehouse  # pass through as-is`, so a typo like
    # `--warehouse Postgres` compiled as Redshift output with no error. Now an
    # unknown name raises and the CLI reports the valid list.
    if warehouse:
        try:
            target_warehouse = normalize_warehouse(warehouse)
        except UnknownWarehouseError as exc:
            click.echo(click.style(str(exc), fg="red"), err=True)
            sys.exit(2)
    else:
        target_warehouse = target.warehouse

    metrics = _build.metrics_for_entity(proj, target)
    try:
        result = _build.compile_entity(target, metrics, target_warehouse)
    except _build.RawEntityBoundaryError as exc:
        click.echo(click.style(str(exc), fg="red", bold=True), err=True)
        click.echo(click.style(
            "COMPILE FAILED: raw-layer entity boundary. See MESA Rulebook, section 4.",
            fg="red", bold=True), err=True)
        sys.exit(1)

    for warning in result.type_inference_warnings:
        click.echo(click.style(warning, fg="yellow"), err=True)

    metric_sql = result.compiled_metric_layer_sql.rstrip() + "\n"
    wide_sql = result.compiled_widetable_sql.rstrip() + "\n"

    if out:
        from mesa_core.build import _GENERATED_BANNER

        Path(out).write_text(_GENERATED_BANNER + metric_sql + "\n" + wide_sql)
        click.echo(f"Wrote {out}")
    else:
        click.echo(f"-- {entity}Metric (Metric Layer)")
        click.echo(metric_sql)
        click.echo(f"-- {entity}Wide (Wide Layer)")
        click.echo(wide_sql)


@cli.command()
@click.option("--models-dir", default="models", metavar="DIR", help="Models directory.")
@click.option("--json", "as_json", is_flag=True, help="Emit the scorecard as JSON.")
@click.option("--strict", is_flag=True, help="Exit non-zero if any WARN/FAIL line exists.")
def evaluate(models_dir: str, as_json: bool, strict: bool) -> None:
    """Grade the project's engineering health (advisory scorecard).

    ``mesa evaluate`` is the mirror, not the gate. It runs the full best-practice
    suite — structure/DAG, identity/grain, metric governance, enrichment + docs,
    and a safety roll-up — and prints a graded scorecard per entity + per project.

    \b
    This is NOT ``mesa validate``. The distinction is the point:
      - ``mesa validate``  the CI gate — blocking rules only, exits non-zero.
      - ``mesa evaluate``   the advisory report — grades everything, never
                           fails a build by default.

    \b
    Every non-pass line carries a one-sentence "why it matters" + a pointer, so
    the report teaches, not just scores.

    \b
    Flags:
      --json    emit the scorecard as machine-readable JSON (for CI/tooling)
      --strict  exit non-zero if any WARN/FAIL line exists (opt-in gate)

    \b
    Examples:
      mesa evaluate
      mesa evaluate --json
      mesa evaluate --strict
      mesa evaluate --models-dir custom_models/
    """
    from mesa_core.evaluate.framework import evaluate as run_evaluate
    from mesa_core.evaluate.render import render_scorecard

    proj = _load(models_dir)
    score = run_evaluate(proj)

    if as_json:
        click.echo(score.to_json())
    else:
        click.echo(render_scorecard(score))

    has_nonpass = any(
        r.status in ("warn", "fail")
        for es in score.entities for r in es.results
    ) or any(r.status in ("warn", "fail") for r in score.project_results)

    if strict and has_nonpass:
        sys.exit(1)


@cli.command()
@click.option("--models-dir", default="models", metavar="DIR", help="Models directory.")
def validate(models_dir: str) -> None:
    """Run the validation brain over all definitions (refuse bad code).

    MESA's validation engine checks for architectural violations that would
    break the four-tier contract. This is the gatekeeper — code that passes
    validation is guaranteed to be semantically sound and audit-ready.

    \b
    What gets checked:
      - Hashed IDs: every Raw Layer entity must have a hashed primary key
        with source_system prefix (prevents fat-finger join collisions)
      - No SELECT *: explicit column lists required everywhere
      - Metric shape: exactly 2 columns (ID + metric value)
      - Wide Layer purity: no CASE, no WHERE, only STRUCT assembly
      - Cross-entity joins: a raw model never resolves another entity at
        build time. It carries that entity's system key as-is (never hashed)
        and the join happens in a metric CTE or a view. Joining its own source
        tables is unlimited. Rule: MESA Rulebook, section 4. The raw-model
        check is SPEC_114 STRUCT-005 and is not yet built.
      - Metric naming conventions: IsActive, NumberOfOrders, etc.

    \b
    Exit codes:
      0  validation passed, no findings
      1  blocking violations found (CI should fail)

    Use this in CI as a quality gate before deploying. If validation fails,
    the findings tell you exactly what to fix and why it matters.

    \b
    Examples:
      mesa validate
      mesa validate --models-dir custom_models/

    Run this after every edit, before committing. Think of it as "pytest for
    your data architecture."
    """
    from mesa_core import build as _build

    proj = _load(models_dir)
    result = _build.validate(proj)

    for f in result.findings:
        color = "red" if f.severity == "block" else "yellow"
        click.echo(click.style(f"[{f.severity.upper()}] {f.code}", fg=color, bold=True))
        click.echo(f"  {f.message}")
        if f.location:
            click.echo(f"  (in {f.location})")

    if result.blocking:
        click.echo(click.style(
            f"VALIDATION FAILED: {len(result.blocking)} blocking finding(s).",
            fg="red", bold=True))
        sys.exit(1)
    if result.findings:
        click.echo(click.style(f"{len(result.findings)} warning(s), no blockers.", fg="yellow"))
    else:
        click.echo(click.style("VALIDATION PASSED — no findings.", fg="green"))


@cli.command()
@click.option("--models-dir", default="models", metavar="DIR", help="Models directory.")
def fmt(models_dir: str) -> None:
    """Run the MESA formatter over authored SQL files, rewriting in place.

    \b
    Rewrites SQL files to match MESA's strict formatting rules:
      - PascalCase for all aliases
      - Leading commas (comma BEFORE each field)
      - Explicit table prefixes on every column
      - Consistent indentation and alignment

    This ensures diffs are minimal and code reviews focus on logic, not
    style. Safe to run repeatedly — formatting is idempotent.

    Only touches authored files in models/. Generated files in target/ are
    not formatted (they're compiler output).

    \b
    Examples:
      mesa fmt
      mesa fmt --models-dir custom_models/

    Use 'mesa lint' in CI to verify files are formatted without modifying them.
    """
    from mesa_core import build as _build

    proj = _load(models_dir)
    rewritten = _build.format_project(proj, models_dir)
    if rewritten:
        click.echo(f"Formatted {len(rewritten)} file(s):")
        for f in rewritten:
            click.echo(f"  {f}")
    else:
        click.echo("No files needed reformatting.")


@cli.command()
@click.option("--models-dir", default="models", metavar="DIR", help="Models directory.")
def lint(models_dir: str) -> None:
    """Formatter check-mode — non-zero exit on any violation (CI gate).

    Checks if all SQL files match MESA formatting rules without modifying
    them. Exits 1 if any file needs reformatting, 0 if everything is clean.

    \b
    Use this in CI/CD pipelines as a pre-merge gate:
      - Prevents unformatted code from landing in main
      - Forces contributors to run 'mesa fmt' before pushing
      - Keeps diffs minimal and code reviews focused on logic

    If lint fails, run 'mesa fmt' locally, commit the changes, and push again.

    \b
    Examples:
      mesa lint
      mesa lint --models-dir custom_models/

    \b
    Typical CI workflow:
      mesa lint        # fail if unformatted
      mesa validate    # fail if architecture violations
      mesa build       # fail if compilation errors
    """
    from mesa_core import build as _build

    proj = _load(models_dir)
    findings = _build.lint_project(proj, models_dir)
    if findings:
        for f in findings:
            click.echo(click.style(
                f"[LINT] {f.get('rule', '')} {f.get('message', '')}",
                fg="red"))
        click.echo(click.style(f"LINT FAILED: {len(findings)} finding(s).", fg="red", bold=True))
        sys.exit(1)
    click.echo(click.style("LINT PASSED.", fg="green"))


@cli.command()
@click.option("--reset", is_flag=True, help="Reset progress and start from Lesson 1.")
@click.option("--jump", metavar="N", type=int, help="Jump to lesson N (1-5).")
def learn(reset: bool, jump: int) -> None:
    """The guided tutorial — learn MESA in ~20 minutes.

    Interactive hands-on lessons that teach MESA's four-tier architecture
    through break-first pedagogy — you'll see the mess naive code creates,
    then learn how MESA prevents it.

    \b
    Five lessons:
      1. Fat-finger join collision  → hashed IDs with source_system prefix
      2. Silent schema change       → explicit column contracts
      3. Buried metric in gold SQL  → one-file-one-metric-one-owner
      4. Semantic compilation       → compile once, ship everywhere
      5. Entity isolation           → Reference Carrier for cross-entity links

    The tutorial runs entirely locally using DuckDB — no warehouse, no
    network, no setup. Progress is saved automatically — quit anytime and
    resume where you left off.

    \b
    Examples:
      mesa learn               # start (or resume) the tutorial
      mesa learn --reset       # start over from lesson 1
      mesa learn --jump 4      # skip to the semantic compilation lesson

    After completing the tutorial, you'll understand MESA vocabulary and be
    ready to scaffold your first project with 'mesa init'.
    """
    from pathlib import Path
    from mesa_core.learn.harness import run_learn
    from mesa_core.learn.lessons import ALL_LESSONS
    
    # Fixture is shipped with the package
    fixture_dir = Path(__file__).parent / "learn" / "fixture"
    
    run_learn(
        lessons=ALL_LESSONS,
        fixture_dir=fixture_dir,
        reset=reset,
        jump_to=jump,
    )


@cli.command()
@click.option("--out", default=None, metavar="PATH",
              help="Write the markdown report here (default: docs/WAREHOUSE_BEHAVIOR.md).")
@click.option("--stdout", "to_stdout", is_flag=True,
              help="Print the report instead of writing a file.")
def conformance(out: str, to_stdout: bool) -> None:
    """Run the warehouse behavior harness (SPEC_103 Slice 8a).

    Runs one deliberately nasty fixture — a NULL natural key, a trailing space,
    case variants, an integer ratio, a microsecond timestamp, mixed-case struct
    keys, a boolean column, an all-NULL column, a constant column — and reports
    each behavior as VERIFIED or FALSIFIED.

    \b
    What this settles, and what it doesn't:
      This is the FREE half. It runs on DuckDB, in CI, with no credentials.
      It pins DuckDB's own behavior, and one row runs the compiler's canonical
      ID expression against a SHA-256 test vector. It is NOT a stand-in
      for cloud behavior. DuckDB's concat ignores NULL and / returns a double,
      which is not what SQL Server does. Every DOCUMENTED claim about T-SQL,
      Redshift and BigQuery still waits for the cloud run (Slice 8b), which
      costs about $1/hr per warehouse.

    \b
    Examples:
      mesa conformance                  # write docs/WAREHOUSE_BEHAVIOR.md
      mesa conformance --stdout         # print it
      mesa conformance --out /tmp/wb.md # write somewhere else

    Exits non-zero when any check is FALSIFIED, so CI catches a regression.
    """
    from mesa_core.conformance import render_markdown, run_duckdb_conformance

    report = run_duckdb_conformance()
    markdown = render_markdown([report])

    if to_stdout:
        click.echo(markdown)
    else:
        target = Path(out) if out else Path("docs") / "WAREHOUSE_BEHAVIOR.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(markdown)
        click.echo(f"Wrote {target}")

    click.echo(report.summary())
    for result in report.falsified:
        click.echo(click.style(
            f"FALSIFIED {result.case}: expected {result.expected}, got {result.actual}",
            fg="red"), err=True)

    if not report.ok:
        sys.exit(1)


@cli.command("blast-radius")
@click.argument("entity")
@click.option("--models-dir", default="models", metavar="DIR",
              help="Models directory.")
@click.option("--json", "as_json", is_flag=True, help="Emit JSON.")
def blast_radius_cmd(entity: str, models_dir: str, as_json: bool) -> None:
    """What has to be rebuilt when ENTITY changes (SPEC_117 S1E).

    \b
    This is a STRUCTURAL COUNT from the dependency graph. It is not a time
    estimate and not a cost estimate — nobody can defend a number that looks
    like one and isn't.

    \b
    Two kinds of edge count:
      - a ref() edge: a model that names the changed model directly;
      - a cross-entity read: another entity's metric that reads the changed
        entity through a CTE. This is the edge a text search misses, because
        the metric's terminal FROM is its own anchor, so grepping for the
        changed entity's name finds nothing.

    \b
    Examples:
      mesa blast-radius Customer
      mesa blast-radius Customer --json
    """
    from mesa_core.compiler.blast import blast_radius

    proj = _load(models_dir)
    result = blast_radius(proj, entity)

    if as_json:
        click.echo(json.dumps(result.to_dict(), indent=2))
        return

    click.echo(click.style(f"Blast radius: {result.entity}", bold=True))
    click.echo(f"  {result.count} model(s) rebuild")
    for layer, names in sorted(result.by_layer().items()):
        click.echo(f"  {layer}: {', '.join(names)}")
    if result.cross_entity_metrics:
        click.echo(
            f"  cross-entity metrics ({len(result.cross_entity_metrics)}): "
            f"{', '.join(result.cross_entity_metrics)}")
    click.echo(click.style(f"  basis: {result.basis}", fg="yellow"))


@cli.command("check-manifest")
@click.argument("manifest_path", type=click.Path(exists=False, dir_okay=False))
@click.option("--strict", is_flag=True,
              help="Exit 1 when any raw-to-raw edge is found.")
def check_manifest_cmd(manifest_path: str, strict: bool) -> None:
    """Find raw-to-raw edges in a dbt manifest (SPEC_117 S1E).

    \b
    A raw model never resolves another entity at build time. This reads the
    manifest's own depends_on edges, so it follows lineage rather than matching
    on a name suffix — a raw named anything at all is caught.

    \b
    A missing or unreadable manifest is an ERROR, not a skip. A gate that skips
    silently is not a gate: it reports health it never verified.

    \b
    Examples:
      mesa check-manifest target/manifest.json
      mesa check-manifest target/manifest.json --strict
    """
    from mesa_core.validate.manifest_check import (
        ManifestError,
        find_raw_to_raw_edges,
    )

    path = Path(manifest_path)
    if not path.is_file():
        click.echo(click.style(
            f"ERROR: no manifest at {path}. Run `dbt parse` first — a missing "
            f"manifest is an error, not a clean result.", fg="red", bold=True),
            err=True)
        sys.exit(2)

    try:
        manifest = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        click.echo(click.style(
            f"ERROR: cannot read {path}: {exc}", fg="red", bold=True), err=True)
        sys.exit(2)

    try:
        edges = find_raw_to_raw_edges(manifest)
    except ManifestError as exc:
        click.echo(click.style(f"ERROR: {exc}", fg="red", bold=True), err=True)
        sys.exit(2)

    if not edges:
        click.echo(click.style(
            "No raw-to-raw edges. Every raw model carries its keys and joins "
            "at the point of need.", fg="green"))
        return

    for edge in edges:
        click.echo(click.style(
            f"RAW-TO-RAW  {edge.model} depends on {edge.depends_on}",
            fg="yellow", bold=True))
        click.echo(
            f"  Carry {edge.depends_entity or edge.depends_on}'s system key "
            f"as-is inside SystemIds and join at the point of need — a "
            f"metric's CTE, or a view.")

    click.echo(click.style(
        f"{len(edges)} raw-to-raw edge(s).", fg="yellow"))
    if strict:
        sys.exit(1)


@cli.command("migrate-v2")
@click.option("--models-dir", default="models", metavar="DIR",
              help="Models directory.")
@click.option("--plan", "plan_only", is_flag=True,
              help="Produce the plan. This is the only mode that exists today.")
@click.option("--out", default=None, metavar="PATH",
              help="Write the plan here instead of stdout.")
def migrate_v2_cmd(models_dir: str, plan_only: bool, out) -> None:
    """Plan a V2 migration. READ-ONLY — it never edits a file (SPEC_117 S1E).

    \b
    Produces the inventory: every metric's pattern class (P0 own-only, P1 child
    aggregate, P2 terminal join, P3 multi-entity, P4 global scalar), and the
    key-availability verdict per cross-entity read.

    \b
    Every claim is labelled VERIFIED (parsed from the file) or UNVERIFIED
    (inferred). A plan that mixes the two without saying which is which is how
    a migration gets approved on a guess.

    \b
    `--apply` does not exist yet. S1G builds it, and only after Z1-Z4 have
    proved the shapes on real data.

    \b
    Examples:
      mesa migrate-v2 --plan
      mesa migrate-v2 --plan --out V2_MIGRATION_PLAN.md
    """
    from mesa_core.migrate_v2 import build_plan, render_plan

    proj = _load(models_dir)
    plan = build_plan(proj)
    text = render_plan(plan)

    if out:
        Path(out).write_text(text)
        click.echo(f"Wrote {out}")
    else:
        click.echo(text)

    if not plan_only:
        click.echo(click.style(
            "Note: --apply is not built. This run wrote nothing.", fg="yellow"))


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
