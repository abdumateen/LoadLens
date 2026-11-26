# Plan: LoadLens — Comprehension-Load Estimator (standalone, from scratch)

**Source PRD**: `C:\AI-Projects\TradingBot\.claude\prds\loadlens.prd.md` (copied to `D:\LoadLens\.claude\prds\loadlens.prd.md`)
**Selected Milestone**: all of M1–M6. M1 is not complete — no source exists anywhere. Everything is greenfield.
**Complexity**: Large

## Summary

Build a standalone Python project at `D:\LoadLens` implementing a deterministic function from evidence-bundle shape to predicted reviewer load, with a threshold that changes how the bundle is rendered. Three code deliverables (schema + features, estimator + rendering policy, Stage 1 calibration harness), two study-tooling deliverables (Stage 2 instrument, mixed-model analysis), one documentation deliverable (the go/no-go gate). No LLM in the estimator path. No hosted service. No `tradingagents` dependency.

The load-bearing milestone is Stage 1: if held-out AUC ≤ 0.60 on the revert proxy, the project stops. Everything before Stage 1 exists only to produce a feature vector Stage 1 can fit.

## Patterns to Mirror

Target directory is empty with no git history, so there is no local convention to copy. Patterns come from the source repo `C:\AI-Projects\TradingBot`, which the author works in and which the PRD was written against.

| Category | Source | Pattern |
|---|---|---|
| Package layout | `tradingagents/` (flat package at repo root, modules by concern, no `src/`) | Flat `loadlens/` package, one module per concern |
| Module docstring | `tradingagents/backtest.py:1-15` | Opens with what the module does, then an explicit **Scope** paragraph naming what it must not grow into. Every non-trivial module gets one. |
| Types | `tradingagents/backtest.py` | `@dataclass` result objects with `render() -> str`. No pydantic, no attrs. |
| Errors | `tradingagents/backtest.py:33-36` | `ValueError` with the expected format named in the message. No custom exception hierarchy. |
| Logging | `tradingagents/backtest.py:20` | Module-level `logger = logging.getLogger(__name__)`; no `print` in library code, `print` only in `render()` and CLI. |
| CLI | `cli/main.py:1-20` | `typer` app, one subcommand per verb, `Annotated[..., typer.Argument(help=...)]`. |
| Tests | `tests/test_backtest.py:1-35` | `pytest`, `@pytest.mark.unit`, hand-built fakes over fixtures, one test file per module, exact-value assertions. |
| Test isolation | `tests/conftest.py` | Autouse fixture refuses network. Stage 1 tests build throwaway git repos in `tmp_path`, never clone remote. |
| Lint | `pyproject.toml` `[tool.ruff]` | `line-length = 100`, `select = ["E","W","F","I","B","UP","C4","SIM"]`, `ignore = ["E501"]`. Copy verbatim. |

## Files to Change

Every file below is CREATE. Nothing exists at `D:\LoadLens`.

### Scaffold

| File | Action | Why |
|---|---|---|
| `pyproject.toml` | CREATE | `name = "loadlens"`, `requires-python = ">=3.11"`, deps `typer>=0.21`, `numpy>=1.26`. Extras: `fit = ["scikit-learn>=1.4"]`, `study = ["statsmodels>=0.14"]`, `dev = ["pytest>=8.0", "ruff>=0.16"]`. Console script `loadlens = "loadlens.cli:app"`. Ruff config copied from source repo. |
| `README.md` | CREATE | What it does, four rendering decisions, Stage 1 kill threshold, how to run. Points at the PRD. |
| `.gitignore` | CREATE | `__pycache__/`, `.venv/`, `*.egg-info/`, `data/`, `out/`. |
| `loadlens/__init__.py` | CREATE | Re-export `Bundle`, `features`, `estimate`, `decide`. `__version__ = "0.1.0"`. |

### Core (M1, M6)

