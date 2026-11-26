# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# MESA(tm) and Mesantic(tm) are trademarks of Mesantic LLC.
# ------------------------------------------------------------------------
"""
project.py — the file-based front door.

SPEC_66 Slice 2: ``load_project(path)`` walks a MESA four-tier project on disk
and builds plain dataclasses (``mesa_core.model``) for the compiler to consume.

This is the net-new artifact that lets the SAME compiler core read definitions
from files instead of from the Mesantic ORM. The on-disk format IS CAO's layout
(verified 2026-08-28) — this module does not invent a competing format.

Two project-file shapes are accepted (neither is mandatory):

  * ``mesa_project.yml`` — the net-new mesa-core project file (``mesa init``).
  * ``dbt_project.yml``    — CAO's shape: ``name`` + ``model-paths``.

When neither exists, the reader degrades to directory-name + conventional
``models/`` layout and records a load_error note rather than raising. A
hard-requirement on ``mesa_project.yml`` would make Slice 6 (the CAO
acceptance gate) unwinnable, because CAO has no such file.

Discipline: NEVER raise on a malformed file. Collect every parse problem into
``Project.load_errors`` and surface them — fail loud, but don't crash.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from mesa_core.model import Entity, Metric, View
from mesa_core.annotations import is_annotation_line, parse_annotations
from mesa_core.naming import entity_of_raw_model, entity_of_wide_model, norm
from mesa_core.validate.system_keys import parse_system_keys

try:
    import yaml
    _YAML_AVAILABLE = True
except ImportError:  # pragma: no cover — pyyaml is a declared dependency
    _YAML_AVAILABLE = False


# ── Regexes for on-disk parsing ──────────────────────────────────────────────

# {{ config(tags=[...]) }} — Jinja config line; not SQL, must be stripped first.
_CONFIG_BLOCK_RE = re.compile(r"^\s*\{\{\s*config\s*\(.*?\)\s*\}\}", re.DOTALL)

# {{ source('name', 'table') }} → capture name + table.
_SOURCE_RE = re.compile(
    r"\{\{\s*source\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*\)\s*\}\}",
    re.IGNORECASE,
)

# {{ ref('Name') }} → capture Name.
_REF_RE = re.compile(r"\{\{\s*ref\(\s*['\"]([^'\"]+)['\"]\s*\)\s*\}\}", re.IGNORECASE)

# Doctrine header lines in a raw entity file.
_RAW_ENTITY_RE = re.compile(r"^\s*--\s*RAW ENTITY\s*:\s*(.+?)\s*$", re.IGNORECASE)
_GRAIN_RE = re.compile(r"^\s*--\s*Grain\s*:\s*(.+?)\s*$", re.IGNORECASE)
_ID_RE = re.compile(r"^\s*--\s*ID\s*:\s*(.+?)\s*$", re.IGNORECASE)
_NATURAL_KEY_RE = re.compile(r"^\s*--\s*Natural key\s*:\s*(.+?)\s*$", re.IGNORECASE)

# Metric-layer doctrine header lines (SPEC_71 Group 3 / Group 4).
_OWNER_RE = re.compile(r"^\s*--\s*Owner\s*:\s*(.+?)\s*$", re.IGNORECASE)
_CONTRACT_RE = re.compile(r"^\s*--\s*Contract\s*:\s*(.+?)\s*$", re.IGNORECASE)
_METRIC_DESC_RE = re.compile(r"^\s*--\s*METRIC\s*:\s*(.+?)\s*$", re.IGNORECASE)

DEFAULT_WAREHOUSE = "Snowflake"


@dataclass(frozen=True)
class Project:
    """A loaded MESA project — the plain-dataclass view of a four-tier dir."""

    name: str
    default_warehouse: str
    entities: list[Entity] = field(default_factory=list)
    metrics: list[Metric] = field(default_factory=list)
    views: list[View] = field(default_factory=list)
    sources: dict = field(default_factory=dict)
    target_dir: str = "target"
    load_errors: list[str] = field(default_factory=list)
    # ``model name -> column names`` for every raw model a yml sidecar declares
    # (``schema.yml``, ``_raw.yml``). Empty when the project declares none —
    # TEST-001 then reports n_a rather than a pass it never earned.
    sidecar_columns: dict = field(default_factory=dict)
    # ``wide model name -> its SQL`` for every model in ``wide_layer/``.
    # SPEC_117 S1B decision D-6. WIDE-001 and WIDE-002 read this; before it
    # existed they reported n_a on every project, so two checks were decorative.
    # Empty when the project has no wide layer — the checks then say n_a, which
    # is honest, rather than passing on SQL they never read.
    wide_sql: dict = field(default_factory=dict)


# ── Path resolution ──────────────────────────────────────────────────────────

def _find_project_root(path: Path) -> Path:
    """Return the project root (the dir that holds the project file, if any).

    ``path`` may be the project root itself, or a ``models/`` dir whose parent
    is the root. CAO's layout is ``<root>/dbt_project.yml`` + ``<root>/models/``,
    so a caller pointing straight at ``models/`` still resolves the root.
    """
    p = path.resolve()
    for candidate in (p, p.parent):
        if (candidate / "mesa_project.yml").exists() or (candidate / "dbt_project.yml").exists():
            return candidate
    return p


def _resolve_models_dir(root: Path, path: Path) -> Path:
    """Resolve the four-tier models directory from the project root.

    Honors ``model-paths`` from ``dbt_project.yml`` when present; otherwise
    falls back to a conventional ``models/`` subdir, and finally to ``path``
    itself if it already looks like a models dir (has raw_layer/ etc.).
    """
    dbt_project = root / "dbt_project.yml"
    if dbt_project.exists() and _YAML_AVAILABLE:
        try:
            cfg = yaml.safe_load(dbt_project.read_text()) or {}
            model_paths = cfg.get("model-paths")
            if model_paths:
                first = model_paths[0] if isinstance(model_paths, list) else model_paths
                resolved = (root / first).resolve()
                if resolved.is_dir():
                    return resolved
        except Exception:
            pass  # fall through to defaults — never raise on a bad project file

    for candidate in (root / "models", path):
        if (candidate / "raw_layer").is_dir() or (candidate / "metric_layer").is_dir():
            return candidate.resolve()
    return (root / "models").resolve()


# ── Header / config stripping ────────────────────────────────────────────────

def _strip_config_and_header(sql: str) -> str:
    """Strip the leading ``{{ config(...) }}`` line and any ``--`` comment
    header block, returning the bare SQL body (WITH/SELECT ...)."""
    if not sql:
        return ""

    sql = _CONFIG_BLOCK_RE.sub("", sql, count=1)

    lines = sql.splitlines()
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        stripped = line.strip()
        if stripped == "" or stripped.startswith("--"):
            idx += 1
            continue
        break
    return "\n".join(lines[idx:])


def _parse_doctrine_header(sql: str) -> dict:
    """Extract the raw-layer doctrine header metadata (entity / grain / ID /
    natural key) as a dict. Missing keys are absent, not errors."""
    meta: dict = {}
    for line in sql.splitlines():
        m = _RAW_ENTITY_RE.match(line)
        if m:
            meta.setdefault("entity", m.group(1).strip())
            continue
        m = _GRAIN_RE.match(line)
        if m:
            meta.setdefault("grain", m.group(1).strip())
            continue
        m = _NATURAL_KEY_RE.match(line)
        if m:
            meta.setdefault("natural_key", m.group(1).strip())
            continue
    return meta


def _parse_metric_header(sql: str) -> dict:
    """Extract metric-layer doctrine header metadata (owner / contract /
    description) as a dict. Missing keys are absent, not errors.

    The header lines live ABOVE the SQL body in the authored file, so this
    reads the FULL file text (config block + comment header included) — the
    caller passes the raw file text, not the stripped body.

    ``description`` is the prose comment line(s) between the ``-- METRIC:``
    line and the ``-- Owner:`` line — the free-text "what this metric means".
    """
    meta: dict = {}
    prose: list[str] = []
    for line in sql.splitlines():
        m = _OWNER_RE.match(line)
        if m:
            meta.setdefault("owner", m.group(1).strip())
            continue
        m = _CONTRACT_RE.match(line)
        if m:
            meta.setdefault("contract", m.group(1).strip())
            continue
        m = _METRIC_DESC_RE.match(line)
        if m:
            meta.setdefault("description", m.group(1).strip())
            continue
        # A prose comment line: `-- text` that is not one of the known keys.
        stripped = line.strip()
        if stripped.startswith("--") and not stripped.startswith("-- "):
            # skip decorative separators like "----"
            continue
        if stripped.startswith("-- "):
            # SPEC_101 Slice 1: an annotation directive is machine metadata, not
            # prose. Without this skip a file whose only "description" is
            # `-- WIDE_TYPE: FLOAT` passed the documentation-completeness check.
            if is_annotation_line(line):
                continue
            text = stripped[3:].strip()
            if text and not _RAW_ENTITY_RE.match(stripped):
                prose.append(text)
    # Only treat prose as a description if a -- METRIC: line was present (so
    # the header is a metric doctrine header, not a raw entity's).
    if "description" in meta and prose:
        meta["description"] = " ".join(prose)
    return meta


def _parse_raw_identity_tests(yml_path: Path, entity_name: str) -> tuple[tuple[str, ...] | None, str | None]:
    """Read the raw sidecar (``_raw.yml``) and return the identity column's
    declared tests + description for the model ``<Entity>Raw``.

    Returns ``(tests_tuple, description)`` where ``tests_tuple`` is None when
    the sidecar is missing/unparseable, the model isn't declared, or the ID
    column has no tests declared.
    """
    if not yml_path.exists() or not _YAML_AVAILABLE:
        return None, None
    try:
        doc = yaml.safe_load(yml_path.read_text()) or {}
    except Exception:
        return None, None
    model_name = f"{entity_name}Raw"
    for model in doc.get("models", []) or []:
        if (model.get("name") or "") != model_name:
            continue
        for col in model.get("columns", []) or []:
            if (col.get("name") or "").upper() == "ID":
                tests = col.get("tests") or []
                tests_tuple = tuple(t for t in tests if isinstance(t, str))
                desc = col.get("description")
                return tests_tuple, (desc if isinstance(desc, str) else None)
    return None, None


def _first_source_ref(sql: str) -> tuple[str, str]:
    """Return (source_name, base_table_name) from the first ``source()`` ref,
    or ("", "") if none. Deterministic; Slice 3/6 may refine the spine choice."""
    m = _SOURCE_RE.search(sql)
    if m:
        return m.group(1), m.group(2)
    return "", ""


def _parse_wide_join_type(wide_yml_path: Path, entity_name: str) -> str:
    """Read the wide-layer sidecar (``_wide.yml``) and return the entity's
    declared wide-layer JOIN type (INNER vs LEFT).

    The join type is entity config, so it lives as a structured
    ``meta.wide_join_type`` key on the ``<Entity>Wide`` model (SPEC_72 Slice 2).
    Returns the default LEFT when the sidecar is missing/unparseable, the model
    isn't declared, or no ``wide_join_type`` key exists — never silently drops a
    row that lacks one metric.
    """
    if not wide_yml_path.exists() or not _YAML_AVAILABLE:
        return "LEFT"
    try:
        doc = yaml.safe_load(wide_yml_path.read_text()) or {}
    except Exception:
        return "LEFT"
    model_name = f"{entity_name}Wide"
    for model in doc.get("models", []) or []:
        if (model.get("name") or "") != model_name:
            continue
        meta = model.get("meta") or {}
        jt = meta.get("wide_join_type")
        if isinstance(jt, str) and jt.strip().upper() in ("INNER", "LEFT"):
            return jt.strip().upper()
    return "LEFT"


# ── Layer loaders ────────────────────────────────────────────────────────────

def _load_entities(models_dir: Path, warehouse: str, errors: list[str]) -> list[Entity]:
    """Load every raw entity, in either on-disk layout.

    Two layouts exist in the product and both have to work (SPEC_117 D-6):

      * ``raw_layer/<Entity>/<Entity>Raw.sql`` — one subfolder per entity.
        This is what mesa-core's own quickstart uses.
      * ``raw_layer/raw_<entity>.sql`` — flat files, no subfolders. This is
        what all four zoos use, and before S1A the loader found zero entities
        in any of them, so ``mesa evaluate`` proved nothing about the tooling.

    The entity name for a flat file comes from the ``<Entity>_Metrics`` folder
    whose ``norm()`` matches, falling back to title-case of the stem. That
    fallback matters: a project can have a raw with no metrics yet.
    """
    entities: list[Entity] = []
    raw_dir = models_dir / "raw_layer"
    if not raw_dir.is_dir():
        errors.append(f"raw_layer/ not found under {models_dir}")
        return entities

    # Flat layout: raw_*.sql sitting directly in raw_layer/.
    flat_files = sorted(p for p in raw_dir.glob("*.sql") if p.is_file())
    if flat_files:
        metric_entities = _metric_entity_names(models_dir)
        for sql_file in flat_files:
            entity_name = _entity_name_for_flat_raw(sql_file.stem, metric_entities)
            entity = _build_entity(
                models_dir, raw_dir, sql_file, entity_name, warehouse, errors)
            if entity is not None:
                entities.append(entity)
        return entities

    # Subfolder layout: raw_layer/<Entity>/<Entity>Raw.sql.
    for sub in sorted(raw_dir.iterdir()):
        if not sub.is_dir():
            continue
        # <Entity>/<Entity>Raw.sql
        sql_files = sorted(sub.glob("*.sql"))
        if not sql_files:
            errors.append(f"raw_layer/{sub.name}/ has no .sql definition file")
            continue
        entity = _build_entity(
            models_dir, raw_dir, sql_files[0], sub.name, warehouse, errors)
        if entity is not None:
            entities.append(entity)
    return entities


def _metric_entity_names(models_dir: Path) -> dict[str, str]:
    """``norm(entity) -> entity`` for every ``<Entity>_Metrics`` folder.

    Used to recover the real casing of an entity from a flat raw file name:
    ``raw_lineitem.sql`` should resolve to ``LineItem``, not ``Lineitem``.
    """
    out: dict[str, str] = {}
    metric_dir = models_dir / "metric_layer"
    if not metric_dir.is_dir():
        return out
    for sub in sorted(metric_dir.iterdir()):
        if sub.is_dir() and sub.name.endswith("_Metrics"):
            entity = sub.name[: -len("_Metrics")]
            out[norm(entity)] = entity
    return out


def _entity_name_for_flat_raw(stem: str, metric_entities: dict[str, str]) -> str:
    """Recover an entity name from a flat raw file's stem.

    ``raw_lineitem`` -> ``LineItem`` when a ``LineItem_Metrics`` folder exists,
    otherwise ``Lineitem``. The metric folder is the authority because it is
    where the author wrote the casing down.
    """
    entity = entity_of_raw_model(stem) or norm(stem)
    return metric_entities.get(entity, entity[:1].upper() + entity[1:])


def _build_entity(models_dir: Path, raw_dir: Path, sql_file: Path,
                  entity_name: str, warehouse: str,
                  errors: list[str]) -> Entity | None:
    """Read one raw file and build its Entity. None when the file can't be read."""
    try:
        sql = sql_file.read_text()
    except OSError as exc:
        errors.append(f"cannot read {sql_file}: {exc}")
        return None

    header = _parse_doctrine_header(sql)
    source_name, base_table_name = _first_source_ref(sql)

    identity_tests, identity_description = _parse_raw_identity_tests(
        raw_dir / "_raw.yml", entity_name)
    wide_join_type = _parse_wide_join_type(
        models_dir / "wide_layer" / "_wide.yml", entity_name)

    return Entity(
        entity_name=entity_name,
        base_table_name=base_table_name,
        source_name=source_name,
        warehouse=warehouse,
        identity_column="ID",
        definition_sql=sql,
        grain_description=header.get("grain"),
        grain_columns=None,
        uniqueness=None,
        identity_tests=identity_tests,
        identity_description=identity_description,
        wide_join_type=wide_join_type,
        system_keys=parse_system_keys(sql),
        raw_model_name=sql_file.stem,
    )


