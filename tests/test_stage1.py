"""Tests for the Stage 1 harness: miner, fit, and report.

Three things are asserted, in the order the harness runs them.

**The miner** is exercised against a throwaway repo with exactly one revert, because the only
honest test of a revert detector is a real revert in a real git history. Every number is
asserted exactly — one positive, its target sha, and a control drawn from the same size bucket.

**The fit** is exercised on a synthetic cohort large enough to clear the pre-registered
thresholds, because the refusal path and the fitted path are different behaviours and both
matter. A cohort below 100 positives must refuse and name the threshold; above it, the size-only
baseline must return a number rather than an exception, since a report missing that baseline is
not a Stage 1 result.

**The report** is asserted line by line against the protocol's seven required items. The verdict
is tested across every branch of the interval logic, including the two outcomes the protocol's
table does not name.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from loadlens.schema import (
    Bundle,
    ChangedLines,
    FileOrderEntry,
    MissingMask,
    OwnershipSpread,
    Provenance,
)
from loadlens.stage1.fit import FitError, FitResult, MissingnessRow, ModelFit, fit
from loadlens.stage1.mine import Observation, bucket_of, mine_repo
from loadlens.stage1.report import (
    CLEAR_AUC,
    STOP_AUC,
    Verdict,
    dominant_feature,
    render,
    verdict_of,
)

pytestmark = pytest.mark.unit

_ENV = {
    "GIT_AUTHOR_NAME": "LoadLens Test",
    "GIT_AUTHOR_EMAIL": "test@loadlens.invalid",
    "GIT_COMMITTER_NAME": "LoadLens Test",
    "GIT_COMMITTER_EMAIL": "test@loadlens.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "PATH": os.environ.get("PATH", ""),
}


def _git(repo: Path, *args: str) -> str:
    """Run git in ``repo`` and return stdout, failing the test rather than the assertion."""
    completed = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, env=_ENV
    )
    return completed.stdout.decode("utf-8", errors="replace").strip()


@pytest.fixture(scope="module")
def reverted_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A repo whose third commit reverts its first: one positive, one control, one revert.

    Module-scoped because ``git`` setup costs about a second and every test that uses it only
    reads; a per-test clone would buy nothing but wall-clock.
    """
    path = tmp_path_factory.mktemp("reverted")
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "core.autocrlf", "false")
    _git(path, "config", "commit.gpgsign", "false")
    _git(path, "config", "user.name", "LoadLens Test")
    _git(path, "config", "user.email", "test@loadlens.invalid")

    (path / "a.py").write_text("".join(f"a{n}\n" for n in range(1, 13)), encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "feature that will be reverted")
    target = _git(path, "rev-parse", "HEAD")

    (path / "b.py").write_text("".join(f"b{n}\n" for n in range(1, 13)), encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "unrelated work")

    (path / "a.py").write_text("", encoding="utf-8")
    _git(path, "add", "-A")
    _git(
        path,
        "commit",
        "-q",
        "-m",
        f'Revert "feature that will be reverted"\n\nThis reverts commit {target}.',
    )
    return path


# -- the miner -------------------------------------------------------------------------


def test_miner_finds_exactly_one_positive(reverted_repo: Path) -> None:
    assert [row.label for row in mine_repo(reverted_repo)].count(1) == 1


def test_miner_positive_is_the_reverted_commit(reverted_repo: Path) -> None:
    target = _git(reverted_repo, "rev-list", "--max-parents=0", "HEAD")
    positives = [row for row in mine_repo(reverted_repo) if row.label == 1]
    assert len(positives) == 1
    assert positives[0].sha == target


def test_miner_never_emits_the_revert_commit_as_a_row(reverted_repo: Path) -> None:
    head = _git(reverted_repo, "rev-parse", "HEAD")
    assert all(row.sha != head for row in mine_repo(reverted_repo))


def test_control_shares_the_positive_size_bucket(reverted_repo: Path) -> None:
    observations = mine_repo(reverted_repo)
    positives = {row.bucket for row in observations if row.label == 1}
    negatives = {row.bucket for row in observations if row.label == 0}
    assert negatives <= positives


def test_miner_is_deterministic(reverted_repo: Path) -> None:
    first = [(row.sha, row.label) for row in mine_repo(reverted_repo, seed=7)]
    second = [(row.sha, row.label) for row in mine_repo(reverted_repo, seed=7)]
    assert first == second


def test_repo_without_a_revert_yields_only_controls(tmp_path: Path) -> None:
    path = tmp_path / "clean"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.name", "LoadLens Test")
    _git(path, "config", "user.email", "test@loadlens.invalid")
    for index in range(3):
        (path / f"f{index}.py").write_text(f"x = {index}\n", encoding="utf-8")
        _git(path, "add", "-A")
        _git(path, "commit", "-q", "-m", f"commit {index}")
    assert [row.label for row in mine_repo(path)] == []


