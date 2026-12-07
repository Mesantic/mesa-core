# The MESA Rulebook

This is the reference every `mesa evaluate` pointer sends you to. It documents the
rules MESA grades against, grouped the same way the scorecard groups them, so a
"read the MESA Rulebook — 'Hashed Identity'" line lands you in the right place.

MESA's whole bet is that a semantic layer has to govern two halves that every other
tool treats as one: **identity** (what a `Customer` *is*) and **interpretation**
(what a `Customer` *means*). Most tools start at meaning and assume identity was
already solved by whatever table happened to have an ID column. MESA makes both
halves explicit, owned, and reviewable. Every rule below traces back to closing one
silent assumption the rest of the industry tolerates.

---

## 1. The four tiers

Data flows one direction, and each tier has exactly one job. No layer is skipped,
no logic lives outside its tier.

```
RAW LAYER (Tier 1)      →  METRIC LAYER (Tier 2)  →  WIDE LAYER (Tier 3)  →  VIEW LAYER (Tier 4)
  Business concepts          One file = one metric    Pure assembly           Consumer-facing views
  Hashed IDs, PascalCase     2 columns: ID + value   SELECT whole STRUCTs    WHERE filters allowed
  No calculations            INNER JOIN only         No logic, no CASE       ID aliased for BI
```

If you find yourself writing logic from one tier into another, stop — that's the
moment you're about to break the contract.

### What "entity" means

An entity is a raw material, not a metaphor for one. Think of a materials list for
a bridge deck: cement, water, gravel, sand. Each one *just is* what it is — nobody
asks "what does this bag of cement mean?" It has an identity, and that identity is
stable and uninterpreted. That's the Raw Layer. The mixing ratio — water-cement,
aggregate proportions, the psi the mix cures to — is the Metric Layer. Nobody
confuses the bag of cement with the psi rating. That one sentence is the entire
Raw/Metric boundary.

---

## 2. Hashed identity

Every Raw Layer table carries a **hashed surrogate key** built from the source
system and the source ID together:

```sql
-- Snowflake
BASE64_ENCODE(SHA2(CONCAT(source_system, '-', source_id), 256)) AS ID

-- BigQuery
TO_BASE64(SHA256(CONCAT(source_system, '-', source_id))) AS ID
```

The `source_system` prefix is load-bearing. Without it, source-system-1's ID `123`
and source-system-2's ID `123` hash to the same value and silently merge two
different entities. This is the fat-finger join the hashed ID exists to make
impossible — it has happened in production.

A bare source key (`p.part_id AS ID`) is never a valid MESA identity.

---

## 3. Grain

One Raw Layer table = one business entity = one grain. "One row = one policy." If
the reality is "one row per policy per month," that's a snapshot, and it belongs in
the Metric Layer, not here.

The grain is stated in the doctrine header's `-- Grain:` line, and it is *proven*
by the `unique` + `not_null` tests on the ID column in the sidecar. A grain that's
written down but never tested is a claim nobody verified — the test is the
empirical backstop.

A join with no key equality, or a cross-row aggregate in the Raw Layer, can
silently multiply rows and corrupt the grain. Collapse it (aggregate, or
`QUALIFY` / `ROW_NUMBER() = 1`), or move the aggregate up to the Metric Layer.

---

## 4. Entity isolation & system keys

A raw model never resolves another entity. A relationship is **carried at the Raw
Layer as a key and joined where it's needed** — in a metric's CTE, or in a view.

The key is the **system key**: the value as it already sits in this entity's own
source (an account number, a policy number, a foreign key from the source system).
It's carried as-is in the entity's system-ID STRUCT. It's never hashed. The only
hash in a Raw Layer table is the entity's own `ID`.

```sql
STRUCT(OrderEvent.customer_number AS CustomerNumber,
       OrderEvent.agent_number    AS AgentNumber) AS SystemIds   -- carried as-is, never hashed
```

The wide layer carries `SystemIds` through no matter what. A metric may use a
system key inside its join, but never in its two output columns. A view exposes one
only when the consumer's tool needs it — to join back to source-system data, for
example.

