"""Producer adapters: turn a real evidence source into a normalized ``Bundle``.

**Scope.** One adapter per evidence source, each a pure translation. Adapters never score,
never render, and never fill a field the source cannot supply — an unknown field is marked
in ``missing_mask`` instead. Only ``git-hook`` exists at MVP; comprehende, Parallel Code and
runrail adapters are deferred until the estimator clears Stage 1.

The ``ADAPTERS`` registry and the ``git_hook`` import land in Phase 3. This marker stays
import-free until then so ``import loadlens.adapters`` works during scaffold.
"""

__all__: list[str] = []
