# LoadLens Calibration Protocol v0.1

Two-stage calibration. Stage 1 is free and decides go/no-go in days. Stage 2 is the human study and only runs if Stage 1 clears. Nothing in Stage 1 requires recruiting anyone.

Companion to [loadlens-bundle-schema.md](loadlens-bundle-schema.md) and [comprehension-load-estimator-report.md](comprehension-load-estimator-report.md).

## Why this shape

The obvious study — 20–30 bundles, 2–3 humans each, fit the estimator — cannot answer the question. Six features on 20–30 bundle-level observations is below the ~10–15 observations-per-predictor floor; the fit would be noise. And 2–3 reviewers scoring the *same* bundles does not multiply n: reviewer is a crossed random effect that adds variance, not power.

So Stage 1 uses ground truth that already exists in git, at a sample size that can actually support a fit. Stage 2 uses humans only for the thing proxies cannot measure: actual load on a reviewer.

## Stage 1 — Proxy fit (free, days)

**Hypothesis.** Bundle shape predicts whether a reviewer misses a defect.

**Cohort.** Public repositories with merge history. Two arms:
- **Positive:** PRs merged, then reverted or hotfixed within 30 days. Proxy for "defect missed at review."
- **Negative:** matched controls — same repo, merged, no revert/hotfix in the same 30-day window. Match on `files_touched` bucket and `changed_lines` bucket so the comparison is not just size.

Exclusions: reverts of the revert, revert commits themselves, PRs whose revert reason is stated as a product/requirements change (not a defect), PRs with zero review activity (nobody looked — different phenomenon).

**Features.** From [loadlens-bundle-schema.md](loadlens-bundle-schema.md), five core:
`hunks`, `capture_density`, `failure_classes_present`, `unverified_claims`, `order_entropy`.

Where a field is unavailable (most public repos will have no capture bytes), set `missing_mask` and fit with the missingness indicator as its own term. Report the fit both with and without missing-heavy features; the deliverable is which fields actually carry signal, which is also an input to the schema.

**Model.** Logistic regression, L2, standardized features. Transparent on purpose — no gradient boosting. A tree model that scores 0.75 tells you nothing about which feature matters, and you need that to design the rendering policy.

**Splitting.** Group by repository. Train on some repos, test on held-out repos. Never split by PR within a repo — sibling PRs share conventions, and a within-repo split leaks.

**Outcome metric.** AUC on held-out repos. Report with bootstrap CI over repos (resample repos, not PRs).

**Pre-registered kill threshold.** Set before looking:

| Held-out AUC | Verdict |
|---|---|
| < 0.60 | **Stop.** Bundle shape does not predict missed defects. Estimator not viable on this evidence. |
| 0.60 – 0.70 | **Weak.** Proceed to Stage 2 only if a specific feature dominates and is mechanistically plausible. Otherwise stop. |
| > 0.70 | **Clears.** Seed dataset exists. Proceed to Stage 2. |

Write the threshold into the protocol before the first query runs. If it moves after seeing results, the result is void.

**Confound to check explicitly.** Positive-arm PRs may simply be larger or touch riskier files. Report AUC of a size-only model (`files_touched`, `changed_lines`) as the baseline. The estimator must beat size-only, not just beat chance. If size-only already hits 0.68 and the full model hits 0.69, the honest finding is that shape adds nothing over size — which is a real and publishable negative result.

**Sample size.** Target ≥2,000 PRs across ≥40 repos, ≥100 positives. Fewer positives than ~100 gives a CI too wide to distinguish 0.60 from 0.70. arXiv 2609.22610 shows the corpus exists at 330k PRs; this is a sampling problem, not a data-availability problem.

**What Stage 1 cannot tell you.** It says nothing about *load*. It tests a proxy outcome (missed defect) against shape features. A bundle can be high-load and still defect-free, or low-load and defective. Stage 1 answers "is shape informative at all"; only Stage 2 answers "does predicted load match experienced load."

## Stage 2 — Human calibration (weeks, only if Stage 1 clears)

**Purpose.** Fit the actual estimator against measured reviewer load, and locate `τ_low` / `τ_high`.

**Design.** Within-subject. Each participant reviews a set of bundles under controlled conditions; order randomized per participant to control for fatigue drift.

**Sample.** ≥12 participants, each reviewing ≥20 bundles → ≥240 review observations. This is enough to fit 5 features with reviewer as a random intercept (mixed model), which is the correct structure — reviewer is a crossed effect, modeled, not averaged away.

**Bundles.** Drawn from real changes with real evidence. Stratify deliberately across the `hunks` and `capture_density` ranges so the design has leverage at both ends; random sampling will over-represent the middle and leave the thresholds unidentified.

**Dependent variables.**
1. **Review time** — wall clock from bundle-open to review-submitted. Primary, but noisy.
2. **Comprehension** — short post-review instrument (5–7 items) on what the change does and what could break. Needs ground truth, which is why bundles are drawn from changes with known outcomes.
3. **Defect detection** — for a subset of bundles, inject or select changes with a known latent defect and measure detection. This is the variable that matters most and the one that requires care in construction.

**Model.** Mixed-effects: `load ~ features + (1 | reviewer) + (1 | bundle_source)`. Fit on time and on comprehension separately. Do not collapse them into one score — they are different constructs and the whole point of the estimator is that they diverge.

**Threshold selection.** Pick `τ_low` and `τ_high` to maximize the separation between "reviewer completed without strain" and "reviewer showed measurable degradation" (time blowup or comprehension drop), subject to a constraint on how often `ESCALATE` fires. A threshold that escalates 40% of bundles is useless in practice. Report the escalation rate alongside the fit.

**Pre-registered success criterion.** The estimator is viable if predicted load explains a meaningful share of variance in at least one dependent variable *and* the threshold produces a rendering decision that humans rate as better than the unrendered bundle on a blind comparison. If neither holds, the estimator is a curiosity, not a tool.

## Risks and what kills this

| Risk | Consequence | Mitigation |
|---|---|---|
| Revert is a poor proxy for missed defect | Stage 1 signal diluted | Validate proxy on a hand-labelled sample of 100 reverts; report precision |
| Size dominates; shape adds nothing | Estimator is redundant | Report size-only baseline explicitly; accept the negative result |
| Reviewer load is unmeasurable in a lab | Stage 2 produces noise | Pilot with 2 participants before full study; if time variance swamps bundle effect, redesign |
| Threshold escalation rate too high | Tool unusable | Constrain threshold selection; report escalation rate as a first-class output |
| Comprehension instrument invalid | Stage 2 DV is garbage | Pilot the instrument; use changes with known ground truth |

## Deliverables per stage

**Stage 1:** fitted model, held-out AUC with CI, size-only baseline AUC, per-feature coefficients, missingness report, and a one-line go/no-go against the pre-registered threshold.

**Stage 2:** mixed-model fit per DV, threshold values with escalation rate, blind comparison result, and the calibration dataset itself — the corpus mapping bundle shapes to measured human review outcomes. That corpus is the artifact no one else has; it is the moat, not the CLI.
