"""Turn a predicted load into one of four rendering decisions, and apply its transform.

The thresholds are calibrated, never hardcoded: ``decide`` reads ``tau_low`` and ``tau_high``
off the coefficient file and returns ``UNKNOWN_UNCALIBRATED`` when either is null. A tool that
guessed a threshold would be unauditable, so an uncalibrated model reports that it cannot
decide rather than picking something plausible.

Decision table, verbatim from ``docs/loadlens-bundle-schema.md``:

| Predicted load | Decision |
|---|---|
| ``<= tau_low`` | ``PASS_THROUGH`` |
| ``tau_low < load <= tau_high`` | ``SUMMARISE_HARDER`` |
| ``> tau_high``, single failure class dominant | ``SPLIT`` |
| ``> tau_high``, mixed classes or high ``unverified_claims`` | ``ESCALATE`` |

**Scope.** Decision and rendering transforms only. This module does not score (it calls
``loadlens.estimator``), does not fit, and does not write files. Every transform returns a new
``Bundle``; the input is never mutated, because a caller holding the original must be able to
compare it against the rendered form — that comparison is the Stage 2 blind test.

Two honest limitations, recorded here rather than papered over with invented fields:

1. The schema carries ``capture_bytes`` as a single aggregate, not per file, so
   ``summarise_harder`` demotes the whole capture block to a pointer (``raw_total`` preserved,
   nothing persisted) instead of selecting individual captures above ``cap``.
2. ``unverified_claims`` is a count, not a list, so ``escalate`` can demote captures but cannot
   reorder claim entries the schema does not carry.
"""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from loadlens.estimator import Coefficients, EstimationResult, estimate
from loadlens.schema import Bundle, CaptureBytes, ChangedLines, FileOrderEntry

logger = logging.getLogger(__name__)

#: Default per-file capture cap in bytes, used when the bundle does not record one. Matches the
#: schema doc's example cap. This is a rendering constant, not a calibrated threshold.
DEFAULT_CAPTURE_CAP = 65536

#: A reviewer holding this many unadjudicated claims is over the line no matter the load.
#: A policy constant, deliberately not calibrated — Stage 2 may move it, and moving it is a
#: decision to record, not a number to tune silently.
HIGH_UNVERIFIED_CLAIMS = 3

#: Share of ``failure_classes`` entries one class must hold to count as dominant. Below this
#: the classes are mixed and the bundle escalates instead of splitting.
DOMINANCE_SHARE = 0.6

#: ``split`` refuses to recurse past this depth. A bundle that cannot drop below ``tau_high``
#: in three levels escalates rather than looping.
MAX_SPLIT_DEPTH = 3


class Decision(StrEnum):
    """What to do with a bundle. ``str`` mixin so a decision serializes as its own name."""

    PASS_THROUGH = "PASS_THROUGH"
    SUMMARISE_HARDER = "SUMMARISE_HARDER"
    SPLIT = "SPLIT"
    ESCALATE = "ESCALATE"
    UNKNOWN_UNCALIBRATED = "UNKNOWN_UNCALIBRATED"


def _fmt(value: float | None) -> str:
    return "uncalibrated" if value is None else f"{value:.6f}"


def _lines_of(bundle: Bundle) -> str:
    return "missing" if bundle.changed_lines is None else str(bundle.changed_lines.total)


