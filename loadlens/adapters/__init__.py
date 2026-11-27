"""Producer adapters: turn a real evidence source into a normalized ``Bundle``.

**Scope.** One adapter per evidence source, each a pure translation. Adapters never score,
never render, and never fill a field the source cannot supply — an unknown field is marked
in ``missing_mask`` instead. Only ``git-hook`` exists at MVP; comprehende, Parallel Code and
runrail adapters are deferred until the estimator clears Stage 1.

The registry is the seam a caller uses instead of importing a module by name, so adding a
producer is one dict entry plus one sibling module — never a branch inside an existing adapter.
"""

from __future__ import annotations

from collections.abc import Callable

from loadlens.adapters.git_hook import GitAdapterError, from_git
from loadlens.schema import Bundle

#: Adapter name (the schema's ``produced_by`` value) to its entry point.
ADAPTERS: dict[str, Callable[..., Bundle]] = {
    "git-hook": from_git,
}

__all__ = ["ADAPTERS", "GitAdapterError", "from_git"]
