"""Command-line surface for LoadLens.

One subcommand per verb, mirroring the source repo's ``cli/main.py`` typer style. Every
subcommand is a thin shim over the library — no logic lives here beyond argument parsing and
exit codes. ``score`` without a calibrated coefficient file prints ``uncalibrated`` and exits
non-zero; it never invents thresholds.

**Scope.** Wiring only. This module must not grow scoring, mining, or rendering logic — those
live in ``loadlens.estimator``, ``loadlens.stage1`` and ``loadlens.study``.

Each subcommand that has not landed yet exits non-zero naming the phase that fills it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from loadlens.adapters import GitAdapterError, from_git as bundle_from_git
from loadlens.estimator import CoefficientError, Coefficients, estimate
from loadlens.features import features
from loadlens.policy import Decision, apply_decision, decide
from loadlens.schema import Bundle, SchemaError
from loadlens.stage1.fit import FitError, fit
from loadlens.stage1.mine import MineError, mine
from loadlens.stage1.report import render

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Deterministic comprehension-load estimator over evidence-bundle shape.",
)

study_app = typer.Typer(no_args_is_help=True, help="Stage 2 study tooling.")
app.add_typer(study_app, name="study")

_NOT_YET = "not implemented yet - arrives in phase {phase} of .claude/plans/loadlens.plan.md"

#: Exit code for "scored, but the model is uncalibrated so no decision can be justified".
#: Distinct from 1 (an error) so a calling script can tell "cannot decide" from "crashed".
EXIT_UNCALIBRATED = 2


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
    try:
        parsed = Bundle.from_path(bundle)
    except (OSError, json.JSONDecodeError, SchemaError) as exc:
        typer.echo(f"cannot read bundle {bundle}: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if coeffs is None:
        # No coefficient file is not a scoring error — it is the honest state before Stage 1
        # has fitted anything. Report the uncalibrated result and exit non-zero so a script
        # cannot mistake it for a decision.
        typer.echo(f"bundle                  {parsed.bundle_id}")
        typer.echo("decision                UNKNOWN_UNCALIBRATED")
        typer.echo("reason                  no coefficient file supplied; pass --coeffs to score")
        typer.echo(features(parsed).render())
        raise typer.Exit(code=EXIT_UNCALIBRATED)

    try:
        model = Coefficients.from_path(coeffs)
        estimated = estimate(parsed, model)
    except CoefficientError as exc:
        typer.echo(f"cannot score: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    decision = apply_decision(decide(estimated.load, parsed, result=estimated), parsed, model)

    typer.echo(f"bundle                  {parsed.bundle_id}")
    typer.echo(estimated.render())
    typer.echo(decision.render())
    if render and decision.rendered is not None:
        typer.echo("rendered bundle")
        typer.echo(json.dumps(decision.rendered.to_json(), indent=2))

    if decision.decision is Decision.UNKNOWN_UNCALIBRATED:
        raise typer.Exit(code=EXIT_UNCALIBRATED)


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
    try:
        bundle = bundle_from_git(repo, rev_range, checks=checks)
    except (GitAdapterError, SchemaError) as exc:
        typer.echo(f"cannot build bundle: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if out is None:
        typer.echo(json.dumps(bundle.to_json(), indent=2))
        return

    try:
        bundle.to_path(out)
    except (OSError, SchemaError) as exc:
        typer.echo(f"cannot write bundle to {out}: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"wrote {out}")


@app.command()
def stage1(
    repos: Annotated[list[Path], typer.Argument(help="Local clones to mine for the cohort.")],
    out: Annotated[
        Path | None, typer.Option("--out", help="Write the Stage 1 report here (Markdown).")
    ] = None,
    window_days: Annotated[
        int, typer.Option("--window-days", help="Days after a commit in which a revert counts.")
    ] = 30,
    seed: Annotated[int, typer.Option("--seed", help="Seed for folds and control sampling.")] = 0,
) -> None:
    """Mine, fit and report Stage 1; refuses below 100 positives or 40 repos."""
    try:
        observations = mine(repos, window_days=window_days, seed=seed)
        result = fit(observations, window_days=window_days, seed=seed)
    except (MineError, FitError) as exc:
        typer.echo(f"cannot run stage 1: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    report = render(result)
    if out is None:
        typer.echo(report)
        return
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report, encoding="utf-8")
    except OSError as exc:
        typer.echo(f"cannot write report to {out}: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"wrote {out}")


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