This is why cross-entity reads get flagged on the scorecard: a metric reaching
another entity's raw directly usually means the key was never carried at the Raw
Layer first. Carry the key, then join where it's needed.

**A raw model never joins or `ref()`s another entity's raw, and there is no
exception.** A system key can always be carried, so the join can always happen
later. Joining its *own* source tables is unlimited and expected — a real entity
routinely joins 15+ sources, and source count is never a finding. The finding is
*resolving another entity* at build time, for two reasons. It moves the
relationship out of the carried key and into build SQL, where nobody reading the
STRUCTs can see it. And it makes every rebuild pay that join's full scan whether or
not anything downstream reads the columns it produced. Joined at the point of need,
the cost lands only on the metric or view that uses it.

Never hash another entity's key in a raw model. Carry it as-is; the join matches on
the system key.

**Metrics read a second entity only through a CTE.** The CTE filters or aggregates
that entity's rows down to the anchor's grain, and the final select joins it to the
anchor on a system key both entities carry. The anchor's Raw Layer table is the only
thing in the terminal `FROM`; the second entity never appears outside its CTE. The
filter belongs inside the CTE, not in the `ON` clause of a terminal join. The key
comes from the second entity at the moment it's needed — it is not stored on the
anchor, and it doesn't appear in the metric's output.

A worked example of this shape: aggregate `SalesOpportunity` to one row per
`AccountId` in a CTE, then `LEFT JOIN` that onto `Account` on the account's own
system key. That passes. Joining two entity-scoped CTEs that only line up because
both filter on the same literal value — with no shared key — is not this pattern;
that is the violation the rule exists to catch.

---

## 5. Metric governance

**One file = one metric = one owner.** Each metric file returns exactly two
columns — `ID` and the metric value — and carries a header that names its owner,
its contract (the grain it returns), and what it means:

```sql
-- METRIC: TenureDays
-- Days since inception, as of today.
-- Owner: Retention Analytics
-- Contract: 1 row per policy ID = 1:1
```

Bundling two metrics into one file makes "which metric changed" ambiguous and
undoes git blame. An unowned metric is a metric nobody answers for. A missing
contract means a downstream join can't trust the row count.

### Naming conventions

Metric names are a type signal — an analyst should be able to tell a binary from
a count from a date just by reading the name. The table:

| Pattern | Prefix/Suffix | Example |
|---|---|---|
| Binary/boolean | `Is` / `Has` | `IsLive`, `HasPended` |
| Count | `NumberOf` | `NumberOfCasesLast30Days` |
| Distinct count | `NumberOfDistinct` | `NumberOfDistinctProducts` |
| Average | `AverageNumberOf` | `AverageNumberOfEmployees` |
| Date | `Date` suffix | `FirstContractDate` |
| Timeframe | include exact days | `NumberOfCasesClosedLast30Days` |
| Previous / next | `Previous` / `Next` prefix | `NextRenewalDate` |
| Unit of measure | prefix with unit | `MonthsToLive`, `SecondsToAnswer` |

---

## 6. Enrichment

A "thin" entity is a system concept wearing a business name — a 4-column
"Customer" is not a real entity, because it can't answer questions without a
cross-entity join. A well-enriched entity carries 30–80 stable business attributes
(name, address, industry, tenure, tier) so it can answer more questions on its own
grain.

`mesa evaluate` counts the attributes *you've declared* and warns when an entity is
thin. The cross-source *suggestions* for fields you haven't mapped yet — "25
candidate fields found across 3 connected sources" — are a Mesantic feature, not
part of the free definitions-only check.

---

## 7. Documentation

Three things make a definition reviewable without reading the SQL line by line:

1. **The doctrine header** — the five-line block at the top of a Raw Layer file
   (`-- RAW ENTITY`, `-- Grain`, `-- ID`, `-- Doctrine`) that states the grain,
   the ID formula, and any doctrine notes. A reviewer checks the header before the
   query.
