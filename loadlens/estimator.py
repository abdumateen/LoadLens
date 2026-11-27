"""Score a bundle with a coefficient file. No model call, no network, no randomness.

``estimate()`` is the whole estimator: it computes the seven-feature vector
(``loadlens.features``), standardises each value with the mean and scale stored in the
coefficient file, takes the dot product plus intercept, and squashes the result with a
logistic function. A missing feature is imputed with its stored mean — which standardises to
zero, so it contributes nothing beyond leaving the intercept alone — and is reported by name.
Nothing is imputed silently.

**Scope.** Scoring only. This module does not decide what to render (``loadlens.policy``),
does not fit coefficients (``loadlens.stage1``), and does not invent a threshold. Thresholds
come from the file; when they are absent the load is still returned and the decision layer
refuses to act on it. It must not grow a fallback model, a default coefficient set, or a
"reasonable guess" for a missing file — a missing coefficient file is a refusal, not a prompt
to improvise.

Design rules:

1. The coefficient file is the model. If it is absent or malformed, refuse.
2. The feature list in the file is the contract. A file fitted on different features than the
   caller asked for is a mismatch, not something to reorder and hope.
3. Missing is imputed with the stored mean and named in ``EstimationResult.imputed``.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loadlens.features import FEATURE_NAMES, FeatureVector, features
from loadlens.schema import Bundle

logger = logging.getLogger(__name__)

#: Logistic overflow guard. ``exp(710)`` overflows a float, and any logit past this is already
#: a probability indistinguishable from 0 or 1, so clamping here loses nothing real.
_LOGIT_CLAMP = 500.0


class CoefficientError(ValueError):
    """A coefficient file is absent, malformed, or does not match the requested features."""


# -- the coefficient file ----------------------------------------------------------------


@dataclass(frozen=True)
class Coefficients:
    """The fitted model, as persisted. One JSON file, no pickle, no model object.

    ``mean`` and ``scale`` are the standardisation the fit used; scoring with a different
    standardisation than the fit is how a linear model silently becomes wrong. ``tau_low`` and
    ``tau_high`` are ``None`` until Stage 2 calibration supplies them, and a ``None`` threshold
    is what makes :func:`loadlens.policy.decide` return ``UNKNOWN_UNCALIBRATED``.
    """

    features: tuple[str, ...]
    coefficients: tuple[float, ...]
    intercept: float = 0.0
    mean: tuple[float, ...] = ()
    scale: tuple[float, ...] = ()
    tau_low: float | None = None
    tau_high: float | None = None
    version: str = ""

    def __post_init__(self) -> None:
        # Omitted standardisation means identity: mean 0, scale 1. Fill it before validating so
        # a hand-built model does not have to restate the default for every feature.
        if not self.mean:
            object.__setattr__(self, "mean", (0.0,) * len(self.features))
        if not self.scale:
            object.__setattr__(self, "scale", (1.0,) * len(self.features))
        self.validate()

    @property
    def calibrated(self) -> bool:
        """True only when both thresholds are present. One threshold is not calibration."""
        return self.tau_low is not None and self.tau_high is not None

    def index(self, name: str) -> int:
        """Position of ``name`` in the file's feature order."""
        return self.features.index(name)

    def validate(self) -> None:
        """Enforce the file's internal consistency. Raises ``CoefficientError``."""
        n = len(self.features)
        if n == 0:
            raise CoefficientError("coefficient file lists no features")
        if len(set(self.features)) != n:
            raise CoefficientError(
                f"coefficient file repeats a feature name: {list(self.features)}"
            )
        unknown = set(self.features) - set(FEATURE_NAMES)
        if unknown:
            raise CoefficientError(
                f"coefficient file names unknown features {sorted(unknown)}; "
                f"the schema defines {list(FEATURE_NAMES)}"
            )
        for label, values in (
            ("coefficients", self.coefficients),
            ("mean", self.mean),
            ("scale", self.scale),
        ):
            if len(values) != n:
                raise CoefficientError(
                    f"coefficient file has {len(values)} {label} for {n} features; "
                    "every parallel array must be the same length as features"
                )
        for name, value in zip(self.features, self.scale, strict=True):
            if value <= 0.0:
                raise CoefficientError(
                    f"scale for {name!r} must be positive, got {value}; "
                    "a zero or negative scale cannot standardise"
                )
        if (self.tau_low is None) != (self.tau_high is None):
            raise CoefficientError(
                "tau_low and tau_high must both be set or both be null, "
                f"got tau_low={self.tau_low!r} tau_high={self.tau_high!r}"
            )
        if self.tau_low is not None and self.tau_high is not None:
            if not self.tau_low < self.tau_high:
                raise CoefficientError(
                    f"tau_low must be below tau_high, got {self.tau_low} >= {self.tau_high}"
                )
            for label, value in (("tau_low", self.tau_low), ("tau_high", self.tau_high)):
                if not 0.0 <= value <= 1.0:
                    raise CoefficientError(f"{label} is a probability in [0, 1], got {value}")

    def to_json(self) -> dict[str, Any]:
        """The file's JSON form. Round-trips through :meth:`from_json`."""
        return {
            "version": self.version,
            "features": list(self.features),
            "coefficients": list(self.coefficients),
            "intercept": self.intercept,
            "mean": list(self.mean),
            "scale": list(self.scale),
            "tau_low": self.tau_low,
            "tau_high": self.tau_high,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> Coefficients:
        """Build from a parsed JSON object. Validation runs in ``__post_init__``."""
        if "features" not in raw or "coefficients" not in raw:
            raise CoefficientError(
                "coefficient file must carry both 'features' and 'coefficients'"
            )
        names = tuple(str(name) for name in raw["features"])
        n = len(names)
        mean = tuple(float(v) for v in raw.get("mean") or ()) or (0.0,) * n
        scale = tuple(float(v) for v in raw.get("scale") or ()) or (1.0,) * n
        tau_low = raw.get("tau_low")
        tau_high = raw.get("tau_high")
        return cls(
            features=names,
            coefficients=tuple(float(v) for v in raw["coefficients"]),
            intercept=float(raw.get("intercept", 0.0)),
            mean=mean,
            scale=scale,
            tau_low=None if tau_low is None else float(tau_low),
            tau_high=None if tau_high is None else float(tau_high),
            version=str(raw.get("version", "")),
        )

    @classmethod
    def from_path(cls, path: str | Path) -> Coefficients:
        """Read a coefficient file. Raises ``CoefficientError`` when it is not there.

        A missing file is not a calibration problem to work around — without coefficients
        there is no model, and inventing one would make the output unauditable.
        """
        location = Path(path)
        if not location.is_file():
            raise CoefficientError(
                f"no coefficient file at {location}; fit one with `loadlens stage1` and "
                "convert it with loadlens.stage1.coeffs, or score without --coeffs to see the "
                "uncalibrated result"
            )
        try:
            raw = json.loads(location.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise CoefficientError(f"{location} is not valid JSON: {exc}") from exc
        if not isinstance(raw, dict):
            raise CoefficientError(
                f"{location} must contain a JSON object, got {type(raw).__name__}"
            )
        return cls.from_json(raw)

    def to_path(self, path: str | Path) -> None:
        """Write the file, validating first."""
        self.validate()
        Path(path).write_text(json.dumps(self.to_json(), indent=2) + "\n", encoding="utf-8")


# -- the result --------------------------------------------------------------------------


def _render_thresholds(tau_low: float | None, tau_high: float | None) -> str:
    if tau_low is None or tau_high is None:
        return "uncalibrated (tau_low and tau_high are null)"
    return f"tau_low={tau_low:.6f} tau_high={tau_high:.6f}"


@dataclass
class EstimationResult:
    """One bundle's predicted load, and everything needed to audit how it was reached."""

    load: float
    logit: float
    vector: FeatureVector | None = None
    imputed: list[str] = field(default_factory=list)
    coefficients_version: str = ""
    tau_low: float | None = None
    tau_high: float | None = None

    @property
    def calibrated(self) -> bool:
        """True when the coefficient file carried both thresholds."""
        return self.tau_low is not None and self.tau_high is not None

    def render(self) -> str:
        """Human-readable summary. Imputed features are named, never hidden."""
        lines = [
            f"load                    {self.load:.6f}",
            f"logit                   {self.logit:.6f}",
            f"coefficient version     {self.coefficients_version or 'unversioned'}",
            f"thresholds              {_render_thresholds(self.tau_low, self.tau_high)}",
            f"imputed features        {', '.join(self.imputed) if self.imputed else 'none'}",
        ]
        if self.vector is not None:
            lines.append("features")
            lines.extend(f"  {line}" for line in self.vector.render().splitlines())
        return "\n".join(lines)


# -- scoring -----------------------------------------------------------------------------


def _sigmoid(logit: float) -> float:
    """Logistic squash, clamped so a large logit cannot overflow ``math.exp``."""
    clamped = max(-_LOGIT_CLAMP, min(_LOGIT_CLAMP, logit))
    return 1.0 / (1.0 + math.exp(-clamped))


def _resolve_names(
    coeffs: Coefficients, names: tuple[str, ...] | list[str] | None
) -> tuple[str, ...]:
    """Pick the feature order to score in, refusing anything the model was not fitted on."""
    if names is None:
        return coeffs.features
    requested = tuple(names)
    unknown = set(requested) - set(FEATURE_NAMES)
    if unknown:
        raise CoefficientError(
            f"asked to score unknown features {sorted(unknown)}; "
            f"the schema defines {list(FEATURE_NAMES)}"
        )
    if requested != coeffs.features:
        raise CoefficientError(
            "feature list mismatch: the coefficient file was fitted on "
            f"{list(coeffs.features)}, but scoring was asked for {list(requested)}; "
            "refusing to reorder coefficients onto a different feature set"
        )
    return requested


def estimate(
    bundle: Bundle,
    coeffs: Coefficients | str | Path,
    *,
    names: tuple[str, ...] | list[str] | None = None,
) -> EstimationResult:
    """Predict reviewer load for ``bundle`` under ``coeffs``.

    ``coeffs`` may be a :class:`Coefficients` or a path to a coefficient file; a path that
    does not exist raises :class:`CoefficientError`. ``names`` defaults to the file's own
    feature order, and when given must match it exactly.

    ``bundle`` is read, never modified.
    """
    model = coeffs if isinstance(coeffs, Coefficients) else Coefficients.from_path(coeffs)
    order = _resolve_names(model, names)

    vector = features(bundle)
    imputed: list[str] = []
    logit = model.intercept
    for name in order:
        position = model.index(name)
        value = vector[name]
        standardised = 0.0
        if value is None:
            # Impute with the stored mean, which standardises to exactly zero: the feature
            # drops out of the dot product instead of dragging the score toward an invented
            # value. The name is recorded so the caller knows the score is partly blind.
            imputed.append(name)
        else:
            standardised = (value - model.mean[position]) / model.scale[position]
        logit += model.coefficients[position] * standardised

    result = EstimationResult(
        load=_sigmoid(logit),
        logit=logit,
        vector=vector,
        imputed=imputed,
        coefficients_version=model.version,
        tau_low=model.tau_low,
        tau_high=model.tau_high,
    )
    logger.debug(
        "scored bundle %s: load=%.6f logit=%.6f imputed=%s",
        bundle.bundle_id,
        result.load,
        result.logit,
        imputed,
    )
    return result
