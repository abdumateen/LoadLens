"""Stage 1 fit: labelled observations in, a held-out AUC and its intervals out.

The model is deliberately the least interesting thing here. A logistic regression with L2 and
standardised features is transparent enough that a coefficient can be read as a direction and a
magnitude, which is what the rendering policy needs; a gradient-boosted model scoring 0.75 would
say nothing about *which* feature carries the signal. The protocol fixes this choice before any
data is seen, and this module does not offer an alternative.

**Splitting.** Grouped by repository, never by commit. Sibling commits in one repo share
conventions, reviewers and tooling, so a within-repo split leaks the answer into the test fold
and inflates the AUC. Keeping every repo's rows in exactly one fold is the whole defence.

**Intervals.** Bootstrapped over *repos*, not observations. Resampling commits would treat
sibling commits as independent draws and produce an interval far too narrow to distinguish 0.60
from 0.70 — which is the only decision the interval exists to support.

**Baseline.** A size-only model (``files_touched`` and ``changed_lines``) is fitted through the
identical pipeline. The protocol's question is whether shape beats size, not whether shape beats
chance, so a full model that fails to clear its own baseline is reported as such rather than
quietly omitted.

**Refusal.** Below 100 positives or 40 repos the fit refuses and names the threshold it failed.
A fit on 12 positives produces a number, and that number would be read as a result. Refusing is
the honest output.

**Scope.** Fitting and measuring only. This module does not mine (``loadlens.stage1.mine``),
does not write Markdown (``loadlens.stage1.report``), and does not emit a coefficient file
(``loadlens.stage1.coeffs``). It must not grow a fallback model, a different split strategy, or
a threshold search: ``tau_low``/``tau_high`` come from Stage 2 human calibration and nowhere
else.
"""

from __future__ import annotations

import logging
import math
import random
from dataclasses import dataclass
from typing import Any

from loadlens.features import FEATURE_NAMES

logger = logging.getLogger(__name__)

#: Pre-registered minimum positives. Below this the confidence interval cannot separate the
#: protocol's 0.60 stop line from its 0.70 clear line, so a fit would be unreadable.
MIN_POSITIVES = 100

#: Pre-registered minimum repositories. Grouped CV on fewer repos puts almost every fold's test
#: set inside one or two repos, which measures repo identity rather than bundle shape.
MIN_REPOS = 40

#: Default CV folds. Five is the usual compromise between a test fold large enough to estimate
#: an AUC and enough folds to use most of the cohort for training.
DEFAULT_FOLDS = 5

#: Default bootstrap resamples over repos.
DEFAULT_BOOTSTRAP = 2000

#: Default seed. Same seed, same folds, same interval, every run.
DEFAULT_SEED = 0

#: A feature missing from more than this share of observations is "missing-heavy": the protocol
#: requires the fit to be reported with and without it, because a feature absent from most rows
#: cannot carry the thesis however large its coefficient looks.
MISSING_HEAVY_RATE = 0.5

#: Two-sided 95% percentile interval.
CI_PERCENTILES = (2.5, 97.5)

#: The size-only baseline's feature set. These two are the confound the protocol names: if the
#: positive arm is simply bigger, this model already scores well and shape adds nothing.
SIZE_ONLY_FEATURES: tuple[str, ...] = ("files_touched", "changed_lines")

#: A standard deviation below this is treated as constant. Standardising by a near-zero scale
#: turns float noise into a coefficient of arbitrary size.
_MIN_SCALE = 1e-12


class FitError(ValueError):
    """The cohort cannot support a fit, or the fit itself failed. The message names which."""


# -- matrix ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Matrix:
    """A design matrix in ``feature_names`` order. ``None`` marks a feature the producer lacked."""

    feature_names: tuple[str, ...]
    rows: tuple[tuple[float | None, ...], ...]
    labels: tuple[int, ...]
    groups: tuple[str, ...]

    @property
    def n_rows(self) -> int:
        return len(self.rows)

    def missing_counts(self) -> dict[str, int]:
        """How many rows lack each feature."""
        return {
            name: sum(1 for row in self.rows if row[index] is None)
            for index, name in enumerate(self.feature_names)
        }


def build_matrix(observations: list[Any]) -> Matrix:
    """Project observations into a design matrix, keeping missing values as ``None``.

    Imputation happens after standardisation, not here: a value filled in before the mean is
    computed would drag that mean toward itself and bias the feature it belongs to.
    """
    if not observations:
        raise FitError("no observations to fit; the miner produced an empty cohort")

    rows: list[tuple[float | None, ...]] = []
    labels: list[int] = []
    groups: list[str] = []
    for observation in observations:
        vector = observation.features
        rows.append(tuple(vector[name] for name in FEATURE_NAMES))
        labels.append(int(observation.label))
        groups.append(str(observation.repo))

    return Matrix(
        feature_names=FEATURE_NAMES,
        rows=tuple(rows),
        labels=tuple(labels),
        groups=tuple(groups),
    )


