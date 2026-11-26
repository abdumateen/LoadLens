# LoadLens Bundle Schema v0.1

The normalized shape that any evidence-bundle producer can be adapted into. This schema *is* the feature vector — every field below either feeds the estimator or exists to make a producer's bundle mappable. Fields not needed by the estimator are marked `[context]` and may be dropped by adapters.

Companion to [comprehension-load-estimator-report.md](comprehension-load-estimator-report.md) and [loadlens-calibration-protocol.md](loadlens-calibration-protocol.md).

## Design rules

1. **Merge-time computable.** Every field must be derivable from artifacts that exist at the moment the change is presented for review. Nothing post-merge (revert discussion, later comments, follow-up commits) may enter the feature vector.
2. **Reviewer-visible quantities only.** Where a producer caps output (e.g. 64KB per capture file), record the capped value as the feature. The reviewer reads the capped artifact, not the raw log. Keep the raw value in a `[context]` field for auditing.
3. **Missing is data.** A producer that cannot supply a field sets it to `null` and sets the corresponding bit in `missing_mask`. Adapters never impute. The estimator treats missingness explicitly.
4. **One row per bundle.** A bundle is the unit a human is asked to review. If a producer emits one bundle per commit and the review happens per PR, the adapter aggregates at review granularity and records the aggregation in `provenance.aggregation`.

## Schema

```jsonc
{
  "schema_version": "0.1.0",
  "bundle_id": "string",              // stable, producer-scoped
  "produced_by": "comprehende|parallel-code|runrail|git-hook|custom",
  "change_id": "string",              // PR number, or "sha..sha" range

  "files_touched": 0,                 // int, distinct paths in the change
  "hunks": 0,                         // int, unified-diff hunks across all files
  "changed_lines": {
    "added": 0,                       // int
    "removed": 0,                     // int
    "total": 0                        // int, added + removed
  },

  "checks": [                         // one entry per executed check
    {
      "name": "string",
      "kind": "lint|type|unit|integration|security|perf|other",
      "status": "pass|fail|skipped|unknown",
      "duration_ms": 0                // int, 0 if unmeasured
    }
  ],

  "capture_bytes": {
    "stdout": 0,                      // int, capped bytes as persisted
    "stderr": 0,                      // int, capped bytes as persisted
    "total": 0,                       // int, stdout + stderr
    "raw_total": null,                // [context] int or null, uncapped
    "cap_per_file": null              // [context] int or null, e.g. 65536
  },

  "failure_classes": [                // enum list, empty if none observed
    "correctness|test-gap|security|dependency|perf|migration|unknown"
  ],

  "unverified_claims": 0,             // int, agent assertions with no check backing

  "file_order": [                     // review order as presented to the human
    {
      "path": "string",
      "rank": 0,                      // int, 0-based presentation position
      "added_lines": 0,
      "removed_lines": 0
    }
  ],

  "ownership_spread": {               // [context] optional
    "directories": 0,                 // int, distinct top-level dirs
    "teams": null                     // int or null, distinct CODEOWNERS teams
  },

  "provenance": {                     // [context] optional, never a feature
    "agent_id": "string",
    "model": "string",
    "run_id": "string",
    "started_at": "ISO8601",
    "ended_at": "ISO8601",
    "aggregation": "per-pr|per-commit|per-bundle"
  },

  "missing_mask": {                   // bool per feature-bearing field
    "files_touched": false,
    "hunks": false,
    "changed_lines": false,
    "checks": false,
    "capture_bytes": false,
    "failure_classes": false,
    "unverified_claims": false,
    "file_order": false
  }
}
```

## Derived features

Computed by the adapter, not supplied by the producer. These are what the estimator sees. Five core features, plus two optional, kept deliberately small so the proxy fit stays inside its observation budget.

