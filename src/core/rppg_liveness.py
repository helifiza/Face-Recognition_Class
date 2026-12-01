"""Application quality gate around paper POS; not a validated replay detector.

POS extraction is in pos.py. Welch, peak-based SNR and REAL/FAKE decisions
below are application policies, not steps or evaluation metrics of Algorithm 1.
"""
from collections import deque

import numpy as np
from scipy.signal import welch

from .pos import POSUndefinedError, PULSE_RATE_BPM, pos_signal, pos_window_frames


def skin_rgb(frame, bbox):
    """Spatial RGB mean over the application's forehead/cheek pixel selection.

    The three rectangles are the existing application's ROI approximation,
    not the paper's OC-SVM skin-pixel selection (section V.A).
    """
    height, width = frame.shape[:2]
    x1, y1, x2, y2 = np.asarray(bbox, dtype=int)
    x1, x2 = np.clip([x1, x2], 0, width)
    y1, y2 = np.clip([y1, y2], 0, height)
    w, h = x2 - x1, y2 - y1
    if min(w, h) < 20:
        raise ValueError("Face ROI is too small")
    regions = [(0.25, 0.15, 0.75, 0.35), (0.10, 0.50, 0.40, 0.72),
               (0.60, 0.50, 0.90, 0.72)]
    total = np.zeros(3, dtype=np.float64)
    count = 0
    for left, top, right, bottom in regions:
        roi = frame[y1 + int(top*h):y1 + int(bottom*h),
                    x1 + int(left*w):x1 + int(right*w)]
        total += roi.sum(axis=(0, 1), dtype=np.float64)[::-1]
        count += roi.shape[0] * roi.shape[1]
    return total / count  # Algorithm 1 step 3: average pixels, not ROI means.


class PulseGate:
    """Existing application policy, evaluated separately from paper POS.

    window/stride are the BPM/SNR evaluation cadence, NOT the POS window/hop.
    POS always uses 1.6 seconds, a one-frame hop and the entire continuous prefix.
    """

    def __init__(self, fps=30.0, window=120, stride=15, min_snr=0.5):
        if (not np.isfinite(fps) or fps <= 2 * PULSE_RATE_BPM[1] / 60
                or not isinstance(window, int) or window < 60
                or not isinstance(stride, int) or stride < 1 or not np.isfinite(min_snr)):
            raise ValueError("Invalid pulse window settings")
        self.pos_window = pos_window_frames(fps)
        if window < self.pos_window:
            raise ValueError("Evaluation window must contain a complete POS window")
        self.fps, self.window, self.stride, self.min_snr = fps, window, stride, min_snr
        self.reset()

    def reset(self):
        self.samples = deque(maxlen=self.window)
        self.times = deque(maxlen=self.window)
        self.bpms = deque(maxlen=3)
        # Each request is bounded to 300 frames by FacePipeline. Retain the
        # continuous prefix so overlap contributions are not lost at the edge
        # of the shorter BPM/SNR evaluation buffer.
        self.pos_samples = []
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
            if abs(gap - 1/self.fps) > 0.5/self.fps:
                self.reset()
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
            self.bpms.clear()
            self.result = {"status": "FAKE", "bpm": None, "snr_db": None,
                           "reason": "POS_UNDEFINED"}
            self._log(timestamp)
            return dict(self.result)
        # Application-only spectral estimate. Algorithm 1 itself returns H.
        freq, power = welch(pulse, fs=self.fps, nperseg=len(pulse), nfft=max(2048, len(pulse)))
        band = (freq >= PULSE_RATE_BPM[0] / 60) & (freq <= PULSE_RATE_BPM[1] / 60)
        peak = freq[band][np.argmax(power[band])]
        signal = band & ((abs(freq-peak) <= 0.15) | (abs(freq-2*peak) <= 0.15))
        energy = power[band].sum()
        snr = float(10*np.log10(max(power[signal].sum(), 1e-20) /
                               max(power[band & ~signal].sum(), 1e-20)))
        bpm = float(peak*60)
        self.bpms.append(bpm)
        status = "COLLECTING"
        if energy < 1e-12 or snr < self.min_snr:
            status = "FAKE"
            self.bpms.clear()
        elif len(self.bpms) == 3:
            status = "REAL" if np.std(self.bpms) <= 10 else "FAKE"
        self.result = {"status": status, "bpm": bpm, "snr_db": snr}
        self._log(timestamp)
        return dict(self.result)

    def _log(self, timestamp):
        snr, bpm = self.result["snr_db"], self.result["bpm"]
        snr_text = f"{snr:.2f}" if snr is not None else "N/A"
        bpm_text = f"{bpm:.1f}" if bpm is not None else "N/A"
        print(
            f"[rPPG] t={timestamp:.3f}s | SNR_est={snr_text} dB | "
            f"nguong_app={self.min_snr:.2f} | BPM={bpm_text} | "
            f"POS_l={self.pos_window} | POS_hop=1 | eval_window={self.window} | "
            f"cua_so={len(self.bpms)}/{self.bpms.maxlen} | status={self.result['status']} | "
            f"reason={self.result.get('reason', '-')}",
            flush=True,
        )