def _load_metrics(models_dir: Path, errors: list[str]) -> list[Metric]:
    metrics: list[Metric] = []
    metric_dir = models_dir / "metric_layer"
    if not metric_dir.is_dir():
        errors.append(f"metric_layer/ not found under {models_dir}")
        return metrics

    for sub in sorted(metric_dir.iterdir()):
        if not sub.is_dir():
            continue
        if not sub.name.endswith("_Metrics"):
            errors.append(f"metric_layer/{sub.name}/ — expected <Entity>_Metrics naming")
            continue
        entity_name = sub.name[: -len("_Metrics")]

        for sql_file in sorted(sub.glob("*.sql")):
            try:
                sql = sql_file.read_text()
            except OSError as exc:
                errors.append(f"cannot read {sql_file}: {exc}")
                continue
            metric_name = sql_file.stem
            header = _parse_metric_header(sql)
            body = _strip_config_and_header(sql)
            # SPEC_101 Slice 1: read annotations from the RAW file text — the
            # stripped `body` no longer carries the leading comment block, which
            # is exactly where these directives live.
            annotations = tuple(sorted(parse_annotations(sql).items()))
            if not body.strip():
                errors.append(f"{sql_file}: empty SQL body after stripping config/header")
                continue
            metrics.append(Metric(
                metric_name=metric_name,
                entity_name=entity_name,
                definition_sql=body,
                owner=header.get("owner"),
                contract=header.get("contract"),
                description=header.get("description"),
                annotations=annotations,
            ))
    return metrics