2. **Metric descriptions** — a one-line "what this means" above `-- Owner:`.
   A metric with no description is a number with no story.
3. **Sidecar column descriptions** — the `_raw.yml` description on the ID column is
   where the hashed-ID rule gets documented for the next person.

---

## 8. Safety rules

MESA-SEC-001 through -007 scan for security and safety issues in the SQL itself.
`mesa evaluate` reports all of them as scorecard lines; `mesa validate` gates on
the blocking subset.

| Rule | What it catches | Severity |
|---|---|---|
| SEC-001 | Hardcoded secrets (AWS keys, credentials, private keys, JWTs, high-entropy literals) | blocking |
| SEC-002 | PII literals (SSNs, email addresses) | warn |
| SEC-003 | Bare `CAST` — use `SAFE_CAST` / `TRY_CAST` | warn |
| SEC-004 | Division without `NULLIF(..., 0)` | warn |
| SEC-005 | `LEFT/RIGHT JOIN` to a `ref()` in the metric layer — use `INNER JOIN` | blocking |
| SEC-006 | Text comparisons without `UPPER()`/`LOWER()` case-folding | warn |
| SEC-007 | `SELECT DISTINCT` as a dedup crutch | warn |

`evaluate` is the mirror; `validate` is the gate. The two are deliberately
different commands: `evaluate` grades everything and never fails a build by
default, `validate` refuses bad code and exits non-zero.

---

## 9. The wide layer is a required artifact, not a scaffold nicety

Every warehouse needs "join the raw entity to its metrics and hand the result to
the View Layer" solved somehow. The shape of that solution is warehouse-dependent:

- **BigQuery** — native and zero-maintenance: `SELECT Entity, EntityMetric` as
  plain typed STRUCTs. No cast wrapper, no combiner needed.
- **Snowflake** — needs an explicit typed cast per metric
  (`OBJECT_CONSTRUCT_KEEP_NULL(...)::OBJECT(<TYPE>)`), which is why the Snowflake
  path assembles the wide table as one typed OBJECT per metric.
- **Redshift / DuckDB** — a qualified wildcard with no typed cast, closer to
  BigQuery's zero-maintenance shape than Snowflake's.

Whatever the dialect, one rule does not change: **a new raw entity is not done
until it has a wide-layer file.** `mesa new entity` stamps a wide-layer *stub*
automatically — a placeholder that references the raw table but joins no metrics,
because at scaffold time there are none to join. That stub is not the finished
artifact. Once the entity has its first metric file, regenerate the wide layer:

```
mesa compile <Entity>    # or: mesa build
```

