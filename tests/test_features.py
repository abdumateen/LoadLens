"""Tests for ``loadlens.features`` — exact values for all seven, plus every degenerate edge."""

from __future__ import annotations

import math

import pytest

from loadlens.features import (
    FEATURE_NAMES,
    FeatureVector,
    capture_density,
    changed_lines,
    describe,
    failure_classes_present,
    features,
    files_touched,
    hunks,
    order_entropy,
    unverified_claims,
)
from loadlens.schema import Bundle, CaptureBytes, ChangedLines, FileOrderEntry, MissingMask

pytestmark = pytest.mark.unit


# -- the easy five -----------------------------------------------------------------------


def test_hunks(bundle: Bundle) -> None:
    assert hunks(bundle) == 5.0


def test_files_touched(bundle: Bundle) -> None:
    assert files_touched(bundle) == 3.0


def test_changed_lines(bundle: Bundle) -> None:
    assert changed_lines(bundle) == 160.0


def test_failure_classes_present_counts_distinct(bundle: Bundle) -> None:
    assert failure_classes_present(bundle) == 2.0


def test_failure_classes_present_deduplicates() -> None:
    bundle = Bundle(
        bundle_id="dup",
        produced_by="custom",
        failure_classes=["perf", "perf", "perf"],
    )
    assert failure_classes_present(bundle) == 1.0


def test_failure_classes_present_empty_is_zero() -> None:
    bundle = Bundle(bundle_id="none", produced_by="custom", failure_classes=[])
    assert failure_classes_present(bundle) == 0.0


def test_unverified_claims(bundle: Bundle) -> None:
    assert unverified_claims(bundle) == 4.0


# -- capture_density ---------------------------------------------------------------------


def test_capture_density(bundle: Bundle) -> None:
    """64000 captured bytes over 160 changed lines."""
    assert capture_density(bundle) == 400.0


def test_capture_density_zero_changed_lines_returns_total() -> None:
    """``max(1, total)`` in the denominator: no ZeroDivisionError, value is the raw total."""
    bundle = Bundle(
        bundle_id="zero-lines",
        produced_by="custom",
        changed_lines=ChangedLines.of(0, 0),
        capture_bytes=CaptureBytes.of(1024, 0),
    )

    assert capture_density(bundle) == 1024.0


def test_capture_density_zero_capture_is_zero(bundle: Bundle) -> None:
    bundle.capture_bytes = CaptureBytes.of(0, 0)

    assert capture_density(bundle) == 0.0


def test_capture_density_missing_capture_is_none(bundle: Bundle) -> None:
    bundle.capture_bytes = None
    bundle.missing_mask.capture_bytes = True

    assert capture_density(bundle) is None


def test_capture_density_missing_changed_lines_is_none(bundle: Bundle) -> None:
    bundle.changed_lines = None
    bundle.missing_mask.changed_lines = True

    assert capture_density(bundle) is None


# -- order_entropy -----------------------------------------------------------------------


def test_order_entropy_single_file_is_zero() -> None:
    """``n == 1`` is defined as 0, not undefined."""
    bundle = Bundle(
        bundle_id="one-file",
        produced_by="custom",
        file_order=[FileOrderEntry(path="a.py", rank=0, added_lines=500)],
    )

    assert order_entropy(bundle) == 0.0


def test_order_entropy_empty_file_order_is_zero() -> None:
    bundle = Bundle(bundle_id="no-files", produced_by="custom", file_order=[])

    assert order_entropy(bundle) == 0.0


def test_order_entropy_all_zero_added_lines_is_zero() -> None:
    """All-zero ``added_lines`` is 0, not undefined — the doc's explicit rule."""
    bundle = Bundle(
        bundle_id="all-zero",
        produced_by="custom",
        file_order=[
            FileOrderEntry(path="a.py", rank=0, added_lines=0),
            FileOrderEntry(path="b.py", rank=1, added_lines=0),
            FileOrderEntry(path="c.py", rank=2, added_lines=0),
        ],
    )

    assert order_entropy(bundle) == 0.0


def test_order_entropy_single_dominant_file_is_near_zero() -> None:
    """One file holding almost all the work drives entropy toward 0."""
    bundle = Bundle(
        bundle_id="dominant",
        produced_by="custom",
        file_order=[
            FileOrderEntry(path="a.py", rank=0, added_lines=1000),
            FileOrderEntry(path="b.py", rank=1, added_lines=1),
            FileOrderEntry(path="c.py", rank=2, added_lines=1),
        ],
    )

    value = order_entropy(bundle)

    assert value is not None
    assert 0.0 < value < 0.05


def test_order_entropy_perfectly_even_spread_is_one() -> None:
    """Four equal positions: maximum normalised entropy, clamped to exactly 1.0."""
    bundle = Bundle(
        bundle_id="even",
        produced_by="custom",
        file_order=[
            FileOrderEntry(path=f"f{i}.py", rank=i, added_lines=25) for i in range(4)
        ],
    )

    assert order_entropy(bundle) == pytest.approx(1.0, abs=1e-12)


def test_order_entropy_two_files_exact_value() -> None:
    """75/25 split over two files: H = 0.811278..., normalised by log2(2) = 1."""
    bundle = Bundle(
        bundle_id="two",
        produced_by="custom",
        file_order=[
            FileOrderEntry(path="a.py", rank=0, added_lines=75),
            FileOrderEntry(path="b.py", rank=1, added_lines=25),
        ],
    )

    expected = -(0.75 * math.log2(0.75)) - (0.25 * math.log2(0.25))

    assert order_entropy(bundle) == pytest.approx(expected, rel=1e-12)


