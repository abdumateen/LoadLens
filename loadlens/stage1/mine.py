"""Stage 1 miner: a local git history in, labelled observations out.

Stage 1 tests one hypothesis — bundle shape predicts whether a reviewer misses a defect — using
ground truth that already exists in git. This module produces that ground truth without a
network call, an API token, or a hosted service.

**Cohort.** The unit is the *commit*, not the PR, because a PR-level cohort needs PR metadata and
PR metadata needs the GitHub API, which breaks the zero-cloud constraint. The report says so in
its header rather than letting a reader assume PR-level numbers.

- **Positive**: a commit that something else reverts within ``window_days``. The positive is the
  *reverted* commit, never the revert commit — the revert is the evidence, the earlier commit is
  the change whose defect was missed.
- **Negative**: a commit in the same repo with no revert of it inside the window, drawn from a
  matched pool so the comparison is about shape, not size. Matching is on the pair
  ``(files_touched bucket, changed_lines bucket)``; for every positive in a bucket, one negative
  is sampled from that same bucket with a seeded shuffle, so a rerun with the same seed produces
  the same cohort.

**Exclusions**, applied before matching: the revert commit itself; a revert of a revert; a merge
commit (its diff is not a review artifact); a commit whose revert fell outside the window. The
protocol's fourth exclusion — zero review activity — cannot be applied here because git records
no review. That is a stated limitation of the cohort unit, not something this module papers over
with a guess.

**Scope.** Mining and labelling only. This module does not fit, does not score, does not decide,
and does not write a report. It must not grow a heuristic for inferring whether a revert was
"really" a defect fix: the protocol excludes only reverts whose reason is stated as a
requirements change, and detecting that reliably needs a human or a model, neither of which
belongs in a deterministic miner. It also must not fill a feature git cannot see — the four
git-invisible fields stay ``None`` with their ``missing_mask`` bit set, which is what makes the
missingness table in the Stage 1 report honest.

Extraction is one small function per step, composed in :func:`mine_repo`:

| Step | Function | Source |
|---|---|---|
| read history | ``_read_history`` / ``_read_patches`` | ``git log --numstat -z`` / ``--patch -U0`` |
| split records | ``_parse_log`` | the ``%x01…%x07`` record format |
| per-file line counts | ``_parse_numstat`` | ``--numstat -z`` |
| hunk count | ``_count_hunks`` | ``@@`` headers in a ``-U0`` patch |
| resolve revert targets | ``_revert_targets`` | ``This reverts commit <sha>`` |
| bucket | ``bucket_of`` | the two size edges |
| match controls | ``_sample_controls`` | seeded shuffle per bucket |
"""

from __future__ import annotations

import logging
import os
import random
import re
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from loadlens.features import FeatureVector, features
from loadlens.schema import (
    Bundle,
    ChangedLines,
    FileOrderEntry,
    MissingMask,
    OwnershipSpread,
    Provenance,
)

logger = logging.getLogger(__name__)

#: The ``produced_by`` value every bundle built here carries. Mining and the git-hook adapter
#: read the same source with the same field semantics, so they share the producer label.
PRODUCED_BY = "git-hook"

#: Default revert window, from the calibration protocol: reverted or hotfixed within 30 days.
DEFAULT_WINDOW_DAYS = 30

#: Default ceiling on commits read per repo. A full history of a large repo is minutes of git
#: and gigabytes of patch; mining is a sampling exercise, so the cap is explicit and reported.
DEFAULT_MAX_COMMITS = 5000

#: Default seed for the matched-control shuffle. Same seed, same cohort, every run.
DEFAULT_SEED = 0

#: Generous ceiling: a deep history is slow, a hung git is not worth waiting on.
_GIT_TIMEOUT_SECONDS = 300.0

#: Upper bounds of the ``files_touched`` buckets, in files. A value lands in the first bucket
#: whose edge it is below; anything past the last edge lands in the final bucket.
FILES_BUCKET_EDGES: tuple[int, ...] = (1, 2, 4, 8, 16, 32)

#: Upper bounds of the ``changed_lines.total`` buckets, in lines.
LINES_BUCKET_EDGES: tuple[int, ...] = (10, 50, 200, 1000, 5000)

#: The four feature-bearing fields git cannot see. Kept here so the mask and the ``None`` values
#: are built from one list and cannot drift apart.
_GIT_INVISIBLE = ("checks", "capture_bytes", "failure_classes", "unverified_claims")

