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


def analyze_sweep_full(
    recorded: np.ndarray,
    inv_filter: np.ndarray,
    fs: int = SAMPLE_RATE,
    mic_cal: tuple[np.ndarray, np.ndarray] | None = None,
    eval_freqs: np.ndarray = eq_opt.DEFAULT_FREQS,
) -> SweepMeasurement:
    """Deconvolve recorded sweep to obtain smoothed frequency response, relative level, and arrival time."""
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

    peak_idx = int(np.argmax(np.abs(ir)))
    # Sub-sample parabolic interpolation for arrival time accuracy (~0.02 ms)
    peak_f = float(peak_idx)
    if 0 < peak_idx < len(ir) - 1:
        y0, y1, y2 = abs(ir[peak_idx - 1]), abs(ir[peak_idx]), abs(ir[peak_idx + 1])
        denom = (y0 - 2.0 * y1 + y2)
        if abs(denom) > 1e-12:
            peak_f += 0.5 * (y0 - y2) / denom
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

    # Midband reference level (400 Hz – 2000 Hz)
    mid_mask = (eval_freqs >= 400.0) & (eval_freqs <= 2000.0)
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


def average_measurements(items: list[SweepMeasurement]) -> SweepMeasurement:
    """Average multiple spatial measurements (e.g. around the listening position)."""
    avg_curve = np.mean([m.curve_db for m in items], axis=0)
    avg_level = float(np.mean([m.raw_level_db for m in items]))
    avg_time = float(np.median([m.peak_time_ms for m in items]))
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
    time_diff_ms = meas_l.peak_time_ms - meas_r.peak_time_ms
    # Speed of sound ~ 34.3 cm/ms
    dist_diff_cm = time_diff_ms * 34.3

    return {
        "rmse_l_db": round(float(np.sqrt(np.mean(err_l ** 2))), 2),
        "rmse_r_db": round(float(np.sqrt(np.mean(err_r ** 2))), 2),
        "max_dev_l_db": round(float(np.max(np.abs(err_l))), 2),
        "max_dev_r_db": round(float(np.max(np.abs(err_r))), 2),
        "stereo_match_rmse_db": round(float(np.sqrt(np.mean(lr_diff ** 2))), 2),
        "level_balance_lr_db": round(float(level_diff_db), 2),
        "time_diff_ms": round(float(time_diff_ms), 2),
        "dist_diff_cm": round(float(dist_diff_cm), 1),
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
    """List available audio input/output devices on Desktop (or built-in on Android)."""
    if is_android():
        return {
            "inputs": [{"id": 0, "name": "Mikrofon telefonu (Android UNPROCESSED)"}],
            "outputs": [{"id": 0, "name": "Wyjście systemowe / USB Audio (Arylic OTG)"}],
        }
    try:
        import sounddevice as sd
    except ImportError:
        return {"inputs": [], "outputs": [], "error": "Zainstaluj 'sounddevice' (pip install sounddevice) na PC."}

    inputs: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []
    for idx, dev in enumerate(sd.query_devices()):
        if dev["max_input_channels"] > 0:
            inputs.append({"id": idx, "name": f"[{idx}] {dev['name']}"})
        if dev["max_output_channels"] > 0:
            outputs.append({"id": idx, "name": f"[{idx}] {dev['name']}"})
    return {"inputs": inputs, "outputs": outputs}


def play_and_record_sweep(
    channel: str = "L",
    input_device: int | None = None,
    output_device: int | None = None,
    duration_s: float = 4.0,
    fs: int = SAMPLE_RATE,
) -> tuple[np.ndarray, np.ndarray]:
    """Play log sweep on L, R, or LR and simultaneously record microphone audio."""
    sweep, inv_filter = generate_log_sweep(duration_s=duration_s, fs=fs)
    pad_n = int(0.45 * fs)  # tail for room reverb
    total_n = len(sweep) + pad_n

    stereo_out = np.zeros((total_n, 2), dtype=np.float32)
    ch_u = channel.upper()
    if ch_u in ("L", "LEFT", "LR", "BOTH"):
        stereo_out[: len(sweep), 0] = sweep
    if ch_u in ("R", "RIGHT", "LR", "BOTH"):
        stereo_out[: len(sweep), 1] = sweep

    if is_android():
        recorded = _android_play_record(stereo_out, fs)
        return recorded, inv_filter

    import sounddevice as sd

    rec = sd.playrec(
        stereo_out,
        samplerate=fs,
        channels=1,
        dtype="float32",
        device=(input_device, output_device),
        blocking=True,
    )
    return rec[:, 0], inv_filter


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
) -> RoomCalibrationResult:
    """Compute optimal Main(10) + Left(10) + Right(10) DSP filters + L/R level balance.

    When `prior_corr_l`/`prior_corr_r` are passed (iterative refinement after verification),
    applies damped residual correction on top of the previous correction curve.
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

    if prior_corr_l is not None and prior_corr_r is not None:
        corr_l = np.clip(prior_corr_l + damping * delta_l, -15.0, max_boost_db)
        corr_r = np.clip(prior_corr_r + damping * delta_r, -15.0, max_boost_db)
    else:
        corr_l = delta_l
        corr_r = delta_r

    common = 0.5 * (corr_l + corr_r)
    main_eq, main_c = eq_opt.fit_peq_bank(common, freqs, max_bands=10, min_freq=min_corr_hz, max_freq=max_corr_hz)
    left_eq, left_c = eq_opt.fit_peq_bank(corr_l - main_c, freqs, max_bands=10, min_freq=min_corr_hz, max_freq=max_corr_hz)
    right_eq, right_c = eq_opt.fit_peq_bank(corr_r - main_c, freqs, max_bands=10, min_freq=min_corr_hz, max_freq=max_corr_hz)

    # Automatic L/R level matching for centered stereo image (via Left/Right EQ PreGain)
    if isinstance(measured_l, SweepMeasurement) and isinstance(measured_r, SweepMeasurement):
        bal_diff = float(np.clip(measured_l.raw_level_db - measured_r.raw_level_db, -6.0, 6.0))
        if abs(bal_diff) >= 0.15:
            # Attenuate the louder channel rather than boosting
            if bal_diff > 0:
                left_eq.pre_gain_db = round(-bal_diff, 2)
                right_eq.pre_gain_db = 0.0
            else:
                left_eq.pre_gain_db = 0.0
                right_eq.pre_gain_db = round(bal_diff, 2)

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
