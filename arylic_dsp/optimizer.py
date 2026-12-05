"""Multi-stage biquad EQ optimizer: splits arbitrary L/R APO filters across Main + Left + Right EQ (up to 20 bands/ch)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

try:
    from scipy.optimize import least_squares as _scipy_least_squares
except ImportError:
    _scipy_least_squares = None

from .protocol import EqFilter, EqState

FS = 48000.0
DEFAULT_FREQS = np.geomspace(20.0, 20000.0, 260)


def biquad_response_db_vec(
    ftype: str,
    fc: float,
    q: float,
    gain_db: float,
    freqs: np.ndarray,
    fs: float = FS,
) -> np.ndarray:
    """Vectorized RBJ Audio EQ Cookbook magnitude response in dB."""
    fc = float(np.clip(fc, 10.0, fs / 2.0 - 10.0))
    q = float(np.clip(q, 0.05, 30.0))
    gain_db = float(np.clip(gain_db, -24.0, 24.0))
    ftype = ftype.upper()

    w0 = 2.0 * math.pi * fc / fs
    cosw = math.cos(w0)
    sinw = math.sin(w0)
    a_amp = 10.0 ** (gain_db / 40.0)
    alpha = sinw / (2.0 * q)

    if ftype == "PK":
        b0, b1, b2 = 1.0 + alpha * a_amp, -2.0 * cosw, 1.0 - alpha * a_amp
        a0, a1, a2 = 1.0 + alpha / a_amp, -2.0 * cosw, 1.0 - alpha / a_amp
    elif ftype == "LS":
        sq = 2.0 * math.sqrt(a_amp) * alpha
        b0 = a_amp * ((a_amp + 1.0) - (a_amp - 1.0) * cosw + sq)
        b1 = 2.0 * a_amp * ((a_amp - 1.0) - (a_amp + 1.0) * cosw)
        b2 = a_amp * ((a_amp + 1.0) - (a_amp - 1.0) * cosw - sq)
        a0 = (a_amp + 1.0) + (a_amp - 1.0) * cosw + sq
        a1 = -2.0 * ((a_amp - 1.0) + (a_amp + 1.0) * cosw)
        a2 = (a_amp + 1.0) + (a_amp - 1.0) * cosw - sq
    elif ftype == "HS":
        sq = 2.0 * math.sqrt(a_amp) * alpha
        b0 = a_amp * ((a_amp + 1.0) + (a_amp - 1.0) * cosw + sq)
        b1 = -2.0 * a_amp * ((a_amp - 1.0) + (a_amp + 1.0) * cosw)
        b2 = a_amp * ((a_amp + 1.0) + (a_amp - 1.0) * cosw - sq)
        a0 = (a_amp + 1.0) - (a_amp - 1.0) * cosw + sq
        a1 = 2.0 * ((a_amp - 1.0) - (a_amp + 1.0) * cosw)
        a2 = (a_amp + 1.0) - (a_amp - 1.0) * cosw - sq
    elif ftype == "LP":
        b0, b1, b2 = (1.0 - cosw) / 2.0, 1.0 - cosw, (1.0 - cosw) / 2.0
        a0, a1, a2 = 1.0 + alpha, -2.0 * cosw, 1.0 - alpha
    elif ftype == "HP":
        b0, b1, b2 = (1.0 + cosw) / 2.0, -(1.0 + cosw), (1.0 + cosw) / 2.0
        a0, a1, a2 = 1.0 + alpha, -2.0 * cosw, 1.0 - alpha
    elif ftype == "BP":
        b0, b1, b2 = alpha, 0.0, -alpha
        a0, a1, a2 = 1.0 + alpha, -2.0 * cosw, 1.0 - alpha
    elif ftype == "NH":
        b0, b1, b2 = 1.0, -2.0 * cosw, 1.0
        a0, a1, a2 = 1.0 + alpha, -2.0 * cosw, 1.0 - alpha
    else:
        return np.zeros_like(freqs, dtype=np.float64)

    w = 2.0 * math.pi * freqs / fs
    cw = np.cos(w)
    sw = np.sin(w)
    c2w = np.cos(2.0 * w)
    s2w = np.sin(2.0 * w)

    num_re = (b0 + b1 * cw + b2 * c2w) / a0
    num_im = -(b1 * sw + b2 * s2w) / a0
    den_re = (a0 + a1 * cw + a2 * c2w) / a0
    den_im = -(a1 * sw + a2 * s2w) / a0

    mag2 = (num_re * num_re + num_im * num_im) / np.maximum(1e-18, den_re * den_re + den_im * den_im)
    return 10.0 * np.log10(np.maximum(1e-12, mag2))


def eval_filter_list_db(
    filters: list[EqFilter],
    preamp_db: float,
    freqs: np.ndarray,
    fs: float = FS,
) -> np.ndarray:
    total = np.full_like(freqs, float(preamp_db), dtype=np.float64)
    for f in filters:
        if f.enabled:
            total += biquad_response_db_vec(f.filter_type, f.freq_hz, f.q, f.gain_db, freqs, fs)
    return total


def _estimate_q_from_residual(residual: np.ndarray, idx: int, freqs: np.ndarray) -> float:
    """Estimate a good initial Q from the half-amplitude width of the peak at idx."""
    peak_val = residual[idx]
    if abs(peak_val) < 0.2:
        return 2.0
    half = peak_val * 0.5
    sign = 1.0 if peak_val > 0 else -1.0

    left = idx
    while left > 0 and residual[left] * sign > half * sign:
        left -= 1
    right = idx
    while right < len(freqs) - 1 and residual[right] * sign > half * sign:
        right += 1

    f_lo = freqs[max(0, left)]
    f_hi = freqs[min(len(freqs) - 1, right)]
    bw_oct = math.log2(max(1.05, f_hi / max(1.0, f_lo)))
    q_est = math.sqrt(2.0 ** bw_oct) / max(0.05, (2.0 ** bw_oct - 1.0))
    return float(np.clip(q_est, 0.5, 10.0))


def fit_peq_bank(
    target_db: np.ndarray,
    freqs: np.ndarray,
    max_bands: int = 10,
    min_freq: float = 20.0,
    max_freq: float = 20000.0,
    stop_tol_db: float = 0.15,
) -> tuple[EqState, np.ndarray]:
    """Fit up to `max_bands` biquad filters (PK + optional LS/HS) to `target_db`."""
    if max_bands <= 0 or float(np.max(np.abs(target_db))) < stop_tol_db:
        empty = EqState(enabled=False, pre_gain_db=0.0, filters=[EqFilter() for _ in range(10)])
        return empty, np.zeros_like(target_db)

    mask = (freqs >= min_freq) & (freqs <= max_freq)
    fit_target = np.where(mask, target_db, 0.0)

    # 1. Greedy initialization: pick largest residual peaks one by one
    residual = fit_target.copy()
    init_types: list[str] = []
    init_params: list[tuple[float, float, float]] = []  # (log10_fc, log10_q, gain)

    for _ in range(max_bands):
        masked_err = np.where(mask, np.abs(residual), 0.0)
        idx = int(np.argmax(masked_err))
        peak_err = float(residual[idx])
        if abs(peak_err) < stop_tol_db:
            break

        fc = float(freqs[idx])
        # Use shelf if peak is at the very edge of the frequency range
        if idx <= 2 and min_freq <= 30.0:
            ftype = "LS"
            fc = max(min_freq, min(120.0, fc * 1.8))
            q = 0.707
        elif idx >= len(freqs) - 3 and max_freq >= 15000.0:
            ftype = "HS"
            fc = min(max_freq, max(4000.0, fc * 0.6))
            q = 0.707
        else:
            ftype = "PK"
            q = _estimate_q_from_residual(residual, idx, freqs)

        gain = float(np.clip(peak_err, -18.0, 18.0))
        init_types.append(ftype)
        init_params.append((math.log10(fc), math.log10(q), gain))
        residual = residual - biquad_response_db_vec(ftype, fc, q, gain, freqs)

    n_bands = len(init_types)
    if n_bands == 0:
        empty = EqState(enabled=False, pre_gain_db=0.0, filters=[EqFilter() for _ in range(10)])
        return empty, np.zeros_like(target_db)

    # 2. Joint refinement (SciPy TRF on desktop; lightweight pure-NumPy coordinate descent fallback on Android)
    x0 = np.array([v for triple in init_params for v in triple], dtype=np.float64)
    lb_list: list[float] = []
    ub_list: list[float] = []
    log_fmin = math.log10(max(15.0, min_freq))
    log_fmax = math.log10(min(20000.0, max_freq))
    for ftype in init_types:
        lb_list.extend([log_fmin, math.log10(0.35 if ftype in ("LS", "HS") else 0.4), -18.0])
        ub_list.extend([log_fmax, math.log10(1.5 if ftype in ("LS", "HS") else 14.0), 18.0])

    lb_arr = np.array(lb_list, dtype=np.float64)
    ub_arr = np.array(ub_list, dtype=np.float64)
    weights = np.where(mask, 1.0, 0.25)

    def residuals_fn(x: np.ndarray) -> np.ndarray:
        curve = np.zeros_like(freqs, dtype=np.float64)
        for i, ftype in enumerate(init_types):
            fc = 10.0 ** x[3 * i]
            q = 10.0 ** x[3 * i + 1]
            g = x[3 * i + 2]
            curve += biquad_response_db_vec(ftype, fc, q, g, freqs)
        return (curve - fit_target) * weights

    if _scipy_least_squares is not None:
        res = _scipy_least_squares(
            residuals_fn,
            x0,
            bounds=(lb_arr, ub_arr),
            method="trf",
            max_nfev=120,
            ftol=1e-4,
            xtol=1e-4,
        )
        best_x = res.x
    else:
        # Pure-NumPy coordinate refinement (works on Android APK without SciPy/Fortran)
        best_x = x0.copy()
        best_cost = float(np.sum(residuals_fn(best_x) ** 2))
        step_sizes = np.tile(np.array([0.04, 0.08, 1.2], dtype=np.float64), n_bands)
        for _round in range(6):
            improved = False
            for idx_p in range(len(best_x)):
                step = step_sizes[idx_p]
                for sign in (1.0, -1.0):
                    cand = best_x.copy()
                    cand[idx_p] = np.clip(cand[idx_p] + sign * step, lb_arr[idx_p], ub_arr[idx_p])
                    cost = float(np.sum(residuals_fn(cand) ** 2))
                    if cost < best_cost:
                        best_x = cand
                        best_cost = cost
                        improved = True
                        break
            if not improved:
                step_sizes *= 0.5

    # 3. Quantize to BP1048 hardware resolution and build EqState
    fitted_filters: list[EqFilter] = []
    for i, ftype in enumerate(init_types):
        fc = int(round(10.0 ** best_x[3 * i]))
        q = round(float(10.0 ** best_x[3 * i + 1]), 3)
        gain = round(float(best_x[3 * i + 2]), 2)
        if abs(gain) < 0.15:
            continue
        fitted_filters.append(
            EqFilter(
                enabled=True,
                filter_type=ftype,
                freq_hz=max(10, min(24000, fc)),
                q=max(0.1, min(20.0, q)),
                gain_db=max(-24.0, min(24.0, gain)),
            )
        )

    # Sort by frequency for clean display in GUI
    fitted_filters.sort(key=lambda f: f.freq_hz)
    while len(fitted_filters) < 10:
        fitted_filters.append(EqFilter(enabled=False))

    state = EqState(
        enabled=any(f.enabled for f in fitted_filters),
        pre_gain_db=0.0,
        filters=fitted_filters[:10],
    )
    actual_curve = eval_filter_list_db(state.filters, state.pre_gain_db, freqs)
    return state, actual_curve


@dataclass
class SplitOptimizationResult:
    main_eq: EqState
    left_eq: EqState
    right_eq: EqState
    recommended_pre_gain_db: float
    freqs: list[float]
    target_l: list[float]
    target_r: list[float]
    main_curve: list[float]
    fit_l: list[float]
    fit_r: list[float]
    rmse_l_db: float
    max_err_l_db: float
    rmse_r_db: float
    max_err_r_db: float
    input_count_l: int
    input_count_r: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "main_eq": self.main_eq.to_dict(),
            "left_eq": self.left_eq.to_dict(),
            "right_eq": self.right_eq.to_dict(),
            "recommended_pre_gain_db": round(self.recommended_pre_gain_db, 2),
            "rmse_l_db": round(self.rmse_l_db, 3),
            "max_err_l_db": round(self.max_err_l_db, 3),
            "rmse_r_db": round(self.rmse_r_db, 3),
            "max_err_r_db": round(self.max_err_r_db, 3),
            "input_count_l": self.input_count_l,
            "input_count_r": self.input_count_r,
        }


def optimize_split_lr(
    left_filters: list[EqFilter],
    right_filters: list[EqFilter],
    left_preamp_db: float = 0.0,
    right_preamp_db: float = 0.0,
    max_main_bands: int = 10,
    main_min_freq_hz: float = 20.0,
) -> SplitOptimizationResult:
    """Split arbitrary L/R filter lists across Main EQ (common) + Left EQ + Right EQ (residual)."""
    freqs = DEFAULT_FREQS

    # Compute exact target curves (strip DC preamp offset into preamp so filters stay centered)
    target_l_raw = eval_filter_list_db(left_filters, 0.0, freqs)
    target_r_raw = eval_filter_list_db(right_filters, 0.0, freqs)

    # Preserve L/R relative balance if preamps differ
    rel_diff = left_preamp_db - right_preamp_db
    left_ch_pregain = round(rel_diff / 2.0, 2) if abs(rel_diff) >= 0.05 else 0.0
    right_ch_pregain = round(-rel_diff / 2.0, 2) if abs(rel_diff) >= 0.05 else 0.0

    # Stage 1: Common average curve -> Main EQ
    common_target = 0.5 * (target_l_raw + target_r_raw)
    main_eq, main_curve = fit_peq_bank(
        common_target,
        freqs,
        max_bands=max_main_bands,
        min_freq=main_min_freq_hz,
        max_freq=20000.0,
    )

    # Stage 2: Per-channel residuals -> Left EQ and Right EQ
    res_l = target_l_raw - main_curve
    res_r = target_r_raw - main_curve

    left_eq, left_curve = fit_peq_bank(res_l, freqs, max_bands=10, min_freq=20.0, max_freq=20000.0)
    right_eq, right_curve = fit_peq_bank(res_r, freqs, max_bands=10, min_freq=20.0, max_freq=20000.0)

    left_eq.pre_gain_db = left_ch_pregain
    right_eq.pre_gain_db = right_ch_pregain

    fit_l = main_curve + left_curve
    fit_r = main_curve + right_curve

    err_l = fit_l - target_l_raw
    err_r = fit_r - target_r_raw

    # Compute safe global 1:Pre Gain so combined curve never clips above 0 dB
    peak_boost = float(
        max(
            0.0,
            np.max(fit_l + left_ch_pregain),
            np.max(fit_r + right_ch_pregain),
        )
    )
    recommended_pre_gain = round(-(peak_boost + 0.5), 2) if peak_boost > 0.1 else 0.0

    return SplitOptimizationResult(
        main_eq=main_eq,
        left_eq=left_eq,
        right_eq=right_eq,
        recommended_pre_gain_db=recommended_pre_gain,
        freqs=freqs.tolist(),
        target_l=target_l_raw.tolist(),
        target_r=target_r_raw.tolist(),
        main_curve=main_curve.tolist(),
        fit_l=fit_l.tolist(),
        fit_r=fit_r.tolist(),
        rmse_l_db=float(np.sqrt(np.mean(err_l ** 2))),
        max_err_l_db=float(np.max(np.abs(err_l))),
        rmse_r_db=float(np.sqrt(np.mean(err_r ** 2))),
        max_err_r_db=float(np.max(np.abs(err_r))),
        input_count_l=sum(1 for f in left_filters if f.enabled),
        input_count_r=sum(1 for f in right_filters if f.enabled),
    )