def _load_views(models_dir: Path, errors: list[str]) -> list[View]:
    views: list[View] = []
    view_dir = models_dir / "view_layer"
    if not view_dir.is_dir():
        errors.append(f"view_layer/ not found under {models_dir}")
        return views

    for sql_file in sorted(view_dir.glob("*.sql")):
        try:
            sql = sql_file.read_text()
        except OSError as exc:
            errors.append(f"cannot read {sql_file}: {exc}")
            continue

        # Infer the entity from the wide model it reads. Both naming styles
        # have to work: `{{ ref('CustomerWide') }}` and `{{ ref('wide_customer') }}`.
        # Before S1A only the suffix style was recognised, so every view in the
        # zoos loaded with an empty entity name.
        entity_name = ""
        metric_entities = _metric_entity_names(models_dir)
        for m in _REF_RE.finditer(sql):
            ref = m.group(1)
            resolved = entity_of_wide_model(ref)
            if resolved:
                # Prefer the author's casing when a metric folder declares it.
                # The fallback title-cases the RESOLVED entity, not the ref —
                # using the ref here produced `Wamma` for `wide_gamma`.
                entity_name = metric_entities.get(
                    resolved, resolved[:1].upper() + resolved[1:])
                break

        views.append(View(
            view_name=sql_file.stem,
            entity_name=entity_name,
            definition_sql=sql,
        ))
    return views


