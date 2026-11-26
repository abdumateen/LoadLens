# LoadLens — Comprehension-Load Estimator

**Status**: DRAFT — requirements only. Implementation plan at `.claude/plans/loadlens.plan.md`.
**Date**: 26 November 2026

## Problem

AI coding agents produce evidence bundles — diffs, test logs, checks transcripts, captured stdout/stderr — at volumes no human review process was designed for. Existing tooling sizes that evidence for an LLM context window (comprehende's "fits one agent tool result", runrail's token/spend budgets, tokenjuice compaction). A bundle that fits a 200k-token window does not fit human working memory. When a bundle is too large or poorly ordered, review attention dilutes across positions and defects survive review. The cost is **comprehension debt**: approved-but-not-understood changes accumulate silently, and every one of them raises the risk of a defect that nobody actually read past.

## Evidence

- arXiv 2609.22610 ("Does Order Matter?"): 330,343 PRs, 756,814 file instances, 182 projects; each added file cuts the odds of any review comment ~8.7%; latent-bug rate rises 56.7% → 61.5%; ~10 files is the lowest-risk band.
- arXiv 2609.04207 ("Breaking the Alphabet"): survey n=1,355; 57.6% of developers report context switching/fatigue, 63.9% fear missed bugs, 66% want dependency-aware grouping.
- arXiv 2606.17099 (Software Delegation Contracts): an evidence-bundle condition improved reviewability +0.83/5 on a 1–5 rubric — but review time was not measured.
- Landscape survey (this repo, `comprehension-load-estimator-report.md`): no tool or paper defines `f(bundle shape) → predicted reviewer load` with a threshold that changes rendering. ReviewDebt is the closest estimator and scores PR metadata, not the evidence artifact; comprehende is the closest evidence bounder and sizes for agent context, not human memory.
- Assumption — needs validation via Stage 1 git-history fit: that bundle shape predicts missed defects well enough to be useful (AUC > 0.70 held out).

## Users

