"""LoadLens — deterministic comprehension-load estimator over evidence-bundle shape.

Estimates how much comprehension load an evidence bundle places on a human reviewer and
returns one of four rendering decisions against calibrated thresholds. The estimator is a
coefficient file applied with numpy; there is no model call, no network, and no service.

**Scope.** This package scores the proof artifact, never the change itself. It does not
verify correctness, does not score PR metadata, and does not ask the reviewer anything.
"""

from loadlens.estimator import CoefficientError, Coefficients, EstimationResult, estimate
from loadlens.features import FeatureVector, features
from loadlens.policy import (
    Decision,
    DecisionResult,
    apply_decision,
    decide,
    escalate,
    score,
    split,
    summarise_harder,
)
from loadlens.schema import Bundle

__version__ = "0.1.0"

__all__ = [
    "Bundle",
    "CoefficientError",
    "Coefficients",
    "Decision",
    "DecisionResult",
    "EstimationResult",
    "FeatureVector",
    "__version__",
    "apply_decision",
    "decide",
    "escalate",
    "estimate",
    "features",
    "score",
    "split",
    "summarise_harder",
]
