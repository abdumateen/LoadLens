"""Stage 1 report: a ``FitResult`` in, the Markdown gate artifact out.

The report is generated, never hand-authored. Every number in it comes from the fit, and the
verdict line is computed against the pre-registered thresholds rather than typed by whoever ran
the harness. A report that could be edited into a pass is not a gate.

The protocol requires seven things and this module emits all seven, in this order:

1. the cohort unit, with its limitation stated in the header rather than in a footnote
2. positives, negatives and repos
3. held-out AUC with its repo-bootstrap interval
4. the size-only baseline AUC and the delta against it
5. per-feature coefficients, with the fitted sign shown
6. the missingness table
7. a one-line verdict against 0.60 / 0.70

**Verdicts.** The protocol states its thresholds against held-out AUC; this gate applies them to
the *interval*, not the point estimate. A point estimate of 0.72 whose lower bound is 0.66 does
not clear a 0.70 line — the sample does not support the claim that the model clears it. Reading
the interval is the stricter reading, and a gate that can be passed by a lucky point estimate is
not a gate.

| Evidence | Verdict |
|---|---|
| full AUC ``<=`` size-only AUC | ``STOP`` — shape added nothing over size |
| ``ci_low > 0.70`` | ``CLEARS`` — proceed to Stage 2 |
| ``ci_high < 0.60`` | ``STOP`` — shape does not predict missed defects |
| interval wholly inside ``0.60 – 0.70`` | ``WEAK`` — proceed only if one feature dominates |
| anything else | ``INCONCLUSIVE`` — the interval straddles a line |

``STOP`` on the size-only comparison and ``INCONCLUSIVE`` are not in the protocol's table. Both
are added because the data can produce them and folding them into ``STOP`` would misreport what
happened: shape losing to size is the protocol's own named negative result, and an interval too
wide to place on one side of a line is not evidence of anything. The protocol says a report
missing the size-only baseline is not a Stage 1 result; the same logic applies to an interval
that straddles both thresholds.

**Scope.** Rendering only. This module does not fit, does not mine, and does not decide anything
the fit did not already compute. It must not gain a parameter that lets a caller override the
verdict, a threshold, or the cohort description: those are the report's whole value.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from loadlens.stage1.fit import FitResult, MissingnessRow, ModelFit

#: Pre-registered stop line. At or below this the project stops.
STOP_AUC = 0.60

#: Pre-registered clear line. Above this Stage 1 clears.
CLEAR_AUC = 0.70

#: A feature whose absolute coefficient is at least this multiple of the next largest is reported
#: as dominant, which is the protocol's condition for proceeding from a ``WEAK`` verdict.
DOMINANCE_RATIO = 2.0


class Verdict(StrEnum):
    """The gate outcome. ``str`` mixin so a verdict serializes as its own name."""

    STOP = "STOP"
    WEAK = "WEAK"
    CLEARS = "CLEARS"
    INCONCLUSIVE = "INCONCLUSIVE"


@dataclass(frozen=True)
class DominantFeature:
    """The largest-magnitude coefficient, and whether it dominates the next largest."""

    feature: str
    coefficient: float
    runner_up: str | None
    ratio: float | None

    @property
    def dominant(self) -> bool:
        """True when this feature's magnitude is at least ``DOMINANCE_RATIO`` times the next."""
        return self.ratio is None or self.ratio >= DOMINANCE_RATIO


def dominant_feature(model: ModelFit) -> DominantFeature | None:
    """The largest-magnitude coefficient in ``model``, or ``None`` for an empty model."""
    ranked = sorted(
        zip(model.feature_names, model.coefficients, strict=True),
        key=lambda pair: abs(pair[1]),
        reverse=True,
    )
    if not ranked:
        return None
    feature, coefficient = ranked[0]
    if len(ranked) == 1:
        return DominantFeature(feature, coefficient, None, None)
    runner_up, runner_coefficient = ranked[1]
    ratio = None if runner_coefficient == 0.0 else abs(coefficient / runner_coefficient)
    return DominantFeature(feature, coefficient, runner_up, ratio)


