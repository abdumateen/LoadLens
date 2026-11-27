"""Tests for ``loadlens.adapters.git_hook`` against throwaway repos built in ``tmp_path``.

The fixture repo is fixed and small on purpose: a two-file, three-hunk commit, so every number
the adapter reports can be asserted exactly rather than bounded. One test then removes the
sidecar and asserts the four git-invisible features come back missing instead of zero — the
whole point of the adapter is that it says what it does not know.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from loadlens.adapters import ADAPTERS, GitAdapterError, from_git
from loadlens.adapters.git_hook import (
    _count_hunks,
    _parse_name_only,
    _parse_numstat,
    _resolve_change_id,
    _split_range,
)
from loadlens.features import features
from loadlens.schema import Bundle

pytestmark = pytest.mark.unit

#: Twelve-line bodies so a single changed line lands far from its neighbours and git emits one
#: hunk per edit even at ``-U0``. Two edits in ``a.py``, one in ``b.py``: three hunks, two files.
_A_ORIGINAL = "".join(f"a{line}\n" for line in range(1, 13))
_A_CHANGED = _A_ORIGINAL.replace("a2\n", "A2\n").replace("a11\n", "A11\n")
_B_ORIGINAL = "".join(f"b{line}\n" for line in range(1, 13))
_B_CHANGED = _B_ORIGINAL.replace("b5\n", "B5\n")

#: Fixed identity and no line-ending translation, so the diff is byte-identical on every host.
_ENV = {
    "GIT_AUTHOR_NAME": "LoadLens Test",
    "GIT_AUTHOR_EMAIL": "test@loadlens.invalid",
    "GIT_COMMITTER_NAME": "LoadLens Test",
    "GIT_COMMITTER_EMAIL": "test@loadlens.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "PATH": os.environ.get("PATH", ""),
}


def _git(repo: Path, *args: str) -> None:
    """Run a git command in ``repo``, failing the test rather than the assertion if it breaks."""
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        env=_ENV,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repo with one commit changing two files in three hunks."""
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "core.autocrlf", "false")
    _git(path, "config", "commit.gpgsign", "false")
    _git(path, "config", "user.name", "LoadLens Test")
    _git(path, "config", "user.email", "test@loadlens.invalid")

    (path / "a.py").write_text(_A_ORIGINAL, encoding="utf-8")
    (path / "b.py").write_text(_B_ORIGINAL, encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "init")

    (path / "a.py").write_text(_A_CHANGED, encoding="utf-8")
    (path / "b.py").write_text(_B_CHANGED, encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "change")
    return path


