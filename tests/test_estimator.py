"""Tests for ``loadlens.estimator`` — sigmoid output, stored standardisation, and refusals.

The estimator has one job and three ways to fail it: score outside ``[0, 1]``, standardise with
something other than the stored mean and scale, or proceed when the model is absent or was
fitted on a different feature set. Each of those gets a test here, and exact logits are
asserted so a silent change to the arithmetic cannot pass.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from loadlens.estimator import CoefficientError, Coefficients, EstimationResult, estimate
from loadlens.schema import Bundle, CaptureBytes, ChangedLines, MissingMask

pytestmark = pytest.mark.unit

FULL_FEATURES = (
    "hunks",
    "capture_density",
    "failure_classes_present",
    "unverified_claims",
    "order_entropy",
    "files_touched",
    "changed_lines",
)


def model(
    *,
    features: tuple[str, ...] = ("hunks", "files_touched"),
    coefficients: tuple[float, ...] = (0.5, -0.25),
    intercept: float = 0.1,
    mean: tuple[float, ...] = (4.0, 3.0),
    scale: tuple[float, ...] = (2.0, 1.0),
    tau_low: float | None = None,
    tau_high: float | None = None,
    version: str = "test-v1",
) -> Coefficients:
    """A two-feature model whose arithmetic is small enough to check by hand."""
    return Coefficients(
        features=features,
        coefficients=coefficients,
        intercept=intercept,
        mean=mean,
        scale=scale,
        tau_low=tau_low,
        tau_high=tau_high,
        version=version,
    )


# -- the arithmetic ----------------------------------------------------------------------


def test_estimate_returns_exact_logit(bundle: Bundle) -> None:
    """hunks 5 -> (5-4)/2 = 0.5; files_touched 3 -> (3-3)/1 = 0.0; logit = 0.1 + 0.25 = 0.35."""
    result = estimate(bundle, model())

    assert result.logit == pytest.approx(0.35, rel=1e-12)
    assert result.load == pytest.approx(1.0 / (1.0 + math.exp(-0.35)), rel=1e-12)


def test_estimate_load_is_a_probability(bundle: Bundle) -> None:
    result = estimate(bundle, model())

    assert 0.0 <= result.load <= 1.0


def test_estimate_uses_stored_mean_and_scale_not_recomputed() -> None:
    """A bundle sitting exactly on the stored mean standardises to zero and moves nothing.

    This is the test that catches a fit and a score disagreeing about standardisation, which is
    how a linear model becomes quietly wrong rather than loudly broken.
    """
    on_mean = Bundle(bundle_id="on-mean", produced_by="custom", hunks=4, files_touched=3)

    result = estimate(on_mean, model())

    assert result.logit == pytest.approx(0.1, rel=1e-12)


def test_estimate_shifts_with_the_stored_scale(bundle: Bundle) -> None:
    """Widening the stored scale shrinks the standardised term and its contribution."""
    wide = model(scale=(4.0, 1.0))

    result = estimate(bundle, wide)

    # hunks standardises to (5-4)/4 = 0.25, so logit = 0.1 + 0.5*0.25 = 0.225
    assert result.logit == pytest.approx(0.225, rel=1e-12)


def test_estimate_handles_a_huge_logit_without_overflow() -> None:
    """A logit past the clamp is already 0 or 1; it must not raise ``OverflowError``."""
    extreme = model(coefficients=(1e6, 0.0), intercept=0.0, mean=(0.0, 0.0), scale=(1.0, 1.0))
    bundle = Bundle(bundle_id="huge", produced_by="custom", hunks=1000, files_touched=3)

    result = estimate(bundle, extreme)

    assert result.load == pytest.approx(1.0)
    assert math.isfinite(result.logit)


def test_estimate_carries_thresholds_from_the_file(bundle: Bundle) -> None:
    result = estimate(bundle, model(tau_low=0.3, tau_high=0.7))

    assert result.tau_low == 0.3
    assert result.tau_high == 0.7
    assert result.calibrated is True


def test_estimate_uncalibrated_when_thresholds_null(bundle: Bundle) -> None:
    result = estimate(bundle, model())

    assert result.calibrated is False
    assert result.tau_low is None
    assert result.tau_high is None


def test_estimate_carries_version(bundle: Bundle) -> None:
    result = estimate(bundle, model(version="stage1-2026-03-01"))

    assert result.coefficients_version == "stage1-2026-03-01"


# -- imputation --------------------------------------------------------------------------


def test_estimate_names_imputed_features(bundle: Bundle) -> None:
    """A missing feature is imputed with the stored mean and reported, never hidden."""
    bundle.capture_bytes = None
    bundle.missing_mask.capture_bytes = True
    full = model(
        features=("hunks", "capture_density"),
        coefficients=(0.5, 0.5),
        intercept=0.0,
        mean=(4.0, 100.0),
        scale=(2.0, 50.0),
    )

    result = estimate(bundle, full)

    assert result.imputed == ["capture_density"]
    # Imputed at the mean, so it standardises to zero: only hunks contributes.
    assert result.logit == pytest.approx(0.25, rel=1e-12)


def test_estimate_reports_no_imputation_when_complete(bundle: Bundle) -> None:
    assert estimate(bundle, model()).imputed == []


def test_estimate_result_render_names_imputed_features(bundle: Bundle) -> None:
    bundle.capture_bytes = None
    bundle.missing_mask.capture_bytes = True
    full = model(
        features=("hunks", "capture_density"),
        coefficients=(0.5, 0.5),
        mean=(4.0, 100.0),
        scale=(2.0, 50.0),
    )

    rendered = estimate(bundle, full).render()

    assert "capture_density" in rendered
    assert "imputed" in rendered
    assert "uncalibrated" in rendered


def test_estimation_result_render_shows_thresholds(bundle: Bundle) -> None:
    rendered = estimate(bundle, model(tau_low=0.3, tau_high=0.7)).render()

    assert "tau_low=0.300000" in rendered
    assert "tau_high=0.700000" in rendered


# -- refusals ----------------------------------------------------------------------------


def test_estimate_refuses_missing_coefficient_file(bundle: Bundle, tmp_path: Path) -> None:
    with pytest.raises(CoefficientError, match="no coefficient file"):
        estimate(bundle, tmp_path / "absent.json")


def test_estimate_refuses_feature_list_mismatch(bundle: Bundle) -> None:
    """A file fitted on two features cannot be asked to score one, or three."""
    with pytest.raises(CoefficientError, match="feature list mismatch"):
        estimate(bundle, model(), names=["hunks"])


def test_estimate_refuses_unknown_feature_name(bundle: Bundle) -> None:
    with pytest.raises(CoefficientError, match="unknown features"):
        estimate(bundle, model(), names=["vibes"])


def test_estimate_accepts_matching_names_explicitly(bundle: Bundle) -> None:
    result = estimate(bundle, model(), names=["hunks", "files_touched"])

    assert result.logit == pytest.approx(0.35, rel=1e-12)


# -- the coefficient file ----------------------------------------------------------------


def test_coefficients_round_trip_through_json(tmp_path: Path) -> None:
    original = model(tau_low=0.3, tau_high=0.7)
    path = tmp_path / "coeffs.json"

    original.to_path(path)
    reloaded = Coefficients.from_path(path)

    assert reloaded == original


def test_coefficients_from_path_rejects_invalid_json(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(CoefficientError, match="not valid JSON"):
        Coefficients.from_path(path)


def test_coefficients_from_path_rejects_non_object(tmp_path: Path) -> None:
    path = tmp_path / "list.json"
    path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")

    with pytest.raises(CoefficientError, match="must contain a JSON object"):
        Coefficients.from_path(path)


def test_coefficients_requires_features_and_coefficients() -> None:
    with pytest.raises(CoefficientError, match="both 'features' and 'coefficients'"):
        Coefficients.from_json({"features": ["hunks"]})


def test_coefficients_rejects_empty_feature_list() -> None:
    with pytest.raises(CoefficientError, match="no features"):
        Coefficients(features=(), coefficients=())


def test_coefficients_rejects_duplicate_feature() -> None:
    with pytest.raises(CoefficientError, match="repeats a feature name"):
        Coefficients(features=("hunks", "hunks"), coefficients=(0.1, 0.2))


def test_coefficients_rejects_unknown_feature() -> None:
    with pytest.raises(CoefficientError, match="unknown features"):
        Coefficients(features=("vibes",), coefficients=(0.1,))


def test_coefficients_rejects_length_mismatch() -> None:
    with pytest.raises(CoefficientError, match="same length as features"):
        Coefficients(features=("hunks", "files_touched"), coefficients=(0.5,))


def test_coefficients_rejects_non_positive_scale() -> None:
    with pytest.raises(CoefficientError, match="must be positive"):
        Coefficients(features=("hunks",), coefficients=(0.5,), mean=(0.0,), scale=(0.0,))


def test_coefficients_rejects_one_sided_threshold() -> None:
    with pytest.raises(CoefficientError, match="both be set or both be null"):
        Coefficients(features=("hunks",), coefficients=(0.5,), tau_low=0.3)


def test_coefficients_rejects_inverted_thresholds() -> None:
    with pytest.raises(CoefficientError, match="tau_low must be below tau_high"):
        Coefficients(features=("hunks",), coefficients=(0.5,), tau_low=0.8, tau_high=0.2)


def test_coefficients_rejects_threshold_outside_probability_range() -> None:
    with pytest.raises(CoefficientError, match="probability in"):
        Coefficients(features=("hunks",), coefficients=(0.5,), tau_low=0.3, tau_high=1.4)


def test_coefficients_defaults_mean_zero_and_scale_one() -> None:
    """A file without standardisation scores raw values: the identity standardisation."""
    coeffs = Coefficients.from_json({"features": ["hunks"], "coefficients": [1.0]})

    assert coeffs.mean == (0.0,)
    assert coeffs.scale == (1.0,)


def test_estimate_accepts_a_path(bundle: Bundle, tmp_path: Path) -> None:
    path = tmp_path / "coeffs.json"
    model().to_path(path)

    result = estimate(bundle, path)

    assert result.logit == pytest.approx(0.35, rel=1e-12)


def test_estimate_does_not_mutate_bundle(bundle: Bundle) -> None:
    before = bundle.to_json()

    estimate(bundle, model())

    assert bundle.to_json() == before


def test_estimate_returns_estimation_result(bundle: Bundle) -> None:
    assert isinstance(estimate(bundle, model()), EstimationResult)


# -- a git-only bundle, the real Stage 1 shape -------------------------------------------


def test_estimate_imputes_the_features_git_cannot_see() -> None:
    """The git-hook adapter's honest bundle: three features missing, all imputed and named."""
    git_only = Bundle(
        bundle_id="git-only",
        produced_by="git-hook",
        files_touched=2,
        hunks=3,
        changed_lines=ChangedLines.of(10, 4),
        capture_bytes=None,
        failure_classes=None,
        unverified_claims=None,
        missing_mask=MissingMask(
            capture_bytes=True,
            failure_classes=True,
            unverified_claims=True,
        ),
    )
    full = Coefficients(
        features=FULL_FEATURES,
        coefficients=(0.4, -0.1, 0.6, 0.8, 0.05, 0.3, 0.2),
        intercept=-1.2,
        mean=(4.0, 200.0, 1.0, 2.0, 0.5, 3.0, 150.0),
        scale=(2.0, 100.0, 1.0, 1.5, 0.3, 2.0, 100.0),
    )

    result = estimate(git_only, full)

    assert set(result.imputed) == {
        "capture_density",
        "failure_classes_present",
        "unverified_claims",
    }
    assert 0.0 <= result.load <= 1.0


def test_estimate_parses_a_bundle_built_from_json() -> None:
    """A bundle parsed from JSON scores identically to one built in code."""
    raw = {
        "bundle_id": "b",
        "produced_by": "custom",
        "hunks": 5,
        "files_touched": 3,
        "capture_bytes": CaptureBytes.of(10, 20).to_json(),
    }

    result = estimate(Bundle.from_json(raw), model())

    assert result.logit == pytest.approx(0.35, rel=1e-12)