def test_bucket_of_is_monotone_in_size() -> None:
    assert bucket_of(1, 1) < bucket_of(4, 100) < bucket_of(100, 10000)


# -- synthetic cohorts -----------------------------------------------------------------


def _bundle(seed: int) -> Bundle:
    """A bundle whose size fields vary with ``seed``; the four git-invisible fields are missing."""
    files = 1 + seed % 9
    lines = 5 + (seed * 7) % 400
    return Bundle(
        bundle_id=f"synthetic-{seed}",
        produced_by="custom",
        change_id=f"c{seed}",
        files_touched=files,
        hunks=(seed * 3) % 11,
        changed_lines=ChangedLines.of(lines, 0),
        file_order=[
            FileOrderEntry(path=f"f{n}.py", rank=n, added_lines=lines // files, removed_lines=0)
            for n in range(files)
        ],
        ownership_spread=OwnershipSpread(directories=1, teams=None),
        provenance=Provenance(aggregation="per-commit"),
        missing_mask=MissingMask(
            checks=True,
            capture_bytes=True,
            failure_classes=True,
            unverified_claims=True,
        ),
    )


def _observation(repo_index: int, index: int, label: int) -> Observation:
    """One synthetic row. Positives and controls share a bundle, so features carry no signal."""
    seed = repo_index * 10 + index
    return Observation(
        repo=f"repo-{repo_index:02d}",
        sha=f"sha-{repo_index}-{index}-{label}",
        label=label,
        bucket=bucket_of(1 + seed % 9, 5 + (seed * 7) % 400),
        committed_at=1_700_000_000 + seed,
        bundle=_bundle(seed),
    )


def _cohort(*, repos: int, per_repo: int) -> list[Observation]:
    """``repos`` repos of ``per_repo`` positives each, with one control per positive."""
    rows: list[Observation] = []
    for repo_index in range(repos):
        for index in range(per_repo):
            rows.append(_observation(repo_index, index, 1))
            rows.append(_observation(repo_index, index, 0))
    return rows


# -- the fit ---------------------------------------------------------------------------


def test_fit_refuses_below_the_positive_threshold() -> None:
    with pytest.raises(FitError, match="positive"):
        fit(_cohort(repos=40, per_repo=2))


def test_fit_refuses_below_the_repo_threshold() -> None:
    with pytest.raises(FitError, match="repo"):
        fit(_cohort(repos=5, per_repo=25))


def test_fit_names_every_failed_threshold_at_once() -> None:
    with pytest.raises(FitError) as caught:
        fit(_cohort(repos=5, per_repo=2))
    message = str(caught.value)
    assert "positive" in message
    assert "repo" in message


def test_size_only_baseline_returns_a_number() -> None:
    result = fit(_cohort(repos=40, per_repo=3), resamples=200)
    assert 0.0 <= result.size_only.held_out_auc <= 1.0


def test_fit_reports_the_three_models() -> None:
    result = fit(_cohort(repos=40, per_repo=3), resamples=200)
    assert result.full.name == "full"
    assert result.size_only.name == "size-only"
    assert result.observations == result.positives + result.negatives


def test_fit_marks_the_git_invisible_features_missing() -> None:
    result = fit(_cohort(repos=40, per_repo=3), resamples=200)
    rates = {row.feature: row.rate for row in result.missingness}
    assert rates["capture_density"] == 1.0
    assert rates["failure_classes_present"] == 1.0
    assert rates["unverified_claims"] == 1.0
    assert rates["hunks"] == 0.0


def test_missing_heavy_features_are_dropped_from_the_reduced_model() -> None:
    result = fit(_cohort(repos=40, per_repo=3), resamples=200)
    assert result.reduced is not None
    assert set(result.dropped_features) == {
        "capture_density",
        "failure_classes_present",
        "unverified_claims",
    }
    assert "hunks" in result.reduced.feature_names


def test_fit_is_deterministic_for_a_fixed_seed() -> None:
    cohort = _cohort(repos=40, per_repo=3)
    first = fit(cohort, resamples=200, seed=11)
    second = fit(cohort, resamples=200, seed=11)
    assert first.full.held_out_auc == second.full.held_out_auc
    assert first.full.ci_low == second.full.ci_low


# -- the verdict -----------------------------------------------------------------------


def _model(name: str, auc: float, low: float, high: float) -> ModelFit:
    return ModelFit(
        name=name,
        feature_names=("hunks", "files_touched"),
        coefficients=(0.9, 0.2),
        intercept=0.0,
        mean=(0.0, 0.0),
        scale=(1.0, 1.0),
        held_out_auc=auc,
        ci_low=low,
        ci_high=high,
        observations=200,
        positives=100,
        negatives=100,
    )


def _result(full: ModelFit, size_only: ModelFit) -> FitResult:
    return FitResult(
        cohort_unit="commit",
        window_days=30,
        observations=200,
        positives=100,
        negatives=100,
        repos=("a", "b"),
        full=full,
        reduced=None,
        size_only=size_only,
        missingness=(MissingnessRow(feature="hunks", missing=0, total=200),),
        dropped_features=(),
        folds=5,
        seed=0,
    )


def test_verdict_clears_when_the_whole_interval_is_above_the_clear_line() -> None:
    result = _result(_model("full", 0.74, 0.71, 0.78), _model("size-only", 0.62, 0.55, 0.69))
    assert verdict_of(result) is Verdict.CLEARS


def test_verdict_is_weak_when_the_interval_sits_inside_the_band() -> None:
    result = _result(_model("full", 0.65, 0.61, 0.69), _model("size-only", 0.60, 0.55, 0.65))
    assert verdict_of(result) is Verdict.WEAK


def test_verdict_stops_when_the_interval_is_below_the_stop_line() -> None:
    result = _result(_model("full", 0.55, 0.45, 0.58), _model("size-only", 0.50, 0.40, 0.60))
    assert verdict_of(result) is Verdict.STOP


def test_verdict_stops_when_shape_does_not_beat_size() -> None:
    result = _result(_model("full", 0.60, 0.50, 0.70), _model("size-only", 0.60, 0.50, 0.70))
    assert verdict_of(result) is Verdict.STOP


def test_a_high_point_estimate_with_a_straddling_interval_is_not_a_clear() -> None:
    """The gate reads the interval: 0.72 with a 0.66 lower bound has not cleared 0.70."""
    result = _result(_model("full", 0.72, 0.66, 0.78), _model("size-only", 0.60, 0.55, 0.65))
    assert verdict_of(result) is Verdict.INCONCLUSIVE


def test_dominant_feature_requires_the_dominance_ratio() -> None:
    dominant = dominant_feature(_model("full", 0.7, 0.65, 0.75))
    assert dominant is not None
    assert dominant.feature == "hunks"
    assert dominant.ratio is not None
    assert dominant.dominant is True


def test_a_single_feature_model_is_reported_as_dominant() -> None:
    model = ModelFit(
        name="size-only",
        feature_names=("files_touched",),
        coefficients=(0.4,),
        intercept=0.0,
        mean=(0.0,),
        scale=(1.0,),
        held_out_auc=0.6,
        ci_low=0.5,
        ci_high=0.7,
        observations=200,
        positives=100,
        negatives=100,
    )
    dominant = dominant_feature(model)
    assert dominant is not None
    assert dominant.runner_up is None
    assert dominant.dominant is True


def test_empty_model_has_no_dominant_feature() -> None:
    model = ModelFit(
        name="empty",
        feature_names=(),
        coefficients=(),
        intercept=0.0,
        mean=(),
        scale=(),
        held_out_auc=0.5,
        ci_low=0.5,
        ci_high=0.5,
        observations=0,
        positives=0,
        negatives=0,
    )
    assert dominant_feature(model) is None


# -- the report ------------------------------------------------------------------------


def test_report_contains_every_required_section() -> None:
    report = render(
        _result(_model("full", 0.65, 0.61, 0.69), _model("size-only", 0.60, 0.55, 0.65))
    )
    for heading in (
        "# Stage 1 results",
        "## Cohort",
        "## Held-out performance",
        "## Coefficients (full model)",
        "## Missingness",
        "## Verdict",
    ):
        assert heading in report


def test_report_states_the_cohort_unit_and_its_limitation() -> None:
    report = render(
        _result(_model("full", 0.65, 0.61, 0.69), _model("size-only", 0.60, 0.55, 0.65))
    )
    assert "**Cohort unit**: `commit`" in report
    assert "not the pull request" in report


def test_report_shows_the_size_only_delta() -> None:
    report = render(
        _result(_model("full", 0.65, 0.61, 0.69), _model("size-only", 0.60, 0.55, 0.65))
    )
    assert "**Delta over size-only**: +0.0500" in report


def test_report_restates_the_pre_registered_thresholds() -> None:
    report = render(
        _result(_model("full", 0.65, 0.61, 0.69), _model("size-only", 0.60, 0.55, 0.65))
    )
    assert f"stop at or below {STOP_AUC:.2f}" in report
    assert f"clear above {CLEAR_AUC:.2f}" in report
    assert "voids the result" in report


def test_report_verdict_line_names_the_verdict_it_computed() -> None:
    report = render(
        _result(_model("full", 0.74, 0.71, 0.78), _model("size-only", 0.62, 0.55, 0.69))
    )
    assert f"**{Verdict.CLEARS}**" in report


def test_report_warns_that_git_cannot_measure_three_features() -> None:
    report = render(
        _result(_model("full", 0.65, 0.61, 0.69), _model("size-only", 0.60, 0.55, 0.65))
    )
    assert "`capture_density`" in report
    assert "`failure_classes_present`" in report
    assert "`unverified_claims`" in report


def test_report_has_no_overridable_verdict_parameter() -> None:
    """The gate is the point: ``render`` must not accept anything that could change its answer."""
    import inspect

    assert set(inspect.signature(render).parameters) == {"result"}