- **Primary — human code reviewers.** Reviewers on teams running agents in CI. Trigger: a PR arrives with an evidence artifact too large to read attentively. Their need is not less evidence but *better-shaped* evidence; full logs must remain reachable.
- **Primary — agent harness builders / platform engineers.** Own the pipeline between agent output and reviewer. They need a schema and a deterministic policy they can wire into existing CI without new infrastructure.
- **Not for**: teams with no agent-generated evidence (nothing to size); PR-scoring use cases (that is ReviewDebt's job); correctness verification (LoadLens does not check whether the change is right); comprehension quizzing (cdebt/CodeVoight territory).

## Hypothesis

We believe a **calibrated comprehension-load estimator over evidence-bundle shape** will **reshape evidence artifacts to fit human working memory**, for **human reviewers of agent-produced changes**, and reduce missed defects without slowing review.
We'll know we're right when **held-out AUC > 0.70 on a git-history proxy fit, and a rendered artifact is preferred over the unrendered one by a majority of study participants, while escalation fires on under 15% of bundles**.

## Success Metrics

| Metric | Target | How measured |
|---|---|---|
| Stage 1 held-out AUC | > 0.70 | Logistic fit on reverted/hotfixed-vs-control PRs; group split by repo; bootstrap CI over repos |
| Stage 1 delta over size-only baseline | positive | Compare AUC vs `files_touched` + `changed_lines`-only model |
| Stage 1 positives | ≥ 100 | Positive-arm count; below this the CI cannot separate 0.60 from 0.70 |
| Stage 2 escalation rate | < 15% of bundles | Threshold selection constrained; reported with the fit |
| Stage 2 SPLIT rate | < 25% of bundles | Same |
| Stage 2 variance explained (review time) | meaningful share | Mixed-effects fit; report R², do not pre-commit a value |
| Stage 2 variance explained (comprehension) | meaningful share | Same instrument, separate fit |
| Blind comparison | rendered preferred by majority | Paired blind rating by study participants |
| Field: reviewer time-to-completion | reduced vs baseline, same repos | Pre/post deployment measurement |
| Field: comprehension score | not reduced | Short instrument; guards against speed bought by skimming |
| Field: defect escape rate | flat or reduced | Revert/hotfix rate on the same repos |

Below Stage 1 AUC 0.60 the project stops. No "try harder" branch.

## Scope

**MVP** — the thing that tests the hypothesis:

A pure function over a normalized JSON bundle document, producing a predicted load and one of four rendering decisions against calibrated thresholds:

```
f(hunks, capture_density, failure_classes_present, unverified_claims, order_entropy,
  files_touched, changed_lines)
  -> load
  -> PASS_THROUGH | SUMMARISE_HARDER | SPLIT | ESCALATE
```

Plus the two-stage calibration that produces `τ_low` / `τ_high`, and one minimal producer adapter (git-hook) so the schema has a real source. Nothing else.

Rendering semantics, fixed at MVP:

- `PASS_THROUGH` — render as produced.
- `SUMMARISE_HARDER` — captures above a per-file cap become a pointer plus one-line summary; hunks in directories with no failing check collapse.
- `SPLIT` — partition by `failure_class` (or `ownership_spread.directories` when classes are uniform); each sub-bundle re-scored until under `τ_high`.
- `ESCALATE` — route to a human with `unverified_claims` front-loaded and captures demoted to pointers.

**Out of scope**

- Correctness verification — LoadLens never says whether a change is right. Separate concern (veridict, linejudge, Proof Loop).
- LLM calls in the estimator path — the estimator is deterministic and auditable by design. Any model that scores load must be a coefficient file, not a prompt.
- Hosted service, dashboard, web UI — local CLI and library import only.
- PR metadata scoring — ReviewDebt already does this well; `changed_lines` and `ownership_spread` enter only as bundle context.
- Comprehension quizzes — cdebt and CodeVoight gate on them; LoadLens never asks the reviewer anything.
- Field deployment automation — Stage 3 metrics are defined but rolling this out across repos is post-MVP.
- Adapters beyond git-hook — comprehende / Parallel Code / runrail adapters are documented in the schema but deferred until the estimator clears Stage 1.

## Delivery Milestones

| # | Milestone | Outcome | Status | Plan |
|---|---|---|---|---|
| 1 | Schema + git-hook adapter | A real producer's bundle normalizes into the five core features | pending | `.claude/plans/loadlens.plan.md` |
| 2 | Stage 1 harness | Reproducible held-out AUC with CI and size-only baseline on public repo history | pending | `.claude/plans/loadlens.plan.md` |
| 3 | Stage 1 gate | Documented go/no-go against the pre-registered threshold | pending | — |
| 4 | Stage 2 pilot | Study instrument and 2-participant pilot; time variance separable from bundle effect | pending | — |
| 5 | Stage 2 full | ≥12 participants × ≥20 bundles; mixed-effects fit; `τ_low`/`τ_high` proposed | pending | — |
| 6 | Rendering policy | Four rendering decisions implemented against calibrated thresholds; escalation < 15% | pending | — |

## Open Questions

- [ ] Is "reverted or hotfixed within 30 days" a good proxy for "defect missed at review"? Needs a hand-labelled sample of ~100 reverts before Stage 1 results are trusted.
- [ ] Does even spread of review work raise or lower load? `order_entropy` direction is an empirical question; arXiv 2609.22610 shows position dilutes attention but not which functional form fits.
- [ ] Can `capture_density` be measured in public repos at all? Most public PRs carry no CI log captures, which would leave the most LoadLens-specific feature untested in Stage 1.
- [ ] How much summarization is acceptable before the reviewer is trusting the summarizer rather than the evidence? Stage 2 must inform this, not a design guess.
- [ ] Who are the ≥12 Stage 2 participants? Needs a recruitment plan before M4.
- [ ] Is "predicted load" a single scalar or per-dimension? A scalar drives one threshold pair; per-dimension would need a policy matrix.

## Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Revert is a poor proxy for missed defect | Medium | High — Stage 1 signal diluted | Hand-label ~100 reverts; report precision; accept negative result if precision is low |
| Size dominates; shape adds nothing | Medium | High — estimator redundant | Report size-only baseline explicitly; publish the negative result |
| `capture_density` missing from public data | High | Medium — weakest test of the key differentiator | Fit with/without; report missingness; rely on Stage 2 for that feature |
| Reviewer load unmeasurable in a lab | Medium | High — Stage 2 produces noise | 2-participant pilot first; redesign if time variance swamps bundle effect |
| Escalation rate too high in practice | Medium | High — tool unusable | Constrain threshold selection; escalation rate is a first-class reported output |
| Comprehension instrument invalid | Medium | High — Stage 2 DV is garbage | Pilot the instrument; draw bundles from changes with known ground truth |
| Teams ignore the rendering decision (advisory-only) | Medium | Medium — no effect | Ship deterministic decision + explainable output; enforcement mode is a later policy choice |

## Explicit Distinctions

Held throughout, because the whole artifact turns on them:

- **Agent context budget ≠ human working memory.** A bundle sized to fit one tool result or 200k tokens is sized for a machine. LoadLens sizes for the person reading.
- **Review burden (PR) ≠ evidence load (bundle).** ReviewDebt scores the change and routes author obligations. LoadLens scores the proof artifact and routes reviewer rendering.
- **Correctness ≠ comprehension.** A bundle can be low-load and wrong, or high-load and correct. LoadLens estimates only the second axis.
- **Reducing load ≠ reducing evidence.** Every rendering decision replaces artifacts with pointers; the full evidence remains reachable on demand.

---
*Status: DRAFT — requirements only. Implementation plan at `.claude/plans/loadlens.plan.md`.*
