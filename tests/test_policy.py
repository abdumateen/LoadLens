"""Tests for ``loadlens.policy`` — each decision at its threshold, and each transform's effect.

The policy is the part a reviewer sees, so the tests are behavioural: at this load the answer is
this decision; after this transform the bundle looks like this; and in every case the input
bundle is byte-for-byte unchanged. That last one is not a nicety — the Stage 2 blind comparison
renders the raw and transformed forms side by side, so a transform that mutated its input would
destroy the comparison it exists to serve.
"""

from __future__ import annotations

import copy
import math
from pathlib import Path

import pytest

from loadlens.estimator import Coefficients
from loadlens.policy import (
    DEFAULT_CAPTURE_CAP,
    DOMINANCE_SHARE,
    HIGH_UNVERIFIED_CLAIMS,
    MAX_SPLIT_DEPTH,
    Decision,
    DecisionResult,
    apply_decision,
    decide,
    escalate,
    score,
    split,
    summarise_harder,
)
from loadlens.schema import Bundle, CaptureBytes, ChangedLines, FileOrderEntry, MissingMask

pytestmark = pytest.mark.unit

CALIBRATED = Coefficients(
    features=("hunks",),
    coefficients=(1.0,),
    intercept=0.0,
    mean=(0.0,),
    scale=(1.0,),
    tau_low=0.3,
    tau_high=0.7,
    version="test-calibrated",
)


def multi_class_bundle() -> Bundle:
    """One dominant class, enough files to partition, and claims below the policy limit."""
    return Bundle(
        bundle_id="dominant",
        produced_by="custom",
        files_touched=4,
        hunks=9,
        changed_lines=ChangedLines.of(80, 20),
        capture_bytes=CaptureBytes.of(1000, 500),
        failure_classes=["correctness", "correctness", "correctness", "test-gap"],
        unverified_claims=1,
        file_order=[
            FileOrderEntry(path="loadlens/schema.py", rank=0, added_lines=40),
            FileOrderEntry(path="loadlens/policy.py", rank=1, added_lines=30),
            FileOrderEntry(path="tests/test_schema.py", rank=2, added_lines=20),
            FileOrderEntry(path="README.md", rank=3, added_lines=10),
        ],
    )


# -- the decision table ------------------------------------------------------------------


def test_pass_through_at_or_below_tau_low(bundle: Bundle) -> None:
    result = decide(0.30, bundle, CALIBRATED)

    assert result.decision is Decision.PASS_THROUGH
    assert result.calibrated is True
    assert "tau_low" in result.reason


def test_pass_through_below_tau_low(bundle: Bundle) -> None:
    assert decide(0.05, bundle, CALIBRATED).decision is Decision.PASS_THROUGH


def test_summarise_harder_just_above_tau_low(bundle: Bundle) -> None:
    assert decide(0.31, bundle, CALIBRATED).decision is Decision.SUMMARISE_HARDER


def test_summarise_harder_at_tau_high(bundle: Bundle) -> None:
    """The upper bound is inclusive, per the schema table's ``tau_low < load <= tau_high``."""
    assert decide(0.70, bundle, CALIBRATED).decision is Decision.SUMMARISE_HARDER


def test_split_above_tau_high_with_dominant_class() -> None:
    result = decide(0.95, multi_class_bundle(), CALIBRATED)

    assert result.decision is Decision.SPLIT
    assert result.dominant_class == "correctness"


def test_escalate_above_tau_high_with_mixed_classes() -> None:
    bundle = multi_class_bundle()
    bundle.failure_classes = ["correctness", "security", "perf", "test-gap"]

    result = decide(0.95, bundle, CALIBRATED)

    assert result.decision is Decision.ESCALATE
    assert result.dominant_class is None
    assert "mixed" in result.reason


def test_escalate_above_tau_high_with_high_unverified_claims() -> None:
    bundle = multi_class_bundle()
    bundle.unverified_claims = HIGH_UNVERIFIED_CLAIMS

    result = decide(0.95, bundle, CALIBRATED)

    assert result.decision is Decision.ESCALATE
    assert "unverified claims" in result.reason


def test_escalate_when_failure_classes_are_missing() -> None:
    """Dominance cannot be established from a missing field, so the bundle escalates."""
    bundle = multi_class_bundle()
    bundle.failure_classes = None
    bundle.missing_mask.failure_classes = True

    result = decide(0.95, bundle, CALIBRATED)

    assert result.decision is Decision.ESCALATE
    assert "missing" in result.reason