def verdict_of(result: FitResult) -> Verdict:
    """Compute the gate verdict from the fit, never from a caller's judgement.

    Order matters. Shape failing to beat size is a stop regardless of the raw AUC — a full model
    that matches its own size-only baseline is the protocol's named negative result. After that,
    each decision line is crossed only when the whole interval is on the far side of it.
    """
    full = result.full
    if full.held_out_auc <= result.size_only.held_out_auc:
        return Verdict.STOP
    if full.ci_low > CLEAR_AUC:
        return Verdict.CLEARS
    if full.ci_high < STOP_AUC:
        return Verdict.STOP
    if full.ci_low > STOP_AUC and full.ci_high < CLEAR_AUC:
        return Verdict.WEAK
    return Verdict.INCONCLUSIVE


def _verdict_line(result: FitResult, verdict: Verdict) -> str:
    """The one-line gate outcome, with the number and threshold it rests on."""
    full = result.full
    auc_text = (
        f"held-out AUC {full.held_out_auc:.4f} "
        f"(95% CI {full.ci_low:.4f}-{full.ci_high:.4f}, repo bootstrap)"
    )
    if verdict is Verdict.STOP and full.held_out_auc <= result.size_only.held_out_auc:
        return (
            f"**{Verdict.STOP}** — {auc_text} does not beat the size-only baseline "
            f"({result.size_only.held_out_auc:.4f}). Bundle shape adds nothing over size. This is "
            "the protocol's named negative result, not a harness failure."
        )
    if verdict is Verdict.STOP:
        return (
            f"**{Verdict.STOP}** — {auc_text} is at or below the pre-registered {STOP_AUC:.2f} "
            "stop line. Bundle shape does not predict missed defects on this evidence. The "
            "estimator is not viable and the project stops here."
        )
    if verdict is Verdict.WEAK:
        dominant = dominant_feature(full)
        if dominant is None:
            return (
                f"**{Verdict.WEAK}** — {auc_text} sits inside the {STOP_AUC:.2f}-{CLEAR_AUC:.2f} "
                "band, but the full model has no coefficients to inspect."
            )
        detail = (
            f" The largest coefficient is `{dominant.feature}` ({dominant.coefficient:+.4f})"
        )
        if not dominant.dominant:
            detail += (
                f", but it does not dominate `{dominant.runner_up}` by the required "
                f"{DOMINANCE_RATIO:.0f}x, so the protocol's condition for proceeding is not met"
            )
        return (
            f"**{Verdict.WEAK}** — {auc_text} lies wholly inside the {STOP_AUC:.2f}-"
            f"{CLEAR_AUC:.2f} band.{detail}. Proceed to Stage 2 only if that feature is "
            "mechanistically plausible; otherwise stop."
        )
    if verdict is Verdict.CLEARS:
        return (
            f"**{Verdict.CLEARS}** — {auc_text} clears the pre-registered {CLEAR_AUC:.2f} line. A "
            "seed dataset exists; proceed to Stage 2 human calibration."
        )
    return (
        f"**{Verdict.INCONCLUSIVE}** — {auc_text} straddles a pre-registered decision line, so the "
        f"interval cannot place the estimate on one side of {STOP_AUC:.2f} or {CLEAR_AUC:.2f}. "
        "The sample is too small to decide; more repos are needed before this result means "
        "anything."
    )


def _coefficient_rows(model: ModelFit) -> list[str]:
    """One row per feature: coefficient, standardisation, and the fitted direction."""
    rows = [
        "| Feature | Coefficient | Direction | Standardisation (mean, scale) |",
        "|---|---|---|---|",
    ]
    for name, coefficient, mean, scale in zip(
        model.feature_names, model.coefficients, model.mean, model.scale, strict=True
    ):
        direction = "more load" if coefficient > 0 else ("less load" if coefficient < 0 else "none")
        rows.append(f"| `{name}` | {coefficient:+.6f} | {direction} | {mean:.6f}, {scale:.6f} |")
    rows.append(f"| _(intercept)_ | {model.intercept:+.6f} | | |")
    return rows


def _missingness_rows(rows: tuple[MissingnessRow, ...]) -> list[str]:
    """The missingness table. A feature absent from most rows cannot carry the thesis."""
    table = ["| Feature | Missing | Total | Rate |", "|---|---|---|---|"]
    for row in rows:
        table.append(f"| `{row.feature}` | {row.missing} | {row.total} | {row.rate:.1%} |")
    return table


