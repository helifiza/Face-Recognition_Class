"""Application quality gate around paper POS; not a validated replay detector.

POS extraction is in pos.py. Welch, peak-based SNR and REAL/FAKE decisions
below are application policies, not steps or evaluation metrics of Algorithm 1.
"""
from collections import deque
from statistics import fmean

import numpy as np
from scipy.signal import welch

from .pos import POSUndefinedError, PULSE_RATE_BPM, pos_signal, pos_window_frames


ATTENDANCE_BPM_THRESHOLD = 70
SKIN_REGIONS = ((0.25, 0.15, 0.75, 0.35), (0.10, 0.50, 0.40, 0.72),
                (0.60, 0.50, 0.90, 0.72))


def roi_boxes(bbox, frame_shape=(480, 640)):
    """Integer (x1, y1, x2, y2) forehead and cheek boxes used by skin_rgb."""
    height, width = frame_shape[:2]
    x1, y1, x2, y2 = np.asarray(bbox, dtype=int)
    x1, x2 = np.clip([x1, x2], 0, width)
    y1, y2 = np.clip([y1, y2], 0, height)
    w, h = int(x2 - x1), int(y2 - y1)
    if min(w, h) < 20:
        raise ValueError("Face ROI is too small")
    return [
        (int(x1 + int(left * w)), int(y1 + int(top * h)),
         int(x1 + int(right * w)), int(y1 + int(bottom * h)))
        for left, top, right, bottom in SKIN_REGIONS
    ]


def skin_rgb(frame, bbox):
    """Spatial RGB mean over the application's forehead/cheek pixel selection.

    The three rectangles are the existing application's ROI approximation,
    not the paper's OC-SVM skin-pixel selection (section V.A).
    """
    boxes = roi_boxes(bbox, frame.shape)
    total = np.zeros(3, dtype=np.float64)
    count = 0
    for rx1, ry1, rx2, ry2 in boxes:
        roi = frame[ry1:ry2, rx1:rx2]
        total += roi.sum(axis=(0, 1), dtype=np.float64)[::-1]
        count += roi.shape[0] * roi.shape[1]
    return total / count  # Algorithm 1 step 3: average pixels, not ROI means.