| Feature | Definition | Unit | Rationale |
|---|---|---|---|
| `hunks` | `hunks` | count | Primary volume term. |
| `capture_density` | `capture_bytes.total / max(1, changed_lines.total)` | bytes per changed line | Evidence weight relative to change size. A small change with 128KB of logs is the pathological case. |
| `failure_classes_present` | `len(unique(failure_classes))` | count | Diversity of things the reviewer must hold simultaneously. |
| `unverified_claims` | `unverified_claims` | count | Claims the reviewer must personally adjudicate — the load that cannot be offloaded to a check. |
| `order_entropy` | `H / log2(n)` over `file_order` added_lines, where `H = -Σ p_i log2 p_i`, `p_i = added_lines_i / Σ added_lines`, `n = len(file_order)` | 0–1, unitless | 0 = one file dominates the review, 1 = work spread evenly across positions. arXiv 2609.22610 shows position dilutes attention; even spread maximises the number of positions competing for it. |
| `cross_dir_ratio` *(optional)* | hunks spanning >1 top-level directory / hunks | 0–1 | Context switching cost. |
| `check_coverage` *(optional)* | `count(checks.status == pass) / max(1, files_touched)` | ratio | Whether the change is backed by execution or by assertion. |

`order_entropy` is the only feature requiring care: define `H = 0` when `n ≤ 1`, and treat all-zero `added_lines` as `H = 0` rather than undefined. Record the computation in the adapter so the definition cannot drift between producers.

## Producer adapters

Each adapter maps a native bundle into the schema. Only the mapping rules differ; the schema does not.

**comprehende** (0.14.0). Source: grouped review file + `digest`.
- `hunks` ← per-file hunk counts summed.
- `file_order` ← digest group order; `rank` = presentation position.
- `capture_bytes` ← digest size guess, capped interpretation; `raw_total` ← size guess as reported.
- `checks`, `failure_classes`, `unverified_claims` ← not produced; set null / empty, set `missing_mask`.

**Parallel Code** (Evidence Package). Source: evidence package + confidence cascade.
- `checks` ← the cascade steps (`Checking`, `Checks outdated`, `Low`, `Medium`, `High`) mapped to `status`: `High|Medium` → `pass`, `Low|Checks outdated` → `unknown`, `Checking` → `skipped`. `kind` ← `other` unless a step names lint/type/test.
- `capture_bytes` ← top-5 findings and log tails; sum persisted bytes; `raw_total` null.
- The confidence level itself is **not** a feature. It scores correctness, not load. Record it in `provenance` only if an adapter wants it for a join; never feed it to the estimator.
- `unverified_claims` ← findings the package could not attribute to an observed fact.

**runrail**. Source: content-free evidence record.
- `checks` ← verification results; `status` from exit codes.
- `capture_bytes` ← capped command output as recorded; `cap_per_file` ← configured cap.
- `unverified_claims` ← steps with no verification result attached.

**git-hook (minimal)**. Source: `git diff --numstat` plus a `checks.jsonl` the hook writes.
- Everything except `capture_bytes` and `file_order` derivable directly; `file_order` ← `git diff --name-only` order; `capture_bytes` ← 0 with `missing_mask.capture_bytes = true`.

## Rendering policy (consumer side)

The schema exists to feed a decision. Thresholds `τ_low < τ_high` are calibrated, not hardcoded.

| Predicted load | Decision | Effect on the bundle |
|---|---|---|
| `≤ τ_low` | `PASS_THROUGH` | Render as produced. |
| `τ_low < load ≤ τ_high` | `SUMMARISE_HARDER` | Replace every capture above a per-file cap with a pointer plus a one-line summary; collapse hunks in directories with no failing check. |
| `> τ_high`, single failure class dominant | `SPLIT` | Partition by `failure_class` (or by `ownership_spread.directories` when classes are uniform); emit sub-bundles, each re-scored until under `τ_high`. |
| `> τ_high`, mixed classes or high `unverified_claims` | `ESCALATE` | Route to a human with the `unverified_claims` list front-loaded and captures demoted to pointers. |

`SUMMARISE_HARDER` and `SPLIT` are rendering changes on the same artifact. `ESCALATE` is the only branch that adds a human — consistent with the design goal of reducing, not relocating, comprehension debt.

## Non-goals

- Not a correctness score. A bundle can be low-load and wrong.
- Not a quiz. The estimator never asks the reviewer anything.
- Not a PR scorer. Input is the evidence artifact; PR metadata enters only through `changed_lines` and `ownership_spread`, and only as context for the bundle.