@dataclass
class DecisionResult:
    """A decision plus the reasoning a reviewer needs to trust or challenge it."""

    decision: Decision
    reason: str
    load: float
    tau_low: float | None = None
    tau_high: float | None = None
    dominant_class: str | None = None
    unverified_claims: int = 0
    sub_bundles: list[Bundle] = field(default_factory=list)
    rendered: Bundle | None = None

    @property
    def calibrated(self) -> bool:
        """False only for ``UNKNOWN_UNCALIBRATED``."""
        return self.decision is not Decision.UNKNOWN_UNCALIBRATED

    def render(self) -> str:
        """Multi-line summary: the decision, why, and the thresholds it was measured against."""
        lines = [
            f"decision                {self.decision.value}",
            f"reason                  {self.reason}",
            f"load                    {self.load:.6f}",
            f"tau_low                 {_fmt(self.tau_low)}",
            f"tau_high                {_fmt(self.tau_high)}",
            f"dominant failure class  {self.dominant_class or 'none'}",
            f"unverified claims       {self.unverified_claims}",
        ]
        if self.sub_bundles:
            lines.append(f"sub-bundles             {len(self.sub_bundles)}")
            for sub in self.sub_bundles:
                lines.append(
                    f"  {sub.bundle_id}  files={sub.files_touched}  "
                    f"lines={_lines_of(sub)}  classes={sub.failure_classes}"
                )
        return "\n".join(lines)


# -- classification helpers --------------------------------------------------------------


def _dominant_class(failure_classes: list[str] | None) -> str | None:
    """The class holding at least ``DOMINANCE_SHARE`` of the entries, or ``None`` if mixed.

    ``None`` also covers the empty case: a bundle with no class recorded cannot be shown to
    have a dominant one, so it escalates rather than splitting on a guess.
    """
    if not failure_classes:
        return None
    counts: dict[str, int] = {}
    for name in failure_classes:
        counts[name] = counts.get(name, 0) + 1
    top, top_count = max(counts.items(), key=lambda item: item[1])
    if top_count / len(failure_classes) >= DOMINANCE_SHARE:
        return top
    return None


def _distinct_classes(failure_classes: list[str] | None) -> int:
    return len(set(failure_classes or []))


def _head(path: str) -> str:
    """Top-level directory of ``path``; a root-level file falls under ``"."``."""
    return path.split("/", 1)[0] if "/" in path else "."


def _replace(bundle: Bundle, **changes: object) -> Bundle:
    """Return a copy of ``bundle`` with ``changes`` applied. The original is untouched."""
    clone = copy.deepcopy(bundle)
    for name, value in changes.items():
        setattr(clone, name, value)
    return clone


# -- the decision ------------------------------------------------------------------------


