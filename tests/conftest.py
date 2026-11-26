"""Shared test fixtures.

Two things every test in this repo gets for free:

1. **No network.** An autouse fixture refuses to open a socket. The estimator path is
   deterministic and local by design; a test that needs the network has drifted from the
   design and should fail loudly rather than quietly reach the internet.
2. **Bundle factories.** Hand-built ``Bundle`` objects with every field populated, so each
   test can vary exactly the one field it is about.

**Scope.** Fixtures only. No assertions live here, and nothing here imports the estimator or
the policy — a fixture that started scoring would make the tests circular.
"""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

from loadlens.schema import (
    Bundle,
    CaptureBytes,
    ChangedLines,
    Check,
    FileOrderEntry,
    MissingMask,
    OwnershipSpread,
    Provenance,
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse every outbound socket. Autouse: no test may opt out."""

    def _refuse(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError(
            "network access is forbidden in this test suite; LoadLens is local and "
            "deterministic, so a test that dials out is testing something else"
        )

    monkeypatch.setattr(socket.socket, "connect", _refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", _refuse)
    monkeypatch.setattr(socket, "create_connection", _refuse)


@pytest.fixture
def bundle() -> Bundle:
    """A fully populated bundle matching ``tests/fixtures/bundle_sample.json``."""
    return Bundle(
        bundle_id="sample-2026-03-01-001",
        produced_by="git-hook",
        change_id="9f2c1ab..4de7701",
        files_touched=3,
        hunks=5,
        changed_lines=ChangedLines.of(120, 40),
        checks=[
            Check(name="ruff", kind="lint", status="pass", duration_ms=420),
            Check(name="pytest", kind="unit", status="fail", duration_ms=3150),
        ],
        capture_bytes=CaptureBytes.of(48000, 16000, raw_total=412000, cap_per_file=65536),
        failure_classes=["correctness", "test-gap"],
        unverified_claims=4,
        file_order=[
            FileOrderEntry(path="loadlens/schema.py", rank=0, added_lines=90, removed_lines=10),
            FileOrderEntry(path="tests/test_schema.py", rank=1, added_lines=24, removed_lines=30),
            FileOrderEntry(path="README.md", rank=2, added_lines=6, removed_lines=0),
        ],
        ownership_spread=OwnershipSpread(directories=2, teams=1),
        provenance=Provenance(aggregation="per-commit"),
        missing_mask=MissingMask(),
    )


@pytest.fixture
def empty_bundle() -> Bundle:
    """A minimal bundle: nothing changed, nothing captured, nothing claimed."""
    return Bundle(bundle_id="empty-001", produced_by="custom")


@pytest.fixture
def sample_bundle_path() -> Path:
    """Path to the on-disk fixture bundle."""
    return FIXTURES / "bundle_sample.json"
