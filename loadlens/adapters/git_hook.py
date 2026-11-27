"""The git-hook adapter: a git revision range in, a normalized ``Bundle`` out.

git can see exactly four of the eight feature-bearing fields — ``files_touched``, ``hunks``,
``changed_lines`` and ``file_order`` — so those are derived and the other four are marked
missing. git cannot see what a check returned, how many bytes of stdout the agent captured,
which failure classes were observed, or which agent assertions went unbacked. Those arrive from
a sidecar ``checks.jsonl`` when one exists, and stay ``None`` with their ``missing_mask`` bit set
when it does not. The adapter never writes a zero where the source said nothing.

**Scope.** Translation only. This module does not score, does not decide, does not render, and
does not read the worktree's contents — it shells out to ``git diff`` and reads one optional
sidecar. It must not grow heuristics for guessing a capture size or inferring a failure class
from a filename: an inferred field is a fabricated feature, and a fabricated feature is a
fitted coefficient that means nothing. Adding a producer means adding a sibling module, not a
branch here.

Extraction is one small pure function per step, composed in :func:`from_git`:

| Step | Function | Source |
|---|---|---|
| run git | ``_git`` | ``subprocess``, no shell, no pager |
| per-file line counts | ``_parse_numstat`` | ``git diff --numstat -z`` |
| file order | ``_parse_name_only`` | ``git diff --name-only -z`` |
| hunk count | ``_count_hunks`` | ``git diff --patch -U0`` |
| checks and evidence | ``_read_sidecar`` | ``checks.jsonl`` |
| ownership | ``_ownership_spread`` | the touched paths |

``--numstat`` reports line counts but not hunks, which is why the third git call reads the
unified patch and counts its ``@@`` headers — the only place git states a hunk count.

**Binary files** are counted in ``files_touched`` and contribute no lines and no hunks, because
git reports ``-`` rather than a line count for them. That is the true line count of the diff,
not an imputed zero; the paths are logged at warning level so the omission is visible.

**Sidecar format** (``checks.jsonl``, one JSON object per line, blank lines ignored):

```jsonc
{"name": "pytest", "kind": "unit", "status": "fail", "duration_ms": 3150}   // a check
{"capture_bytes": {"stdout": 48000, "stderr": 16000, "raw_total": 412000}}  // evidence
{"failure_classes": ["correctness", "test-gap"]}                            // evidence
{"unverified_claims": 4}                                                    // evidence
```

A record with ``name`` is a check; a record with only evidence keys is evidence. Anything else
is rejected with the file and line number, so a typo cannot silently degrade a feature to
missing. ``capture_bytes.total`` is always derived from ``stdout + stderr``; a supplied
``total`` is ignored rather than trusted.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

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

logger = logging.getLogger(__name__)

#: The ``produced_by`` value every bundle from this adapter carries.
PRODUCED_BY = "git-hook"

#: Sidecar filename looked up at the repo root when no explicit path is given.
DEFAULT_CHECKS_FILENAME = "checks.jsonl"

#: Generous ceiling: a diff of a very large tree is slow, a hung git is not worth waiting on.
_GIT_TIMEOUT_SECONDS = 120.0

#: Flags shared by every diff call. ``--no-color``/``--no-ext-diff``/``--no-textconv`` keep the
#: output byte-identical across a developer's machine, a CI runner and a hook.
_DIFF_FLAGS = ("diff", "--no-color", "--no-ext-diff", "--no-textconv")

#: Keys a sidecar line may carry when it is not a check record.
_EVIDENCE_KEYS = frozenset({"capture_bytes", "failure_classes", "unverified_claims"})

#: The four feature fields git cannot see, in the order the schema lists them. A supplied value
#: needs its name; a missing one needs ``None``. Used to keep the two in lockstep.
_GIT_INVISIBLE = ("checks", "capture_bytes", "failure_classes", "unverified_claims")


class GitAdapterError(ValueError):
    """git could not answer, or answered with something this adapter cannot read."""


# -- git -------------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> bytes:
    """Run one git command in ``repo`` and return raw stdout.

    Bytes, not text: paths are NUL-separated and need not be UTF-8, so decoding happens per
    field with ``surrogateescape`` rather than once for the whole stream.
    """
    command = ["git", "-C", str(repo), *args]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            check=False,
            timeout=_GIT_TIMEOUT_SECONDS,
            env={
                "GIT_OPTIONAL_LOCKS": "0",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_PAGER": "cat",
                "PATH": os.environ.get("PATH", ""),
            },
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitAdapterError(f"cannot run {' '.join(command)}: {exc}") from exc
    if completed.returncode != 0:
        detail = _decode(completed.stderr).strip() or f"exit {completed.returncode}"
        raise GitAdapterError(f"git {' '.join(args)} failed in {repo}: {detail}")
    return completed.stdout


def _decode(raw: bytes) -> str:
    """Decode git output, keeping undecodable path bytes round-trippable."""
    return raw.decode("utf-8", errors="surrogateescape")


def _split_range(rev_range: str) -> tuple[str, str] | None:
    """Split ``A..B`` / ``A...B`` into its two sides, ``HEAD`` filling an empty side.

    Returns ``None`` for a single revision, which is still a legal ``git diff`` argument
    (it means "worktree against that revision") but has no two-sided form.
    """
    for separator in ("...", ".."):
        if separator in rev_range:
            left, _, right = rev_range.partition(separator)
            return (left or "HEAD", right or "HEAD")
    return None


def _rev_parse(repo: Path, rev: str) -> str | None:
    """Resolve ``rev`` to a short commit sha, or ``None`` when it does not name a commit."""
    try:
        raw = _git(repo, "rev-parse", "--verify", "--quiet", "--short=12", f"{rev}^{{commit}}")
    except GitAdapterError:
        return None
    sha = _decode(raw).strip()
    return sha or None


def _resolve_change_id(repo: Path, rev_range: str) -> str:
    """``change_id`` as ``sha..sha`` when both sides resolve, else the range as given.

    Resolved shas keep a bundle identifiable after the branch moves; an unresolvable range is
    still reported verbatim rather than replaced with a guess.
    """
    parts = _split_range(rev_range)
    if parts is None:
        return rev_range
    left = _rev_parse(repo, parts[0])
    right = _rev_parse(repo, parts[1])
    if left is not None and right is not None:
        return f"{left}..{right}"
    return rev_range


# -- extraction ------------------------------------------------------------------------


@dataclass(frozen=True)
class NumstatEntry:
    """One ``--numstat`` record. ``added``/``removed`` are ``None`` for a binary file."""

    path: str
    added: int | None
    removed: int | None
    previous_path: str | None = None

    @property
    def binary(self) -> bool:
        """True when git reported ``-`` instead of a line count."""
        return self.added is None or self.removed is None


def _parse_numstat(raw: bytes) -> list[NumstatEntry]:
    """Parse ``git diff --numstat -z`` output.

    With ``-z`` a plain record is ``added\\tremoved\\tpath\\0`` and a rename is
    ``added\\tremoved\\t\\0old\\0new\\0`` — the path slot is empty and the two names follow as
    their own NUL-terminated fields.
    """
    fields = raw.split(b"\0")
    entries: list[NumstatEntry] = []
    index = 0
    while index < len(fields):
        record = fields[index]
        if not record.strip():
            index += 1
            continue
        parts = record.split(b"\t", 2)
        if len(parts) != 3:
            raise GitAdapterError(f"malformed --numstat record: {_decode(record)!r}")
        added_raw, removed_raw, path_raw = parts
        previous: str | None = None
        if path_raw == b"":
            if index + 2 >= len(fields) or not fields[index + 2]:
                raise GitAdapterError(f"truncated --numstat rename record: {_decode(record)!r}")
            previous = _decode(fields[index + 1])
            path = _decode(fields[index + 2])
            index += 3
        else:
            path = _decode(path_raw)
            index += 1
        entries.append(
            NumstatEntry(
                path=path,
                added=None if added_raw == b"-" else int(added_raw),
                removed=None if removed_raw == b"-" else int(removed_raw),
                previous_path=previous,
            )
        )
    return entries


def _parse_name_only(raw: bytes) -> list[str]:
    """Parse ``git diff --name-only -z`` into the paths, in git's presentation order."""
    return [_decode(field) for field in raw.split(b"\0") if field]


