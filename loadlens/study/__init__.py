"""Stage 2: human study tooling that calibrates ``tau_low`` / ``tau_high``.

A terminal instrument records review time and comprehension per bundle, a mixed-effects fit
separates bundle effect from reviewer effect, and a paired blind comparison checks whether the
transformed artifact is actually preferred. No server, no network, no telemetry.

**Scope.** Study tooling only. It never scores a bundle in production and never mutates the
estimator. Modules ``instrument``, ``analyze`` and ``blind`` land in Phase 6.
"""

__all__: list[str] = []