| File | Action | Why |
|---|---|---|
| `loadlens/schema.py` | CREATE | `Bundle` dataclass mirroring `loadlens-bundle-schema.md` v0.1.0 exactly: `schema_version`, `bundle_id`, `produced_by`, `change_id`, `files_touched`, `hunks`, `changed_lines{added,removed,total}`, `checks[]`, `capture_bytes{stdout,stderr,total,raw_total,cap_per_file}`, `failure_classes[]`, `unverified_claims`, `file_order[]`, `ownership_spread`, `provenance`, `missing_mask`. `from_json` / `to_json` / `validate()`. Validation: `schema_version` must be `0.1.0`; a feature field may be `null` only if its `missing_mask` bit is `true`; `changed_lines.total == added + removed` when not missing. |
| `loadlens/features.py` | CREATE | Seven pure functions producing the feature vector: `hunks`, `capture_density`, `failure_classes_present`, `unverified_claims`, `order_entropy`, `files_touched`, `changed_lines`. `capture_density = capture_bytes.total / max(1, changed_lines.total)`. `order_entropy = H / log2(n)` with `H = -Σ p log2 p`, `p_i = added_lines_i / Σ added_lines`; returns `0.0` when `n <= 1` or denominator is zero. Returns `FeatureVector` dataclass plus the list of missing feature names. |
| `loadlens/estimator.py` | CREATE | Loads a coefficient file (JSON: `{"features": [...], "coefficients": [...], "intercept": float, "mean": [...], "scale": [...], "tau_low": float|null, "tau_high": float|null, "version": "..."}`), standardizes with stored mean/scale, returns `load = sigmoid(w·x + b)`. Missing features imputed with stored mean and flagged. `EstimationResult` dataclass with `render()`. Refuses to run when the coefficient file is absent or its `features` list does not match the names it was given. |
| `loadlens/policy.py` | CREATE | `decide(load, bundle, coeffs) -> Decision` returning `PASS_THROUGH`, `SUMMARISE_HARDER`, `SPLIT`, `ESCALATE`, or `UNKNOWN_UNCALIBRATED` when thresholds are null, plus the reason (which threshold, which failure class dominated, how many unverified claims). Transformers: `summarise_harder(bundle, cap)`, `split(bundle)`, `escalate(bundle)`. Each returns a new `Bundle`; the original is never mutated. `split` partitions by `failure_class` when one class dominates, by `ownership_spread.directories` otherwise, and recursively re-scores sub-bundles until under `tau_high` or depth 3. `ponytail:` recursion depth capped at 3 — a bundle that cannot drop below `tau_high` in three levels escalates instead of looping. |

### Adapter (M1)

| File | Action | Why |
|---|---|---|
| `loadlens/adapters/__init__.py` | CREATE | Registry dict `ADAPTERS = {"git-hook": git_hook}`. |
| `loadlens/adapters/git_hook.py` | CREATE | `from_git(repo_path, rev_range) -> Bundle`. Derives `files_touched`, `hunks`, `changed_lines`, `file_order` from `git diff --numstat -U0` and `git diff --name-only`. Reads `checks.jsonl` when present (one JSON object per line: `{name, kind, status, duration_ms}`). Sets `missing_mask` for `capture_bytes`, `failure_classes`, `unverified_claims` when no `checks.jsonl` supplies them. Never fabricates a field. |

### Stage 1 harness (M2)

| File | Action | Why |
|---|---|---|
| `loadlens/stage1/__init__.py` | CREATE | Package marker. |
| `loadlens/stage1/mine.py` | CREATE | Git-history miner. Positives: a commit whose message contains `This reverts commit <sha>` — the *reverted* commit is the positive, not the revert commit. Negatives: commits in the same repo with no revert of them inside a 30-day window, bucketed on `(files_touched bucket, changed_lines.total bucket)` and sampled to match the positive arm's bucket distribution. Exclusions per protocol: reverts of reverts, revert commits themselves, changes with zero review activity. Returns `list[Observation]` where `Observation(repo, sha, features, missing, label, buckets)`. |
| `loadlens/stage1/fit.py` | CREATE | Standardize non-missing features; `LogisticRegression(penalty="l2", class_weight="balanced", max_iter=1000)`; `GroupKFold` grouped on repo (never split within a repo). Report held-out AUC, bootstrap CI resampling **repos**, size-only baseline AUC (`files_touched` + `changed_lines.total`), per-feature coefficients, missingness table. Refuse to fit and name the failed threshold when positives < 100 or repos < 40. |
| `loadlens/stage1/report.py` | CREATE | `Stage1Report` dataclass with `render()` emitting Markdown: cohort unit, positives/negatives/repos, AUC, CI, size-only AUC, delta, coefficients, missingness, verdict line against 0.60/0.70. Verdict computed, never typed by hand. |
| `loadlens/stage1/coeffs.py` | CREATE | Convert a fitted model into the coefficient-file JSON `estimator.py` consumes. Refuses to emit `tau_low`/`tau_high` unless a Stage 2 fit supplied them — writes `null` with `thresholds_uncalibrated: true` instead. |