def _count_hunks(patch: bytes) -> int:
    """Count unified-diff hunk headers in a ``-U0`` patch.

    A hunk header is the only line git emits that starts at column 0 with ``@@``; every content
    line carries a ``+``, ``-``, space or ``\\`` prefix, so the test cannot collide with file
    content. A combined diff (merge commit) emits ``@@@`` and is counted once, as one hunk.
    """
    return sum(1 for line in patch.split(b"\n") if line.startswith(b"@@"))


def _top_level(path: str) -> str:
    """The top-level directory a repo-relative path sits in, ``.`` for a root-level file."""
    parts = PurePosixPath(path).parts
    return parts[0] if len(parts) > 1 else "."


def _ownership_spread(paths: list[str]) -> OwnershipSpread:
    """Distinct top-level directories. ``teams`` stays ``None``: no CODEOWNERS is read."""
    return OwnershipSpread(directories=len({_top_level(path) for path in paths}), teams=None)


# -- the sidecar -----------------------------------------------------------------------


@dataclass(frozen=True)
class _Sidecar:
    """What ``checks.jsonl`` supplied. ``None`` means the file did not speak to that field."""

    checks: list[Check] | None
    capture_bytes: CaptureBytes | None
    failure_classes: list[str] | None
    unverified_claims: int | None