class PulseGate:
    """Existing application policy, evaluated separately from paper POS.

    window/stride are the BPM/SNR evaluation cadence, NOT the POS window/hop.
    POS always uses 1.6 seconds, a one-frame hop and the entire continuous prefix.
    """

    def __init__(self, fps=30.0, window=120, stride=15, *, max_history=None, gap_tolerance=None):
        if (not np.isfinite(fps) or fps <= 2 * PULSE_RATE_BPM[1] / 60
                or not isinstance(window, int) or window < 60
                or not isinstance(stride, int) or stride < 1):
            raise ValueError("Invalid pulse window settings")
        self.pos_window = pos_window_frames(fps)
        if window < self.pos_window:
            raise ValueError("Evaluation window must contain a complete POS window")
        min_history = window + self.pos_window - 1
        if max_history is not None and (not isinstance(max_history, int) or max_history < min_history):
            raise ValueError(f"max_history must be at least {min_history} frames")
        if gap_tolerance is not None and (not np.isfinite(gap_tolerance) or gap_tolerance <= 0):
            raise ValueError("gap_tolerance must be positive and finite")
        self.fps, self.window, self.stride = fps, window, stride
        self.max_history = max_history
        self.gap_tolerance = float(gap_tolerance) if gap_tolerance is not None else 0.5 / fps
        self.reset()

    def reset(self):
        self.measurements = []  # One (BPM, SNR) pair per measurable window in the clip.
        self._reset_segment()

    def _reset_segment(self):
        self.samples = deque(maxlen=self.window)
        self.times = deque(maxlen=self.window)
        # Batch requests retain the full prefix; continuous realtime streams bound
        # history to window + pos_window - 1 frames, which preserves 100% of POS
        # overlap-add contributions to the trailing evaluation window.
        self.pos_samples = deque(maxlen=self.max_history) if self.max_history else []
        self.segment_measurements = []
        self.failed_windows = 0
        self.count = 0
        self.result = {"status": "COLLECTING", "bpm": None, "snr_db": None}

    def update(self, rgb, timestamp):
        rgb = np.asarray(rgb, dtype=float)
        if rgb.shape != (3,) or not np.isfinite(rgb).all() or np.any(rgb <= 0):
            raise ValueError("RGB must contain three positive finite values")
        if not np.isfinite(timestamp):
            raise ValueError("Timestamp must be finite")
        if self.times:
            gap = timestamp - self.times[-1]
            if gap <= 0:
                raise ValueError("Timestamps must increase")
            if abs(gap - 1/self.fps) > self.gap_tolerance:
                self._reset_segment()
        self.samples.append(rgb)
        self.pos_samples.append(rgb.copy())
        self.times.append(timestamp)
        self.count += 1
        if len(self.samples) < self.window:
            return dict(self.result)
        if (self.count - self.window) % self.stride:
            return dict(self.result)
        try:
            pulse = pos_signal(self.pos_samples, self.pos_window)[-self.window:]
        except POSUndefinedError:
            # Application rejection of an undefined measurement, not a POS
            # fallback or a synthesized zero-SNR/heart-rate estimate.
            self.failed_windows += 1
            self.result = {"status": "FAKE", "bpm": None, "snr_db": None,
                           "reason": "POS_UNDEFINED"}
            self._log(timestamp)
            return dict(self.result)
        # Application-only spectral estimate. Algorithm 1 itself returns H.
        freq, power = welch(pulse, fs=self.fps, nperseg=len(pulse), nfft=max(2048, len(pulse)))
        band = (freq >= PULSE_RATE_BPM[0] / 60) & (freq <= PULSE_RATE_BPM[1] / 60)
        energy = power[band].sum()
        if not np.isfinite(energy) or energy < 1e-12:
            self.failed_windows += 1
            self.result = {"status": "FAKE", "bpm": None, "snr_db": None,
                           "reason": "NO_MEASURABLE_PULSE"}
            self._log(timestamp)
            return dict(self.result)
        peak = freq[band][np.argmax(power[band])]
        signal = band & ((abs(freq-peak) <= 0.15) | (abs(freq-2*peak) <= 0.15))
        snr = float(10*np.log10(max(power[signal].sum(), 1e-20) /
                               max(power[band & ~signal].sum(), 1e-20)))
        bpm = float(peak*60)
        self.failed_windows = 0
        self.measurements.append((bpm, snr))
        self.segment_measurements.append((bpm, snr))
        self.result = {"status": "COLLECTING", "bpm": bpm, "snr_db": snr}
        self._log(timestamp)
        return dict(self.result)

    def live_decision(self, *, min_windows=3, max_windows=6, max_failed_windows=3):
        """Evaluate progressive realtime stream status without mutating batch finish()."""
        required_frames = self.window + self.stride * max(0, min_windows - 1)
        recent = self.segment_measurements[-max_windows:]
        mean_bpm = fmean(bpm for bpm, _ in recent) if recent else self.result.get("bpm")
        last_snr = recent[-1][1] if recent else self.result.get("snr_db")
        progress = min(1.0, self.count / max(1, required_frames))
        if len(recent) >= min_windows and mean_bpm is not None and mean_bpm > ATTENDANCE_BPM_THRESHOLD:
            return {"status": "REAL", "bpm": mean_bpm, "bpm_count": len(recent),
                    "snr_db": last_snr, "frames": self.count,
                    "required_frames": required_frames, "progress": 1.0}
        if len(self.segment_measurements) >= max_windows:
            return {"status": "FAKE", "bpm": mean_bpm, "bpm_count": len(recent),
                    "snr_db": last_snr, "reason": "BPM_AT_OR_BELOW_THRESHOLD",
                    "frames": self.count, "required_frames": required_frames, "progress": 1.0}
        if not recent and self.failed_windows >= max_failed_windows:
            return {"status": "FAKE", "bpm": None, "bpm_count": 0, "snr_db": None,
                    "reason": self.result.get("reason", "NO_MEASURABLE_PULSE"),
                    "frames": self.count, "required_frames": required_frames, "progress": 1.0}
        return {"status": "COLLECTING", "bpm": mean_bpm, "bpm_count": len(recent),
                "snr_db": last_snr, "frames": self.count,
                "required_frames": required_frames, "progress": progress}

    def finish(self):
        """Decide attendance after all windows of this clip have been evaluated."""
        if not self.measurements:
            return {**self.result, "bpm_count": 0}
        mean_bpm = fmean(bpm for bpm, _ in self.measurements)
        return {"status": "REAL" if mean_bpm > ATTENDANCE_BPM_THRESHOLD else "FAKE",
                "bpm": mean_bpm, "bpm_count": len(self.measurements),
                "snr_db": self.measurements[-1][1]}

    def _log(self, timestamp):
        snr, bpm = self.result["snr_db"], self.result["bpm"]
        snr_text = f"{snr:.2f}" if snr is not None else "N/A"
        bpm_text = f"{bpm:.1f}" if bpm is not None else "N/A"
        print(
            f"[rPPG] t={timestamp:.3f}s | SNR_est={snr_text} dB | "
            f"BPM_window={bpm_text} | "
            f"POS_l={self.pos_window} | POS_hop=1 | eval_window={self.window} | "
            f"status={self.result['status']} | "
            f"reason={self.result.get('reason', '-')}",
            flush=True,
        )