def render(result: FitResult) -> str:
    """Render ``result`` as the Markdown gate artifact.

    Every required line is present unconditionally. A section that has nothing to say says so
    rather than disappearing, because a reader cannot tell a missing section from a section the
    generator chose to omit.
    """
    verdict = verdict_of(result)
    full = result.full
    lines: list[str] = []

    lines.append("# Stage 1 results")
    lines.append("")
    lines.append(
        "Generated by `loadlens stage1`. Not hand-authored: every number below comes from the "
        "fit, and the verdict is computed against the pre-registered thresholds."
    )
    lines.append("")

    lines.append("## Cohort")
    lines.append("")
    lines.append(f"- **Cohort unit**: `{result.cohort_unit}`")
    lines.append(f"- **Revert window**: {result.window_days} days")
    lines.append(f"- **Observations**: {result.observations}")
    lines.append(f"- **Positives**: {result.positives}")
    lines.append(f"- **Negatives**: {result.negatives}")
    lines.append(f"- **Repositories**: {result.repo_count}")
    lines.append(f"- **CV folds** (grouped by repo): {result.folds}")
    lines.append(f"- **Seed**: {result.seed}")
    lines.append("")
    lines.append(
        "The cohort unit is the **commit**, not the pull request. A PR-level cohort needs PR "
        "metadata, which needs a hosted API, which the zero-cloud constraint forbids. Commit-level "
        "labels are therefore weaker than the protocol specifies and the AUC below is not "
        "directly comparable to a PR-level 0.70. The protocol's `zero review activity` exclusion "
        "cannot be applied either, because git records no review."
    )
    lines.append("")

    lines.append("## Held-out performance")
    lines.append("")
    lines.append("| Model | Features | Held-out AUC | 95% CI (repo bootstrap) |")
    lines.append("|---|---|---|---|")
    for model in (full, result.reduced, result.size_only):
        if model is None:
            continue
        lines.append(
            f"| {model.name} | {len(model.feature_names)} | {model.held_out_auc:.4f} | "
            f"{model.ci_low:.4f} – {model.ci_high:.4f} |"
        )
    lines.append("")
    lines.append(
        f"**Delta over size-only**: {result.delta_over_size:+.4f}. A full model that does not beat "
        "its own size-only baseline means shape added nothing over size — the protocol treats that "
        "as a real, publishable negative result."
    )
    lines.append("")
    if result.reduced is None:
        lines.append(
            "No feature was missing for more than half the cohort, so the reduced model is "
            "identical to the full model and is not reported separately."
        )
    else:
        lines.append(
            "**Reduced model** drops the missing-heavy features "
            f"({', '.join(f'`{name}`' for name in result.dropped_features)}) and is reported "
            "because a feature absent from most rows cannot carry the thesis however large its "
            "coefficient looks."
        )
    lines.append("")

    lines.append("## Coefficients (full model)")
    lines.append("")
    lines.extend(_coefficient_rows(full))
    lines.append("")
    lines.append(
        "Coefficients are on standardised features, so their magnitudes are comparable to each "
        "other. A positive coefficient means the feature raises predicted load."
    )
    lines.append("")

    lines.append("## Missingness")
    lines.append("")
    lines.extend(_missingness_rows(result.missingness))
    lines.append("")
    lines.append(
        "Stage 1 mines git, which can see only `hunks`, `files_touched`, `changed_lines` and "
        "`order_entropy`. `capture_density`, `failure_classes_present` and `unverified_claims` "
        "come from fields git does not record, so they are missing for every observation and "
        "cannot be tested here. That is the largest limitation of this stage: the features most "
        "specific to the thesis are the ones Stage 1 cannot measure."
    )
    lines.append("")

    lines.append("## Verdict")
    lines.append("")
    lines.append(_verdict_line(result, verdict))
    lines.append("")
    lines.append(
        f"Pre-registered thresholds: stop at or below {STOP_AUC:.2f}, clear above "
        f"{CLEAR_AUC:.2f}. These were fixed before the first query ran; moving them after seeing "
        "results voids the result."
    )
    lines.append("")

    return "\n".join(lines)