#: git's own revert message. The sha may be abbreviated, so it is resolved by prefix.
_REVERT_MESSAGE = re.compile(r"This reverts commit ([0-9a-fA-F]{7,64})\b")

#: A log record starts with STX, a full sha, and ETX. Splitting on this pattern rather than on a
#: bare sentinel keeps a patch body that happens to contain one control byte from being read as
#: a record boundary.
_RECORD_START = re.compile(rb"\x01([0-9a-f]{40,64})\x02")

#: Field separators inside a record header, emitted by ``_LOG_FORMAT``.
_SEP_PARENTS = b"\x03"
_SEP_TIME = b"\x04"
_SEP_SUBJECT = b"\x05"
_SEP_BODY = b"\x06"

#: Metadata format: ``%x01%H%x02`` is the record start, then parents, timestamp, subject, body,
#: and a terminator that keeps a body ending in a control byte from being read as a field break.
_META_FORMAT = "%x01%H%x02%x03%P%x04%ct%x05%s%x06%b%x07"

#: Diff format: the record start and nothing else. A ``%b`` here would be interleaved into the
#: NUL-separated numstat stream and corrupt it, which is why metadata is a separate git call.
_DIFF_FORMAT = "%x01%H%x02"

#: Flags shared by every log call, so the diff is byte-identical across machines.
_LOG_FLAGS = ("--no-color", "--no-ext-diff", "--no-textconv")


class MineError(ValueError):
    """git could not be read, or a log record did not parse."""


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
        raise MineError(f"cannot run {' '.join(command)}: {exc}") from exc
    if completed.returncode != 0:
        detail = _decode(completed.stderr).strip() or f"exit {completed.returncode}"
        raise MineError(f"git {' '.join(args)} failed in {repo}: {detail}")
    return completed.stdout


def _decode(raw: bytes) -> str:
    """Decode git output, keeping undecodable path bytes round-trippable."""
    return raw.decode("utf-8", errors="surrogateescape")


def _read_meta(repo: Path, max_commits: int) -> bytes:
    """Read identity and message for the last ``max_commits`` commits."""
    return _git(
        repo,
        "log",
        f"--max-count={max_commits}",
        f"--format={_META_FORMAT}",
        *_LOG_FLAGS,
    )


def _read_history(repo: Path, max_commits: int) -> bytes:
    """Read the numstat form of the last ``max_commits`` commits, one record per commit."""
    return _git(
        repo,
        "log",
        f"--max-count={max_commits}",
        f"--format={_DIFF_FORMAT}",
        *_LOG_FLAGS,
        "--numstat",
        "-z",
    )


def _read_patches(repo: Path, max_commits: int) -> bytes:
    """Read the unified-patch form of the same commits, for hunk counts.

    A third call rather than one combined call: ``--numstat`` and ``--patch`` interleave in a
    single stream, and single-purpose parsers are cheaper to trust than one that has to decide
    which block it is looking at.
    """
    return _git(
        repo,
        "log",
        f"--max-count={max_commits}",
        f"--format={_DIFF_FORMAT}",
        *_LOG_FLAGS,
        "--patch",
        "-U0",
    )


# -- records ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FileLineCount:
    """One file's line counts within one commit. ``added``/``removed`` are ``None`` if binary."""

    path: str
    added: int | None
    removed: int | None

    @property
    def binary(self) -> bool:
        """True when git reported ``-`` instead of a line count."""
        return self.added is None or self.removed is None


@dataclass(frozen=True)
class CommitRecord:
    """One commit's identity, message, and diff shape."""

    sha: str
    parents: tuple[str, ...]
    committed_at: int
    subject: str
    body: str
    files: tuple[FileLineCount, ...] = ()
    hunks: int = 0

    @property
    def message(self) -> str:
        """Subject and body joined, which is what the revert scan reads."""
        return f"{self.subject}\n{self.body}"

    @property
    def is_merge(self) -> bool:
        """A merge commit's diff is not the change a reviewer read."""
        return len(self.parents) > 1

    @property
    def files_touched(self) -> int:
        return len(self.files)

    @property
    def added(self) -> int:
        return sum(entry.added or 0 for entry in self.files)

    @property
    def removed(self) -> int:
        return sum(entry.removed or 0 for entry in self.files)

    @property
    def changed_lines(self) -> int:
        return self.added + self.removed


