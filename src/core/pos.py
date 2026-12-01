
from math import ceil

import numpy as np


POS_WINDOW_SECONDS = 1.6
PULSE_RATE_BPM = (40.0, 240.0)  # Range discussed in section V.C, not a filter.


class POSUndefinedError(ValueError):
    """The paper's normalization or alpha ratio is undefined for the input."""


def pos_window_frames(fps):
    """Convert the paper's 1.6 s to whole frames (round up if non-integral)."""
    if not np.isfinite(fps) or fps <= 0:
        raise ValueError("FPS must be positive and finite")
    return ceil(POS_WINDOW_SECONDS * fps)


def pos_signal(rgb, window_length):
    """Algorithm 1, steps 1 and 4-10, on an N x 3 array ordered R, G, B.

    Every complete l-frame window contributes h-mean(h) to H. There is no
    detrending, band-pass filtering, window weighting, overlap-count division,
    SNR threshold or liveness classification in this function.

    A zero denominator is reported, not replaced with an epsilon or a made-up
    pulse. The paper gives no fallback for this mathematically undefined case.
    """
    colors = np.asarray(rgb, dtype=np.float64)
    if colors.ndim != 2 or colors.shape[1] != 3:
        raise ValueError("POS input must have shape (N, 3) in RGB order")
    if not np.isfinite(colors).all() or np.any(colors < 0):
        raise ValueError("POS input must contain finite non-negative RGB values")
    if not isinstance(window_length, (int, np.integer)) or window_length < 2:
        raise ValueError("POS window must contain at least two frames")

    pulse = np.zeros(len(colors), dtype=np.float64)  # Step 1: H = zeros(1,N).
    projection = np.array([[0., 1., -1.], [-2., 1., 1.]])  # Eq. (33).
    # Python's exclusive end index implements paper's inclusive m -> n.
    # The first window includes frames 0..l-1; the last includes frame N-1.
    for end in range(window_length, len(colors) + 1):
        start = end - window_length  # Step 4; advance by exactly one frame.
        window = colors[start:end]
        mean = window.mean(axis=0)
        if np.any(mean == 0):
            raise POSUndefinedError("POS temporal RGB mean is zero")
        normalized = (window / mean).T  # Step 5: Cn = C / temporal mean(C).
        s1, s2 = projection @ normalized  # Step 6.
        sigma1, sigma2 = np.std(s1, ddof=1), np.std(s2, ddof=1)
        if sigma2 == 0:
            raise POSUndefinedError("POS sigma(S2) is zero; alpha is undefined")
        h = s1 + (sigma1 / sigma2) * s2  # Step 7 / Eq. (34); PLUS sign.
        pulse[start:end] += h - h.mean()  # Step 8: overlap-add, without averaging.
    return pulse
