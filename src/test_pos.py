"""Mathematical checks for the supplied paper's Algorithm 1, independent of UI/DB."""
import unittest
from unittest.mock import patch

import numpy as np

from .core.pos import POSUndefinedError, pos_signal, pos_window_frames
from .core.rppg_liveness import PulseGate, skin_rgb


class PaperPOSTests(unittest.TestCase):
    def test_hand_calculated_overlap_add_includes_first_and_last_windows(self):
        # R=B=1; G=[2,4,6]. For l=2 the two h segments are
        # [-2/3,2/3] and [-2/5,2/5]. Their sum is [-2/3,4/15,2/5].
        # Dividing by overlap counts, missing the first/last window, or
        # changing the tuning sign would produce a different answer.
        rgb = np.array([[1., 2., 1.], [1., 4., 1.], [1., 6., 1.]])
        np.testing.assert_allclose(pos_signal(rgb, 2), [-2/3, 4/15, 2/5], atol=1e-14)

    def test_window_duration_matches_paper_at_20fps_and_application_at_30fps(self):
        self.assertEqual(pos_window_frames(20), 32)
        self.assertEqual(pos_window_frames(30), 48)
        self.assertEqual(pos_window_frames(29.97), 48)
        self.assertEqual(PulseGate().pos_window, 48)

    def test_no_output_before_one_full_window_and_no_filter_on_output(self):
        # An analytic single-window example: only G varies; S1=S2, alpha=1,
        # so H is exactly twice the normalized G variation. 5 Hz intentionally
        # lies outside both the old filter and the application's HR search band.
        n = np.arange(48)
        wave = .01 * np.sin(2 * np.pi * 8 * n / 48)
        rgb = np.column_stack((np.full(48, 80.), 100 * (1 + wave), np.full(48, 60.)))
        np.testing.assert_array_equal(pos_signal(rgb[:-1], 48), np.zeros(47))
        np.testing.assert_allclose(pos_signal(rgb, 48), 2 * wave, atol=1e-14)
        self.assertEqual(pos_signal(np.empty((0, 3)), 48).size, 0)

    def test_temporal_normalization_is_invariant_to_channel_gains(self):
        n = np.arange(120)
        wave = np.sin(2 * np.pi * 1.2 * n / 30)
        rgb = np.array([80., 100., 60.]) * (1 + wave[:, None] * [.002, .01, .006])
        original = rgb.copy()
        np.testing.assert_allclose(pos_signal(rgb, 48), pos_signal(rgb * [1.5, .7, 2.], 48), atol=1e-12)
        np.testing.assert_array_equal(rgb, original)

    def test_undefined_denominators_are_reported_without_synthetic_signal(self):
        for rgb in (np.ones((48, 3)), np.tile([0., 100., 80.], (48, 1)),
                    np.tile([[1., 1.125, .875], [1., .875, 1.125]], (24, 1))):
            with self.subTest(first_row=rgb[0]):
                with self.assertRaises(POSUndefinedError):
                    pos_signal(rgb, 48)
        gate = PulseGate()
        with patch('builtins.print'):
            for n in range(120):
                result = gate.update([120., 100., 80.], n / 30)
        self.assertEqual(result, {'status': 'FAKE', 'bpm': None, 'snr_db': None, 'reason': 'POS_UNDEFINED'})

    def test_invalid_input_is_rejected(self):
        for rgb in (np.ones((48, 2)), np.full((48, 3), np.nan),
                    np.full((48, 3), np.inf), -np.ones((48, 3))):
            with self.assertRaises(ValueError):
                pos_signal(rgb, 48)
        for fps in (0, -1, np.nan, np.inf):
            with self.assertRaises(ValueError):
                pos_window_frames(fps)
        for length in (0, 1, 1.6):
            with self.assertRaises(ValueError):
                pos_signal(np.ones((48, 3)), length)

    def test_spatial_mean_weights_each_selected_pixel_equally(self):
        frame = np.zeros((100, 100, 3), dtype=np.uint8)
        frame[15:35, 25:75] = [1, 2, 3]  # 1000 forehead pixels, BGR.
        frame[50:72, 10:40] = [10, 20, 30]  # 660 cheek pixels each.
        frame[50:72, 60:90] = [10, 20, 30]
        expected = (1000 * np.array([3., 2., 1.]) + 1320 * np.array([30., 20., 10.])) / 2320
        np.testing.assert_allclose(skin_rgb(frame, [0, 0, 100, 100]), expected)

    def test_application_search_includes_40_and_240_bpm(self):
        # This checks the separate application spectrum search, not POS itself.
        frequencies = np.array([0., 40/60, 1., 2., 4., 8.])
        for peak_index, bpm in ((1, 40.), (4, 240.)):
            with self.subTest(bpm=bpm):
                power = np.ones(6)
                power[peak_index] = 100
                gate = PulseGate()
                with patch('src.core.rppg_liveness.pos_signal', return_value=np.ones(120)), \
                        patch('src.core.rppg_liveness.welch', return_value=(frequencies, power)), \
                        patch('builtins.print'):
                    for n in range(120):
                        result = gate.update([120., 100., 80.], n / 30)
                self.assertEqual(result['bpm'], bpm)

    def test_gate_preserves_full_pos_prefix_and_resets_it_on_a_gap(self):
        from .core.pos import pos_signal as paper_pos
        gate = PulseGate()
        with patch('src.core.rppg_liveness.pos_signal', wraps=paper_pos) as extract, patch('builtins.print'):
            for n in range(150):
                gate.update([120., 100. + np.sin(n / 3), 80.], n / 30)
            self.assertEqual(len(gate.pos_samples), 150)
            self.assertEqual(len(gate.samples), 120)
            self.assertEqual(extract.call_count, 3)  # Existing application evaluation cadence.
            self.assertEqual(extract.call_args.args[1], 48)
            gate.update([120., 100., 80.], 10)
            self.assertEqual(len(gate.pos_samples), 1)
            self.assertEqual(gate.result['status'], 'COLLECTING')

    def test_attendance_compares_mean_of_all_measurable_windows_once_per_clip(self):
        from .core.face_pipeline import VideoPulse
        frequencies = np.array([1., 80/60, 1.5, 1.9, 2.3, 2.7, 3.7])
        for peaks, expected, count, status in [
                ([60, 80], 70., 2, 'FAKE'),          # Last BPM alone would pass.
                ([90, 60, 0], 75., 2, 'REAL'),       # Below threshold, then unmeasurable.
                ([0, 0], None, 0, 'FAKE')]:
            with self.subTest(peaks=peaks):
                spectra = []
                for peak in peaks:
                    power = np.zeros_like(frequencies)
                    if peak:
                        power.fill(8.)  # Measurable BPM counts even with low SNR.
                        power[np.argmin(abs(frequencies * 60 - peak))] = 10.
                    spectra.append((frequencies, power))
                frames = 120 + 15 * (len(peaks) - 1) + 7  # End mid-stride.
                samples = [([120., 100. + np.sin(n / 3), 80.], n / 30) for n in range(frames)]
                with patch('src.core.rppg_liveness.welch', side_effect=spectra), patch('builtins.print'):
                    result = VideoPulse(30., samples).check_liveness()
                self.assertEqual((result['bpm'], result['bpm_count'], result['status']), (expected, count, status))
                if count:
                    self.assertLess(result['snr_db'], 0)

    def test_time_gap_restarts_windows_but_keeps_valid_estimates_from_both_segments(self):
        from .core.face_pipeline import VideoPulse
        frequencies = np.array([1., 1.5])
        samples = [([120., 100. + np.sin(n / 3), 80.], start + n / 30)
                   for start in (0, 5) for n in range(120)]
        spectra = [(frequencies, np.array(power)) for power in ([0., 1.], [1., 0.])]
        with patch('src.core.rppg_liveness.welch', side_effect=spectra), patch('builtins.print'):
            result = VideoPulse(30., samples).check_liveness()
        self.assertEqual((result['bpm'], result['bpm_count'], result['status']), (75., 2, 'REAL'))


if __name__ == '__main__':
    unittest.main()