def _field(blob: bytes, sentinel: bytes, *, sha: str, label: str) -> tuple[bytes, bytes]:
    """Split ``blob`` at the first ``sentinel``, returning the value before it and the rest.

    Every header field is prefixed by its separator, so the first call consumes the leading one
    and yields an empty value; the caller ignores that and keeps the remainder.
    """
    value, found, rest = blob.partition(sentinel)
    if not found:
        raise MineError(f"commit {sha}: log record has no {label} separator")
    return value, rest


def _parse_header(sha: str, header: bytes) -> tuple[tuple[str, ...], int, str]:
    """Split a record header into parents, timestamp and subject.

    The header is ``\\x03<parents>\\x04<timestamp>\\x05<subject>``. The body is not part of it:
    it is multi-line and may itself contain a field separator, so the caller splits on
    ``_SEP_BODY`` first and passes only what precedes it.
    """
    _, rest = _field(header, _SEP_PARENTS, sha=sha, label="parents")
    parents_raw, rest = _field(rest, _SEP_TIME, sha=sha, label="timestamp")
    time_raw, subject_raw = _field(rest, _SEP_SUBJECT, sha=sha, label="subject")
    parents = tuple(part for part in _decode(parents_raw).split() if part)
    try:
        committed_at = int(time_raw.strip() or b"0")
    except ValueError as exc:
        raise MineError(f"commit {sha}: timestamp {time_raw!r} is not an integer") from exc
    return parents, committed_at, _decode(subject_raw)


def _parse_log(raw: bytes) -> list[tuple[str, bytes]]:
    """Split a ``git log`` stream into ``(sha, header-and-body)`` pairs."""
    pieces = _RECORD_START.split(raw)
    records: list[tuple[str, bytes]] = []
    for index in range(1, len(pieces), 2):
        records.append((pieces[index].decode("ascii"), pieces[index + 1]))
    return records


def _parse_numstat(blob: bytes) -> tuple[FileLineCount, ...]:
    """Parse one commit's ``--numstat -z`` body.

    A plain record is ``added\\tremoved\\tpath\\0``; a rename is
    ``added\\tremoved\\t\\0old\\0new\\0``, where the path slot is empty and the two names follow
    as their own NUL-terminated fields.
    """
    fields = blob.split(b"\0")
    entries: list[FileLineCount] = []
    index = 0
    while index < len(fields):
        record = fields[index]
        if not record.strip() or record.strip() == b"\x07":
            index += 1
            continue
        parts = record.split(b"\t", 2)
        if len(parts) != 3:
            raise MineError(f"malformed --numstat record: {_decode(record)!r}")
        added_raw, removed_raw, path_raw = parts
        if path_raw == b"":
            if index + 2 >= len(fields) or not fields[index + 2]:
                raise MineError(f"truncated --numstat rename record: {_decode(record)!r}")
            path = _decode(fields[index + 2])
            index += 3
        else:
            path = _decode(path_raw)
            index += 1
        entries.append(
            FileLineCount(
                path=path,
                added=None if added_raw == b"-" else int(added_raw),
                removed=None if removed_raw == b"-" else int(removed_raw),
            )
        )
    return tuple(entries)


def _count_hunks(patch: bytes) -> int:
    """Count ``@@`` headers in a ``-U0`` patch.

    A hunk header is the only line git emits at column 0 starting with ``@@``; content lines
    carry a ``+``, ``-``, space or ``\\`` prefix, so the test cannot collide with file content.
    A combined diff (merge commit) emits ``@@@`` and is counted once, as one hunk.
    """
    return sum(1 for line in patch.split(b"\n") if line.startswith(b"@@"))


def read_commits(repo: Path, *, max_commits: int = DEFAULT_MAX_COMMITS) -> list[CommitRecord]:
    """Read the last ``max_commits`` commits of ``repo``, oldest first.

    Raises :class:`MineError` when git cannot answer or a record does not parse.
    """
    if not repo.is_dir():
        raise MineError(f"not a directory: {repo}")

    meta = dict(_parse_log(_read_meta(repo, max_commits)))
    numstat_bodies = dict(_parse_log(_read_history(repo, max_commits)))
    patch_bodies = dict(_parse_log(_read_patches(repo, max_commits)))

    commits: list[CommitRecord] = []
    for sha, header_and_body in meta.items():
        header, _, body = header_and_body.partition(_SEP_BODY)
        parents, committed_at, subject = _parse_header(sha, header)
        commits.append(
            CommitRecord(
                sha=sha,
                parents=parents,
                committed_at=committed_at,
                subject=subject,
                body=_decode(body).rstrip("\x07"),
                files=_parse_numstat(numstat_bodies.get(sha, b"")),
                hunks=_count_hunks(patch_bodies.get(sha, b"")),
            )
        )
    commits.reverse()
    return commits