def test_split_when_a_single_class_is_uniform() -> None:
    bundle = multi_class_bundle()
    bundle.failure_classes = ["correctness", "correctness"]

    assert decide(0.95, bundle, CALIBRATED).decision is Decision.SPLIT


# -- uncalibrated ------------------------------------------------------------------------


def test_unknown_uncalibrated_when_thresholds_null(bundle: Bundle) -> None:
    uncalibrated = Coefficients(features=("hunks",), coefficients=(1.0,))

    result = decide(0.99, bundle, uncalibrated)

    assert result.decision is Decision.UNKNOWN_UNCALIBRATED
    assert result.calibrated is False
    assert "null" in result.reason


def test_unknown_uncalibrated_without_any_coefficients(bundle: Bundle) -> None:
    assert decide(0.99, bundle).decision is Decision.UNKNOWN_UNCALIBRATED


def test_unknown_uncalibrated_reports_the_load_anyway(bundle: Bundle) -> None:
    """Refusing to decide is not refusing to score: the load still comes back for inspection."""
    assert decide(0.42, bundle).load == 0.42


def test_decision_result_render_lists_thresholds_and_reason() -> None:
    rendered = decide(0.95, multi_class_bundle(), CALIBRATED).render()

    assert "SPLIT" in rendered
    assert "tau_low" in rendered
    assert "tau_high" in rendered
    assert "reason" in rendered


def test_decision_result_render_marks_uncalibrated(bundle: Bundle) -> None:
    rendered = decide(0.5, bundle).render()

    assert "UNKNOWN_UNCALIBRATED" in rendered
    assert "uncalibrated" in rendered


def test_decision_is_a_string_enum() -> None:
    assert Decision.PASS_THROUGH == "PASS_THROUGH"
    assert Decision("SPLIT") is Decision.SPLIT


# -- summarise_harder --------------------------------------------------------------------


def test_summarise_harder_demotes_captures_above_cap() -> None:
    bundle = multi_class_bundle()
    bundle.capture_bytes = CaptureBytes.of(50000, 40000, raw_total=500000, cap_per_file=65536)

    rendered = summarise_harder(bundle, cap=1024)

    assert rendered.capture_bytes is not None
    assert rendered.capture_bytes.total == 0
    assert rendered.capture_bytes.raw_total == 500000
    assert rendered.capture_bytes.cap_per_file == 1024


def test_summarise_harder_leaves_captures_under_cap_alone() -> None:
    bundle = multi_class_bundle()
    bundle.capture_bytes = CaptureBytes.of(100, 100)

    rendered = summarise_harder(bundle, cap=DEFAULT_CAPTURE_CAP)

    assert rendered.capture_bytes is not None
    assert rendered.capture_bytes.total == 200


def test_summarise_harder_preserves_raw_total_when_absent() -> None:
    """With no ``raw_total`` recorded, the pre-demotion total becomes the pointer's total."""
    bundle = multi_class_bundle()
    bundle.capture_bytes = CaptureBytes.of(4000, 2000)

    rendered = summarise_harder(bundle, cap=100)

    assert rendered.capture_bytes is not None
    assert rendered.capture_bytes.raw_total == 6000


def test_summarise_harder_does_not_mutate_input() -> None:
    bundle = multi_class_bundle()
    bundle.capture_bytes = CaptureBytes.of(50000, 40000, raw_total=500000)
    before = copy.deepcopy(bundle.to_json())

    summarise_harder(bundle, cap=1024)

    assert bundle.to_json() == before


def test_summarise_harder_keeps_identity_and_shape() -> None:
    bundle = multi_class_bundle()

    rendered = summarise_harder(bundle, cap=10)

    assert rendered.bundle_id == bundle.bundle_id
    assert rendered.files_touched == bundle.files_touched
    assert rendered.hunks == bundle.hunks
    assert rendered.changed_lines == bundle.changed_lines


def test_summarise_harder_handles_missing_capture_block() -> None:
    bundle = multi_class_bundle()
    bundle.capture_bytes = None
    bundle.missing_mask.capture_bytes = True

    assert summarise_harder(bundle, cap=10).capture_bytes is None


def test_summarise_harder_result_passes_validation() -> None:
    bundle = multi_class_bundle()
    bundle.capture_bytes = CaptureBytes.of(50000, 40000, raw_total=500000)

    summarise_harder(bundle, cap=1024).validate()


# -- escalate ----------------------------------------------------------------------------