def _load_sources(models_dir: Path, errors: list[str]) -> dict:
    """Load declared sources from ``sources/*.yml`` and from ``models/*.yml``.

    SPEC_117 S1A: the zoos declare their sources in ``models/_tpch_sources.yml``
    — a dbt convention — not in a ``sources/`` subfolder. Reading only the
    subfolder meant every ``source('tpch', ...)`` in every zoo came back as
    undeclared, which is a false failure on a healthy project.

    Both locations are read. A source declared in both is not an error; the
    later file wins, which matches dbt's own last-definition-wins behaviour.
    """
    sources: dict = {}
    if not _YAML_AVAILABLE:
        errors.append("pyyaml not available — sources not parsed")
        return sources

    yml_files: list[Path] = []
    src_dir = models_dir / "sources"
    if src_dir.is_dir():
        yml_files.extend(sorted(src_dir.glob("*.yml")))
    # dbt convention: source declarations sit beside the models.
    yml_files.extend(sorted(models_dir.glob("*.yml")))
    # A project may point at a subdirectory of models/ (the zoos keep their
    # MESA models in models/mesa/ and declare sources one level up, in
    # models/_tpch_sources.yml). Look there too rather than reporting a
    # healthy project as having undeclared sources.
    if models_dir.parent != models_dir:
        yml_files.extend(sorted(models_dir.parent.glob("*.yml")))

    if not yml_files:
        errors.append(f"no source declarations found under {models_dir}")
        return sources

    for yml_file in yml_files:
        try:
            doc = yaml.safe_load(yml_file.read_text()) or {}
        except Exception as exc:
            errors.append(f"cannot parse {yml_file}: {exc}")
            continue

        for src in doc.get("sources", []) or []:
            name = src.get("name")
            if not name:
                errors.append(f"{yml_file}: source entry missing 'name'")
                continue
            tables = [t.get("name") for t in (src.get("tables", []) or []) if t.get("name")]
            sources[name] = {
                "database": src.get("database"),
                "schema": src.get("schema"),
                "tables": tables,
            }
    return sources


