"""The seven-feature vector the estimator consumes, computed from a ``Bundle``.

Each feature is one pure function of a bundle. Nothing here mutates the bundle, reads the
filesystem, or consults the network. A feature whose source field is marked missing in
``missing_mask`` is returned as ``None`` and its name is recorded in ``FeatureVector.missing``;
no feature is ever imputed here — the estimator imputes with a stored mean and flags it.

**Scope.** Feature computation only. This module does not score, does not decide, does not
render, and does not validate the bundle shape (``loadlens.schema`` owns that). It must not
grow a feature that the schema cannot supply, and it must not change a definition without
the same change landing in ``docs/loadlens-bundle-schema.md`` — the definition has to stay
identical across every producer, or the fitted coefficients stop meaning anything.

Definitions, verbatim from the schema doc:

| Feature | Definition |
|---|---|
| ``hunks`` | ``hunks`` |
| ``capture_density`` | ``capture_bytes.total / max(1, changed_lines.total)`` |
| ``failure_classes_present`` | ``len(unique(failure_classes))`` |
| ``unverified_claims`` | ``unverified_claims`` |
| ``order_entropy`` | ``H / log2(n)`` over ``file_order`` added_lines, ``H = -Σ pᵢ log2 pᵢ`` |
| ``files_touched`` | ``files_touched`` |
| ``changed_lines`` | ``changed_lines.total`` |
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from loadlens.schema import Bundle

#: Canonical feature order. Coefficient files name features in this order; the estimator
#: refuses a file whose ``features`` list does not match what it was asked to score.
FEATURE_NAMES: tuple[str, ...] = (
    "hunks",
    "capture_density",
    "failure_classes_present",
    "unverified_claims",
    "order_entropy",
    "files_touched",
    "changed_lines",
)


# -- the seven feature functions ---------------------------------------------------------


def hunks(bundle: Bundle) -> float | None:
    """Primary volume term: unified-diff hunks across all files."""
    if bundle.missing_mask.hunks or bundle.hunks is None:
        return None
    return float(bundle.hunks)


def capture_density(bundle: Bundle) -> float | None:
    """Evidence weight relative to change size, in bytes per changed line.

    Uses ``max(1, changed_lines.total)`` so a zero-line change yields ``capture_bytes.total``
    rather than a division error. Missing when either operand is missing.
    """
    if bundle.missing_mask.capture_bytes or bundle.capture_bytes is None:
        return None
    if bundle.missing_mask.changed_lines or bundle.changed_lines is None:
        return None
    return float(bundle.capture_bytes.total) / max(1, bundle.changed_lines.total)


def failure_classes_present(bundle: Bundle) -> float | None:
    """Diversity of things the reviewer must hold simultaneously."""
    if bundle.missing_mask.failure_classes or bundle.failure_classes is None:
        return None
    return float(len(set(bundle.failure_classes)))


def unverified_claims(bundle: Bundle) -> float | None:
    """Claims the reviewer must personally adjudicate — load no check can offload."""
    if bundle.missing_mask.unverified_claims or bundle.unverified_claims is None:
        return None
    return float(bundle.unverified_claims)


def order_entropy(bundle: Bundle) -> float | None:
    """Normalised Shannon entropy of added lines across presentation positions, 0–1.

    ``0`` means one file dominates the review; ``1`` means work is spread evenly across every
    position competing for attention. Returns ``0.0`` — never an error, never ``None`` for a
    supplied field — when ``n <= 1`` or when every ``added_lines`` is zero, so the definition
    cannot drift between producers.
    """
    if bundle.missing_mask.file_order or bundle.file_order is None:
        return None

    counts = [float(entry.added_lines) for entry in bundle.file_order]
    n = len(counts)
    if n <= 1:
        return 0.0

    total = sum(counts)
    if total <= 0.0:
        return 0.0

    entropy = 0.0
    for count in counts:
        if count <= 0.0:
            continue
        p = count / total
        entropy -= p * math.log2(p)

    normaliser = math.log2(n)
    if normaliser <= 0.0:
        return 0.0
    # Floating-point noise can push a perfectly even spread a hair above 1.0; clamp it.
    return min(1.0, max(0.0, entropy / normaliser))


def files_touched(bundle: Bundle) -> float | None:
    """Distinct paths in the change."""
    if bundle.missing_mask.files_touched or bundle.files_touched is None:
        return None
    return float(bundle.files_touched)


def changed_lines(bundle: Bundle) -> float | None:
    """Total lines added plus removed."""
    if bundle.missing_mask.changed_lines or bundle.changed_lines is None:
        return None
    return float(bundle.changed_lines.total)


#: The seven functions, keyed by canonical feature name.
FEATURE_FUNCTIONS = {
    "hunks": hunks,
    "capture_density": capture_density,
    "failure_classes_present": failure_classes_present,
    "unverified_claims": unverified_claims,
    "order_entropy": order_entropy,
    "files_touched": files_touched,
    "changed_lines": changed_lines,
}


# -- the vector --------------------------------------------------------------------------


@dataclass
class FeatureVector:
    """One bundle's feature values, plus the names of the features that were unavailable."""

    values: dict[str, float | None] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        unknown = set(self.values) - set(FEATURE_NAMES)
        if unknown:
            raise ValueError(
                f"unknown feature names {sorted(unknown)}; expected a subset of "
                f"{list(FEATURE_NAMES)}"
            )

    def __getitem__(self, name: str) -> float | None:
        return self.values[name]

    def to_dict(self) -> dict[str, float | None]:
        """Feature name to value, in canonical order. ``None`` marks a missing feature."""
        return {name: self.values.get(name) for name in FEATURE_NAMES}

    def as_array(self, names: tuple[str, ...] | list[str] = FEATURE_NAMES) -> list[float | None]:
        """Values in ``names`` order. ``None`` entries are left for the estimator to impute."""
        return [self.values.get(name) for name in names]

    def render(self) -> str:
        """One line per feature, missing features marked rather than hidden."""
        lines = []
        for name in FEATURE_NAMES:
            value = self.values.get(name)
            shown = "missing" if value is None else f"{value:.4f}"
            lines.append(f"{name:<24} {shown}")
        return "\n".join(lines)


def features(bundle: Bundle) -> FeatureVector:
    """Compute all seven features for ``bundle``.

    ``bundle`` is read, never modified. A feature backed by a field the producer marked
    missing comes back as ``None`` and is listed in ``FeatureVector.missing``.
    """
    values: dict[str, float | None] = {}
    missing: list[str] = []
    for name in FEATURE_NAMES:
        value = FEATURE_FUNCTIONS[name](bundle)
        values[name] = value
        if value is None:
            missing.append(name)
    return FeatureVector(values=values, missing=missing)


def describe(bundle: Bundle) -> dict[str, Any]:
    """Feature vector plus the bundle identity, for logging and report rows."""
    vector = features(bundle)
    return {
        "bundle_id": bundle.bundle_id,
        "change_id": bundle.change_id,
        "produced_by": bundle.produced_by,
        "features": vector.to_dict(),
        "missing": vector.missing,
    }