def test_escalate_demotes_captures_to_pointers() -> None:
    bundle = multi_class_bundle()
    bundle.capture_bytes = CaptureBytes.of(30000, 20000, raw_total=900000)

    rendered = escalate(bundle, cap=2048)

    assert rendered.capture_bytes is not None
    assert rendered.capture_bytes.total == 0
    assert rendered.capture_bytes.raw_total == 900000
    assert rendered.capture_bytes.cap_per_file == 2048


def test_escalate_keeps_the_claim_count_for_the_human() -> None:
    bundle = multi_class_bundle()
    bundle.unverified_claims = 7

    assert escalate(bundle).unverified_claims == 7


def test_escalate_does_not_mutate_input() -> None:
    bundle = multi_class_bundle()
    before = copy.deepcopy(bundle.to_json())

    escalate(bundle, cap=1)

    assert bundle.to_json() == before


def test_escalate_result_passes_validation() -> None:
    escalate(multi_class_bundle(), cap=1).validate()


# -- split -------------------------------------------------------------------------------


def test_split_by_directory_when_classes_are_uniform() -> None:
    bundle = multi_class_bundle()
    bundle.failure_classes = ["correctness"]

    subs = split(bundle)

    assert len(subs) == 3  # loadlens, tests, and "." for README.md
    assert {sub.bundle_id for sub in subs} == {
        "dominant-split0-.",
        "dominant-split1-loadlens",
        "dominant-split2-tests",
    }


def test_split_by_failure_class_when_classes_differ() -> None:
    subs = split(multi_class_bundle())

    assert len(subs) == 2
    assert [sub.failure_classes for sub in subs] == [["correctness"], ["test-gap"]]


def test_split_by_class_is_a_partition_not_a_duplication() -> None:
    """Every file lands in exactly one sub-bundle: the parts add back to the whole.

    The first version of this partition copied every file into every class group, which made
    each part as large as the original — a "split" that increased the total work. This test is
    what caught it, so it stays.
    """
    bundle = multi_class_bundle()

    subs = split(bundle)

    paths = [entry.path for sub in subs for entry in (sub.file_order or [])]
    assert sorted(paths) == sorted(entry.path for entry in bundle.file_order or [])
    assert len(paths) == len(set(paths))
    assert sum(sub.changed_lines.total for sub in subs if sub.changed_lines) == 100


def test_split_by_class_apportions_files_to_match_recorded_counts() -> None:
    """3 correctness to 1 test-gap over 4 files deals 3 files to the dominant class."""
    subs = split(multi_class_bundle())

    assert [len(sub.file_order or []) for sub in subs] == [3, 1]


def test_split_by_class_keeps_each_part_smaller_than_the_whole() -> None:
    bundle = multi_class_bundle()

    for sub in split(bundle):
        assert sub.files_touched < bundle.files_touched


def test_split_marks_unattributable_fields_missing() -> None:
    """Hunks and captures belong to the whole change; reusing them per part would multiply them."""
    for sub in split(multi_class_bundle()):
        assert sub.hunks is None
        assert sub.missing_mask.hunks is True
        assert sub.capture_bytes is None
        assert sub.missing_mask.capture_bytes is True
        assert sub.unverified_claims is None
        assert sub.missing_mask.unverified_claims is True


def test_split_re_ranks_files_within_each_sub_bundle() -> None:
    for sub in split(multi_class_bundle()):
        assert sub.file_order is not None
        assert [entry.rank for entry in sub.file_order] == list(range(len(sub.file_order)))


def test_split_keeps_checks_on_every_part() -> None:
    """A check ran against the whole change, so its result is still true of each part."""
    bundle = multi_class_bundle()

    for sub in split(bundle):
        assert sub.checks == bundle.checks


def test_split_does_not_mutate_input() -> None:
    bundle = multi_class_bundle()
    before = copy.deepcopy(bundle.to_json())

    split(bundle)

    assert bundle.to_json() == before


def test_split_returns_original_when_it_cannot_partition() -> None:
    bundle = Bundle(
        bundle_id="atomic",
        produced_by="custom",
        files_touched=1,
        hunks=2,
        failure_classes=["correctness"],
        file_order=[FileOrderEntry(path="only.py", rank=0, added_lines=10)],
    )

    subs = split(bundle)

    assert len(subs) == 1
    assert subs[0].bundle_id == "atomic"