def decide(
    load: float,
    bundle: Bundle,
    coeffs: Coefficients | None = None,
    *,
    result: EstimationResult | None = None,
) -> DecisionResult:
    """Map ``load`` to a decision against the thresholds carried by ``coeffs``.

    ``coeffs`` supplies ``tau_low`` / ``tau_high``. ``result`` may be passed instead when the
    caller already has an :class:`~loadlens.estimator.EstimationResult`; it carries the same
    thresholds and saves a second read of the file.

    Uncalibrated thresholds are not an error — they are the expected state until Stage 2 runs,
    and the returned decision says so. ``bundle`` is read, never modified.
    """
    if result is not None:
        tau_low, tau_high = result.tau_low, result.tau_high
    elif coeffs is not None:
        tau_low, tau_high = coeffs.tau_low, coeffs.tau_high
    else:
        tau_low, tau_high = None, None

    claims = bundle.unverified_claims
    claims_known = claims is not None and not bundle.missing_mask.unverified_claims
    claim_count = claims if claims_known else 0

    if tau_low is None or tau_high is None:
        return DecisionResult(
            decision=Decision.UNKNOWN_UNCALIBRATED,
            reason=(
                "tau_low and tau_high are null: Stage 2 has not calibrated this model, so no "
                "rendering decision can be justified. The load is reported for inspection only."
            ),
            load=load,
            tau_low=tau_low,
            tau_high=tau_high,
            unverified_claims=claim_count,
        )

    if load <= tau_low:
        return DecisionResult(
            decision=Decision.PASS_THROUGH,
            reason=f"load {load:.6f} is at or below tau_low {tau_low:.6f}; render as produced.",
            load=load,
            tau_low=tau_low,
            tau_high=tau_high,
            unverified_claims=claim_count,
        )

    if load <= tau_high:
        return DecisionResult(
            decision=Decision.SUMMARISE_HARDER,
            reason=(
                f"load {load:.6f} is above tau_low {tau_low:.6f} and at or below tau_high "
                f"{tau_high:.6f}; demote captures to pointers."
            ),
            load=load,
            tau_low=tau_low,
            tau_high=tau_high,
            unverified_claims=claim_count,
        )

    # Above tau_high: split when one class dominates and claims are manageable, else escalate.
    dominant = _dominant_class(bundle.failure_classes)
    mixed = _distinct_classes(bundle.failure_classes) > 1 and dominant is None
    classes_missing = bundle.failure_classes is None or bundle.missing_mask.failure_classes

    if claims_known and claim_count >= HIGH_UNVERIFIED_CLAIMS:
        return DecisionResult(
            decision=Decision.ESCALATE,
            reason=(
                f"load {load:.6f} is above tau_high {tau_high:.6f} and "
                f"{claim_count} unverified claims reach the policy limit "
                f"{HIGH_UNVERIFIED_CLAIMS}; a human must adjudicate them."
            ),
            load=load,
            tau_low=tau_low,
            tau_high=tau_high,
            dominant_class=dominant,
            unverified_claims=claim_count,
        )

    if mixed:
        return DecisionResult(
            decision=Decision.ESCALATE,
            reason=(
                f"load {load:.6f} is above tau_high {tau_high:.6f} and failure classes are "
                f"mixed with no class holding {DOMINANCE_SHARE:.0%}; no honest partition "
                "exists, so a human takes it."
            ),
            load=load,
            tau_low=tau_low,
            tau_high=tau_high,
            dominant_class=None,
            unverified_claims=claim_count,
        )

    if classes_missing:
        return DecisionResult(
            decision=Decision.ESCALATE,
            reason=(
                f"load {load:.6f} is above tau_high {tau_high:.6f} but failure classes are "
                "missing, so dominance cannot be established; escalating rather than "
                "splitting on a guess."
            ),
            load=load,
            tau_low=tau_low,
            tau_high=tau_high,
            dominant_class=None,
            unverified_claims=claim_count,
        )

    return DecisionResult(
        decision=Decision.SPLIT,
        reason=(
            f"load {load:.6f} is above tau_high {tau_high:.6f} with "
            f"{dominant!r} dominant; partition and re-score each sub-bundle."
        ),
        load=load,
        tau_low=tau_low,
        tau_high=tau_high,
        dominant_class=dominant,
        unverified_claims=claim_count,
    )


# -- transforms --------------------------------------------------------------------------


def _demote_captures(bundle: Bundle, cap: int) -> Bundle:
    """Replace the persisted capture block with a pointer, preserving the raw total.

    Nothing is deleted that cannot be re-fetched: ``raw_total`` and ``cap_per_file`` survive, so
    the pointer still says how much evidence exists and where the cap was — the point of
    "pointer plus one-line summary" rather than silent truncation.
    """
    if bundle.capture_bytes is None:
        return bundle
    raw_total = bundle.capture_bytes.raw_total
    if raw_total is None:
        raw_total = bundle.capture_bytes.total
    demoted = CaptureBytes.of(0, 0, raw_total=raw_total, cap_per_file=cap)
    return _replace(bundle, capture_bytes=demoted)


def summarise_harder(bundle: Bundle, cap: int = DEFAULT_CAPTURE_CAP) -> Bundle:
    """Demote captures above ``cap`` to a pointer plus summary. Returns a new bundle."""
    if bundle.capture_bytes is None:
        return copy.deepcopy(bundle)
    if bundle.capture_bytes.total <= cap:
        return copy.deepcopy(bundle)
    logger.debug(
        "summarise_harder: demoting %d captured bytes for %s to a pointer (cap %d)",
        bundle.capture_bytes.total,
        bundle.bundle_id,
        cap,
    )
    return _demote_captures(copy.deepcopy(bundle), cap)