### Stage 2 study tooling (M4, M5)

| File | Action | Why |
|---|---|---|
| `loadlens/study/__init__.py` | CREATE | Package marker. |
| `loadlens/study/instrument.py` | CREATE | Terminal session presenting one bundle at a time, recording wall-clock from open to submit, running the 5–7 item comprehension instrument, recording defect detection against a known latent defect. Writes one JSONL row per review. Order randomized per participant. No network, no server. |
| `loadlens/study/analyze.py` | CREATE | Mixed-effects fit via `statsmodels`: `load ~ features + (1|reviewer) + (1|bundle_source)`, fit separately on review time and comprehension. Never collapsed into one score. Threshold search: choose `tau_low`/`tau_high` maximizing separation between "completed without strain" and "measurable degradation", subject to escalation < 15% and SPLIT < 25%. Reports achieved rates alongside the fit. |
| `loadlens/study/blind.py` | CREATE | Paired blind comparison: renders the same bundle raw and transformed, hides which is which, records preference. Reports majority-preference rate. |

### CLI

| File | Action | Why |
|---|---|---|
| `loadlens/cli.py` | CREATE | `typer` app. Subcommands: `score <bundle.json> [--coeffs path] [--render]`, `from-git <repo> <rev-range> [--checks checks.jsonl] [--out bundle.json]`, `stage1 <repo>... [--out report.md]`, `study run --bundles dir --out results.jsonl`, `study analyze <results.jsonl> [--coeffs-out path]`, `study blind <bundles> [--out path]`. `score` without a coefficient file prints `uncalibrated` and exits non-zero — never invents thresholds. |

### Tests

| File | Action | Why |
|---|---|---|
| `tests/conftest.py` | CREATE | Autouse `_no_network` fixture refusing sockets, plus a `git_repo` factory fixture building a throwaway repo in `tmp_path`. |
| `tests/test_schema.py` | CREATE | Round-trip `from_json`/`to_json`; `validate()` rejects bad `schema_version`; rejects `null` feature without `missing_mask` bit; rejects `changed_lines.total != added + removed`. |
| `tests/test_features.py` | CREATE | Exact-value tests for all seven features. `order_entropy` edges: `n == 1`, all-zero `added_lines`, single dominant file, perfectly even spread. `capture_density` with `changed_lines.total == 0` returns `capture_bytes.total`. |
| `tests/test_estimator.py` | CREATE | Sigmoid output in `[0,1]`; standardization uses stored mean/scale; refuses on feature-list mismatch; refuses on missing coefficient file. |
| `tests/test_policy.py` | CREATE | Each decision reached at the right threshold; `UNKNOWN_UNCALIBRATED` when thresholds null; `SUMMARISE_HARDER` demotes captures above cap to pointers and leaves input unmutated; `SPLIT` re-scores sub-bundles and terminates; `ESCALATE` front-loads `unverified_claims`. |
| `tests/test_git_hook.py` | CREATE | Temp repo with a known 2-file, 3-hunk commit: adapter reports exact `files_touched`, `hunks`, `changed_lines`, `file_order`; sets `missing_mask` for the four git-invisible features. |
| `tests/test_stage1.py` | CREATE | Temp repo with one revert: miner finds exactly one positive and its target sha; matched control drawn from same bucket; fit refuses below 100 positives; size-only baseline returns a number; report contains every required line. |
| `tests/fixtures/bundle_sample.json` | CREATE | One fully-populated bundle used by CLI tests and the `score` smoke path. |

