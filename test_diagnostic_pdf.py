"""Check raw/processed PDF layout and preservation of diagnostic plot inputs."""

import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
import numpy as np

import analyze_existing_sdfits_test as analyzer


class DiagnosticPdfTests(unittest.TestCase):
    def tearDown(self):
        plt.close("all")

    def entries(self):
        channel = np.arange(1024)
        diagnostic = analyzer.IfDiagnosticSeries(
            channel=channel,
            spectral_axis=110.0 + channel * 0.00001,
            spectral_axis_unit="GHz",
            elapsed_seconds=np.arange(300, dtype=float),
            modes=np.asarray(["ON", "HOT", "OFF"] * 100),
            weighted_mean_spectra={mode: np.sin(channel / 20) + offset
                                   for offset, mode in enumerate(("ON", "HOT", "OFF"))},
            spectral_integrated_intensity=np.sin(np.arange(300) / 10),
            intensity_unit="K",
            integrated_intensity_unit="K GHz",
            raw_total_counts=np.arange(300, dtype=float) + 1000,
            spur_candidate_channels=(30, 31),
        )
        return [
            (analyzer.ConversionProduct(
                line_name="13CO(1-0)", stream_name=stream,
                path=Path(f"{stream}.fits")), diagnostic)
            for stream in ("2LL", "2RL", "3LL", "3RL", "4LL", "4RL", "5LL", "5RL", "COMBINED")
        ]

    def test_pages_keep_all_ifs_and_samples_including_combined_and_ranges(self):
        for stage, panel, ranges, statistic in (
            ("processed", "combined", None, "median"),
            ("raw-precalibration", "spectrum", None, "median"),
            ("raw-precalibration-velocity-range", "spectrum",
             {product.stream_name: (100, 500) for product, _ in self.entries()}, "median"),
            ("raw-precalibration", "total-power", None, "median"),
            ("raw-precalibration", "total-power-count-deviation", None, "median"),
            ("raw-precalibration", "total-power", None, "mean"),
            ("raw-precalibration", "total-power-count-deviation", None, "mean"),
        ):
            with self.subTest(stage=stage, panel=panel, statistic=statistic):
                is_raw = stage.startswith("raw")
                entries = self.entries()[:-1] if is_raw else self.entries()
                seen = []
                for page, figure in enumerate(analyzer.create_line_diagnostic_summary_pages(
                    entries, stage=stage, panel=panel, spectrum_channel_ranges=ranges,
                    total_power_statistic=statistic,
                ), 1):
                    self.assertEqual(page, 1)
                    self.assertIn(f"{len(entries)} IF product(s)",
                                  " ".join(figure._suptitle.get_text().split()))
                    self.assertEqual(
                        figure._suptitle.get_text().splitlines()[0],
                        f"{entries[0][0].line_name} | {stage} quick-look | {len(entries)} IF product(s)",
                    )
                    self.assertNotIn(" | page ", figure._suptitle.get_text())
                    if not is_raw:
                        self.assertAlmostEqual(figure.get_figwidth(), 25.5)
                        self.assertAlmostEqual(figure.get_figheight(), 35.1)
                        self.assertEqual(len(figure.axes), 18)
                    if panel in ("spectrum", "combined"):
                        axes = [axis for axis in figure.axes
                                if axis.get_title() in {product.stream_name for product, _ in entries}
                                or "weighted mean" in axis.get_title()]
                        for axis in axes:
                            seen.append(axis.get_title().split(":")[0])
                            self.assertEqual(len(axis.lines[0].get_xdata()), 1024)
                            np.testing.assert_array_equal(axis.lines[0].get_ydata(),
                                                          entries[0][1].weighted_mean_spectra["ON"])
                            if ranges:
                                np.testing.assert_allclose(axis.get_xlim(),
                                                          entries[0][1].spectral_axis[[100, 500]])
                    else:
                        axes = [axis for axis in figure.axes
                                if axis.get_title() in {product.stream_name for product, _ in entries}]
                        self.assertIn(analyzer.RAW_TOTAL_POWER_TITLES[panel], figure._suptitle.get_text())
                        self.assertIn(
                            f"{analyzer.RAW_TOTAL_POWER_TITLES[panel]} | 10 s {statistic}",
                            figure._suptitle.get_text().splitlines(),
                        )
                        self.assertNotIn("MAD", figure._suptitle.get_text())
                        figure.canvas.draw()
                        bounds = [axis.title.get_window_extent(figure.canvas.get_renderer())
                                  for axis in axes]
                        for bound in bounds:
                            self.assertGreaterEqual(bound.x0, 0)
                            self.assertLessEqual(bound.x1, figure.bbox.width)
                        for left, right in zip(bounds, bounds[1:]):
                            if abs(left.y0 - right.y0) < 1:
                                self.assertLess(left.x1, right.x0)
                        for axis in axes:
                            self.assertEqual(axis.title.get_fontsize(), 36)
                            seen.append(axis.get_title().split(" | ")[0])
                            points = [line for line in axis.lines
                                      if line.get_label().startswith(("ON:", "HOT:", "OFF:"))]
                            self.assertEqual(sum(len(line.get_xdata()) for line in points), 90)
                            self.assertFalse(any(hasattr(artist, "get_sizes")
                                                 for artist in axis.collections))
                    if panel == "combined":
                        time_axes = [axis for axis in figure.axes if "total power vs time" in axis.get_title()]
                        for axis in time_axes:
                            self.assertEqual(sum(len(artist.get_offsets()) for artist in axis.collections), 300)
                    plt.close(figure)
                self.assertEqual(seen, [product.stream_name for product, _ in entries])

    def test_single_if_statistics_title_stays_on_one_line_and_inside_page(self):
        for panel in analyzer.RAW_TOTAL_POWER_TITLES:
            for statistic in ("median", "mean"):
                with self.subTest(panel=panel, statistic=statistic):
                    figure = analyzer.create_line_diagnostic_summary_figure(
                        self.entries()[:1], stage="raw-precalibration", panel=panel,
                        total_power_statistic=statistic,
                    )
                    self.assertIn(
                        f"{analyzer.RAW_TOTAL_POWER_TITLES[panel]} | 10 s {statistic}",
                        figure._suptitle.get_text().splitlines(),
                    )
                    self.assertEqual(len(figure._suptitle.get_text().splitlines()), 2)
                    figure.canvas.draw()
                    axis = figure.axes[0]
                    self.assertAlmostEqual(figure._suptitle.get_fontsize(), 28.6)
                    self.assertAlmostEqual(axis.title.get_fontsize(), 23.4)
                    self.assertAlmostEqual(axis.xaxis.label.get_fontsize(), 11.7)
                    self.assertAlmostEqual(axis.yaxis.label.get_fontsize(), 11.7)
                    self.assertAlmostEqual(axis.yaxis.get_offset_text().get_fontsize(), 10.4)
                    self.assertTrue(all(abs(text.get_fontsize() - 7.8) < 1e-9
                                        for text in axis.get_legend().get_texts()))
                    # New ticks created by a later layout/limit change keep the scale.
                    axis.set_xlim(0, 31)
                    figure.canvas.draw()
                    self.assertTrue(all(abs(text.get_fontsize() - 10.4) < 1e-9
                                        for text in axis.get_xticklabels()))
                    bounds = figure._suptitle.get_window_extent(figure.canvas.get_renderer())
                    self.assertGreaterEqual(bounds.x0, 0)
                    self.assertLessEqual(bounds.x1, figure.bbox.width)
                    self.assertLessEqual(bounds.y1, figure.bbox.height)
                    plt.close(figure)
        for factory in (
            lambda: analyzer.create_line_diagnostic_summary_figure(
                self.entries()[:1], stage="raw-precalibration", panel="spectrum"),
            lambda: analyzer.create_if_diagnostic_figure(
                *self.entries()[0], stage="raw-precalibration", panel="spectrum"),
        ):
            figure = factory()
            figure.canvas.draw()
            axis = figure.axes[0]
            self.assertAlmostEqual(axis.title.get_fontsize(), 23.4)
            self.assertAlmostEqual(axis.yaxis.get_offset_text().get_fontsize(), 6.5)
            self.assertAlmostEqual(axis.child_axes[0].xaxis.label.get_fontsize(),
                                   axis.xaxis.label.get_fontsize())
            plt.close(figure)
        figure = analyzer.create_line_diagnostic_summary_figure(
            self.entries()[:2], stage="raw-precalibration", panel="total-power")
        self.assertGreater(figure._suptitle.get_fontsize(), 28.6)
        self.assertLessEqual(figure._suptitle.get_fontsize(), 44)
        self.assertTrue(all(axis.title.get_fontsize() == 36 for axis in figure.axes))
        plt.close(figure)
        figure = analyzer.create_line_diagnostic_summary_figure(
            self.entries()[:8], stage="raw-precalibration", panel="total-power")
        self.assertEqual(figure._suptitle.get_fontsize(), 44)
        plt.close(figure)
        shared = [(replace(product, line_name=analyzer.RAW_SHARED_LOWER_LINE_NAME), diagnostic)
                  for product, diagnostic in self.entries()[:2]]
        figure = analyzer.create_line_diagnostic_summary_figure(
            shared, stage="raw-precalibration", panel="total-power")
        figure.canvas.draw()
        bounds = figure._suptitle.get_window_extent(figure.canvas.get_renderer())
        self.assertGreaterEqual(bounds.x0, 0)
        self.assertLessEqual(bounds.x1, figure.bbox.width)
        self.assertEqual(len(figure._suptitle.get_text().splitlines()), 2)
        self.assertLess(figure._suptitle.get_fontsize(), 44)
        self.assertTrue(all(axis.title.get_fontsize() == 36 for axis in figure.axes))
        plt.close(figure)
        figure = analyzer.create_line_diagnostic_summary_figure(
            self.entries()[:1], stage="processed")
        self.assertEqual(figure._suptitle.get_fontsize(), 16)
        plt.close(figure)

    def test_raw_lower_group_shares_ifs_ignores_velocity_and_preserves_originals(self):
        first = self.entries()[:2]
        second = [(replace(product, line_name="C18O(1-0)"),
                   replace(diagnostic, velocity_axis_kms=np.arange(1024) + 1000))
                  for product, diagnostic in first]
        # Include an IF present only for C18O and reverse line order.
        second.append((replace(second[0][0], stream_name="4LL"), second[0][1]))
        groups = analyzer.group_raw_diagnostic_plots({"C18O(1-0)": second, "13CO(1-0)": first})
        self.assertEqual(list(groups), [analyzer.RAW_SHARED_LOWER_LINE_NAME])
        shared = groups[analyzer.RAW_SHARED_LOWER_LINE_NAME]
        self.assertEqual([product.stream_name for product, _ in shared], ["2LL", "2RL", "4LL"])
        self.assertIs(shared[0][1], first[0][1])
        self.assertEqual(first[0][0].line_name, "13CO(1-0)")
        self.assertEqual(second[0][0].line_name, "C18O(1-0)")
        self.assertEqual(analyzer.group_raw_diagnostic_plots({"C18O(1-0)": second}),
                         {"C18O(1-0)": second})

    def test_raw_lower_group_keeps_different_plot_data_separate(self):
        product, diagnostic = self.entries()[0]
        counts = diagnostic.raw_total_counts.copy()
        counts[0] = np.nan
        left = replace(diagnostic, raw_total_counts=counts)
        right = replace(left, raw_total_counts=counts.copy())
        inputs = {"13CO(1-0)": [(product, left)],
                  "C18O(1-0)": [(replace(product, line_name="C18O(1-0)"), right)]}
        self.assertEqual(list(analyzer.group_raw_diagnostic_plots(inputs)),
                         [analyzer.RAW_SHARED_LOWER_LINE_NAME])
        for changed in (
            replace(right, raw_total_counts=diagnostic.raw_total_counts),
            replace(right, spectral_axis=diagnostic.spectral_axis + 0.1),
            replace(right, weighted_mean_spectra={"ON": np.zeros(1024)}),
            replace(right, flagged_row_count=1),
        ):
            inputs["C18O(1-0)"] = [(replace(product, line_name="C18O(1-0)"), changed)]
            self.assertEqual(list(analyzer.group_raw_diagnostic_plots(inputs)),
                             ["13CO(1-0)", "C18O(1-0)"])

    def test_raw_exports_share_lower_plots_but_keep_both_qc_records_and_processed(self):
        titles = {}

        class RecordingPdf(PdfPages):
            def __init__(self, path):
                super().__init__(path)
                self.path = Path(path)
                titles[self.path] = []

            def savefig(self, figure, **kwargs):
                titles[self.path].append(figure._suptitle.get_text())
                super().savefig(figure, **kwargs)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            original, diagnostic = self.entries()[0]
            diagnostic = replace(diagnostic, row_count=300)
            products = [replace(original, line_name=line, stream_name=stream,
                                path=root / f"{index}.fits")
                        for index, (line, stream) in enumerate((
                            ("12CO(2-1)", "1LU"), ("12CO(1-0)", "2LU"),
                            ("13CO(1-0)", "2LL"), ("C18O(1-0)", "2LL"),
                        ))]
            for product in products:
                product.path.write_bytes(b"synthetic source identity")
            for stage in ("raw-precalibration", "processed"):
                with self.subTest(stage=stage), \
                     mock.patch.object(analyzer, "read_diagnostic_scantable", return_value=SimpleNamespace()), \
                     mock.patch.object(analyzer, "calculate_if_diagnostics", return_value=diagnostic), \
                     mock.patch.object(analyzer, "raw_diagnostic_lsrk_axis_kms", return_value=np.arange(1024)), \
                     mock.patch("matplotlib.backends.backend_pdf.PdfPages", RecordingPdf):
                    pdf, pngs, qc = analyzer.save_if_diagnostic_plots(
                        products, root / stage, "shared", stage=stage,
                    )
                    document = json.loads(qc.read_text())
                    self.assertEqual(document["product_count"], 4)
                    self.assertEqual({item["line_name"] for item in document["products"]},
                                     {product.line_name for product in products})
                    if stage == "raw-precalibration":
                        self.assertEqual(len(pngs), 15)
                        shared_pngs = [path for path in pngs if "13CO_C18O_1-0" in path.name]
                        self.assertEqual(len(shared_pngs), 5)
                        self.assertTrue(all(path.is_file() for path in shared_pngs))
                        self.assertEqual(len(document["raw_plot_groups"]), 3)
                        for path in (pdf, analyzer.total_power_statistic_pdf_path(pdf, "mean")):
                            self.assertEqual(len(titles[path]), 9)
                            self.assertEqual(sum(analyzer.RAW_SHARED_LOWER_LINE_NAME in title
                                                 for title in titles[path]), 3)
                    else:
                        self.assertEqual(len(pngs), 4)
                        self.assertFalse(any("13CO_C18O" in path.name for path in pngs))
                        self.assertEqual(len(titles[pdf]), 4)
                        self.assertEqual(sum("quick-look" in title for title in titles[pdf]), 4)
                        auxiliary = analyzer.reference_time_auxiliary_path(pdf)
                        self.assertTrue(auxiliary.is_file())
                        self.assertTrue(titles[auxiliary])
                        self.assertTrue(all("quick-look" not in title for title in titles[auxiliary]))

    def test_processed_positive_review_tables_move_to_companion_and_keep_qc_candidates(self):
        titles = {}

        class RecordingPdf(PdfPages):
            def __init__(self, path):
                super().__init__(path)
                self.path = Path(path)
                titles[self.path] = []

            def savefig(self, figure, **kwargs):
                titles[self.path].append(figure._suptitle.get_text())
                super().savefig(figure, **kwargs)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            original, template = self.entries()[0]
            products, diagnostics = [], []
            for stream in ("2LL", "2RL", "3LL", "3RL"):
                product = replace(original, stream_name=stream, path=root / f"{stream}.fits")
                product.path.write_bytes(b"synthetic processed source")
                products.append(product)
                spectrum = np.ones(1024)
                if stream == "3RL":
                    spectrum[300] = 10
                diagnostics.append(replace(template,
                    weighted_mean_spectra={"ON": spectrum}, row_count=300,
                    modes=np.asarray(["ON"] * 300), spur_candidate_channels=(),
                ))
            with (
                mock.patch.object(analyzer, "read_diagnostic_scantable", return_value=SimpleNamespace()),
                mock.patch.object(analyzer, "calculate_if_diagnostics", side_effect=diagnostics),
                mock.patch("matplotlib.backends.backend_pdf.PdfPages", RecordingPdf),
            ):
                pdf, pngs, qc = analyzer.save_if_diagnostic_plots(
                    products, root / "reports", "positive", stage="processed",
                )
            self.assertEqual(len(titles[pdf]), 1)
            self.assertIn("processed quick-look", titles[pdf][0])
            auxiliary = analyzer.reference_time_auxiliary_path(pdf)
            self.assertEqual(len(titles[auxiliary]), 2)
            self.assertIn("cause-screening guidance", titles[auxiliary][0])
            self.assertIn("cross-IF screening candidates", titles[auxiliary][1])
            self.assertEqual(len(pngs), 4)
            comparison = json.loads(qc.read_text())["cross_if_comparison"]
            self.assertEqual(comparison["candidate_count"], 1)
            self.assertEqual(comparison["cause_hint_summary_count"], 1)
            self.assertEqual(comparison["candidates"][0]["stream_name"], "3RL")

    def test_save_rasterizes_data_preserves_text_and_restores_flags_even_on_failure(self):
        for failure in (False, True):
            with self.subTest(failure=failure):
                figure, axis = plt.subplots()
                line, = axis.plot(np.arange(10000), np.sin(np.arange(10000)))
                points = axis.scatter([1, 2], [3, 4], rasterized=True)
                band = axis.axvspan(3, 4, alpha=0.3)
                text = axis.set_xlabel("Frequency [GHz]")
                original = line.get_xydata().copy()

                def save(page, **kwargs):
                    self.assertIs(page, figure)
                    self.assertEqual(kwargs["dpi"], 150)
                    self.assertTrue(all(artist.get_rasterized() for artist in (line, points, band)))
                    self.assertFalse(text.get_rasterized())
                    self.assertFalse(axis.get_rasterized())
                    self.assertFalse(axis.spines["left"].get_rasterized())
                    if failure:
                        raise OSError("simulated full disk")

                pdf = mock.Mock()
                pdf.savefig.side_effect = save
                if failure:
                    with self.assertRaises(OSError):
                        analyzer.save_diagnostic_pdf_page(pdf, figure)
                else:
                    analyzer.save_diagnostic_pdf_page(pdf, figure)
                self.assertFalse(line.get_rasterized())
                self.assertTrue(points.get_rasterized())
                self.assertFalse(band.get_rasterized())
                np.testing.assert_array_equal(line.get_xydata(), original)
                plt.close(figure)

    def test_written_pdf_contains_images_and_fonts(self):
        figure = analyzer.create_line_diagnostic_summary_figure(
            self.entries()[:2], stage="processed",
        )
        output = io.BytesIO()
        with PdfPages(output) as pdf:
            analyzer.save_diagnostic_pdf_page(pdf, figure)
        data = output.getvalue()
        self.assertTrue(data.startswith(b"%PDF-"))
        self.assertIn(b"/Subtype /Image", data)
        self.assertIn(b"/Type /Font", data)


if __name__ == "__main__":
    unittest.main()