def test_split_respects_max_depth() -> None:
    subs = split(multi_class_bundle(), depth=MAX_SPLIT_DEPTH)

    assert len(subs) == 1
    assert subs[0].bundle_id == "dominant"


def test_split_sub_bundles_pass_validation() -> None:
    for sub in split(multi_class_bundle()):
        sub.validate()


def test_split_with_coefficients_terminates() -> None:
    """Re-scoring against a calibrated model must terminate, not recurse forever."""
    subs = split(multi_class_bundle(), CALIBRATED)

    assert 1 <= len(subs) <= 16
    for sub in subs:
        sub.validate()


# -- apply_decision ----------------------------------------------------------------------


def test_apply_decision_attaches_rendered_bundle_for_summarise() -> None:
    bundle = multi_class_bundle()
    bundle.capture_bytes = CaptureBytes.of(50000, 40000, raw_total=500000)
    result = decide(0.5, bundle, CALIBRATED)

    applied = apply_decision(result, bundle, CALIBRATED, cap=1024)

    assert applied.rendered is not None
    assert applied.rendered.capture_bytes is not None
    assert applied.rendered.capture_bytes.total == 0


def test_apply_decision_attaches_sub_bundles_for_split() -> None:
    bundle = multi_class_bundle()

    applied = apply_decision(decide(0.95, bundle, CALIBRATED), bundle, CALIBRATED)

    assert applied.sub_bundles
    assert applied.rendered is not None


def test_apply_decision_pass_through_renders_a_copy() -> None:
    bundle = multi_class_bundle()

    applied = apply_decision(decide(0.1, bundle, CALIBRATED), bundle, CALIBRATED)

    assert applied.rendered == bundle
    assert applied.rendered is not bundle


def test_apply_decision_uncalibrated_still_renders_a_copy() -> None:
    bundle = multi_class_bundle()

    applied = apply_decision(decide(0.5, bundle), bundle)

    assert applied.rendered == bundle
    assert applied.rendered is not bundle


def test_apply_decision_does_not_mutate_input() -> None:
    bundle = multi_class_bundle()
    bundle.capture_bytes = CaptureBytes.of(50000, 40000, raw_total=500000)
    before = copy.deepcopy(bundle.to_json())

    apply_decision(decide(0.5, bundle, CALIBRATED), bundle, CALIBRATED, cap=1)

    assert bundle.to_json() == before


# -- score -------------------------------------------------------------------------------


def test_score_estimates_then_decides(bundle: Bundle) -> None:
    """hunks 5 -> logit 5.0 -> load ~0.9933, above tau_high, so not PASS_THROUGH."""
    result = score(bundle, CALIBRATED)

    assert isinstance(result, DecisionResult)
    assert result.load == pytest.approx(1.0 / (1.0 + math.exp(-5.0)), rel=1e-12)
    assert result.decision is not Decision.PASS_THROUGH


def test_score_accepts_a_coefficient_path(bundle: Bundle, tmp_path: Path) -> None:
    path = tmp_path / "coeffs.json"
    CALIBRATED.to_path(path)

    assert score(bundle, path).calibrated is True


def test_score_uncalibrated_model_never_passes_through(bundle: Bundle) -> None:
    """Even a load driven to ~0 by a negative coefficient cannot pass through uncalibrated."""
    uncalibrated = Coefficients(features=("hunks",), coefficients=(-100.0,))

    assert score(bundle, uncalibrated).decision is Decision.UNKNOWN_UNCALIBRATED


def test_decision_result_uncalibrated_flag(bundle: Bundle) -> None:
    assert decide(0.5, bundle).calibrated is False
    assert decide(0.5, bundle, CALIBRATED).calibrated is True


def test_dominance_share_is_a_policy_constant_not_a_threshold() -> None:
    """The dominance share is a rendering constant; the thresholds come from the file."""
    assert 0.0 < DOMINANCE_SHARE <= 1.0
    assert CALIBRATED.tau_low is not None
    assert CALIBRATED.tau_high is not None


def test_split_handles_a_bundle_with_no_file_order() -> None:
    bundle = Bundle(
        bundle_id="no-files",
        produced_by="custom",
        failure_classes=["correctness"],
        file_order=[],
        missing_mask=MissingMask(),
    )

    assert len(split(bundle)) == 1


def test_sub_bundle_changed_lines_total_matches_parts() -> None:
    for sub in split(multi_class_bundle()):
        assert sub.changed_lines is not None
        assert sub.changed_lines.total == sub.changed_lines.added + sub.changed_lines.removed
