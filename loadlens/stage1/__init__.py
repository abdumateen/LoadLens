"""Stage 1: the load-bearing milestone — does bundle shape predict a missed defect?

Mines git history for reverted commits (positives) and matched controls (negatives), fits a
grouped logistic model, and reports held-out AUC with a repo-bootstrap CI and a size-only
baseline. Below AUC 0.60 the project stops.

**Scope.** Measurement only. Nothing here renders a bundle, picks a threshold, or touches the
estimator path. The fit writes a coefficient file; ``policy`` reads it. Modules ``mine``,
``fit``, ``report`` and ``coeffs`` land in Phase 4.
"""

__all__: list[str] = []