@pytest.fixture
def sidecar(repo: Path) -> Path:
    """A ``checks.jsonl`` supplying all four git-invisible features."""
    path = repo / "checks.jsonl"
    path.write_text(
        "\n".join(
            [
                json.dumps({"name": "ruff", "kind": "lint", "status": "pass", "duration_ms": 420}),
                json.dumps(
                    {"name": "pytest", "kind": "unit", "status": "fail", "duration_ms": 3150}
                ),
                json.dumps(
                    {"capture_bytes": {"stdout": 48000, "stderr": 16000, "raw_total": 412000}}
                ),
                json.dumps({"failure_classes": ["correctness", "test-gap"]}),
                json.dumps({"unverified_claims": 4}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return path


# -- the exact numbers -----------------------------------------------------------------


def test_files_touched(repo: Path) -> None:
    assert from_git(repo, "HEAD~1..HEAD").files_touched == 2


def test_hunks(repo: Path) -> None:
    assert from_git(repo, "HEAD~1..HEAD").hunks == 3


def test_changed_lines(repo: Path) -> None:
    lines = from_git(repo, "HEAD~1..HEAD").changed_lines
    assert lines is not None
    assert (lines.added, lines.removed, lines.total) == (3, 3, 6)


def test_file_order(repo: Path) -> None:
    entries = from_git(repo, "HEAD~1..HEAD").file_order
    assert entries is not None
    assert [(entry.path, entry.rank) for entry in entries] == [("a.py", 0), ("b.py", 1)]
    assert [(entry.added_lines, entry.removed_lines) for entry in entries] == [(2, 2), (1, 1)]


def test_change_id_is_resolved_shas(repo: Path) -> None:
    bundle = from_git(repo, "HEAD~1..HEAD")
    left, _, right = bundle.change_id.partition("..")
    assert len(left) == 12
    assert len(right) == 12
    assert left != right


def test_ownership_spread_counts_root_as_one_directory(repo: Path) -> None:
    assert from_git(repo, "HEAD~1..HEAD").ownership_spread.directories == 1


def test_provenance_is_per_commit(repo: Path) -> None:
    assert from_git(repo, "HEAD~1..HEAD").provenance.aggregation == "per-commit"


# -- honest missingness ----------------------------------------------------------------


def test_without_sidecar_the_four_git_invisible_features_are_missing(repo: Path) -> None:
    bundle = from_git(repo, "HEAD~1..HEAD")
    assert bundle.checks is None
    assert bundle.capture_bytes is None
    assert bundle.failure_classes is None
    assert bundle.unverified_claims is None
    assert bundle.missing_mask.checks is True
    assert bundle.missing_mask.capture_bytes is True
    assert bundle.missing_mask.failure_classes is True
    assert bundle.missing_mask.unverified_claims is True


def test_without_sidecar_the_four_git_visible_features_are_supplied(repo: Path) -> None:
    mask = from_git(repo, "HEAD~1..HEAD").missing_mask
    assert mask.files_touched is False
    assert mask.hunks is False
    assert mask.changed_lines is False
    assert mask.file_order is False


def test_bundle_validates_without_a_sidecar(repo: Path) -> None:
    from_git(repo, "HEAD~1..HEAD").validate()


def test_features_report_missing_rather_than_zero(repo: Path) -> None:
    vector = features(from_git(repo, "HEAD~1..HEAD"))
    assert vector["capture_density"] is None
    assert vector["failure_classes_present"] is None
    assert vector["unverified_claims"] is None
    assert vector["hunks"] == 3.0
    assert vector["files_touched"] == 2.0
    assert vector["changed_lines"] == 6.0


# -- the sidecar -----------------------------------------------------------------------


def test_sidecar_supplies_all_four_features(repo: Path, sidecar: Path) -> None:
    bundle = from_git(repo, "HEAD~1..HEAD")
    assert [(check.name, check.status) for check in bundle.checks or []] == [
        ("ruff", "pass"),
        ("pytest", "fail"),
    ]
    assert bundle.capture_bytes is not None
    assert (bundle.capture_bytes.stdout, bundle.capture_bytes.stderr) == (48000, 16000)
    assert bundle.capture_bytes.total == 64000
    assert bundle.capture_bytes.raw_total == 412000
    assert bundle.failure_classes == ["correctness", "test-gap"]
    assert bundle.unverified_claims == 4
    assert not any(bundle.missing_mask.to_json().values())


def test_sidecar_total_is_derived_not_trusted(repo: Path) -> None:
    (repo / "checks.jsonl").write_text(
        json.dumps({"capture_bytes": {"stdout": 10, "stderr": 5, "total": 999999}}) + "\n",
        encoding="utf-8",
    )
    caps = from_git(repo, "HEAD~1..HEAD").capture_bytes
    assert caps is not None
    assert caps.total == 15


def test_partial_sidecar_marks_only_what_it_omits(repo: Path) -> None:
    (repo / "checks.jsonl").write_text(
        json.dumps({"unverified_claims": 2}) + "\n", encoding="utf-8"
    )
    mask = from_git(repo, "HEAD~1..HEAD").missing_mask
    assert mask.unverified_claims is False
    assert mask.checks is True
    assert mask.capture_bytes is True
    assert mask.failure_classes is True


def test_explicit_sidecar_path_is_used(repo: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere.jsonl"
    elsewhere.write_text(json.dumps({"unverified_claims": 7}) + "\n", encoding="utf-8")
    assert from_git(repo, "HEAD~1..HEAD", checks=elsewhere).unverified_claims == 7


def test_explicit_sidecar_that_is_absent_is_an_error(repo: Path, tmp_path: Path) -> None:
    with pytest.raises(GitAdapterError, match="checks file not found"):
        from_git(repo, "HEAD~1..HEAD", checks=tmp_path / "nope.jsonl")


def test_blank_lines_in_sidecar_are_ignored(repo: Path) -> None:
    (repo / "checks.jsonl").write_text(
        "\n\n" + json.dumps({"unverified_claims": 1}) + "\n\n", encoding="utf-8"
    )
    assert from_git(repo, "HEAD~1..HEAD").unverified_claims == 1


def test_malformed_sidecar_line_names_the_line(repo: Path) -> None:
    (repo / "checks.jsonl").write_text(
        json.dumps({"unverified_claims": 1}) + "\nnot json\n", encoding="utf-8"
    )
    with pytest.raises(GitAdapterError, match=r"checks\.jsonl:2"):
        from_git(repo, "HEAD~1..HEAD")


def test_sidecar_record_that_is_neither_check_nor_evidence_is_rejected(repo: Path) -> None:
    (repo / "checks.jsonl").write_text(json.dumps({"hunks": 99}) + "\n", encoding="utf-8")
    with pytest.raises(GitAdapterError, match="neither a check"):
        from_git(repo, "HEAD~1..HEAD")


def test_check_record_with_unknown_key_is_rejected(repo: Path) -> None:
    (repo / "checks.jsonl").write_text(
        json.dumps({"name": "ruff", "kind": "lint", "status": "pass", "durration_ms": 1}) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(GitAdapterError, match="unknown keys"):
        from_git(repo, "HEAD~1..HEAD")


# -- git failures ----------------------------------------------------------------------


def test_missing_repo_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(GitAdapterError, match="not a directory"):
        from_git(tmp_path / "absent", "HEAD~1..HEAD")


def test_bad_revision_names_the_command(repo: Path) -> None:
    with pytest.raises(GitAdapterError, match="git diff"):
        from_git(repo, "no-such-rev..HEAD")


def test_non_repo_directory_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(GitAdapterError):
        from_git(tmp_path, "HEAD~1..HEAD")


# -- the pure extraction steps ---------------------------------------------------------


def test_split_range_handles_both_separators() -> None:
    assert _split_range("A..B") == ("A", "B")
    assert _split_range("A...B") == ("A", "B")
    assert _split_range("..B") == ("HEAD", "B")
    assert _split_range("A..") == ("A", "HEAD")
    assert _split_range("HEAD") is None


def test_unresolvable_range_is_reported_verbatim(repo: Path) -> None:
    assert _resolve_change_id(repo, "no-such-rev..HEAD") == "no-such-rev..HEAD"


def test_single_revision_change_id_is_passed_through(repo: Path) -> None:
    assert _resolve_change_id(repo, "HEAD") == "HEAD"


def test_parse_numstat_plain_record() -> None:
    entries = _parse_numstat(b"2\t2\ta.py\0")
    assert [(e.path, e.added, e.removed, e.previous_path) for e in entries] == [
        ("a.py", 2, 2, None)
    ]


def test_parse_numstat_binary_record() -> None:
    entries = _parse_numstat(b"-\t-\tbin.dat\0")
    assert entries[0].binary is True
    assert entries[0].added is None


def test_parse_numstat_rename_record() -> None:
    entries = _parse_numstat(b"0\t0\t\0old.py\0new.py\0")
    assert [(e.path, e.previous_path) for e in entries] == [("new.py", "old.py")]


def test_parse_numstat_truncated_rename_is_an_error() -> None:
    with pytest.raises(GitAdapterError, match="truncated"):
        _parse_numstat(b"0\t0\t\0old.py\0")


def test_parse_numstat_rejects_a_malformed_record() -> None:
    with pytest.raises(GitAdapterError, match="malformed"):
        _parse_numstat(b"2\ta.py\0")


def test_parse_name_only() -> None:
    assert _parse_name_only(b"a.py\0b.py\0") == ["a.py", "b.py"]
    assert _parse_name_only(b"") == []


def test_count_hunks_ignores_content_lines_that_begin_with_at() -> None:
    patch = (
        b"diff --git a/x b/x\n"
        b"--- a/x\n"
        b"+++ b/x\n"
        b"@@ -1 +1 @@\n"
        b"-@@ not a header\n"
        b"+@@ still not a header\n"
        b"@@ -9 +9 @@\n"
    )
    assert _count_hunks(patch) == 2


def test_count_hunks_counts_a_combined_diff_header_once() -> None:
    assert _count_hunks(b"@@@ -1,2 -1,2 +1,2 @@@\n") == 1


# -- binary files ----------------------------------------------------------------------


def test_binary_file_counts_as_touched_with_no_lines_or_hunks(repo: Path) -> None:
    (repo / "blob.bin").write_bytes(b"\x00\x01\x02\x03")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "binary")

    bundle = from_git(repo, "HEAD~1..HEAD")
    assert bundle.files_touched == 1
    assert bundle.hunks == 0
    assert bundle.changed_lines is not None
    assert bundle.changed_lines.total == 0
    assert bundle.file_order is not None
    assert bundle.file_order[0].path == "blob.bin"
    assert bundle.file_order[0].added_lines == 0


# -- the registry ----------------------------------------------------------------------


def test_registry_exposes_the_adapter() -> None:
    assert ADAPTERS["git-hook"] is from_git


def test_bundle_round_trips_through_json(repo: Path, sidecar: Path, tmp_path: Path) -> None:
    bundle = from_git(repo, "HEAD~1..HEAD")
    out = tmp_path / "bundle.json"
    bundle.to_path(out)
    assert Bundle.from_path(out).to_json() == bundle.to_json()