# -- labelling -------------------------------------------------------------------------


def _resolve_prefix(prefix: str, by_sha: dict[str, CommitRecord]) -> str | None:
    """Resolve an abbreviated sha from a revert message to the full sha in this history."""
    wanted = prefix.lower()
    if wanted in by_sha:
        return wanted
    matches = [sha for sha in by_sha if sha.startswith(wanted)]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        return None
    raise MineError(f"revert message names {prefix!r}, which matches {len(matches)} commits")


def _revert_targets(commits: list[CommitRecord]) -> dict[str, int]:
    """Map each reverted sha to the earliest timestamp at which something reverted it.

    A revert message that names a commit outside the mined window is not evidence about a
    commit in the window, so it is skipped rather than guessed at.
    """
    by_sha = {commit.sha: commit for commit in commits}
    targets: dict[str, int] = {}
    for commit in commits:
        match = _REVERT_MESSAGE.search(commit.message)
        if match is None:
            continue
        target = _resolve_prefix(match.group(1), by_sha)
        if target is None:
            logger.debug("revert %s names %s, absent from the mined window", commit.sha, match[1])
            continue
        if target == commit.sha:
            continue
        previous = targets.get(target)
        if previous is None or commit.committed_at < previous:
            targets[target] = commit.committed_at
    return targets


def _is_revert_commit(commit: CommitRecord) -> bool:
    """True when ``commit`` is itself a revert, which excludes it as a row."""
    return _REVERT_MESSAGE.search(commit.message) is not None


def _bucket_index(value: int, edges: tuple[int, ...]) -> int:
    """Index of the first edge ``value`` is below, or the last bucket when past every edge."""
    for index, edge in enumerate(edges):
        if value < edge:
            return index
    return len(edges)


def bucket_of(files_touched: int, changed_lines: int) -> tuple[int, int]:
    """The matching cell a commit belongs to: ``(files bucket, changed-lines bucket)``."""
    return (
        _bucket_index(files_touched, FILES_BUCKET_EDGES),
        _bucket_index(changed_lines, LINES_BUCKET_EDGES),
    )


def _top_level(path: str) -> str:
    """The top-level directory a repo-relative path sits in, ``.`` for a root-level file."""
    parts = PurePosixPath(path).parts
    return parts[0] if len(parts) > 1 else "."


def to_bundle(commit: CommitRecord) -> Bundle:
    """Build the bundle a reviewer would have been shown for ``commit``.

    Only the four fields git can see are supplied. ``checks``, ``capture_bytes``,
    ``failure_classes`` and ``unverified_claims`` are ``None`` with their mask bit set, because
    git records none of them. That is what makes the Stage 1 missingness table meaningful.
    """
    file_order = [
        FileOrderEntry(
            path=entry.path,
            rank=rank,
            added_lines=entry.added or 0,
            removed_lines=entry.removed or 0,
        )
        for rank, entry in enumerate(commit.files)
    ]
    bundle = Bundle(
        bundle_id=f"{PRODUCED_BY}-{commit.sha[:12]}",
        produced_by=PRODUCED_BY,
        change_id=commit.sha,
        files_touched=commit.files_touched,
        hunks=commit.hunks,
        changed_lines=ChangedLines.of(commit.added, commit.removed),
        checks=None,
        capture_bytes=None,
        failure_classes=None,
        unverified_claims=None,
        file_order=file_order,
        ownership_spread=OwnershipSpread(
            directories=len({_top_level(entry.path) for entry in commit.files}),
            teams=None,
        ),
        provenance=Provenance(aggregation="per-commit"),
        missing_mask=MissingMask(**dict.fromkeys(_GIT_INVISIBLE, True)),
    )
    bundle.validate()
    return bundle


@dataclass(frozen=True)
class Observation:
    """One labelled commit, ready to fit.

    ``bundle`` is the single source of truth; ``features`` and ``missing`` are derived from it so
    a fitted row and a scored bundle can never disagree about what was measured.
    """

    repo: str
    sha: str
    label: int
    bucket: tuple[int, int]
    committed_at: int
    bundle: Bundle = field(repr=False)

    @property
    def features(self) -> FeatureVector:
        """The seven-feature vector for this commit."""
        return features(self.bundle)

    @property
    def missing(self) -> tuple[str, ...]:
        """Names of the features git could not supply for this commit."""
        return tuple(self.features.missing)


