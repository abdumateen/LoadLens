"""Command-line surface for LoadLens.

One subcommand per verb, mirroring the source repo's ``cli/main.py`` typer style. Every
subcommand is a thin shim over the library — no logic lives here beyond argument parsing and
exit codes. ``score`` without a calibrated coefficient file prints ``uncalibrated`` and exits
non-zero; it never invents thresholds.

**Scope.** Wiring only. This module must not grow scoring, mining, or rendering logic — those
live in ``loadlens.estimator``, ``loadlens.stage1`` and ``loadlens.study``.

Phase 0 ships the app and its subcommand signatures so ``loadlens --help`` is real. Each body
exits non-zero naming the phase that fills it until that phase lands.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Deterministic comprehension-load estimator over evidence-bundle shape.",
)

study_app = typer.Typer(no_args_is_help=True, help="Stage 2 study tooling.")
app.add_typer(study_app, name="study")

_NOT_YET = "not implemented yet - arrives in phase {phase} of .claude/plans/loadlens.plan.md"


def _stub(phase: int) -> None:
    """Exit non-zero naming the phase that will implement this subcommand."""
    typer.echo(_NOT_YET.format(phase=phase), err=True)
    raise typer.Exit(code=1)


@app.command()
def score(
    bundle: Annotated[Path, typer.Argument(help="Bundle JSON produced by an adapter.")],
    coeffs: Annotated[
        Path | None,
        typer.Option("--coeffs", help="Coefficient file; omit to report uncalibrated."),
    ] = None,
    render: Annotated[
        bool, typer.Option("--render", help="Print the bundle as the decision would render it.")
    ] = False,
) -> None:
    """Estimate load for one bundle and print the rendering decision."""
    _stub(2)


@app.command("from-git")
def from_git(
    repo: Annotated[Path, typer.Argument(help="Path to a local git clone.")],
    rev_range: Annotated[str, typer.Argument(help="Revision range, e.g. HEAD~1..HEAD.")],
    checks: Annotated[
        Path | None, typer.Option("--checks", help="checks.jsonl supplying checks and captures.")
    ] = None,
    out: Annotated[Path | None, typer.Option("--out", help="Write the bundle here.")] = None,
) -> None:
    """Normalize a git revision range into a bundle."""
    _stub(3)


@app.command()
def stage1(
    repos: Annotated[list[Path], typer.Argument(help="Local clones to mine for the cohort.")],
    out: Annotated[
        Path | None, typer.Option("--out", help="Write the Stage 1 report here (Markdown).")
    ] = None,
) -> None:
    """Mine, fit and report Stage 1; refuses below 100 positives or 40 repos."""
    _stub(4)


@study_app.command("run")
def study_run(
    bundles: Annotated[Path, typer.Option("--bundles", help="Directory of bundle JSON files.")],
    out: Annotated[Path, typer.Option("--out", help="Write one JSONL row per review here.")],
) -> None:
    """Run one terminal review session, one bundle at a time."""
    _stub(6)


@study_app.command("analyze")
def study_analyze(
    results: Annotated[Path, typer.Argument(help="JSONL rows written by `study run`.")],
    coeffs_out: Annotated[
        Path | None, typer.Option("--coeffs-out", help="Write the calibrated coefficient file.")
    ] = None,
) -> None:
    """Mixed-effects fit and threshold search over a completed study."""
    _stub(6)


@study_app.command("blind")
def study_blind(
    bundles: Annotated[Path, typer.Argument(help="Directory of bundle JSON files.")],
    out: Annotated[Path | None, typer.Option("--out", help="Write preferences here.")] = None,
) -> None:
    """Paired blind comparison of raw against rendered bundles."""
    _stub(6)


if __name__ == "__main__":
    app()