def escalate(bundle: Bundle, cap: int = DEFAULT_CAPTURE_CAP) -> Bundle:
    """Route to a human: captures become pointers and the claim count is surfaced.

    The returned bundle keeps its identity and its ``unverified_claims`` count — that count is
    what the human is being asked to adjudicate. Reordering claim entries is not expressible,
    because the schema carries a count and not a list.
    """
    return _demote_captures(copy.deepcopy(bundle), cap)


def _class_quotas(classes: list[str], failure_classes: list[str], n_files: int) -> dict[str, int]:
    """Apportion ``n_files`` across ``classes`` in proportion to their recorded counts.

    Largest-remainder apportionment: floor each exact share, then hand the leftover slots to the
    classes with the biggest fractional part, ties broken by name so the result is deterministic.
    """
    counts = {name: failure_classes.count(name) for name in classes}
    total = sum(counts.values())
    exact = {name: n_files * counts[name] / total for name in classes}
    quotas = {name: int(exact[name]) for name in classes}
    leftover = n_files - sum(quotas.values())
    order = sorted(classes, key=lambda name: (-(exact[name] - quotas[name]), name))
    for name in order[:leftover]:
        quotas[name] += 1
    return quotas


def _partition_by_class(bundle: Bundle) -> dict[str, list[FileOrderEntry]]:
    """Assign each file to exactly one failure class, in proportion to the recorded counts.

    The schema records which failure classes a bundle touches but not which file belongs to
    which class, so a true attribution is not recoverable. What this does instead is keep the
    partition a *partition*: every file lands in exactly one sub-bundle, the parts add back up
    to the whole, and no part is larger than the original. Files are dealt in presentation
    order, so each class keeps a contiguous run of the review. A producer that later records
    per-file classes can replace this function without touching its callers.
    """
    entries = sorted(bundle.file_order or [], key=lambda entry: entry.rank)
    classes = sorted(set(bundle.failure_classes or []))
    if not classes or not entries:
        return {}

    quotas = _class_quotas(classes, list(bundle.failure_classes or []), len(entries))
    groups: dict[str, list[FileOrderEntry]] = {}
    cursor = 0
    for name in classes:
        take = quotas.get(name, 0)
        if take:
            groups[name] = entries[cursor : cursor + take]
            cursor += take
    return groups


def _partition_by_directory(bundle: Bundle) -> dict[str, list[FileOrderEntry]]:
    """Group files by their top-level directory."""
    groups: dict[str, list[FileOrderEntry]] = {}
    for entry in bundle.file_order or []:
        groups.setdefault(_head(entry.path), []).append(entry)
    return groups


def _sub_bundle(bundle: Bundle, key: str, entries: list[FileOrderEntry], index: int) -> Bundle:
    """Build a sub-bundle from a file subset.

    Fields that cannot be attributed to a file subset are set to ``None`` with their
    ``missing_mask`` bit raised, never carried over wholesale: ``hunks`` and ``capture_bytes``
    are produced for the whole change, and reusing the parent total on every sub-bundle would
    multiply the evidence. ``unverified_claims`` is likewise un-attributable. ``checks``
    survives, because a check ran against the whole change and its result is still true of it.
    """
    ordered = sorted(entries, key=lambda entry: entry.rank)
    re_ranked = [
        FileOrderEntry(
            path=entry.path,
            rank=position,
            added_lines=entry.added_lines,
            removed_lines=entry.removed_lines,
        )
        for position, entry in enumerate(ordered)
    ]
    added = sum(entry.added_lines for entry in re_ranked)
    removed = sum(entry.removed_lines for entry in re_ranked)

    mask = copy.deepcopy(bundle.missing_mask)
    mask.hunks = True
    mask.capture_bytes = True
    mask.unverified_claims = True

    classes: list[str] | None = bundle.failure_classes
    if bundle.failure_classes and _distinct_classes(bundle.failure_classes) > 1:
        classes = [key]

    return _replace(
        bundle,
        bundle_id=f"{bundle.bundle_id}-split{index}-{key.replace('/', '_')}",
        files_touched=len(re_ranked),
        hunks=None,
        changed_lines=ChangedLines.of(added, removed),
        capture_bytes=None,
        failure_classes=classes,
        unverified_claims=None,
        file_order=re_ranked,
        missing_mask=mask,
    )


