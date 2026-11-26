"""Tests for ``loadlens.schema`` — round-trip, missingness, and every rejection rule."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from loadlens.schema import (
    SCHEMA_VERSION,
    Bundle,
    CaptureBytes,
    ChangedLines,
    Check,
    FileOrderEntry,
    MissingMask,
    SchemaError,
)

pytestmark = pytest.mark.unit


# -- round-trip --------------------------------------------------------------------------


def test_round_trip_preserves_every_field(bundle: Bundle) -> None:
    """``to_json`` then ``from_json`` returns an equal bundle."""
    restored = Bundle.from_json(json.loads(json.dumps(bundle.to_json())))

    assert restored.to_json() == bundle.to_json()
    assert restored.bundle_id == bundle.bundle_id
    assert restored.produced_by == bundle.produced_by
    assert restored.change_id == bundle.change_id
    assert restored.files_touched == 3
    assert restored.hunks == 5
    assert restored.changed_lines == ChangedLines(added=120, removed=40, total=160)
    assert restored.capture_bytes == CaptureBytes(
        stdout=48000, stderr=16000, total=64000, raw_total=412000, cap_per_file=65536
    )
    assert restored.failure_classes == ["correctness", "test-gap"]
    assert restored.unverified_claims == 4
    assert [entry.path for entry in restored.file_order or []] == [
        "loadlens/schema.py",
        "tests/test_schema.py",
        "README.md",
    ]
    assert restored.ownership_spread.directories == 2
    assert restored.provenance.aggregation == "per-commit"
    assert restored.missing_mask.to_json() == {
        "files_touched": False,
        "hunks": False,
        "changed_lines": False,
        "checks": False,
        "capture_bytes": False,
        "failure_classes": False,
        "unverified_claims": False,
        "file_order": False,
    }


def test_round_trip_preserves_missing_fields() -> None:
    """A null feature plus its mask bit survives the round trip as null, not as a default."""
    source = Bundle(
        bundle_id="partial-001",
        produced_by="comprehende",
        files_touched=None,
        capture_bytes=None,
        failure_classes=None,
        unverified_claims=None,
        missing_mask=MissingMask(
            files_touched=True,
            capture_bytes=True,
            failure_classes=True,
            unverified_claims=True,
        ),
    )

    restored = Bundle.from_json(json.loads(json.dumps(source.to_json())))

    assert restored.files_touched is None
    assert restored.capture_bytes is None
    assert restored.failure_classes is None
    assert restored.unverified_claims is None
    assert restored.missing_mask.files_touched is True
    restored.validate()


def test_from_path_reads_and_validates(sample_bundle_path) -> None:
    """The on-disk fixture validates and yields the expected counts."""
    bundle = Bundle.from_path(sample_bundle_path)

    assert bundle.bundle_id == "sample-2026-03-01-001"
    assert bundle.schema_version == SCHEMA_VERSION
    assert bundle.files_touched == 3
    assert bundle.hunks == 5
    assert bundle.changed_lines is not None
    assert bundle.changed_lines.total == 160
    assert [check.name for check in bundle.checks or []] == [
        "ruff",
        "pytest tests/test_schema.py",
        "mypy loadlens",
    ]


def test_to_path_round_trips_through_disk(bundle: Bundle, tmp_path) -> None:
    """``to_path`` writes what ``from_path`` reads back."""
    target = tmp_path / "bundle.json"
    bundle.to_path(target)

    restored = Bundle.from_path(target)

    assert restored.to_json() == bundle.to_json()


def test_to_path_validates_before_writing(tmp_path) -> None:
    """An invalid bundle is refused, and no file is left behind."""
    bad = Bundle(bundle_id="", produced_by="git-hook")
    target = tmp_path / "never.json"

    with pytest.raises(SchemaError):
        bad.to_path(target)

    assert not target.exists()


# -- rejection rules ---------------------------------------------------------------------


def test_validate_rejects_bad_schema_version(bundle: Bundle) -> None:
    bundle.schema_version = "0.2.0"

    with pytest.raises(SchemaError, match="schema_version must be '0.1.0'"):
        bundle.validate()


def test_validate_rejects_empty_bundle_id() -> None:
    with pytest.raises(SchemaError, match="bundle_id must be a non-empty string"):
        Bundle(bundle_id="", produced_by="git-hook").validate()


def test_validate_rejects_unknown_producer(bundle: Bundle) -> None:
    bundle.produced_by = "some-other-agent"

    with pytest.raises(SchemaError, match="produced_by must be one of"):
        bundle.validate()


def test_validate_rejects_null_feature_without_mask_bit(bundle: Bundle) -> None:
    """The core rule: null needs the mask bit, or the estimator cannot tell missing from zero."""
    bundle.capture_bytes = None

    with pytest.raises(SchemaError, match="capture_bytes is null but missing_mask.capture_bytes"):
        bundle.validate()


def test_validate_rejects_mask_bit_on_present_feature(bundle: Bundle) -> None:
    """The converse: a present field may not claim to be missing."""
    bundle.missing_mask.files_touched = True

    with pytest.raises(SchemaError, match="missing_mask.files_touched is true but files_touched"):
        bundle.validate()


def test_validate_accepts_null_feature_with_mask_bit(bundle: Bundle) -> None:
    bundle.failure_classes = None
    bundle.missing_mask.failure_classes = True

    bundle.validate()


def test_validate_rejects_total_not_equal_to_added_plus_removed(bundle: Bundle) -> None:
    bundle.changed_lines = ChangedLines(added=10, removed=5, total=99)

    with pytest.raises(SchemaError, match=r"changed_lines.total must equal added \+ removed"):
        bundle.validate()


def test_validate_rejects_negative_line_counts(bundle: Bundle) -> None:
    bundle.changed_lines = ChangedLines(added=-1, removed=0, total=-1)

    with pytest.raises(SchemaError, match="must be non-negative"):
        bundle.validate()


def test_validate_rejects_capture_total_mismatch(bundle: Bundle) -> None:
    bundle.capture_bytes = CaptureBytes(stdout=10, stderr=5, total=99)

    with pytest.raises(SchemaError, match=r"capture_bytes.total must equal stdout \+ stderr"):
        bundle.validate()


def test_validate_rejects_unknown_check_kind(bundle: Bundle) -> None:
    bundle.checks = [Check(name="c", kind="vibes", status="pass")]

    with pytest.raises(SchemaError, match="kind must be one of"):
        bundle.validate()


def test_validate_rejects_unknown_check_status(bundle: Bundle) -> None:
    bundle.checks = [Check(name="c", kind="lint", status="maybe")]

    with pytest.raises(SchemaError, match="status must be one of"):
        bundle.validate()


def test_validate_rejects_unknown_failure_class(bundle: Bundle) -> None:
    bundle.failure_classes = ["correctness", "cosmic-rays"]

    with pytest.raises(SchemaError, match="failure_classes entry 'cosmic-rays'"):
        bundle.validate()


def test_validate_rejects_duplicate_file_order_ranks(bundle: Bundle) -> None:
    bundle.file_order = [
        FileOrderEntry(path="a.py", rank=0, added_lines=1),
        FileOrderEntry(path="b.py", rank=0, added_lines=1),
    ]

    with pytest.raises(SchemaError, match="file_order ranks must be unique"):
        bundle.validate()


def test_validate_rejects_unknown_aggregation(bundle: Bundle) -> None:
    bundle.provenance.aggregation = "per-tea-break"

    with pytest.raises(SchemaError, match="provenance.aggregation must be one of"):
        bundle.validate()


def test_validate_is_idempotent(bundle: Bundle) -> None:
    bundle.validate()
    bundle.validate()


# -- constructor helpers -----------------------------------------------------------------


def test_changed_lines_of_derives_total() -> None:
    assert ChangedLines.of(7, 3) == ChangedLines(added=7, removed=3, total=10)


def test_capture_bytes_of_derives_total() -> None:
    caps = CaptureBytes.of(100, 50)

    assert caps.total == 150
    assert caps.raw_total is None
    assert caps.cap_per_file is None


def test_missing_mask_rejects_non_feature_field() -> None:
    with pytest.raises(KeyError, match="not a feature-bearing field"):
        MissingMask().is_missing("provenance")


def test_validate_does_not_mutate_a_valid_bundle(bundle: Bundle) -> None:
    """Validation reads; it never repairs or rewrites."""
    snapshot = deepcopy(bundle.to_json())

    bundle.validate()

    assert bundle.to_json() == snapshot
