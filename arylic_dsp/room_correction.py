"""Acoustic Room Correction engine (Log-Sine Sweep + FFT deconvolution + auto-PEQ) for Desktop & Android."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from . import optimizer as eq_opt
from .transport import is_android

SAMPLE_RATE = 48000
SWEEP_F1 = 20.0
SWEEP_F2 = 20000.0

ISO_30_BANDS_HZ = [
    25.0, 31.5, 40.0, 50.0, 63.0, 80.0, 100.0, 125.0, 160.0, 200.0,
    250.0, 315.0, 400.0, 500.0, 630.0, 800.0, 1000.0, 1250.0, 1600.0, 2000.0,
    2500.0, 3150.0, 4000.0, 5000.0, 6300.0, 8000.0, 10000.0, 12500.0, 16000.0, 20000.0,
]

# Built-in microphone sensitivity calibration profiles (REW sign convention: negative = mic roll-off)
BUILTIN_MIC_CAL_TEXTS: dict[str, str] = {
    "iPhone 16 / 16 Pro (wbudowany, HouseCurve)": (
        "* iPhone 16 / 16 Pro internal bottom mic compensation (REW convention)\n"
        "20 -6.0\n"
        "30 -6.0\n"
        "40 -3.5\n"
        "50 -1.5\n"
        "60 0.0\n"
        "1000 0.0\n"
        "10000 0.0\n"
        "16000 0.0\n"
        "18000 -3.0\n"
        "20000 -6.0\n"
    ),
}


def generate_pink_noise(
    duration_s: float = 12.0,
    fs: int = SAMPLE_RATE,
    amplitude: float = 0.25,
    seed: int = 42,
) -> np.ndarray:
    """Generate spectrally exact 1/f pink noise (20 Hz - 20 kHz) for Moving Microphone Method (MMM)."""
    n = int(round(duration_s * fs))
    rng = np.random.default_rng(seed)
    white = rng.standard_normal(n)
    spec = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(n, 1.0 / fs)
    scale = np.zeros_like(freqs)
    mask = (freqs >= 18.0) & (freqs <= 21500.0)
    scale[mask] = 1.0 / np.sqrt(freqs[mask])
    pink = np.fft.irfft(spec * scale, n)
    rms = float(np.sqrt(np.mean(pink ** 2))) + 1e-12
    pink = (pink / rms) * (amplitude * 0.35)
    pink = np.clip(pink, -0.95, 0.95)
    fade_n = min(int(0.05 * fs), n // 10)
    if fade_n > 0:
        win = 0.5 * (1.0 - np.cos(np.pi * np.arange(fade_n) / fade_n))
        pink[:fade_n] *= win
        pink[-fade_n:] *= win[::-1]
    return pink.astype(np.float32)


def generate_log_sweep(
    duration_s: float = 4.0,
    fs: int = SAMPLE_RATE,
    f1: float = SWEEP_F1,
    f2: float = SWEEP_F2,
    amplitude: float = 0.35,
) -> tuple[np.ndarray, np.ndarray]:
    """Generate a logarithmic sine sweep and its Farina inverse filter."""
    n = int(round(duration_s * fs))
    t = np.arange(n, dtype=np.float64) / fs
    k = duration_s / math.log(f2 / f1)
    phase = 2.0 * math.pi * f1 * k * (np.exp(t / k) - 1.0)
    sweep = np.sin(phase) * amplitude

    # Fade in/out (30 ms) to avoid clicks
    fade_n = min(int(0.03 * fs), n // 10)
    if fade_n > 0:
        win = 0.5 * (1.0 - np.cos(np.pi * np.arange(fade_n) / fade_n))
        sweep[:fade_n] *= win
        sweep[-fade_n:] *= win[::-1]

    # Farina inverse filter: reverse sweep and weight by +6 dB/octave (higher amplitude at high f)
    # Since sweep[::-1] starts at f2 (high) and ends at f1 (low), multiply by exp(-t / k) * (f1/f2)...
    # Even cleaner & exact: return sweep itself as reference for regularized Wiener deconvolution!
    return sweep.astype(np.float32), sweep.astype(np.float32)


def parse_mic_cal_text(text: str) -> tuple[np.ndarray, np.ndarray]:
    """Parse REW/UMIK/ECM8000 .cal / .txt calibration file (freq_hz, db)."""
    freqs: list[float] = []
    dbs: list[float] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("*", "#", ";")):
            continue
        parts = line.replace(",", " ").split()
        if len(parts) < 2:
            continue
        try:
            f = float(parts[0])
            db = float(parts[1])
            if 5.0 <= f <= 30000.0:
                freqs.append(f)
                dbs.append(db)
        except ValueError:
            continue
    if len(freqs) < 2:
        raise ValueError("Plik kalibracyjny mikrofonu nie zawiera poprawnych par (Hz, dB).")
    order = np.argsort(freqs)
    return np.array(freqs)[order], np.array(dbs)[order]


def smooth_log_fractional_octave(
    freqs: np.ndarray,
    mag_db: np.ndarray,
    eval_freqs: np.ndarray,
    fraction: float = 6.0,
) -> np.ndarray:
    """1/N-octave psychoacoustic smoothing on a logarithmic grid."""
    half_factor = 2.0 ** (1.0 / (2.0 * fraction))
    out = np.zeros_like(eval_freqs, dtype=np.float64)
    for i, fc in enumerate(eval_freqs):
        mask = (freqs >= fc / half_factor) & (freqs <= fc * half_factor)
        if np.any(mask):
            out[i] = float(np.mean(mag_db[mask]))
        else:
            out[i] = float(np.interp(fc, freqs, mag_db))
    return out


@dataclass
class SweepMeasurement:
    curve_db: np.ndarray        # Normalized response (midband = 0 dB)
    raw_level_db: float         # Relative midband SPL level (for L vs R balance)
    peak_time_ms: float         # Impulse peak arrival time (for L vs R distance delta)


def _detect_first_arrival_idx(ir: np.ndarray, fs: int, threshold_ratio: float = 0.35) -> float:
    """Detect direct-sound first arrival (ignoring louder early wall reflections!).

    Searches up to 15 ms BEFORE the absolute maximum for the earliest peak exceeding
    `threshold_ratio * max(|ir|)`, then refines with sub-sample parabolic interpolation.
    """
    abs_ir = np.abs(ir)
    abs_peak = int(np.argmax(abs_ir))
    peak_val = float(abs_ir[abs_peak])
    if peak_val <= 1e-12:
        return float(abs_peak)

    # Look back up to 15 ms (~5 m) for direct sound that arrived before a strong wall reflection
    lookback = int(0.015 * fs)
    start_i = max(1, abs_peak - lookback)
    thresh = peak_val * threshold_ratio
    chosen = abs_peak
    for i in range(start_i, abs_peak):
        if abs_ir[i] >= thresh and abs_ir[i] >= abs_ir[i - 1] and abs_ir[i] >= abs_ir[i + 1]:
            chosen = i
            break

    peak_f = float(chosen)
    if 0 < chosen < len(ir) - 1:
        y0, y1, y2 = float(abs_ir[chosen - 1]), float(abs_ir[chosen]), float(abs_ir[chosen + 1])
        denom = y0 - 2.0 * y1 + y2
        if abs(denom) > 1e-12:
            peak_f += 0.5 * (y0 - y2) / denom
    return peak_f


def compute_echo_position(
    meas_l: SweepMeasurement,
    meas_r: SweepMeasurement,
    ref_l_ms: float | None = None,
    ref_r_ms: float | None = None,
) -> dict[str, float | str]:
    """Estimate lateral (L/R) and depth (front/back) mic offset via acoustic echolocation (TDOA)."""
    if math.isnan(meas_l.peak_time_ms) or math.isnan(meas_r.peak_time_ms):
        return {"valid": 0.0, "lateral_cm": 0.0, "depth_cm": 0.0, "summary": "Brak danych czasu (tryb MMM)"}
    # TDOA: if L arrives earlier than R, mic is closer to Left speaker (negative lateral_cm)
    tdoa_ms = meas_l.peak_time_ms - meas_r.peak_time_ms
    if ref_l_ms is not None and ref_r_ms is not None and not (math.isnan(ref_l_ms) or math.isnan(ref_r_ms)):
        ref_tdoa = ref_l_ms - ref_r_ms
        # Relative lateral shift from calibrated center point (~17.15 cm per ms of TDOA change for stereo pair)
        lat_cm = round((tdoa_ms - ref_tdoa) * 17.15, 1)
        depth_cm = round((((meas_l.peak_time_ms + meas_r.peak_time_ms) - (ref_l_ms + ref_r_ms)) * 0.5) * 34.3, 1)
    else:
        lat_cm = round(tdoa_ms * 17.15, 1)
        depth_cm = 0.0

    if abs(lat_cm) < 3.0:
        lat_txt = "na osi środka"
    elif lat_cm < 0:
        lat_txt = f"{abs(lat_cm):.0f} cm w LEWO"
    else:
        lat_txt = f"{abs(lat_cm):.0f} cm w PRAWO"

    if abs(depth_cm) >= 4.0:
        dep_txt = f", {abs(depth_cm):.0f} cm {'do przodu' if depth_cm < 0 else 'do tyłu'}"
    else:
        dep_txt = ""

    return {
        "valid": 1.0,
        "lateral_cm": lat_cm,
        "depth_cm": depth_cm,
        "summary": f"Echolokacja: {lat_txt}{dep_txt}",
    }


def analyze_sweep_full(
    recorded: np.ndarray,
    inv_filter: np.ndarray,
    fs: int = SAMPLE_RATE,
    mic_cal: tuple[np.ndarray, np.ndarray] | None = None,
    eval_freqs: np.ndarray = eq_opt.DEFAULT_FREQS,
) -> SweepMeasurement:
    """Deconvolve recorded sweep to obtain smoothed frequency response, relative level, and first-arrival time."""
    rec = np.asarray(recorded, dtype=np.float64).ravel()
    ref = np.asarray(inv_filter, dtype=np.float64).ravel()
    n_fft = 1 << int(math.ceil(math.log2(max(len(rec), len(ref)) * 2)))
    R = np.fft.rfft(rec, n_fft)
    S = np.fft.rfft(ref, n_fft)
    # Regularized Wiener deconvolution: H = R * conj(S) / (|S|^2 + eps)
    power = (S.real * S.real + S.imag * S.imag)
    eps = 1e-10 * float(np.max(power))
    H = R * np.conj(S) / (power + eps)
    ir = np.fft.irfft(H, n_fft)

    peak_f = _detect_first_arrival_idx(ir, fs)
    peak_idx = int(round(peak_f))
    peak_time_ms = (peak_f / fs) * 1000.0

    # Window around main impulse peak (-5 ms .. +250 ms) using circular roll
    ir_rolled = np.roll(ir, int(0.005 * fs) - peak_idx)
    ir_win = ir_rolled[: int(0.255 * fs)]

    spec_n = 1 << max(13, int(math.ceil(math.log2(len(ir_win)))))
    spec = np.abs(np.fft.rfft(ir_win, spec_n))
    spec_freqs = np.fft.rfftfreq(spec_n, 1.0 / fs)
    mag_db = 20.0 * np.log10(np.maximum(1e-12, spec))

    smoothed = smooth_log_fractional_octave(spec_freqs, mag_db, eval_freqs, fraction=6.0)

    # Subtract microphone calibration curve if provided
    if mic_cal is not None:
        cal_f, cal_db = mic_cal
        cal_interp = np.interp(np.log10(eval_freqs), np.log10(cal_f), cal_db)
        smoothed = smoothed - cal_interp

    # Broadband perceptual reference level (200 Hz – 4000 Hz) so wall reflections are balanced properly
    mid_mask = (eval_freqs >= 200.0) & (eval_freqs <= 4000.0)
    ref_level = float(np.median(smoothed[mid_mask])) if np.any(mid_mask) else float(np.median(smoothed))
    return SweepMeasurement(
        curve_db=smoothed - ref_level,
        raw_level_db=ref_level,
        peak_time_ms=peak_time_ms,
    )


def analyze_sweep_recording(
    recorded: np.ndarray,
    inv_filter: np.ndarray,
    fs: int = SAMPLE_RATE,
    mic_cal: tuple[np.ndarray, np.ndarray] | None = None,
    eval_freqs: np.ndarray = eq_opt.DEFAULT_FREQS,
) -> np.ndarray:
    """Backward-compatible wrapper returning normalized smoothed frequency response (dB)."""
    return analyze_sweep_full(recorded, inv_filter, fs=fs, mic_cal=mic_cal, eval_freqs=eval_freqs).curve_db


def analyze_pink_noise_mmm(
    recorded: np.ndarray,
    fs: int = SAMPLE_RATE,
    mic_cal: tuple[np.ndarray, np.ndarray] | None = None,
    eval_freqs: np.ndarray = eq_opt.DEFAULT_FREQS,
    n_fft: int = 8192,
) -> SweepMeasurement:
    """Analyze Moving Microphone Method (MMM) pink noise recording via Welch spatial FFT averaging."""
    rec = np.asarray(recorded, dtype=np.float64).ravel()
    trim = min(int(0.45 * fs), len(rec) // 8)
    if len(rec) > 2 * trim + n_fft:
        rec = rec[trim : len(rec) - trim]

    hop = n_fft // 2
    win = np.hanning(n_fft)
    win_pow = float(np.sum(win ** 2))
    acc = np.zeros(n_fft // 2 + 1, dtype=np.float64)
    count = 0
    for start in range(0, max(1, len(rec) - n_fft + 1), hop):
        seg = rec[start : start + n_fft]
        if len(seg) < n_fft:
            seg = np.pad(seg, (0, n_fft - len(seg)))
        sp = np.fft.rfft(seg * win)
        acc += (sp.real * sp.real + sp.imag * sp.imag) / win_pow
        count += 1
    psd = acc / max(1, count)
    spec_freqs = np.fft.rfftfreq(n_fft, 1.0 / fs)

    # Pink noise has power proportional to 1/f; multiply by f/1000 to recover flat transfer function
    psd_flat = psd * np.maximum(spec_freqs, 1.0) / 1000.0
    mag_db = 10.0 * np.log10(np.maximum(1e-18, psd_flat))

    smoothed = smooth_log_fractional_octave(spec_freqs, mag_db, eval_freqs, fraction=6.0)
    if mic_cal is not None:
        cal_f, cal_db = mic_cal
        cal_interp = np.interp(np.log10(eval_freqs), np.log10(cal_f), cal_db)
        smoothed = smoothed - cal_interp

    mid_mask = (eval_freqs >= 200.0) & (eval_freqs <= 4000.0)
    ref_level = float(np.median(smoothed[mid_mask])) if np.any(mid_mask) else float(np.median(smoothed))
    return SweepMeasurement(
        curve_db=smoothed - ref_level,
        raw_level_db=ref_level,
        peak_time_ms=float("nan"),
    )


def compute_30band_graphic_eq(
    corr_l: np.ndarray,
    corr_r: np.ndarray,
    freqs: np.ndarray = eq_opt.DEFAULT_FREQS,
    max_db: float = 12.0,
) -> list[dict[str, float]]:
    """Convert continuous L/R correction curves into a 30-band ISO 1/3-octave car head-unit EQ table."""
    half = 2.0 ** (1.0 / 6.0)
    rows: list[dict[str, float]] = []
    for fc in ISO_30_BANDS_HZ:
        mask = (freqs >= fc / half) & (freqs <= fc * half)
        if np.any(mask):
            vl = float(np.mean(corr_l[mask]))
            vr = float(np.mean(corr_r[mask]))
        else:
            vl = float(np.interp(fc, freqs, corr_l))
            vr = float(np.interp(fc, freqs, corr_r))
        # Round to 0.5 dB steps typical for car 30-band graphic EQs
        l_r = round(float(np.clip(vl, -max_db, max_db)) * 2.0) / 2.0
        r_r = round(float(np.clip(vr, -max_db, max_db)) * 2.0) / 2.0
        avg_r = round(float(np.clip(0.5 * (vl + vr), -max_db, max_db)) * 2.0) / 2.0
        rows.append({"freq_hz": fc, "left_db": l_r, "right_db": r_r, "avg_db": avg_r})
    return rows


def average_measurements(items: list[SweepMeasurement]) -> SweepMeasurement:
    """Average multiple spatial measurements (e.g. around the listening position)."""
    avg_curve = np.mean([m.curve_db for m in items], axis=0)
    avg_level = float(np.mean([m.raw_level_db for m in items]))
    valid_times = [m.peak_time_ms for m in items if not math.isnan(m.peak_time_ms)]
    avg_time = float(np.median(valid_times)) if valid_times else float("nan")
    return SweepMeasurement(curve_db=avg_curve, raw_level_db=avg_level, peak_time_ms=avg_time)


def compute_room_metrics(
    meas_l: SweepMeasurement,
    meas_r: SweepMeasurement,
    target_mode: str = "flat",
    min_hz: float = 40.0,
    max_hz: float = 16000.0,
) -> dict[str, float]:
    """Compute acoustic accuracy & stereo imaging metrics for Before/After comparison."""
    freqs = eq_opt.DEFAULT_FREQS
    mask = (freqs >= min_hz) & (freqs <= max_hz)
    desired = np.zeros_like(freqs, dtype=np.float64)
    if target_mode == "harman":
        desired += eq_opt.biquad_response_db_vec("LS", 105.0, 0.707, 2.5, freqs)
        desired += eq_opt.biquad_response_db_vec("HS", 10000.0, 0.707, -1.5, freqs)
    elif target_mode == "warm":
        desired += eq_opt.biquad_response_db_vec("LS", 110.0, 0.707, 3.0, freqs)
        desired += eq_opt.biquad_response_db_vec("HS", 8000.0, 0.707, -3.0, freqs)

    err_l = meas_l.curve_db[mask] - desired[mask]
    err_r = meas_r.curve_db[mask] - desired[mask]
    # Stereo L/R tonal matching error (lower = sharper center phantom image)
    lr_diff = meas_l.curve_db[mask] - meas_r.curve_db[mask]
    level_diff_db = meas_l.raw_level_db - meas_r.raw_level_db
    has_time = not (math.isnan(meas_l.peak_time_ms) or math.isnan(meas_r.peak_time_ms))
    time_diff_ms = (meas_l.peak_time_ms - meas_r.peak_time_ms) if has_time else float("nan")
    # Speed of sound ~ 34.3 cm/ms
    dist_diff_cm = (time_diff_ms * 34.3) if has_time else float("nan")

    return {
        "rmse_l_db": round(float(np.sqrt(np.mean(err_l ** 2))), 2),
        "rmse_r_db": round(float(np.sqrt(np.mean(err_r ** 2))), 2),
        "max_dev_l_db": round(float(np.max(np.abs(err_l))), 2),
        "max_dev_r_db": round(float(np.max(np.abs(err_r))), 2),
        "stereo_match_rmse_db": round(float(np.sqrt(np.mean(lr_diff ** 2))), 2),
        "level_balance_lr_db": round(float(level_diff_db), 2),
        "time_diff_ms": round(float(time_diff_ms), 2) if has_time else float("nan"),
        "dist_diff_cm": round(float(dist_diff_cm), 1) if has_time else float("nan"),
    }


def compute_correction_target(
    measured_db: np.ndarray,
    freqs: np.ndarray = eq_opt.DEFAULT_FREQS,
    target_mode: str = "flat",
    min_corr_hz: float = 40.0,
    max_corr_hz: float = 16000.0,
    max_boost_db: float = 8.0,
    max_cut_db: float = 15.0,
) -> np.ndarray:
    """Invert measured room response against a target curve with safe boost/cut limits."""
    desired = np.zeros_like(freqs, dtype=np.float64)
    if target_mode == "harman":
        desired += eq_opt.biquad_response_db_vec("LS", 105.0, 0.707, 2.5, freqs)
        desired += eq_opt.biquad_response_db_vec("HS", 10000.0, 0.707, -1.5, freqs)
    elif target_mode == "warm":
        desired += eq_opt.biquad_response_db_vec("LS", 110.0, 0.707, 3.0, freqs)
        desired += eq_opt.biquad_response_db_vec("HS", 8000.0, 0.707, -3.0, freqs)

    corr = desired - measured_db
    corr = np.clip(corr, -max_cut_db, max_boost_db)

    # Smoothly roll off correction outside [min_corr_hz, max_corr_hz]
    lo_taper = np.clip((freqs - min_corr_hz * 0.75) / max(1.0, min_corr_hz * 0.35), 0.0, 1.0)
    hi_taper = np.clip((max_corr_hz * 1.2 - freqs) / max(1.0, max_corr_hz * 0.25), 0.0, 1.0)
    return corr * lo_taper * hi_taper


# ---------------------------------------------------------------------------
# Audio I/O Backends (Desktop via sounddevice, Android via AudioTrack/AudioRecord)
# ---------------------------------------------------------------------------

def list_audio_devices() -> dict[str, list[dict[str, Any]]]:
    """List available audio input/output devices on Desktop (filtering out unreliable WDM-KS)."""
    if is_android():
        return {
            "inputs": [{"id": 0, "name": "Mikrofon telefonu (Android UNPROCESSED)"}],
            "outputs": [{"id": 0, "name": "Wyjście systemowe / USB Audio (Arylic OTG)"}],
        }
    try:
        import sounddevice as sd
    except ImportError:
        return {"inputs": [], "outputs": [], "error": "Zainstaluj 'sounddevice' (pip install sounddevice) na PC."}

    hostapis = sd.query_hostapis()
    inputs: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []
    for idx, dev in enumerate(sd.query_devices()):
        api_name = hostapis[dev["hostapi"]]["name"] if 0 <= dev["hostapi"] < len(hostapis) else ""
        # WDM-KS on Windows frequently opens silently or fails with mismatched input/output
        if "wdm-ks" in api_name.lower():
            continue
        label = f"[{idx}] {dev['name']} ({api_name})"
        if dev["max_input_channels"] > 0:
            inputs.append({"id": idx, "name": label, "api": api_name})
        if dev["max_output_channels"] > 0:
            outputs.append({"id": idx, "name": label, "api": api_name})
    return {"inputs": inputs, "outputs": outputs}


def evaluate_level_check(recorded: np.ndarray) -> dict[str, Any]:
    """Analyze recorded level-check burst (RMS & peak dBFS) to verify speaker volume and mic."""
    rec = np.asarray(recorded, dtype=np.float64).ravel()
    if len(rec) < 256:
        return {"rms_dbfs": -99.0, "peak_dbfs": -99.0, "status": "silent", "message": "Brak danych z mikrofonu!"}
    rms = float(np.sqrt(np.mean(rec ** 2)))
    peak = float(np.max(np.abs(rec)))
    rms_db = round(20.0 * math.log10(max(1e-6, rms)), 1)
    peak_db = round(20.0 * math.log10(max(1e-6, peak)), 1)

    if peak_db < -42.0 or rms_db < -50.0:
        status = "silent"
        msg = f"⚠ Cisza lub bardzo cicho (RMS {rms_db} dBFS, Peak {peak_db} dBFS)! Sprawdź wyjście audio, źródło USB w Arylicu i zwiększ głośność."
    elif rms_db < -30.0:
        status = "low"
        msg = f"Trochę cicho (RMS {rms_db} dBFS, Peak {peak_db} dBFS) — podgłośnij lekko wzmacniacz dla lepszej precyzji."
    elif peak_db > -2.5:
        status = "clip"
        msg = f"⚠ Za głośno — przesterowanie mikrofonu (Peak {peak_db} dBFS)! Ścisz lekko wzmacniacz."
    else:
        status = "ok"
        msg = f"✓ Idealny poziom głośności (RMS {rms_db} dBFS, Peak {peak_db} dBFS)! Możesz rozpocząć pomiar."
    return {"rms_dbfs": rms_db, "peak_dbfs": peak_db, "status": status, "message": msg}


def build_stereo_signal(mono_sig: np.ndarray, channel: str = "L", tail_s: float = 0.45, fs: int = SAMPLE_RATE) -> np.ndarray:
    """Route a mono test signal onto L, R, or LR stereo buffer with optional reverb tail."""
    pad_n = int(tail_s * fs)
    total_n = len(mono_sig) + pad_n
    stereo_out = np.zeros((total_n, 2), dtype=np.float32)
    ch_u = channel.upper()
    if ch_u in ("L", "LEFT", "LR", "BOTH"):
        stereo_out[: len(mono_sig), 0] = mono_sig
    if ch_u in ("R", "RIGHT", "LR", "BOTH"):
        stereo_out[: len(mono_sig), 1] = mono_sig
    return stereo_out


def play_only_stereo(stereo_out: np.ndarray, output_device: int | None = None, fs: int = SAMPLE_RATE) -> None:
    """Play stereo test signal without local recording (used with wireless iPhone Safari mic)."""
    if is_android():
        _android_play_only(stereo_out, fs)
        return
    import sounddevice as sd

    sd.play(stereo_out, samplerate=fs, device=output_device, blocking=True)


def _sd_playrec_safe(
    stereo_out: np.ndarray,
    input_device: int | None,
    output_device: int | None,
    fs: int,
) -> np.ndarray:
    """Simultaneous playback + recording on Desktop, safely handling mismatched Windows Host APIs."""
    import sounddevice as sd

    same_api = True
    try:
        if input_device is not None and output_device is not None:
            d_in = sd.query_devices(input_device)
            d_out = sd.query_devices(output_device)
            same_api = d_in["hostapi"] == d_out["hostapi"]
    except Exception:
        same_api = False

    if same_api:
        try:
            rec = sd.playrec(
                stereo_out,
                samplerate=fs,
                channels=1,
                dtype="float32",
                device=(input_device, output_device),
                blocking=True,
            )
            return rec[:, 0]
        except Exception:
            pass

    # Fallback: independent OutputStream + InputStream (works across any two Windows Host APIs!)
    import threading

    rec_buf = np.zeros((stereo_out.shape[0], 1), dtype=np.float32)
    rec_err: list[Exception] = []

    def _rec_worker() -> None:
        try:
            pos = 0
            with sd.InputStream(samplerate=fs, channels=1, dtype="float32", device=input_device) as istream:
                while pos < len(rec_buf):
                    n = min(2048, len(rec_buf) - pos)
                    chunk, _ = istream.read(n)
                    rec_buf[pos : pos + len(chunk)] = chunk
                    pos += len(chunk)
        except Exception as exc:
            rec_err.append(exc)

    t = threading.Thread(target=_rec_worker, daemon=True)
    t.start()
    time.sleep(0.05)
    sd.play(stereo_out, samplerate=fs, device=output_device, blocking=True)
    t.join(timeout=4.0)
    if rec_err:
        raise rec_err[0]
    return rec_buf[:, 0]


def play_and_record_sweep(
    channel: str = "L",
    input_device: int | None = None,
    output_device: int | None = None,
    duration_s: float = 4.0,
    fs: int = SAMPLE_RATE,
) -> tuple[np.ndarray, np.ndarray]:
    """Play log sweep on L, R, or LR and simultaneously record microphone audio."""
    sweep, inv_filter = generate_log_sweep(duration_s=duration_s, fs=fs)
    stereo_out = build_stereo_signal(sweep, channel=channel, tail_s=0.45, fs=fs)

    if is_android():
        recorded = _android_play_record(stereo_out, fs)
        return recorded, inv_filter

    return _sd_playrec_safe(stereo_out, input_device, output_device, fs), inv_filter


def play_and_record_mmm(
    channel: str = "L",
    input_device: int | None = None,
    output_device: int | None = None,
    duration_s: float = 12.0,
    fs: int = SAMPLE_RATE,
) -> np.ndarray:
    """Play continuous pink noise for Moving Microphone Method (MMM) and record locally."""
    pink = generate_pink_noise(duration_s=duration_s, fs=fs)
    stereo_out = build_stereo_signal(pink, channel=channel, tail_s=0.25, fs=fs)

    if is_android():
        return _android_play_record(stereo_out, fs)

    return _sd_playrec_safe(stereo_out, input_device, output_device, fs)


def _android_play_only(stereo_out: np.ndarray, fs: int) -> None:
    """Play stereo PCM on Android AudioTrack (for wireless iPhone mic mode)."""
    from jnius import autoclass

    AudioFormat = autoclass("android.media.AudioFormat")
    AudioManager = autoclass("android.media.AudioManager")
    AudioTrack = autoclass("android.media.AudioTrack")

    pcm_out = np.clip(stereo_out * 32767.0, -32768, 32767).astype(np.int16).ravel()
    out_bytes = pcm_out.tobytes()
    min_play = int(
        AudioTrack.getMinBufferSize(
            fs, AudioFormat.CHANNEL_OUT_STEREO, AudioFormat.ENCODING_PCM_16BIT
        )
    )
    track = AudioTrack(
        AudioManager.STREAM_MUSIC,
        fs,
        AudioFormat.CHANNEL_OUT_STEREO,
        AudioFormat.ENCODING_PCM_16BIT,
        max(min_play * 2, 16384),
        AudioTrack.MODE_STREAM,
    )
    try:
        track.play()
        step = 8192
        for pos in range(0, len(out_bytes), step):
            seg = bytearray(out_bytes[pos : pos + step])
            track.write(seg, 0, len(seg))
    finally:
        try:
            track.stop()
            track.release()
        except Exception:
            pass


def _android_play_record(stereo_out: np.ndarray, fs: int) -> np.ndarray:
    """Simultaneous AudioTrack playback + AudioRecord capture on Android via PyJNIus."""
    import threading
    from jnius import autoclass

    AudioFormat = autoclass("android.media.AudioFormat")
    AudioManager = autoclass("android.media.AudioManager")
    AudioRecord = autoclass("android.media.AudioRecord")
    AudioTrack = autoclass("android.media.AudioTrack")
    MediaRecorderAudioSource = autoclass("android.media.MediaRecorder$AudioSource")

    pcm_out = np.clip(stereo_out * 32767.0, -32768, 32767).astype(np.int16).ravel()
    out_bytes = pcm_out.tobytes()
    total_frames = stereo_out.shape[0]

    min_rec = int(
        AudioRecord.getMinBufferSize(
            fs, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT
        )
    )
    rec_buf_bytes = max(min_rec * 2, 16384)

    # Prefer UNPROCESSED (9) to bypass phone AGC/NR; fallback to MIC (1)
    recorder = None
    for src in (9, MediaRecorderAudioSource.MIC):
        try:
            r = AudioRecord(
                src, fs, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, rec_buf_bytes
            )
            if int(r.getState()) == AudioRecord.STATE_INITIALIZED:
                recorder = r
                break
            r.release()
        except Exception:
            continue
    if recorder is None:
        raise RuntimeError("Nie udało się otworzyć mikrofonu Androida (sprawdź uprawnienie RECORD_AUDIO).")

    min_play = int(
        AudioTrack.getMinBufferSize(
            fs, AudioFormat.CHANNEL_OUT_STEREO, AudioFormat.ENCODING_PCM_16BIT
        )
    )
    track = AudioTrack(
        AudioManager.STREAM_MUSIC,
        fs,
        AudioFormat.CHANNEL_OUT_STEREO,
        AudioFormat.ENCODING_PCM_16BIT,
        max(min_play * 2, 16384),
        AudioTrack.MODE_STREAM,
    )

    chunks: list[bytes] = []
    rec_err: list[Exception] = []

    def _rec_worker() -> None:
        try:
            chunk_len = 4096
            target_bytes = total_frames * 2
            got = 0
            recorder.startRecording()
            while got < target_bytes:
                buf = bytearray(chunk_len)
                n = int(recorder.read(buf, 0, chunk_len))
                if n > 0:
                    chunks.append(bytes(buf[:n]))
                    got += n
                else:
                    time.sleep(0.005)
        except Exception as exc:
            rec_err.append(exc)
        finally:
            try:
                recorder.stop()
                recorder.release()
            except Exception:
                pass

    t = threading.Thread(target=_rec_worker, daemon=True)
    t.start()
    time.sleep(0.08)

    try:
        track.play()
        step = 8192
        for pos in range(0, len(out_bytes), step):
            seg = bytearray(out_bytes[pos : pos + step])
            track.write(seg, 0, len(seg))
    finally:
        try:
            track.stop()
            track.release()
        except Exception:
            pass

    t.join(timeout=6.0)
    if rec_err:
        raise rec_err[0]
    raw = b"".join(chunks)
    samples = np.frombuffer(raw[: (len(raw) // 2) * 2], dtype=np.int16).astype(np.float32) / 32768.0
    return samples


@dataclass
class RoomCalibrationResult:
    measured_l: list[float]
    measured_r: list[float]
    target_corr_l: list[float]
    target_corr_r: list[float]
    opt_result: eq_opt.SplitOptimizationResult


def calibrate_from_measurements(
    measured_l: np.ndarray | SweepMeasurement,
    measured_r: np.ndarray | SweepMeasurement,
    target_mode: str = "flat",
    min_corr_hz: float = 40.0,
    max_corr_hz: float = 16000.0,
    max_boost_db: float = 8.0,
    prior_corr_l: np.ndarray | None = None,
    prior_corr_r: np.ndarray | None = None,
    damping: float = 0.75,
    prior_pre_l_db: float = 0.0,
    prior_pre_r_db: float = 0.0,
) -> RoomCalibrationResult:
    """Compute optimal Main(10) + Left(10) + Right(10) DSP filters + accumulated L/R level balance.

    When `prior_corr_l`/`prior_corr_r` are passed (iterative refinement after verification),
    applies damped residual correction on top of the previous correction curve AND accumulates
    L/R PreGain balance so wall-boosted speakers stay perfectly level-matched across iterations.
    """
    freqs = eq_opt.DEFAULT_FREQS
    curve_l = measured_l.curve_db if isinstance(measured_l, SweepMeasurement) else np.asarray(measured_l, dtype=np.float64)
    curve_r = measured_r.curve_db if isinstance(measured_r, SweepMeasurement) else np.asarray(measured_r, dtype=np.float64)

    delta_l = compute_correction_target(
        curve_l, freqs, target_mode=target_mode, min_corr_hz=min_corr_hz, max_corr_hz=max_corr_hz, max_boost_db=max_boost_db
    )
    delta_r = compute_correction_target(
        curve_r, freqs, target_mode=target_mode, min_corr_hz=min_corr_hz, max_corr_hz=max_corr_hz, max_boost_db=max_boost_db
    )

    is_refine = prior_corr_l is not None and prior_corr_r is not None
    if is_refine:
        corr_l = np.clip(prior_corr_l + damping * delta_l, -15.0, max_boost_db)
        corr_r = np.clip(prior_corr_r + damping * delta_r, -15.0, max_boost_db)
    else:
        corr_l = delta_l
        corr_r = delta_r

    common = 0.5 * (corr_l + corr_r)
    main_eq, main_c = eq_opt.fit_peq_bank(common, freqs, max_bands=10, min_freq=min_corr_hz, max_freq=max_corr_hz)
    left_eq, left_c = eq_opt.fit_peq_bank(corr_l - main_c, freqs, max_bands=10, min_freq=min_corr_hz, max_freq=max_corr_hz)
    right_eq, right_c = eq_opt.fit_peq_bank(corr_r - main_c, freqs, max_bands=10, min_freq=min_corr_hz, max_freq=max_corr_hz)

    # Automatic L/R level matching (up to ±12 dB for asymmetric wall placement), accumulated across iterations!
    if isinstance(measured_l, SweepMeasurement) and isinstance(measured_r, SweepMeasurement):
        meas_diff = float(measured_l.raw_level_db - measured_r.raw_level_db)
        if is_refine:
            # prior_pre_l - prior_pre_r is the existing L-relative-to-R trim; subtract damped residual
            net_l_minus_r = (prior_pre_l_db - prior_pre_r_db) - 0.85 * meas_diff
        else:
            net_l_minus_r = -meas_diff
        net_l_minus_r = float(np.clip(net_l_minus_r, -12.0, 12.0))
        if abs(net_l_minus_r) >= 0.15:
            # Always attenuate the louder channel (keep max at 0.0 dB to avoid digital clipping)
            if net_l_minus_r < 0:
                left_eq.pre_gain_db = round(net_l_minus_r, 2)
                right_eq.pre_gain_db = 0.0
            else:
                left_eq.pre_gain_db = 0.0
                right_eq.pre_gain_db = round(-net_l_minus_r, 2)

    fit_l = main_c + left_c
    fit_r = main_c + right_c
    err_l = fit_l - corr_l
    err_r = fit_r - corr_r
    peak_boost = float(max(0.0, np.max(fit_l + left_eq.pre_gain_db), np.max(fit_r + right_eq.pre_gain_db)))
    rec_pre = round(-(peak_boost + 0.5), 2) if peak_boost > 0.1 else 0.0

    opt_res = eq_opt.SplitOptimizationResult(
        main_eq=main_eq,
        left_eq=left_eq,
        right_eq=right_eq,
        recommended_pre_gain_db=rec_pre,
        freqs=freqs.tolist(),
        target_l=corr_l.tolist(),
        target_r=corr_r.tolist(),
        main_curve=main_c.tolist(),
        fit_l=fit_l.tolist(),
        fit_r=fit_r.tolist(),
        rmse_l_db=float(np.sqrt(np.mean(err_l ** 2))),
        max_err_l_db=float(np.max(np.abs(err_l))),
        rmse_r_db=float(np.sqrt(np.mean(err_r ** 2))),
        max_err_r_db=float(np.max(np.abs(err_r))),
        input_count_l=10,
        input_count_r=10,
    )
    return RoomCalibrationResult(
        measured_l=curve_l.tolist(),
        measured_r=curve_r.tolist(),
        target_corr_l=corr_l.tolist(),
        target_corr_r=corr_r.tolist(),
        opt_result=opt_res,
    )