def _read_sidecar(path: Path) -> _Sidecar:
    """Parse ``checks.jsonl``. Raises ``GitAdapterError`` naming the file and line on any fault."""
    checks: list[Check] = []
    capture: CaptureBytes | None = None
    failures: list[str] | None = None
    claims: int | None = None

    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        where = f"{path}:{number}"
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise GitAdapterError(f"{where}: not JSON ({exc.msg})") from exc
        if not isinstance(record, dict):
            raise GitAdapterError(f"{where}: expected a JSON object, got {type(record).__name__}")

        if "name" in record:
            extra = set(record) - {"name", "kind", "status", "duration_ms"}
            if extra:
                raise GitAdapterError(f"{where}: check record has unknown keys {sorted(extra)}")
            checks.append(Check.from_json(record))
            continue

        keys = set(record)
        if not keys or not keys <= _EVIDENCE_KEYS:
            raise GitAdapterError(
                f"{where}: record is neither a check (needs 'name') nor evidence "
                f"(keys from {sorted(_EVIDENCE_KEYS)}), got {sorted(keys)}"
            )
        if "capture_bytes" in record:
            capture = _capture_from_json(record["capture_bytes"], where)
        if "failure_classes" in record:
            value = record["failure_classes"]
            if not isinstance(value, list):
                raise GitAdapterError(f"{where}: failure_classes must be a list")
            failures = [str(name) for name in value]
        if "unverified_claims" in record:
            claims = int(record["unverified_claims"])

    # An empty ``failure_classes`` list is a supplied value ("nothing failed"), a ``None`` is
    # silence; ``failures`` already carries that distinction because it is only assigned when
    # the key is present. ``checks`` is accumulated across records, so emptiness is the only
    # evidence available — no check record means the file did not speak to the field.
    return _Sidecar(
        checks=checks or None,
        capture_bytes=capture,
        failure_classes=failures,
        unverified_claims=claims,
    )


def _capture_from_json(raw: object, where: str) -> CaptureBytes:
    """Build ``CaptureBytes`` from a sidecar record, deriving ``total`` from the two streams."""
    if not isinstance(raw, dict):
        raise GitAdapterError(f"{where}: capture_bytes must be an object")
    missing = {"stdout", "stderr"} - set(raw)
    if missing:
        raise GitAdapterError(f"{where}: capture_bytes is missing {sorted(missing)}")
    return CaptureBytes.of(
        int(raw["stdout"]),
        int(raw["stderr"]),
        raw_total=None if raw.get("raw_total") is None else int(raw["raw_total"]),
        cap_per_file=None if raw.get("cap_per_file") is None else int(raw["cap_per_file"]),
    )