def test_order_entropy_three_files_exact_value() -> None:
    """50/30/20 over three files, normalised by log2(3)."""
    bundle = Bundle(
        bundle_id="three",
        produced_by="custom",
        file_order=[
            FileOrderEntry(path="a.py", rank=0, added_lines=50),
            FileOrderEntry(path="b.py", rank=1, added_lines=30),
            FileOrderEntry(path="c.py", rank=2, added_lines=20),
        ],
    )

    entropy = -sum(p * math.log2(p) for p in (0.5, 0.3, 0.2))
    expected = entropy / math.log2(3)

    assert order_entropy(bundle) == pytest.approx(expected, rel=1e-12)


def test_order_entropy_ignores_zero_line_files() -> None:
    """A file at 0 added lines contributes nothing to H but still counts toward ``n``.

    ``n = len(file_order) = 3``, so the normaliser is ``log2(3)``: H is 1.0 (two equal
    halves) and the result is ``1 / log2(3)``, not 1.0.
    """
    bundle = Bundle(
        bundle_id="with-zero",
        produced_by="custom",
        file_order=[
            FileOrderEntry(path="a.py", rank=0, added_lines=10),
            FileOrderEntry(path="b.py", rank=1, added_lines=10),
            FileOrderEntry(path="c.py", rank=2, added_lines=0),
        ],
    )

    value = order_entropy(bundle)

    assert value is not None
    assert 0.0 <= value <= 1.0
    assert value == pytest.approx(1.0 / math.log2(3), rel=1e-12)


def test_order_entropy_never_exceeds_one(bundle: Bundle) -> None:
    value = order_entropy(bundle)

    assert value is not None
    assert 0.0 <= value <= 1.0


def test_order_entropy_missing_file_order_is_none(bundle: Bundle) -> None:
    bundle.file_order = None
    bundle.missing_mask.file_order = True

    assert order_entropy(bundle) is None


# -- the vector --------------------------------------------------------------------------


def test_features_returns_all_seven_in_canonical_order(bundle: Bundle) -> None:
    vector = features(bundle)

    assert list(vector.to_dict()) == list(FEATURE_NAMES)
    assert vector.missing == []


def test_features_exact_values(bundle: Bundle) -> None:
    vector = features(bundle)

    assert vector["hunks"] == 5.0
    assert vector["capture_density"] == 400.0
    assert vector["failure_classes_present"] == 2.0
    assert vector["unverified_claims"] == 4.0
    assert vector["files_touched"] == 3.0
    assert vector["changed_lines"] == 160.0
    assert vector["order_entropy"] == pytest.approx(
        (-sum(p * math.log2(p) for p in (0.75, 0.2, 0.05))) / math.log2(3), rel=1e-12
    )


def test_features_records_missing_names() -> None:
    """A git-hook bundle cannot see captures, failure classes or claims."""
    bundle = Bundle(
        bundle_id="git-only",
        produced_by="git-hook",
        files_touched=2,
        hunks=3,
        changed_lines=ChangedLines.of(10, 4),
        capture_bytes=None,
        failure_classes=None,
        unverified_claims=None,
        file_order=[
            FileOrderEntry(path="a.py", rank=0, added_lines=8),
            FileOrderEntry(path="b.py", rank=1, added_lines=2),
        ],
        missing_mask=MissingMask(
            capture_bytes=True,
            failure_classes=True,
            unverified_claims=True,
        ),
    )

    vector = features(bundle)

    assert vector.missing == [
        "capture_density",
        "failure_classes_present",
        "unverified_claims",
    ]
    assert vector["capture_density"] is None
    assert vector["hunks"] == 3.0
    assert vector["order_entropy"] is not None


def test_features_does_not_mutate_bundle(bundle: Bundle) -> None:
    before = bundle.to_json()

    features(bundle)

    assert bundle.to_json() == before


def test_features_as_array_follows_requested_names(bundle: Bundle) -> None:
    vector = features(bundle)

    assert vector.as_array(["hunks", "files_touched"]) == [5.0, 3.0]


def test_features_as_array_keeps_none_for_missing(empty_bundle: Bundle) -> None:
    empty_bundle.capture_bytes = None
    empty_bundle.missing_mask.capture_bytes = True

    vector = features(empty_bundle)

    assert vector.as_array(["capture_density"]) == [None]


def test_feature_vector_rejects_unknown_name() -> None:
    with pytest.raises(ValueError, match="unknown feature names"):
        FeatureVector(values={"vibes": 1.0})


def test_feature_vector_render_marks_missing(empty_bundle: Bundle) -> None:
    empty_bundle.capture_bytes = None
    empty_bundle.missing_mask.capture_bytes = True

    rendered = features(empty_bundle).render()

    assert "capture_density" in rendered
    assert "missing" in rendered


def test_describe_carries_identity_and_features(bundle: Bundle) -> None:
    row = describe(bundle)

    assert row["bundle_id"] == "sample-2026-03-01-001"
    assert row["produced_by"] == "git-hook"
    assert row["features"]["hunks"] == 5.0
    assert row["missing"] == []


def test_empty_bundle_is_all_zero_not_missing(empty_bundle: Bundle) -> None:
    """Defaults are real zeros with no mask bits set — zero load, not unknown load."""
    vector = features(empty_bundle)

    assert vector.missing == []
    assert vector["hunks"] == 0.0
    assert vector["changed_lines"] == 0.0
    assert vector["capture_density"] == 0.0
    assert vector["order_entropy"] == 0.0