# ── Public entry point ───────────────────────────────────────────────────────

def _load_sidecar_columns(models_dir: Path) -> dict:
    """``model name -> declared column names`` for every raw model a yml declares.

    Reads ``models/*.yml`` and ``raw_layer/*.yml`` (``schema.yml``, ``_raw.yml``).
    Only raw models are kept (``entity_of_raw_model`` resolves them), so a source
    file or a view's yml never appears. Never raises: an unreadable file is
    skipped, and TEST-001 reports n_a when nothing was loaded.
    """
    out: dict = {}
    if not _YAML_AVAILABLE:
        return out
    files: list[Path] = sorted(models_dir.glob("*.yml"))
    raw_dir = models_dir / "raw_layer"
    if raw_dir.is_dir():
        files.extend(sorted(raw_dir.glob("*.yml")))
    for yml in files:
        try:
            doc = yaml.safe_load(yml.read_text()) or {}
        except Exception:  # noqa: BLE001 — one bad yml must not stop the load
            continue
        if not isinstance(doc, dict):
            continue
        for model in doc.get("models", []) or []:
            if not isinstance(model, dict):
                continue
            name = model.get("name") or ""
            if not name or not entity_of_raw_model(name):
                continue
            cols = [str(c.get("name")) for c in (model.get("columns") or [])
                    if isinstance(c, dict) and c.get("name")]
            if cols:
                out[name] = tuple(cols)
    return out