# -- the adapter -----------------------------------------------------------------------


def from_git(
    repo_path: str | Path,
    rev_range: str,
    checks: str | Path | None = None,
) -> Bundle:
    """Normalize ``rev_range`` in ``repo_path`` into a validated ``Bundle``.

    ``checks`` names the sidecar explicitly; when omitted, ``<repo>/checks.jsonl`` is used if it
    exists. A sidecar that was named explicitly but does not exist is an error, not a silent
    downgrade to a missing ``checks`` field.

    Raises ``GitAdapterError`` when git cannot answer or the sidecar cannot be read, and
    ``loadlens.schema.SchemaError`` when the resulting bundle violates the schema.
    """
    repo = Path(repo_path)
    if not repo.is_dir():
        raise GitAdapterError(f"repo_path is not a directory: {repo}")

    change_id = _resolve_change_id(repo, rev_range)

    numstat = _parse_numstat(_git(repo, *_DIFF_FLAGS, "--numstat", "-z", rev_range))
    order = _parse_name_only(_git(repo, *_DIFF_FLAGS, "--name-only", "-z", rev_range))
    hunk_count = _count_hunks(_git(repo, *_DIFF_FLAGS, "--patch", "-U0", rev_range))

    by_path = {entry.path: entry for entry in numstat}
    if set(by_path) != set(order):
        # Cannot happen for a well-formed diff; if it does, the two git calls disagreed and the
        # line counts below would be attributed to the wrong files. Say so rather than guess.
        logger.warning(
            "numstat and name-only disagree for %s: %s vs %s",
            change_id,
            sorted(by_path),
            sorted(order),
        )

    binary = [entry.path for entry in numstat if entry.binary]
    if binary:
        logger.warning(
            "%d binary file(s) in %s contribute no line count or hunk: %s",
            len(binary),
            change_id,
            binary,
        )

    added = sum(entry.added or 0 for entry in numstat)
    removed = sum(entry.removed or 0 for entry in numstat)

    file_order = []
    for rank, path in enumerate(order):
        entry = by_path.get(path)
        file_order.append(
            FileOrderEntry(
                path=path,
                rank=rank,
                added_lines=0 if entry is None or entry.added is None else entry.added,
                removed_lines=0 if entry is None or entry.removed is None else entry.removed,
            )
        )

    sidecar_path = Path(checks) if checks is not None else repo / DEFAULT_CHECKS_FILENAME
    if sidecar_path.is_file():
        sidecar = _read_sidecar(sidecar_path)
    elif checks is not None:
        raise GitAdapterError(f"checks file not found: {sidecar_path}")
    else:
        sidecar = None

    # A supplied field and a missing field are mutually exclusive: the schema rejects a value
    # paired with a set mask bit, and rightly so. Build the pair together so they cannot drift.
    supplied: dict[str, object] = {
        "checks": None if sidecar is None else sidecar.checks,
        "capture_bytes": None if sidecar is None else sidecar.capture_bytes,
        "failure_classes": None if sidecar is None else sidecar.failure_classes,
        "unverified_claims": None if sidecar is None else sidecar.unverified_claims,
    }
    missing = {name: supplied[name] is None for name in _GIT_INVISIBLE}

    bundle = Bundle(
        bundle_id=f"{PRODUCED_BY}-{_slug(change_id)}",
        produced_by=PRODUCED_BY,
        change_id=change_id,
        files_touched=len(order),
        hunks=hunk_count,
        changed_lines=ChangedLines.of(added, removed),
        checks=supplied["checks"],
        capture_bytes=supplied["capture_bytes"],
        failure_classes=supplied["failure_classes"],
        unverified_claims=supplied["unverified_claims"],
        file_order=file_order,
        ownership_spread=_ownership_spread(order),
        provenance=Provenance(aggregation="per-commit"),
        missing_mask=MissingMask(**missing),
    )
    bundle.validate()
    return bundle


def _slug(text: str) -> str:
    """A filesystem- and JSON-safe identifier fragment from a revision range."""
    cleaned = "".join(char if char.isalnum() or char in "-_." else "-" for char in text)
    return cleaned.strip("-") or "range"