def split(
    bundle: Bundle,
    coeffs: Coefficients | None = None,
    *,
    depth: int = 0,
    max_depth: int = MAX_SPLIT_DEPTH,
) -> list[Bundle]:
    """Partition ``bundle`` into sub-bundles, re-scoring each until under ``tau_high``.

    The partition key is ``failure_class`` when the bundle carries more than one distinct class,
    and the top-level directory otherwise — the schema doc's "or by
    ``ownership_spread.directories`` when classes are uniform".

    With ``coeffs`` the sub-bundles are re-scored and any still above ``tau_high`` is split
    again, up to ``max_depth``. Without ``coeffs`` there is no threshold to re-score against, so
    one level is emitted and the caller decides. A bundle that yields fewer than two groups
    cannot be split: the original comes back unchanged, and ``decide`` never routes such a
    bundle here.
    """
    if depth >= max_depth:
        logger.debug(
            "split: depth %d reached for %s; not splitting further", depth, bundle.bundle_id
        )
        return [copy.deepcopy(bundle)]

    if _distinct_classes(bundle.failure_classes) > 1:
        groups = _partition_by_class(bundle)
    else:
        groups = _partition_by_directory(bundle)

    if len(groups) < 2:
        logger.debug(
            "split: %s yields %d group(s); cannot partition", bundle.bundle_id, len(groups)
        )
        return [copy.deepcopy(bundle)]

    sub_bundles = [
        _sub_bundle(bundle, key, entries, index)
        for index, (key, entries) in enumerate(sorted(groups.items()))
    ]

    if coeffs is None:
        return sub_bundles

    result: list[Bundle] = []
    for sub in sub_bundles:
        scored = estimate(sub, coeffs)
        if scored.tau_high is not None and scored.load > scored.tau_high:
            result.extend(split(sub, coeffs, depth=depth + 1, max_depth=max_depth))
        else:
            result.append(sub)
    return result


def apply_decision(
    decision: DecisionResult,
    bundle: Bundle,
    coeffs: Coefficients | None = None,
    *,
    cap: int = DEFAULT_CAPTURE_CAP,
) -> DecisionResult:
    """Fill in the transform for ``decision`` and return the same result with it attached.

    ``PASS_THROUGH`` and ``UNKNOWN_UNCALIBRATED`` attach a deep copy of the input, so a caller
    can always render whatever ``rendered`` holds without branching. ``bundle`` is never
    mutated.
    """
    if decision.decision is Decision.SUMMARISE_HARDER:
        decision.rendered = summarise_harder(bundle, cap)
    elif decision.decision is Decision.ESCALATE:
        decision.rendered = escalate(bundle, cap)
    elif decision.decision is Decision.SPLIT:
        decision.sub_bundles = split(bundle, coeffs)
        decision.rendered = copy.deepcopy(bundle)
    else:
        decision.rendered = copy.deepcopy(bundle)
    return decision


def score(bundle: Bundle, coeffs: Coefficients | str | Path) -> DecisionResult:
    """Estimate then decide, in one call. The path the CLI takes."""
    model = coeffs if isinstance(coeffs, Coefficients) else Coefficients.from_path(coeffs)
    result = estimate(bundle, model)
    return apply_decision(decide(result.load, bundle, result=result), bundle, model)