### Docs and PRD artifacts

| File | Action | Why |
|---|---|---|
| `.claude/prds/loadlens.prd.md` | CREATE | Copy of source PRD, milestone table corrected (M1 → `pending`, nothing exists), paths made local. |
| `docs/loadlens-bundle-schema.md` | CREATE | Copy, unchanged — the spec `schema.py` implements. |
| `docs/loadlens-calibration-protocol.md` | CREATE | Copy, unchanged — the spec `stage1/` and `study/` implement. |
| `docs/comprehension-load-estimator-report.md` | CREATE | Copy — prior-art landscape justifying the gap. |
| `docs/comprehension-debt-verification-report.md` | CREATE | Copy — the comprehension-debt frame. |
| `docs/agent-verification-tooling-report.md` | CREATE | Copy — competitive table. |
| `docs/stage1-results.md` | CREATE (generated) | Written by `loadlens stage1`. The M3 gate artifact. Not hand-authored. |

## Tasks

### Phase 0 — Scaffold

- **Action**: `pyproject.toml`, `.gitignore`, `README.md`, `loadlens/__init__.py`, empty `tests/`, `git init` at `D:\LoadLens`. Copy the five research docs and the PRD into `docs/` and `.claude/prds/`.
- **Mirror**: source repo `pyproject.toml` ruff/pytest config, minus `tradingagents` deps.
- **Validate**: `python -m pip install -e ".[dev,fit]"` succeeds; `loadlens --help` lists subcommands; `python -m pytest -q` collects zero tests without error.

### Phase 1 — Schema and features (M1 part 1)

- **Action**: `schema.py` then `features.py`. `order_entropy` is the only function needing care — implement `n <= 1` and zero-total edges first, then the general case.
- **Mirror**: `tradingagents/backtest.py` dataclasses; `tests/test_backtest.py` exact-value assertions.
- **Validate**: `python -m pytest tests/test_schema.py tests/test_features.py -q`

### Phase 2 — Estimator and rendering policy (M6 core, thresholds deferred)

- **Action**: `estimator.py` consuming a coefficient file; `policy.py` with four decisions plus `UNKNOWN_UNCALIBRATED` and three transformers. Thresholds come from the file; when `tau_low`/`tau_high` are `null` the estimator returns load but `policy.decide` returns `UNKNOWN_UNCALIBRATED` and the CLI exits non-zero.
- **Mirror**: `backtest.py` `summarize()` → dataclass with `render()`.
- **Validate**: `python -m pytest tests/test_estimator.py tests/test_policy.py -q`

### Phase 3 — git-hook adapter (M1 complete)

- **Action**: `adapters/git_hook.py` using `git diff --numstat -U0` for hunks and line counts, `git diff --name-only` for order, optional `checks.jsonl` for checks. Set `missing_mask` honestly for everything git cannot see.
- **Mirror**: `backtest.py:iter_grid` — one small pure function per extraction step, composition in the caller.
- **Validate**: `python -m pytest tests/test_git_hook.py -q`

### Phase 4 — Stage 1 harness (M2)

- **Action**: `stage1/mine.py` → `stage1/fit.py` → `stage1/report.py` → `stage1/coeffs.py`, wired through `loadlens stage1`.
- **Mirror**: `backtest.py` composition style; `tests/conftest.py` network refusal (miner works against local clones only).
- **Validate**: `python -m pytest tests/test_stage1.py -q`, then a real run on 5–10 local clones.

### Phase 5 — Stage 1 gate (M3)

- **Action**: run `loadlens stage1` on the candidate repo set, write `docs/stage1-results.md` from the generated report, record the verdict. If AUC < 0.60, write the stop decision and halt — that is the correct outcome, not a failure.
- **Validate**: report contains cohort unit, positives/negatives/repos, held-out AUC, repo-bootstrap CI, size-only AUC, per-feature coefficients, missingness table, verdict line.

### Phase 6 — Study tooling (M4, M5 support)