and again every time a metric file is added or removed. `mesa build --check` (and
`mesa validate`'s wide-layer drift check) is the automated way to confirm the
committed wide file still matches what the compiler produces today — but a human
adding a new entity has to run the regeneration locally; the check only fires when
you ask it to, not when you edit a metric file.

---

## 10. mesa-core compiles Snowflake SQL — it never connects to Snowflake

mesa-core emits Snowflake-dialect SQL (the `BASE64_ENCODE(SHA2(...))` hashed-ID
idiom in section 2, the `OBJECT_CONSTRUCT_KEEP_NULL(...)::OBJECT(...)` wide-layer
cast in section 9) but it never opens a live connection to a Snowflake account.
Connection and authentication — username/password, key-pair, RSA passphrases,
environment-variable and secrets-manager references — is a Mesantic concern, not a
mesa-core one. It lives in `mesa-governance-api`; see its
`docs/WAREHOUSE_CONNECTIONS.md` for the connection reference.

This is a boundary, not a gap. A solo developer who forks mesa-core can compile
and validate every dialect on one laptop with no account and no credentials — which
is exactly the boundary that keeps mesa-core MIT and freely forkable. Adding
connection or auth code here would pull in live-credential handling and break that
boundary. If a future contributor reaches for a connector while working on
mesa-core, the answer is: that code belongs in Mesantic, not here.

---

## 11. MESA-CORE immutable rules

These rules define the structural contract of MESA itself. They're enforced in
code (`mesa_core/validate/core_rules.py`), not configuration, so no migration or
API call can remove them. They apply to both authoring paths:

- **Guided authoring** (`POST /v1/metrics/guided`): the user provides an entity
  name, metric name, and an expression. The API generates canonical SQL, so
  CORE-001 through CORE-004 are structurally impossible — they're listed as
  "bypassed by guided authoring" in the registry.
- **Raw SQL authoring** (`POST /v1/metrics`): the user provides full
  `definition_sql`. All rules are checked before saving. Any violation returns
  HTTP 422 with the specific rule code.

There's no override path for any of these.

| Rule | Name | What it catches | Severity |
|---|---|---|---|
| MESA-CORE-001 | No raw warehouse paths | Three-part paths in FROM/JOIN (`raw_db.prod.orders`) | blocking |
| MESA-CORE-002 | No SELECT * | Non-deterministic column lists break wide table assembly | blocking |
| MESA-CORE-003 | Identity column required | Every metric must SELECT the entity's ID column as its first output | blocking |
| MESA-CORE-004 | Single metric output column | One file = one metric = one owner; multiple output columns are ambiguous | blocking |
| MESA-CORE-005 | No ID alias collision | An expression that aliases to `ID` produces a duplicate join key | blocking |
| MESA-CORE-006 | Non-trivial expression | A bare column passthrough is not a metric — it has no owner and no business rule | blocking |
| MESA-CORE-007 | No dynamic SQL | `EXECUTE IMMEDIATE`, `sp_executesql`, `IDENTIFIER(...)` defeat every static validator | blocking |
| MESA-CORE-008 | Jinja allowlist | Only `{{ ref(...) }}`, `{{ source(...) }}`, and `{{ config(...) }}` — arbitrary Jinja variables inject SQL at compile time | blocking |
| MESA-CORE-009 | Cross-entity anchor-only terminal FROM | When a metric reads a second entity, that entity lives only inside a WITH CTE | blocking |
| MESA-CORE-010 | Cross-entity filter inside CTE | A filter in the terminal ON silently turns the LEFT JOIN into an INNER JOIN | blocking |
| MESA-CORE-011 | No SystemIds path in output | A metric's output is exactly two columns: identity and value — a key in the output leaks an internal identifier into the wide layer | blocking |

MESA-CORE-009 through MESA-CORE-011 correspond to the three V2 cross-entity rules
documented in section 4 (entity isolation). They're the enforcement layer for the
"carry the key, join where needed" pattern — the checks that make it a gate rather
than guidance.

---

## 12. View Layer rules

The View Layer (Tier 4) has its own set of immutable rules, enforced in the same
`core_rules.py` file as the MESA-CORE rules. A View may only read from a WideTable
— it's the consumer-facing tier, not a place to reach back into raw sources or
define new metrics.

| Rule | Name | What it catches | Severity |
|---|---|---|---|
| VIEW-CORE-001 | Views may only ref() a WideTable | Any `ref()` that doesn't end in `WideTable` — a View reading a raw entity, metric, or another view skips the wide layer and re-derives joins the wide already did | blocking |
| VIEW-CORE-002 | No new metric definitions | Aggregate functions (`SUM`, `AVG`, `COUNT`, etc.) — new aggregations belong in the Metric Layer | blocking |
| VIEW-CORE-003 | Entity ID aliased as `<EntityName>ID` | The ID must be surfaced as `CustomerID`, `PolicyID`, etc. for downstream BI joins to work | blocking |
| VIEW-CORE-004 | No raw source references | `{{ source(...) }}` in a View bypasses the entire governance stack | blocking |

The View Layer exists to filter, rename, and reshape what the WideTable already
assembled. The moment a View reaches backward into raw data or defines a new
aggregation, it's doing two tiers' worth of work — which breaks the DAG contract
and makes lineage untrustworthy.

---

## 13. Raw Boundary checks (SPEC_117)

These checks were added with the V2 raw entity migration. They enforce the
carry-and-join pattern at the scorecard level, with severity calibrated to avoid
false positives on legitimate shapes (global scalars, multi-hop metrics). The
source of truth is `mesa_core/evaluate/raw_boundary.py`.

### Metric checks (METRIC-*)

| Check | What it detects | Severity |
|---|---|---|
| METRIC-001 | A second entity in the terminal FROM, or a filter in the terminal ON | warn |
| METRIC-002 | A SystemIds path appears in the metric's two output columns | warn |
| METRIC-003 | A terminal join key isn't declared in both entities' `SystemIds` | warn |
| METRIC-004 | A single CTE reads 2+ non-anchor entities (multi-hop metric) | info — no grade cost |
| METRIC-005 | A scalar CTE with no join key (global scalar via CROSS JOIN) | info — no grade cost |

METRIC-004 and METRIC-005 are `info` specifically because those shapes are
*correct*. AVG and COUNT DISTINCT don't roll up through an intermediate grain, so a
multi-hop metric can't be split into one CTE per entity without changing the number.
A global scalar ("latest order date in the dataset") has no key to join on, so
CROSS JOIN is the right answer. The info line names it so a reviewer knows the
shape was considered, not overlooked.

### Raw entity checks (STRUCT-005 through STRUCT-012)

| Check | What it detects | Severity |
|---|---|---|
| STRUCT-005 | A raw model `ref()`s or joins another entity's raw | warn |
| STRUCT-006 | An entity has no metric and no view reading it | warn |
| STRUCT-007 | A column appears in the SQL but isn't named in the sidecar | info |
| STRUCT-008 | A raw model contains a hash that isn't its own ID | info (blocked by `mesa validate`) |
| STRUCT-009 | The same system key is carried twice in the same raw entity | warn |
| STRUCT-010 | A system key is wrapped in an extra STRUCT layer | warn |
| STRUCT-011 | A raw uses INNER JOIN on a shared source, which can drop rows | warn |
| STRUCT-012 | A foreign key appears as a component of the entity's own composite ID | info |

STRUCT-008 is worth explaining: it reports `info` on the scorecard because a hash
inside a nested array for a child-row ID is a legitimate pattern — scoring it as
`warn` would punish correct work. But `mesa validate` still blocks it, because the
verifier can't tell a child-row hash from a foreign-entity hash statically. The
distinction is "the scorecard grades by effect; the gate blocks by presence."

### Wide layer and View checks

| Check | What it detects | Severity |
|---|---|---|
| WIDE-001 | A wide-layer file carries the SystemIds STRUCT more than once | warn |
| WIDE-002 | A wide-layer file carries a foreign entity's hashed ID as a packed column | warn |
| VIEW-001 | A View uses GROUP BY with no date filter (a full-scan aggregation) | warn |

### Test checks

| Check | What it detects | Severity |
|---|---|---|
| TEST-001 | A column declared in the yml sidecar doesn't exist in the model's SQL output | warn |

TEST-001 catches stale sidecar declarations before they become build-time binder
errors. A yml test on a column the raw no longer outputs fails at dbt run time with
a confusing "column not found" message — TEST-001 surfaces it at `mesa evaluate`
time, before anything is built.

---

## 14. Scorecard check reference

Every check code maps to a Rulebook section. When `mesa evaluate` or `mesa validate`
points you here with a check code, find it in this table.

### STRUCTURE & DAG (STRUCT-001 to STRUCT-004)

| Code | Check | Gate? | Section |
|---|---|---|---|
| STRUCT-001 | Broken `ref()` or undeclared `source()` | validate | §1 |
| STRUCT-002 | Orphaned metric (entity doesn't exist) | validate | §1 |
| STRUCT-003 | Tier crossing — View reads raw, metric reads wide | warn only | §1 |
| STRUCT-004 | Declared source that nothing reads | warn only | §1 |

### IDENTITY & GRAIN (IDENT-001 to IDENT-004)

| Code | Check | Gate? | Section |
|---|---|---|---|
| IDENT-001 | Identity is a canonical hashed surrogate | validate | §2 |
| IDENT-002 | Doctrine header declares a grain | warn only | §3 |
| IDENT-003 | Grain-guard clean (no fan-out join or cross-row aggregate) | warn only | §3 |
| IDENT-004 | Fanout / join-cost signal | n/a (requires live warehouse) | §3 |

### METRIC GOVERNANCE (GOV-001 to GOV-005)

| Code | Check | Gate? | Section |
|---|---|---|---|
| GOV-001 | One file = one metric (no bundled outputs) | validate | §5 |
| GOV-002 | Every metric has an `-- Owner:` | warn only | §5 |
| GOV-003 | Every metric has a `-- Contract:` | warn only | §5 |
| GOV-004 | Metric name matches the naming convention table | warn only | §5 |
| GOV-005 | ID column has `unique` + `not_null` tests in the sidecar | warn only | §3 |

### ENRICHMENT & DOCS (ENRICH-001, DOC-001 to DOC-004)

| Code | Check | Gate? | Section |
|---|---|---|---|
| ENRICH-001 | Entity carries ≥12 enrichment fields (warns below floor) | warn only | §6 |
| DOC-001 | Doctrine header present and not a placeholder | warn only | §7 |
| DOC-002 | Every metric has a description | warn only | §7 |
| DOC-003 | ID column described in the sidecar | warn only | §7 |
| DOC-004 | Entity reads at least one declared source | warn only | §7 |

### SAFETY (MESA-SEC-001 to MESA-SEC-007)

| Code | Check | Gate? | Section |
|---|---|---|---|
| MESA-SEC-001 | No hardcoded secrets | validate | §8 |
| MESA-SEC-002 | No PII literals | warn only | §8 |
| MESA-SEC-003 | No bare `CAST` — use `SAFE_CAST` / `TRY_CAST` | warn only | §8 |
| MESA-SEC-004 | Division guarded with `NULLIF(..., 0)` | warn only | §8 |
| MESA-SEC-005 | No `LEFT/RIGHT JOIN` to a `ref()` in the metric layer | validate | §8 |
| MESA-SEC-006 | Text comparisons are case-folded | warn only | §8 |
| MESA-SEC-007 | No `SELECT DISTINCT` as a dedup crutch | warn only | §8 |

### RAW BOUNDARY — METRICS (METRIC-001 to METRIC-005)

See §13 for the full descriptions.

| Code | Check | Gate? |
|---|---|---|
| METRIC-001 | Second entity in terminal FROM, or filter in terminal ON | warn only |
| METRIC-002 | SystemIds path in metric output columns | warn only |
| METRIC-003 | Join key not declared in both entities' SystemIds | warn only |
| METRIC-004 | Multi-entity CTE (multi-hop metric — allowed) | info, no grade cost |
| METRIC-005 | Scalar CTE with no join key (global scalar — allowed) | info, no grade cost |

### RAW BOUNDARY — STRUCT (STRUCT-005 to STRUCT-012)

See §13 for the full descriptions.

| Code | Check | Gate? |
|---|---|---|
| STRUCT-005 | Raw joins another entity's raw | warn only |
| STRUCT-006 | Entity has no consumer | warn only |
| STRUCT-007 | Column in SQL missing from sidecar | info, no grade cost |
| STRUCT-008 | Hash that isn't the entity's own ID | info on scorecard; blocking in `mesa validate` |
| STRUCT-009 | Duplicate system key | warn only |
| STRUCT-010 | Wrapped system key | warn only |
| STRUCT-011 | INNER JOIN on shared source | warn only |
| STRUCT-012 | Foreign key as ID component | info, no grade cost |

### RAW BOUNDARY — WIDE, VIEW & TESTS

See §13 for the full descriptions.

| Code | Check | Gate? |
|---|---|---|
| WIDE-001 | SystemIds STRUCT carried more than once in wide layer | warn only |
| WIDE-002 | Foreign entity's hashed ID packed into the wide layer | warn only |
| VIEW-001 | GROUP BY with no date filter (full-scan aggregation) | warn only |
| TEST-001 | Sidecar declares a column the raw SQL doesn't output | warn only |