def _standardisation(
    matrix: Matrix, columns: tuple[int, ...]
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Per-column mean and standard deviation over the *observed* values only.

    Computed from observed values so a missing-heavy feature is not standardised against a mean
    that is mostly its own absence.
    """
    means: list[float] = []
    scales: list[float] = []
    for column in columns:
        observed = [row[column] for row in matrix.rows if row[column] is not None]
        if not observed:
            means.append(0.0)
            scales.append(1.0)
            continue
        mean = sum(observed) / len(observed)
        variance = sum((value - mean) ** 2 for value in observed) / len(observed)
        scale = math.sqrt(variance)
        means.append(mean)
        scales.append(scale if scale > _MIN_SCALE else 1.0)
    return tuple(means), tuple(scales)


def _design(
    matrix: Matrix,
    columns: tuple[int, ...],
    means: tuple[float, ...],
    scales: tuple[float, ...],
) -> list[list[float]]:
    """Standardise ``columns``, imputing a missing value with its mean so it becomes exactly 0.

    That is the same convention ``loadlens.estimator`` scores with, so a coefficient fitted here
    means the same thing when the model is later applied to a bundle with a missing field.
    """
    design: list[list[float]] = []
    for row in matrix.rows:
        design.append(
            [
                0.0 if row[column] is None else (row[column] - means[index]) / scales[index]
                for index, column in enumerate(columns)
            ]
        )
    return design


# -- AUC -------------------------------------------------------------------------------


def _ranks(scores: list[float]) -> list[float]:
    """Average ranks, 1-based, with ties sharing their mean rank (the Mann-Whitney convention)."""
    order = sorted(range(len(scores)), key=lambda index: scores[index])
    ranks = [0.0] * len(scores)
    position = 0
    while position < len(order):
        end = position
        while end + 1 < len(order) and scores[order[end + 1]] == scores[order[position]]:
            end += 1
        average = (position + end) / 2.0 + 1.0
        for index in range(position, end + 1):
            ranks[order[index]] = average
        position = end + 1
    return ranks


def auc(labels: list[int], scores: list[float]) -> float:
    """Area under the ROC curve, by the rank-sum identity.

    Computed directly rather than through ``sklearn.metrics`` so the metric is available even
    when the ``fit`` extra is absent, and so a tie is handled the same way on every run.
    """
    if len(labels) != len(scores):
        raise FitError(f"labels and scores differ in length: {len(labels)} vs {len(scores)}")
    positives = sum(1 for label in labels if label == 1)
    negatives = len(labels) - positives
    if positives == 0 or negatives == 0:
        raise FitError(
            "AUC is undefined when one class is absent: "
            f"{positives} positive(s), {negatives} negative(s)"
        )
    ranks = _ranks(scores)
    positive_rank_sum = sum(rank for rank, label in zip(ranks, labels, strict=True) if label == 1)
    return (positive_rank_sum - positives * (positives + 1) / 2.0) / (positives * negatives)


def _percentile(sorted_values: list[float], fraction: float) -> float:
    """Linear-interpolated percentile of an already sorted list."""
    if not sorted_values:
        raise FitError("cannot take a percentile of an empty sample")
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    weight = position - lower
    return sorted_values[lower] * (1.0 - weight) + sorted_values[upper] * weight


# -- cross-validation ------------------------------------------------------------------


def _fold_of_row(groups: list[str], n_splits: int) -> tuple[list[int], int]:
    """Assign each row a fold index, keeping every repo's rows in exactly one fold.

    Repos are visited in sorted order and dealt round-robin, which balances fold sizes without
    ever splitting a repo across two folds — the leak grouped CV exists to prevent. Written out
    rather than imported so the assignment is reproducible from the cohort alone.
    """
    unique = sorted(set(groups))
    if len(unique) < 2:
        raise FitError(
            f"grouped cross-validation needs at least 2 repositories, got {len(unique)}"
        )
    n_splits = max(2, min(n_splits, len(unique)))
    assignment = {repo: index % n_splits for index, repo in enumerate(unique)}
    return [assignment[group] for group in groups], n_splits


def _fit_logistic(design: list[list[float]], labels: list[int]) -> Any:
    """Fit the protocol's classifier. Lazy import so the module loads without the ``fit`` extra."""
    try:
        from sklearn.linear_model import LogisticRegression
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise FitError(
            "scikit-learn is required to fit; install it with `pip install -e '.[fit]'`"
        ) from exc
    # ``penalty`` is deprecated from scikit-learn 1.8; the default is already L2 (``l1_ratio=0``),
    # so leaving it unset keeps the protocol's L2 model without the FutureWarning.
    model = LogisticRegression(class_weight="balanced", max_iter=1000)
    model.fit(design, labels)
    return model


def _out_of_fold(
    design: list[list[float]],
    labels: list[int],
    fold_of_row: list[int],
    n_splits: int,
) -> list[float] | None:
    """Out-of-fold scores for every row, or ``None`` when a fold could not be fitted.

    A fold whose training half carries only one class cannot fit a classifier at all; that is a
    property of the cohort, not a bug, so it is reported rather than silently scored as 0.5.
    """
    scores = [0.0] * len(design)
    for fold in range(n_splits):
        train = [index for index, assigned in enumerate(fold_of_row) if assigned != fold]
        test = [index for index, assigned in enumerate(fold_of_row) if assigned == fold]
        if not test:
            continue
        if len({labels[index] for index in train}) < 2:
            logger.warning("fold %d has one class in training; held-out AUC is unavailable", fold)
            return None
        model = _fit_logistic(
            [design[index] for index in train], [labels[index] for index in train]
        )
        predicted = model.predict_proba([design[index] for index in test])[:, 1]
        for index, probability in zip(test, predicted, strict=True):
            scores[index] = float(probability)
    return scores


def _bootstrap_ci(
    labels: list[int],
    scores: list[float],
    groups: list[str],
    *,
    seed: int,
    resamples: int,
) -> tuple[float, float]:
    """Percentile interval from resampling *repos* with replacement.

    Resampling commits would treat sibling commits as independent and shrink the interval to a
    width that cannot separate 0.60 from 0.70. Repos are the independent unit, so they are what
    gets resampled.
    """
    by_repo: dict[str, list[int]] = {}
    for index, repo in enumerate(groups):
        by_repo.setdefault(repo, []).append(index)

    unique = sorted(by_repo)
    rng = random.Random(seed)
    draws: list[float] = []
    for _ in range(resamples):
        sample: list[int] = []
        for _ in range(len(unique)):
            sample.extend(by_repo[rng.choice(unique)])
        sample_labels = [labels[index] for index in sample]
        if len(set(sample_labels)) < 2:
            continue
        draws.append(auc(sample_labels, [scores[index] for index in sample]))

    if not draws:
        return (float("nan"), float("nan"))
    draws.sort()
    low, high = CI_PERCENTILES
    return (_percentile(draws, low / 100.0), _percentile(draws, high / 100.0))


# -- results ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MissingnessRow:
    """One feature's absence rate across the cohort. Reported, never imputed here."""

    feature: str
    missing: int
    total: int

    @property
    def rate(self) -> float:
        """Share of observations lacking this feature, 0–1."""
        return 0.0 if self.total == 0 else self.missing / self.total


@dataclass(frozen=True)
class ModelFit:
    """One fitted model and its held-out performance."""

    name: str
    feature_names: tuple[str, ...]
    coefficients: tuple[float, ...]
    intercept: float
    mean: tuple[float, ...]
    scale: tuple[float, ...]
    held_out_auc: float
    ci_low: float
    ci_high: float
    observations: int
    positives: int
    negatives: int

    def coefficient_of(self, feature: str) -> float | None:
        """The fitted coefficient for ``feature``, or ``None`` when the model omitted it."""
        if feature not in self.feature_names:
            return None
        return self.coefficients[self.feature_names.index(feature)]


@dataclass(frozen=True)
class FitResult:
    """Everything Stage 1 measured, ready for the report to render."""

    cohort_unit: str
    window_days: int
    observations: int
    positives: int
    negatives: int
    repos: tuple[str, ...]
    full: ModelFit
    reduced: ModelFit | None
    size_only: ModelFit
    missingness: tuple[MissingnessRow, ...]
    dropped_features: tuple[str, ...]
    folds: int
    seed: int

    @property
    def repo_count(self) -> int:
        return len(self.repos)

    @property
    def delta_over_size(self) -> float:
        """Full-model AUC minus size-only AUC. Negative means shape added nothing."""
        return self.full.held_out_auc - self.size_only.held_out_auc


def _model_fit(
    name: str,
    matrix: Matrix,
    columns: tuple[int, ...],
    *,
    folds: int,
    seed: int,
    resamples: int,
) -> ModelFit:
    """Standardise, cross-validate, bootstrap, and refit on everything for the coefficients."""
    labels = list(matrix.labels)
    groups = list(matrix.groups)
    means, scales = _standardisation(matrix, columns)
    design = _design(matrix, columns, means, scales)
    fold_of_row, n_splits = _fold_of_row(groups, folds)

    scores = _out_of_fold(design, labels, fold_of_row, n_splits)
    if scores is None:
        raise FitError(
            f"{name}: a training fold carried only one class, so no held-out AUC exists. "
            "The cohort is too small or too imbalanced for grouped cross-validation."
        )

    held_out = auc(labels, scores)
    ci_low, ci_high = _bootstrap_ci(labels, scores, groups, seed=seed, resamples=resamples)

    model = _fit_logistic(design, labels)
    coefficients = tuple(float(value) for value in model.coef_[0])
    intercept = float(model.intercept_[0])

    return ModelFit(
        name=name,
        feature_names=tuple(matrix.feature_names[column] for column in columns),
        coefficients=coefficients,
        intercept=intercept,
        mean=means,
        scale=scales,
        held_out_auc=held_out,
        ci_low=ci_low,
        ci_high=ci_high,
        observations=len(labels),
        positives=sum(1 for label in labels if label == 1),
        negatives=sum(1 for label in labels if label != 1),
    )


def _check_cohort(matrix: Matrix) -> None:
    """Refuse a cohort that cannot support a readable fit, naming every failed threshold."""
    positives = sum(1 for label in matrix.labels if label == 1)
    negatives = matrix.n_rows - positives
    repos = len(set(matrix.groups))

    failures: list[str] = []
    if positives < MIN_POSITIVES:
        failures.append(f"{positives} positive(s) < {MIN_POSITIVES} required")
    if repos < MIN_REPOS:
        failures.append(f"{repos} repo(s) < {MIN_REPOS} required")
    if negatives == 0:
        failures.append("no negatives; the matched control arm is empty")
    if failures:
        raise FitError(
            "refusing to fit: " + "; ".join(failures) + ". A fit below these thresholds would "
            "produce a number with an interval too wide to separate the protocol's 0.60 stop "
            "line from its 0.70 clear line, so it would be read as a result it is not."
        )


def fit(
    observations: list[Any],
    *,
    window_days: int = 30,
    folds: int = DEFAULT_FOLDS,
    seed: int = DEFAULT_SEED,
    resamples: int = DEFAULT_BOOTSTRAP,
    missing_heavy_rate: float = MISSING_HEAVY_RATE,
) -> FitResult:
    """Fit the full model, the missing-heavy-reduced model, and the size-only baseline.

    Raises :class:`FitError` when the cohort is below the pre-registered thresholds or when a
    fold cannot be fitted. ``observations`` are read, never modified.
    """
    matrix = build_matrix(observations)
    _check_cohort(matrix)

    counts = matrix.missing_counts()
    missingness = tuple(
        MissingnessRow(feature=name, missing=counts[name], total=matrix.n_rows)
        for name in matrix.feature_names
    )
    dropped = tuple(
        name for name in matrix.feature_names if counts[name] / matrix.n_rows > missing_heavy_rate
    )
    kept = tuple(
        index for index, name in enumerate(matrix.feature_names) if name not in dropped
    )
    size_columns = tuple(
        index for index, name in enumerate(matrix.feature_names) if name in SIZE_ONLY_FEATURES
    )
    if not kept:
        raise FitError(
            "every feature is missing for more than "
            f"{missing_heavy_rate:.0%} of the cohort; nothing is left to fit"
        )

    all_columns = tuple(range(len(matrix.feature_names)))
    full = _model_fit("full", matrix, all_columns, folds=folds, seed=seed, resamples=resamples)
    reduced = (
        _model_fit("reduced", matrix, kept, folds=folds, seed=seed, resamples=resamples)
        if dropped and kept != all_columns
        else None
    )
    size_only = _model_fit(
        "size-only", matrix, size_columns, folds=folds, seed=seed, resamples=resamples
    )

    logger.info(
        "fitted %d observation(s) across %d repo(s): full AUC %.4f [%.4f, %.4f], "
        "size-only AUC %.4f",
        matrix.n_rows,
        len(set(matrix.groups)),
        full.held_out_auc,
        full.ci_low,
        full.ci_high,
        size_only.held_out_auc,
    )

    return FitResult(
        cohort_unit="commit",
        window_days=window_days,
        observations=matrix.n_rows,
        positives=full.positives,
        negatives=full.negatives,
        repos=tuple(sorted(set(matrix.groups))),
        full=full,
        reduced=reduced,
        size_only=size_only,
        missingness=missingness,
        dropped_features=dropped,
        folds=max(2, min(folds, len(set(matrix.groups)))),
        seed=seed,
    )
