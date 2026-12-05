import math

import numpy as np
import pytest

from core.stats import (DAYS, cagr, deflated_sharpe, expected_max_sharpe, max_drawdown,
                        paired_block_bootstrap, probabilistic_sharpe, sharpe, skew_kurtosis)


def test_sharpe_hand_computed():
    r = [0.01, -0.01, 0.02, 0.0]          # mean 0.005, sd (ddof=1) = sqrt(0.00025/... ) computed below
    mean = 0.005
    sd = math.sqrt(sum((x - mean) ** 2 for x in r) / 3)
    assert sharpe(r, annualize=False) == pytest.approx(mean / sd)
    assert sharpe(r) == pytest.approx(mean / sd * math.sqrt(DAYS))
    assert math.isnan(sharpe([0.01, 0.01]))


def test_max_drawdown_hand_computed():
    # equity 1 -> 1.1 -> 0.88 -> 0.968 -> 1.1616: worst fall is 1.1 -> 0.88 = -20%
    assert max_drawdown([0.10, -0.20, 0.10, 0.20]) == pytest.approx(-0.20)
    assert max_drawdown([0.01, 0.02]) == 0.0


def test_cagr():
    assert cagr([0.0] * 251 + [0.10]) == pytest.approx(0.10)   # +10% over exactly one year
    assert cagr([-1.0, 0.5]) == -1.0


def test_skew_kurtosis_of_normal():
    x = np.random.default_rng(1).normal(size=200_000)
    s, k = skew_kurtosis(x)
    assert abs(s) < 0.02 and k == pytest.approx(3, abs=0.05)


def test_bootstrap_identical_and_shifted_series():
    rng = np.random.default_rng(2)
    a = rng.normal(0.0005, 0.01, 1000)
    ci = paired_block_bootstrap(a, a, lambda x, y: x.mean() - y.mean(), n_boot=300)
    assert (ci.estimate, ci.lo, ci.hi) == (0.0, 0.0, 0.0)
    # b = a + c every day: the paired difference has no noise at all.
    ci = paired_block_bootstrap(a + 0.001, a, lambda x, y: (x.mean() - y.mean()) * DAYS, n_boot=300)
    assert ci.lo == pytest.approx(0.252) and ci.hi == pytest.approx(0.252) and ci.excludes_zero()


def test_bootstrap_coverage_close_to_nominal():
    # Independent normal pairs with a known mean difference: the 90% CI should cover it ~90%.
    rng = np.random.default_rng(3)
    true_diff, covered, reps = 0.0004, 0, 200
    for i in range(reps):
        a = rng.normal(0.0004, 0.01, 500)
        b = rng.normal(0.0, 0.01, 500)
        ci = paired_block_bootstrap(a, b, lambda x, y: x.mean() - y.mean(), n_boot=400, level=0.9, seed=i)
        covered += ci.lo <= true_diff <= ci.hi
    assert 0.83 <= covered / reps <= 0.96


def test_bootstrap_rejects_unpaired():
    with pytest.raises(ValueError):
        paired_block_bootstrap([0.1, 0.2, 0.3], [0.1, 0.2], lambda x, y: 0.0)


@pytest.mark.parametrize("n", [10, 100, 1000])
def test_expected_max_sharpe_matches_simulation(n):
    # Max of n draws from N(0, v): the formula is an approximation, good to a few percent.
    v = 0.04
    sims = np.random.default_rng(n).normal(0, math.sqrt(v), (4000, n)).max(axis=1).mean()
    assert expected_max_sharpe(n, v) == pytest.approx(sims, rel=0.05)


def test_probabilistic_sharpe_normal_case():
    # skew 0, kurtosis 3: z = (SR - SR*) sqrt(T-1) / sqrt(1 + SR^2 / 2)
    sr, t = 0.1, 101
    z = 0.1 * 10 / math.sqrt(1 + 0.01 / 2)
    assert probabilistic_sharpe(sr, 0.0, t, 0.0, 3.0) == pytest.approx(0.5 * (1 + math.erf(z / math.sqrt(2))))
    assert probabilistic_sharpe(0.0, 0.0, t, 0.0, 3.0) == pytest.approx(0.5)


def test_deflated_sharpe_falls_with_more_trials():
    rng = np.random.default_rng(4)
    r = rng.normal(0.0006, 0.01, 1260)                # a decent strategy, 5 years
    trials = list(rng.normal(0.0, 0.03, 200))          # per-period Sharpes of other tries
    one = deflated_sharpe(r, trials[:1] + [sharpe(r, annualize=False)])
    many = deflated_sharpe(r, trials + [sharpe(r, annualize=False)])
    assert many < one
    assert 0 <= many <= 1 and 0 <= one <= 1


def test_paired_returns_aligns_on_common_days():
    from datetime import date
    from core.stats import paired_returns
    d = [date(2024, 1, i) for i in (2, 3, 4, 5)]
    a = [(d[0], 100), (d[1], 110), (d[2], 99), (d[3], 99)]
    b = [(d[1], 50), (d[2], 55), (d[3], 66)]
    ra, rb = paired_returns(a, b)
    assert list(ra) == pytest.approx([-0.1, 0.0]) and list(rb) == pytest.approx([0.1, 0.2])