- **Action**: `study/instrument.py` (terminal session, JSONL rows), `study/blind.py` (paired blind comparison), `study/analyze.py` (mixed-effects fit + threshold search with escalation constraint). Code only — participants are recruited by the author, not by this plan.
- **Mirror**: `cli/main.py` typer style for the session entry point.
- **Validate**: `loadlens study run` on a directory of 5 sample bundles produces 5 JSONL rows; `loadlens study analyze` on a synthetic 12×20 dataset returns a fit and a threshold pair with reported rates.

### Phase 7 — Calibrated release (M6 complete)

- **Action**: take the Stage 2 threshold pair, write it into the coefficient file via `stage1/coeffs.py`, verify `loadlens score` now emits a real decision, confirm escalation < 15% / SPLIT < 25% on the study corpus.
- **Validate**: `loadlens score tests/fixtures/bundle_sample.json --render` emits a decision; a synthetic high-load bundle escalates; a small clean bundle passes through.

## Validation

```bash
python -m pip install -e ".[dev,fit,study]"
python -m pytest -q
ruff check loadlens tests
loadlens --help
loadlens from-git . HEAD~1..HEAD --out /tmp/bundle.json
loadlens score /tmp/bundle.json
loadlens stage1 <path-to-clone-1> <path-to-clone-2> --out docs/stage1-results.md
```

Stage 1 is only *done* when `docs/stage1-results.md` contains held-out AUC, repo-bootstrap CI, size-only AUC, per-feature coefficients, missingness table, and a one-line verdict. A report missing the size-only baseline is not a Stage 1 result.

## Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Git-only mining yields far fewer than 100 positives — reverts are a small share of commits | High | High — Stage 1 cannot fit | Count positives on 5–10 candidate repos before writing `fit.py`. If yield is too low, the honest answer is that Stage 1 needs PR metadata (a GitHub API call), which breaks the zero-cloud constraint and must be raised with the author rather than papered over. |
| Commit-level cohort is weaker than the PR-level cohort the protocol specifies | High | Medium — attenuated effect sizes | State the cohort unit in the report header. Do not compare AUC to 0.70 without the caveat. |
| Four of seven features always missing from git data, so the fit tests little of the thesis | Certain | Medium — key differentiator untested | Fit with and without missing-heavy features, as the protocol requires. `capture_density` will not be testable in Stage 1; say so in the report. |
| Matched controls hard to make fair | Medium | High — comparison becomes size, not shape | Bucket on `files_touched` and `changed_lines.total`; report both arms' bucket distributions; if they do not overlap, the comparison is invalid. |
| `order_entropy` direction unknown (PRD open question) | Medium | Medium — sign of coefficient may invert intuition | Treat as empirical. Report the fitted sign; do not assume even spread is worse. |
| Thresholds never calibrated because Stage 2 needs human participants | High | High — tool ships unusable | Ship deterministic decision path with `UNKNOWN_UNCALIBRATED` as the honest default; never invent thresholds. Advisory-only until calibrated, as the PRD risk table already accepts. |
| `scikit-learn` / `statsmodels` weight | Low | Low | Optional extras only; estimator path needs only `numpy`. |
| Second project duplicates tooling the author already has | Low | Low | Deliberate: PRD says standalone, no `tradingagents` dependency. Copy config, do not import. |

## Acceptance

- [ ] `D:\LoadLens` is a git repo with `loadlens/`, `tests/`, `docs/`, `.claude/prds/`, `.claude/plans/`
- [ ] No file imports from `tradingagents`
- [ ] `pytest` and `ruff check` pass
- [ ] All seven features tested, including `order_entropy` edges and `capture_density` divide-by-zero
- [ ] Four rendering decisions each reachable and each leaves the input bundle unmutated
- [ ] `loadlens score` refuses to emit a decision without a calibrated coefficient file
- [ ] `loadlens stage1` emits every required report line or refuses with the failed threshold named
- [ ] Stage 2 tooling produces JSONL rows and a mixed-model fit without a server
- [ ] PRD milestone table updated with real status, no milestone marked complete that has no artifact
- [ ] No code written before sign-off on this plan

---
**WAITING FOR SIGN-OFF.** Reply `yes` / `proceed` to start Phase 0, or `modify: …` to change the plan.
