"""The normalized evidence-bundle shape, version 0.1.0.

Implements `docs/loadlens-bundle-schema.md` exactly. A bundle is the unit a human is asked to
review; every field here either feeds the estimator or exists so a producer's native artifact
can be mapped onto a common shape. `Bundle.validate()` is the only place the schema's rules are
enforced, and adapters are expected to call it before emitting.

**Scope.** Shape and validation only. This module does not compute features (that is
``loadlens.features``), does not score, and does not render. It must not grow adapter logic,
defaulting heuristics, or imputation: a producer that cannot supply a field sets it to ``None``
and sets the matching ``missing_mask`` bit, and nothing here fills it in.

Design rules carried from the schema doc:

1. Every field is computable at the moment the change is presented for review. Nothing
   post-merge enters the feature vector.
2. Where a producer caps output, the capped value is the feature; the raw value is context.
3. Missing is data. ``None`` plus a set ``missing_mask`` bit, never an imputed value.
4. One row per bundle.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "0.1.0"

PRODUCERS = frozenset(
    {"comprehende", "parallel-code", "runrail", "git-hook", "custom"},
)
CHECK_KINDS = frozenset(
    {"lint", "type", "unit", "integration", "security", "perf", "other"},
)
CHECK_STATUSES = frozenset({"pass", "fail", "skipped", "unknown"})
FAILURE_CLASSES = frozenset(
    {"correctness", "test-gap", "security", "dependency", "perf", "migration", "unknown"},
)
AGGREGATIONS = frozenset({"per-pr", "per-commit", "per-bundle"})

#: Feature-bearing fields, in the order the schema doc lists them under ``missing_mask``.
#: An adapter that cannot supply one of these sets the field to ``None`` and sets its bit.
FEATURE_FIELDS = (
    "files_touched",
    "hunks",
    "changed_lines",
    "checks",
    "capture_bytes",
    "failure_classes",
    "unverified_claims",
    "file_order",
)


class SchemaError(ValueError):
    """A bundle violates the schema. The message names the offending field and the rule."""


@dataclass
class ChangedLines:
    """Line counts for the change. ``total`` must equal ``added + removed``.

    ``total`` is not auto-filled: a wrong total is a producer bug and ``Bundle.validate()``
    rejects it rather than quietly repairing it. Use :meth:`of` when computing a fresh one.
    """

    added: int = 0
    removed: int = 0
    total: int = 0

    @classmethod
    def of(cls, added: int, removed: int) -> ChangedLines:
        """Build from the two counts, deriving ``total``."""
        return cls(added=added, removed=removed, total=added + removed)

    def to_json(self) -> dict[str, int]:
        return {"added": self.added, "removed": self.removed, "total": self.total}

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> ChangedLines:
        return cls(
            added=int(raw.get("added", 0)),
            removed=int(raw.get("removed", 0)),
            total=int(raw.get("total", 0)),
        )


@dataclass
class Check:
    """One executed check. ``duration_ms`` is 0 when unmeasured."""

    name: str
    kind: str = "other"
    status: str = "unknown"
    duration_ms: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "status": self.status,
            "duration_ms": self.duration_ms,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> Check:
        return cls(
            name=str(raw["name"]),
            kind=str(raw.get("kind", "other")),
            status=str(raw.get("status", "unknown")),
            duration_ms=int(raw.get("duration_ms", 0)),
        )


@dataclass
class CaptureBytes:
    """Capped capture volume as persisted. ``raw_total`` and ``cap_per_file`` are context.

    ``total`` must equal ``stdout + stderr``; ``validate()`` rejects a mismatch rather than
    repairing it. Use :meth:`of` when computing a fresh one.
    """

    stdout: int = 0
    stderr: int = 0
    total: int = 0
    raw_total: int | None = None
    cap_per_file: int | None = None

    @classmethod
    def of(
        cls,
        stdout: int,
        stderr: int,
        raw_total: int | None = None,
        cap_per_file: int | None = None,
    ) -> CaptureBytes:
        """Build from the two capped byte counts, deriving ``total``."""
        return cls(
            stdout=stdout,
            stderr=stderr,
            total=stdout + stderr,
            raw_total=raw_total,
            cap_per_file=cap_per_file,
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "stdout": self.stdout,
            "stderr": self.stderr,
            "total": self.total,
            "raw_total": self.raw_total,
            "cap_per_file": self.cap_per_file,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> CaptureBytes:
        return cls(
            stdout=int(raw.get("stdout", 0)),
            stderr=int(raw.get("stderr", 0)),
            total=int(raw.get("total", 0)),
            raw_total=None if raw.get("raw_total") is None else int(raw["raw_total"]),
            cap_per_file=None if raw.get("cap_per_file") is None else int(raw["cap_per_file"]),
        )


@dataclass
class FileOrderEntry:
    """One file as presented to the reviewer. ``rank`` is the 0-based presentation position."""

    path: str
    rank: int = 0
    added_lines: int = 0
    removed_lines: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "rank": self.rank,
            "added_lines": self.added_lines,
            "removed_lines": self.removed_lines,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> FileOrderEntry:
        return cls(
            path=str(raw["path"]),
            rank=int(raw.get("rank", 0)),
            added_lines=int(raw.get("added_lines", 0)),
            removed_lines=int(raw.get("removed_lines", 0)),
        )


@dataclass
class OwnershipSpread:
    """Context only, never a feature. ``teams`` is ``None`` when CODEOWNERS is unavailable."""

    directories: int = 0
    teams: int | None = None

    def to_json(self) -> dict[str, Any]:
        return {"directories": self.directories, "teams": self.teams}

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> OwnershipSpread:
        return cls(
            directories=int(raw.get("directories", 0)),
            teams=None if raw.get("teams") is None else int(raw["teams"]),
        )


@dataclass
class Provenance:
    """Context only, never a feature. Records who produced the bundle and how it aggregates."""

    agent_id: str = ""
    model: str = ""
    run_id: str = ""
    started_at: str = ""
    ended_at: str = ""
    aggregation: str = "per-bundle"

    def to_json(self) -> dict[str, str]:
        return {
            "agent_id": self.agent_id,
            "model": self.model,
            "run_id": self.run_id,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "aggregation": self.aggregation,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> Provenance:
        return cls(
            agent_id=str(raw.get("agent_id", "")),
            model=str(raw.get("model", "")),
            run_id=str(raw.get("run_id", "")),
            started_at=str(raw.get("started_at", "")),
            ended_at=str(raw.get("ended_at", "")),
            aggregation=str(raw.get("aggregation", "per-bundle")),
        )


@dataclass
class MissingMask:
    """One bit per feature-bearing field. ``True`` means the producer could not supply it."""

    files_touched: bool = False
    hunks: bool = False
    changed_lines: bool = False
    checks: bool = False
    capture_bytes: bool = False
    failure_classes: bool = False
    unverified_claims: bool = False
    file_order: bool = False

    def to_json(self) -> dict[str, bool]:
        return {name: getattr(self, name) for name in FEATURE_FIELDS}

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> MissingMask:
        return cls(**{name: bool(raw.get(name, False)) for name in FEATURE_FIELDS})

    def is_missing(self, field_name: str) -> bool:
        """Return the bit for ``field_name``; raise ``KeyError`` for a non-feature field."""
        if field_name not in FEATURE_FIELDS:
            raise KeyError(f"{field_name!r} is not a feature-bearing field")
        return bool(getattr(self, field_name))


@dataclass
class Bundle:
    """One evidence bundle. The unit a human is asked to review."""

    bundle_id: str
    produced_by: str
    change_id: str = ""
    schema_version: str = SCHEMA_VERSION
    files_touched: int | None = 0
    hunks: int | None = 0
    changed_lines: ChangedLines | None = field(default_factory=ChangedLines)
    checks: list[Check] | None = field(default_factory=list)
    capture_bytes: CaptureBytes | None = field(default_factory=CaptureBytes)
    failure_classes: list[str] | None = field(default_factory=list)
    unverified_claims: int | None = 0
    file_order: list[FileOrderEntry] | None = field(default_factory=list)
    ownership_spread: OwnershipSpread = field(default_factory=OwnershipSpread)
    provenance: Provenance = field(default_factory=Provenance)
    missing_mask: MissingMask = field(default_factory=MissingMask)

    # -- serialization -------------------------------------------------------------------

    def to_json(self) -> dict[str, Any]:
        """Return the bundle as a JSON-ready dict in schema field order."""
        return {
            "schema_version": self.schema_version,
            "bundle_id": self.bundle_id,
            "produced_by": self.produced_by,
            "change_id": self.change_id,
            "files_touched": self.files_touched,
            "hunks": self.hunks,
            "changed_lines": None if self.changed_lines is None else self.changed_lines.to_json(),
            "checks": None if self.checks is None else [c.to_json() for c in self.checks],
            "capture_bytes": (None if self.capture_bytes is None else self.capture_bytes.to_json()),
            "failure_classes": self.failure_classes,
            "unverified_claims": self.unverified_claims,
            "file_order": None
            if self.file_order is None
            else [f.to_json() for f in self.file_order],
            "ownership_spread": self.ownership_spread.to_json(),
            "provenance": self.provenance.to_json(),
            "missing_mask": self.missing_mask.to_json(),
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> Bundle:
        """Build a bundle from a parsed JSON object. Does not validate; call ``validate()``."""
        return cls(
            schema_version=str(raw.get("schema_version", "")),
            bundle_id=str(raw["bundle_id"]),
            produced_by=str(raw.get("produced_by", "custom")),
            change_id=str(raw.get("change_id", "")),
            files_touched=_opt_int(raw.get("files_touched")),
            hunks=_opt_int(raw.get("hunks")),
            changed_lines=(
                None
                if raw.get("changed_lines") is None
                else ChangedLines.from_json(raw["changed_lines"])
            ),
            checks=None
            if raw.get("checks") is None
            else [Check.from_json(c) for c in raw["checks"]],
            capture_bytes=(
                None
                if raw.get("capture_bytes") is None
                else CaptureBytes.from_json(raw["capture_bytes"])
            ),
            failure_classes=(
                None if raw.get("failure_classes") is None else list(raw["failure_classes"])
            ),
            unverified_claims=_opt_int(raw.get("unverified_claims")),
            file_order=(
                None
                if raw.get("file_order") is None
                else [FileOrderEntry.from_json(f) for f in raw["file_order"]]
            ),
            ownership_spread=OwnershipSpread.from_json(raw.get("ownership_spread") or {}),
            provenance=Provenance.from_json(raw.get("provenance") or {}),
            missing_mask=MissingMask.from_json(raw.get("missing_mask") or {}),
        )

    @classmethod
    def from_path(cls, path: str | Path) -> Bundle:
        """Read and validate a bundle from a JSON file."""
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        bundle = cls.from_json(raw)
        bundle.validate()
        return bundle

    def to_path(self, path: str | Path) -> None:
        """Write the bundle to a JSON file, validating first."""
        self.validate()
        Path(path).write_text(json.dumps(self.to_json(), indent=2) + "\n", encoding="utf-8")

    # -- validation ----------------------------------------------------------------------

    def validate(self) -> None:
        """Enforce every rule in the schema doc. Raises ``SchemaError`` on the first failure."""
        if self.schema_version != SCHEMA_VERSION:
            raise SchemaError(
                f"schema_version must be {SCHEMA_VERSION!r}, got {self.schema_version!r}"
            )
        if not self.bundle_id:
            raise SchemaError("bundle_id must be a non-empty string")
        if self.produced_by not in PRODUCERS:
            raise SchemaError(
                f"produced_by must be one of {sorted(PRODUCERS)}, got {self.produced_by!r}"
            )

        self._validate_missingness()
        self._validate_counts()
        self._validate_checks()
        self._validate_failure_classes()
        self._validate_file_order()
        self._validate_context()

    def _validate_missingness(self) -> None:
        """A feature field may be null only when its missing_mask bit is true, and vice versa."""
        for name in FEATURE_FIELDS:
            value = getattr(self, name)
            bit = self.missing_mask.is_missing(name)
            if value is None and not bit:
                raise SchemaError(
                    f"{name} is null but missing_mask.{name} is false; "
                    "set the mask bit when a producer cannot supply a feature field"
                )
            if value is not None and bit:
                raise SchemaError(
                    f"missing_mask.{name} is true but {name} carries a value; "
                    "a field is either supplied or marked missing, never both"
                )

    def _validate_counts(self) -> None:
        if self.changed_lines is not None:
            lines = self.changed_lines
            if lines.total != lines.added + lines.removed:
                raise SchemaError(
                    "changed_lines.total must equal added + removed, "
                    f"got {lines.total} != {lines.added} + {lines.removed}"
                )
            if lines.added < 0 or lines.removed < 0:
                raise SchemaError("changed_lines.added and .removed must be non-negative")
        if self.files_touched is not None and self.files_touched < 0:
            raise SchemaError("files_touched must be non-negative")
        if self.hunks is not None and self.hunks < 0:
            raise SchemaError("hunks must be non-negative")
        if self.unverified_claims is not None and self.unverified_claims < 0:
            raise SchemaError("unverified_claims must be non-negative")
        if self.capture_bytes is not None:
            caps = self.capture_bytes
            if caps.total != caps.stdout + caps.stderr:
                raise SchemaError(
                    "capture_bytes.total must equal stdout + stderr, "
                    f"got {caps.total} != {caps.stdout} + {caps.stderr}"
                )

    def _validate_checks(self) -> None:
        for check in self.checks or []:
            if check.kind not in CHECK_KINDS:
                raise SchemaError(
                    f"checks[{check.name!r}].kind must be one of {sorted(CHECK_KINDS)}, "
                    f"got {check.kind!r}"
                )
            if check.status not in CHECK_STATUSES:
                raise SchemaError(
                    f"checks[{check.name!r}].status must be one of {sorted(CHECK_STATUSES)}, "
                    f"got {check.status!r}"
                )
            if check.duration_ms < 0:
                raise SchemaError(f"checks[{check.name!r}].duration_ms must be non-negative")

    def _validate_failure_classes(self) -> None:
        for name in self.failure_classes or []:
            if name not in FAILURE_CLASSES:
                raise SchemaError(
                    f"failure_classes entry {name!r} must be one of {sorted(FAILURE_CLASSES)}"
                )

    def _validate_file_order(self) -> None:
        entries = self.file_order or []
        ranks = [entry.rank for entry in entries]
        if len(set(ranks)) != len(ranks):
            raise SchemaError("file_order ranks must be unique")
        if any(rank < 0 for rank in ranks):
            raise SchemaError("file_order ranks must be non-negative")
        for entry in entries:
            if entry.added_lines < 0 or entry.removed_lines < 0:
                raise SchemaError(f"file_order[{entry.path!r}] line counts must be non-negative")

    def _validate_context(self) -> None:
        if self.ownership_spread.directories < 0:
            raise SchemaError("ownership_spread.directories must be non-negative")
        if self.provenance.aggregation not in AGGREGATIONS:
            raise SchemaError(
                f"provenance.aggregation must be one of {sorted(AGGREGATIONS)}, "
                f"got {self.provenance.aggregation!r}"
            )


def _opt_int(value: Any) -> int | None:
    """Coerce a JSON scalar to ``int``, preserving ``None`` as missing."""
    return None if value is None else int(value)
