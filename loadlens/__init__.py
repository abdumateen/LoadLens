"""LoadLens — deterministic comprehension-load estimator over evidence-bundle shape.

Estimates how much comprehension load an evidence bundle places on a human reviewer and
returns one of four rendering decisions against calibrated thresholds. The estimator is a
coefficient file applied with numpy; there is no model call, no network, and no service.

**Scope.** This package scores the proof artifact, never the change itself. It does not
verify correctness, does not score PR metadata, and does not ask the reviewer anything.
Phase 1 re-exports ``Bundle`` and ``features``; ``estimate`` and ``decide`` land in Phase 2.
"""

from loadlens.features import FeatureVector, features
from loadlens.schema import Bundle

__version__ = "0.1.0"

__all__ = ["Bundle", "FeatureVector", "__version__", "features"]
