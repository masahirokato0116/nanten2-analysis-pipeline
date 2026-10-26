import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import numpy as np
import pandas as pd
import analyze_existing_sdfits_test as analyzer
import inspect_flag_counts


class TotalPowerTests(unittest.TestCase):
    def test_statistics_exclude_invalid_and_keep_modes_separate(self):
        result = analyzer.total_power_statistics(
            np.array([0, 1, 10, 11, 20, np.nan]),
            np.array([90, 110, 190, 210, np.nan, 999]))
        self.assertEqual(result["valid_dumps"], 4)
        self.assertEqual(result["median_counts"], 150)
        self.assertAlmostEqual(result["robust_sigma_percent"], 49.42)
        self.assertEqual([b["median_counts"] for b in result["bins"]], [100, 200])
        self.assertEqual([b["mean_counts"] for b in result["bins"]], [100, 200])
        self.assertAlmostEqual(result["bins"][0]["mad_sigma_counts"], 14.826)

    def test_bin_mean_retains_brief_excursion_and_uses_valid_dumps_only(self):
        result = analyzer.total_power_statistics(
            [0, 1, 2, 9.9, 10, 20, np.nan],
            [90, 100, 410, np.nan, 100, 150, 999],
        )
        self.assertEqual(result["valid_dumps"], 5)
        self.assertEqual(result["median_counts"], 100)
        self.assertEqual([item["count"] for item in result["bins"]], [3, 1, 1])
        self.assertEqual([item["median_counts"] for item in result["bins"]], [100, 100, 150])
        self.assertEqual([item["mean_counts"] for item in result["bins"]], [200, 100, 150])
        self.assertAlmostEqual(result["bins"][0]["mad_sigma_counts"], 14.826)

    def test_zero_empty_singleton(self):
        self.assertIsNone(analyzer.total_power_statistics([0, 1], [-1, 1])["robust_sigma_percent"])
        self.assertEqual(analyzer.total_power_statistics([0], [np.nan])["bins"], [])
        self.assertIsNone(analyzer.total_power_statistics([0], [12])["bins"][0]["mad_sigma_counts"])
        with self.assertRaises(ValueError):
            analyzer.total_power_statistics([0], [1], 0)

    def test_counts_are_channel_sum_not_frequency_integral(self):
        scantable = SimpleNamespace(data=np.array([[1., 2., 3.], [2., 3., 4.], [1., np.nan, 3.]]),
            table=pd.DataFrame({"FLAGROW": [False, True, False]}), meta={}, history={})
        with patch.object(analyzer, "observation_modes", return_value=np.array(["ON"] * 3)), \
             patch.object(analyzer, "integration_times_seconds", return_value=np.ones(3)), \
             patch.object(analyzer, "elapsed_seconds_from_table", return_value=np.arange(3)), \
             patch.object(analyzer, "_spectral_integral_per_row", return_value=(np.array([.4, .6, .2]), np.arange(3), "GHz")):
            result = analyzer.calculate_if_diagnostics(scantable, raw_detector_values=True)
        np.testing.assert_allclose(result.raw_total_counts, [6, np.nan, np.nan], equal_nan=True)

    def test_raw_plot_centers_each_mode_in_counts_and_percent(self):
        import matplotlib.pyplot as plt
        diagnostic = analyzer.IfDiagnosticSeries(
            channel=np.arange(3), spectral_axis=np.arange(3), spectral_axis_unit="GHz",
            elapsed_seconds=np.array([0., 1., 2., 10.] * 2), modes=np.array(["ON"] * 4 + ["HOT"] * 4),
            weighted_mean_spectra={"ON": np.ones(3), "HOT": np.ones(3)}, spectral_integrated_intensity=np.ones(8),
            intensity_unit="raw detector units", integrated_intensity_unit="raw detector units GHz",
            raw_total_counts=np.array([900., 1000., 4100., 1000., 9000., 10000., 41000., 10000.]))
        for count_units, statistic in ((True, "median"), (False, "median"),
                                       (True, "mean"), (False, "mean")):
            fig, ax = plt.subplots()
            try:
                analyzer._plot_raw_total_power(ax, diagnostic, count_units=count_units,
                                               total_power_statistic=statistic)
                points = [line for line in ax.lines if line.get_label().startswith(("ON:", "HOT:"))]
                self.assertEqual(len(points), 2)
                for point, spread in zip(points, (100, 1000)):
                    center = 10 * spread
                    scale = 1 if count_units else 100 / center
                    excursion = center if statistic == "mean" else 0
                    np.testing.assert_allclose(point.get_xdata(), [1, 10])
                    np.testing.assert_allclose(point.get_ydata(), [excursion * scale, 0])
                self.assertEqual(len(ax.containers), 0)
                self.assertEqual(len(ax.collections), 0)
                zero_lines = [line for line in ax.lines if line.get_linestyle() == "-"]
                self.assertEqual(len(zero_lines), 1)
                np.testing.assert_allclose(zero_lines[0].get_ydata(), [0, 0])
                self.assertEqual(zero_lines[0].get_linewidth(), 2.5)
                self.assertIn("each mode median", ax.get_ylabel())
                self.assertIn("raw counts" if count_units else "%", ax.get_ylabel())
                self.assertIn("median=1e+03", ax.get_legend_handles_labels()[1][0])
                self.assertEqual("Raw", ax.get_title())
                fig.canvas.draw()
            finally:
                plt.close(fig)

    def test_flag_history_distinguished_from_row_flags(self):
        table = SimpleNamespace(table=pd.DataFrame({"FLAGROW": [False, True]}),
            history={"post_qc_spur_promoted_candidates": "[3]", "post_qc_spur_mode": "flag"})
        with patch.object(analyzer, "read_diagnostic_scantable", return_value=table):
            report = inspect_flag_counts.audit(Path("synthetic.fits"), "1LU")
        self.assertTrue(report["candidate_history_present"])
        self.assertEqual(report["flagrow_count"], 1)
        self.assertEqual(report["spur_candidate_channels"], (3,))
        self.assertEqual(report["repaired_count"], 0)


if __name__ == "__main__":
    unittest.main()
