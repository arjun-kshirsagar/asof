"""Performance statistics and the uncertainty around them.

Everything takes daily simple returns (a list or array). Annualization uses 252 days.

* sharpe, cagr, max_drawdown: the usual definitions; Sharpe uses ddof=1.
* paired_block_bootstrap: CI for any statistic of two return series measured over the
  same days (e.g. PIT vs NAIVE runs of one spec). Both series are resampled with the
  same circular blocks, which keeps their cross-correlation and short-range
  autocorrelation. Percentile intervals.
* deflated_sharpe: Bailey & Lopez de Prado (2014). The probability that the true
  Sharpe exceeds what the best of N trials would show by luck, given skew and kurtosis.
  Used by Experiment 4 (strategy iteration).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist
from typing import Callable, Sequence

import numpy as np

DAYS = 252
EULER_GAMMA = 0.5772156649015329
_N = NormalDist()


def _arr(r: Sequence[float]) -> np.ndarray:
    a = np.asarray(r, dtype=float)
    if a.ndim != 1 or len(a) < 2:
        raise ValueError("need a 1-d series of at least 2 returns")
    return a


def sharpe(r: Sequence[float], *, rf_daily: float = 0.0, annualize: bool = True) -> float:
    a = _arr(r) - rf_daily
    sd = a.std(ddof=1)
    if sd == 0:
        return math.nan
    s = a.mean() / sd
    return float(s * math.sqrt(DAYS)) if annualize else float(s)


def cagr(r: Sequence[float]) -> float:
    a = _arr(r)
    growth = float(np.prod(1 + a))
    return growth ** (DAYS / len(a)) - 1 if growth > 0 else -1.0


def max_drawdown(r: Sequence[float]) -> float:
    """Largest peak-to-trough fall of the equity curve, as a negative fraction."""
    equity = np.concatenate([[1.0], np.cumprod(1 + _arr(r))])
    peaks = np.maximum.accumulate(equity)
    return float((equity / peaks - 1).min())


def skew_kurtosis(r: Sequence[float]) -> tuple[float, float]:
    """Sample skewness and (non-excess) kurtosis; a normal distribution gives (0, 3)."""
    a = _arr(r)
    z = (a - a.mean()) / a.std(ddof=0)
    return float((z**3).mean()), float((z**4).mean())


@dataclass(frozen=True, slots=True)
class Interval:
    estimate: float
    lo: float
    hi: float
    level: float
    share_below_zero: float  # share of bootstrap draws <= 0: a one-sided p-value for "> 0"
    n_boot: int
    block: int

    def excludes_zero(self) -> bool:
        return self.lo > 0 or self.hi < 0


def default_block(n: int) -> int:
    return max(1, round(n ** (1 / 3)))


def paired_block_bootstrap(
    a: Sequence[float],
    b: Sequence[float],
    stat: Callable[[np.ndarray, np.ndarray], float],
    *,
    n_boot: int = 2000,
    block: int | None = None,
    level: float = 0.95,
    seed: int = 0,
) -> Interval:
    """Percentile CI for stat(a, b), e.g. lambda a, b: cagr(a) - cagr(b)."""
    x, y = _arr(a), _arr(b)
    if len(x) != len(y):
        raise ValueError("paired series must have the same length (same days)")
    n = len(x)
    block = block or default_block(n)
    rng = np.random.default_rng(seed)
    n_blocks = math.ceil(n / block)
    offsets = np.arange(block)
    draws = np.empty(n_boot)
    for i in range(n_boot):
        starts = rng.integers(0, n, n_blocks)
        idx = ((starts[:, None] + offsets[None, :]) % n).ravel()[:n]
        draws[i] = stat(x[idx], y[idx])
    alpha = (1 - level) / 2
    lo, hi = np.quantile(draws, [alpha, 1 - alpha])
    return Interval(float(stat(x, y)), float(lo), float(hi), level,
                    float((draws <= 0).mean()), n_boot, block)


def expected_max_sharpe(n_trials: int, sr_variance: float) -> float:
    """Expected maximum of n_trials Sharpe estimates whose true value is 0 and whose
    variance across trials is sr_variance (same units as the Sharpe ratios)."""
    if n_trials < 2:
        return 0.0
    z1 = _N.inv_cdf(1 - 1 / n_trials)
    z2 = _N.inv_cdf(1 - 1 / (n_trials * math.e))
    return math.sqrt(sr_variance) * ((1 - EULER_GAMMA) * z1 + EULER_GAMMA * z2)


def probabilistic_sharpe(sr: float, sr_benchmark: float, n_obs: int, skew: float, kurt: float) -> float:
    """P(true SR > sr_benchmark). sr and sr_benchmark are per-period (not annualized)."""
    denom = 1 - skew * sr + (kurt - 1) / 4 * sr**2
    if denom <= 0:
        return math.nan
    return _N.cdf((sr - sr_benchmark) * math.sqrt(n_obs - 1) / math.sqrt(denom))


def deflated_sharpe(r: Sequence[float], trial_sharpes: Sequence[float]) -> float:
    """Deflated Sharpe ratio of the chosen strategy's daily returns `r`, given the
    per-period Sharpe ratios of all N trials tried (including the chosen one)."""
    a = _arr(r)
    srs = np.asarray(trial_sharpes, dtype=float)
    sr_star = expected_max_sharpe(len(srs), float(srs.var(ddof=1)) if len(srs) > 1 else 0.0)
    skew, kurt = skew_kurtosis(a)
    return probabilistic_sharpe(sharpe(a, annualize=False), sr_star, len(a), skew, kurt)


def summary(r: Sequence[float]) -> dict[str, float]:
    a = _arr(r)
    return {"cagr": cagr(a), "sharpe": sharpe(a), "vol": float(a.std(ddof=1) * math.sqrt(DAYS)),
            "max_drawdown": max_drawdown(a), "days": float(len(a))}


def paired_returns(equity_a: Sequence[tuple], equity_b: Sequence[tuple]) -> tuple[np.ndarray, np.ndarray]:
    """Daily returns of two equity curves [(date, value), ...] over the days both have."""
    a, b = dict(equity_a), dict(equity_b)
    days = sorted(set(a) & set(b))
    if len(days) < 3:
        raise ValueError("equity curves share fewer than 3 days")
    va = np.array([a[d] for d in days], dtype=float)
    vb = np.array([b[d] for d in days], dtype=float)
    return va[1:] / va[:-1] - 1, vb[1:] / vb[:-1] - 1