def _load_wide_sql(models_dir: Path) -> dict:
    """``wide model name -> SQL`` for every model in ``wide_layer/``.

    SPEC_117 S1B (D-6). The wide layer is generated, but it is still authored
    SQL on disk and the two wide checks have to read it: WIDE-001 looks for the
    same key in two structs, WIDE-002 for a resolved foreign ID surviving into
    the wide. Without this the loader exposed no wide SQL at all and both
    checks reported n_a on every project — two checks that never ran.

    Never raises: an unreadable file is skipped, and the checks report n_a when
    nothing was loaded rather than a pass they never earned.
    """
    out: dict = {}
    wide_dir = models_dir / "wide_layer"
    if not wide_dir.is_dir():
        return out
    for sql_file in sorted(wide_dir.glob("*.sql")):
        try:
            out[sql_file.stem] = sql_file.read_text()
        except OSError:
            continue
    return out


def load_project(path: str | Path) -> Project:
    """Load a MESA four-tier project from disk.

    ``path`` may be the project root (holds a project file + ``models/``) or
    the ``models/`` dir directly. Returns a ``Project`` with any parse problems
    collected in ``.load_errors`` — this function never raises on malformed
    input.
    """
    errors: list[str] = []
    p = Path(path).expanduser().resolve()

    root = _find_project_root(p)
    models_dir = _resolve_models_dir(root, p)

    name = root.name
    warehouse = DEFAULT_WAREHOUSE

    # Read the project file for name + default warehouse (either shape).
    for proj_name in ("mesa_project.yml", "dbt_project.yml"):
        proj_file = root / proj_name
        if proj_file.exists() and _YAML_AVAILABLE:
            try:
                cfg = yaml.safe_load(proj_file.read_text()) or {}
            except Exception as exc:
                errors.append(f"cannot parse {proj_file}: {exc}")
                continue
            if cfg.get("name"):
                name = str(cfg["name"])
            if proj_name == "mesa_project.yml" and cfg.get("default_warehouse"):
                warehouse = str(cfg["default_warehouse"])
            break
        elif proj_file.exists():
            errors.append(f"pyyaml not available — cannot parse {proj_file}")

    entities = _load_entities(models_dir, warehouse, errors)
    metrics = _load_metrics(models_dir, errors)
    views = _load_views(models_dir, errors)
    sources = _load_sources(models_dir, errors)
    sidecar_columns = _load_sidecar_columns(models_dir)
    wide_sql = _load_wide_sql(models_dir)

    return Project(
        name=name,
        default_warehouse=warehouse,
        entities=entities,
        metrics=metrics,
        views=views,
        sources=sources,
        target_dir="target",
        load_errors=errors,
        sidecar_columns=sidecar_columns,
        wide_sql=wide_sql,
    )