def _observation(repo: Path, commit: CommitRecord, label: int) -> Observation:
    return Observation(
        repo=repo.name,
        sha=commit.sha,
        label=label,
        bucket=bucket_of(commit.files_touched, commit.changed_lines),
        committed_at=commit.committed_at,
        bundle=to_bundle(commit),
    )


def _sample_controls(
    positives: list[CommitRecord],
    negatives: list[CommitRecord],
    *,
    seed: int,
) -> list[CommitRecord]:
    """Draw one negative per positive from the same bucket, without replacement.

    Deterministic: buckets are visited in sorted order and the shuffle is seeded, so the same
    history and seed always produce the same control arm. A bucket with fewer negatives than
    positives contributes what it has and the shortfall is logged — the alternative is reusing a
    control, which would double-count one observation.
    """
    pools: dict[tuple[int, int], list[CommitRecord]] = defaultdict(list)
    for commit in negatives:
        pools[bucket_of(commit.files_touched, commit.changed_lines)].append(commit)

    rng = random.Random(seed)
    for pool in pools.values():
        rng.shuffle(pool)

    wanted = Counter(bucket_of(c.files_touched, c.changed_lines) for c in positives)
    selected: list[CommitRecord] = []
    shortfall = 0
    for bucket in sorted(wanted):
        need = wanted[bucket]
        pool = pools.get(bucket, [])
        take = min(need, len(pool))
        selected.extend(pool[:take])
        if take < need:
            shortfall += need - take
    if shortfall:
        logger.warning(
            "%d positive(s) have no matched control in their size bucket; the control arm is "
            "smaller than the positive arm and the report's delta is correspondingly noisier",
            shortfall,
        )
    return selected


def mine_repo(
    repo_path: str | Path,
    *,
    window_days: int = DEFAULT_WINDOW_DAYS,
    max_commits: int = DEFAULT_MAX_COMMITS,
    seed: int = DEFAULT_SEED,
) -> list[Observation]:
    """Mine one repo into its labelled, size-matched observations.

    Returns positives plus their matched controls. An empty list means the repo produced no
    revert inside the window — a real answer, not an error, and the caller decides whether the
    cohort is still large enough.
    """
    repo = Path(repo_path)
    commits = read_commits(repo, max_commits=max_commits)
    if not commits:
        logger.warning("%s has no commits in the mined window", repo)
        return []

    window = max(0, window_days) * 86400
    targets = _revert_targets(commits)

    positives: list[CommitRecord] = []
    negatives: list[CommitRecord] = []
    for commit in commits:
        if commit.is_merge:
            continue
        if _is_revert_commit(commit):
            # The revert commit is evidence, never a row; a revert of a revert is excluded too.
            continue
        reverted_at = targets.get(commit.sha)
        if reverted_at is None:
            negatives.append(commit)
            continue
        elapsed = reverted_at - commit.committed_at
        if 0 <= elapsed <= window:
            positives.append(commit)
        else:
            logger.debug(
                "commit %s was reverted %ds later, outside the %d-day window",
                commit.sha,
                elapsed,
                window_days,
            )

    controls = _sample_controls(positives, negatives, seed=seed)
    logger.info(
        "%s: %d commit(s) mined, %d positive(s), %d control(s)",
        repo,
        len(commits),
        len(positives),
        len(controls),
    )
    return [_observation(repo, c, 1) for c in positives] + [
        _observation(repo, c, 0) for c in controls
    ]


def mine(
    repos: list[str | Path],
    *,
    window_days: int = DEFAULT_WINDOW_DAYS,
    max_commits: int = DEFAULT_MAX_COMMITS,
    seed: int = DEFAULT_SEED,
) -> list[Observation]:
    """Mine every repo in ``repos`` and concatenate the observations.

    A repo that git cannot read raises :class:`MineError` naming it; a repo with too little
    history contributes nothing and is logged. Silently dropping an unreadable repo would make
    the cohort look smaller than the request without saying why.
    """
    observations: list[Observation] = []
    for repo in repos:
        observations.extend(
            mine_repo(repo, window_days=window_days, max_commits=max_commits, seed=seed)
        )
    return observations
