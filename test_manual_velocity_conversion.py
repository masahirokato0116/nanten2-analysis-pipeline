"""Manual velocity selection must limit the conversion, not just the analysis."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd
from astropy.io import fits

import analyze_existing_sdfits_test as analyzer
import nanten2_pipeline as pipeline
import nanten2_raw_diagnostics as rawdiag
import nanten2_sdfits_converter as converter
from test_profile_velocity_slice import write_fits
from test_raw_necstdb_diagnostics import converter_module


CONFIG = '''[global]
channel_slice = [0, 200]
[[spectrometers]]
name = "2LU"
polariza = "XX"
db_stream_name = "xffts-board1"
[spectrometers.frequency_axis]
nchan = 32768
definition_mode = "first_center_and_delta"
first_channel_center_hz = 115671201800.0
channel_spacing_hz = -24414.0625
restfreq_hz = 115271201800.0
channel_slice = [10, 200]
'''


def write_slice(command, *, width=4, corrupt_history=False):
    path = Path(command[command.index("--out") + 1])
    stream = command[command.index("--stream-name") + 1]
    label = command[command.index("--vlsrk-kms-slice") + 1]
    history = {"vlsrk_kms_slice_cli": label,
        "vlsrk_slice_0": f"stream={stream};label={label};bounds=(100, 104);ref_mode=ON;t_unix=123;vcorr_kms=1.0"}
    if corrupt_history:
        history["vlsrk_kms_slice_cli"] = "[-999,999]"
    write_fits(path, width=width, include_history=False)
    with fits.open(path, mode="append") as hdul:
        hdul.append(fits.BinTableHDU.from_columns([
            fits.Column(name="KEY", format="80A", array=list(history)),
            fits.Column(name="VALUE", format="256A", array=list(history.values())),
        ], name="HISTORY"))


class ManualVelocityConversionTests(unittest.TestCase):
    def prepared(self, root):
        raw = root / "observation"
        raw.mkdir()
        config = root / "source.conf"
        config.write_text(CONFIG)
        return raw, config

    def convert(self, root, raw, config, *, runner=None, channel_mode="full", output_root=None):
        commands, events = [], []
        def run(command, **kwargs):
            commands.append(command)
            events.append("convert")
            if runner is None:
                write_slice(command)
            else:
                runner(command)
            return ""
        with patch.object(converter, "resolve_converter_command_prefix", return_value=("converter",)), \
             patch.object(converter, "preflight_converter_command"), \
             patch.object(converter, "inspect_available_spectral_tables", return_value={"necst-NANTEN2-data-spectral-xffts-board1": 2}), \
             patch.object(converter, "preflight_conversion_disk_space"), \
             patch.object(converter, "run_converter_with_live_log", side_effect=run), \
             patch.object(converter, "validate_converter_site_provenance"), \
             contextlib.redirect_stdout(io.StringIO()):
            paths = converter.convert_all(raw, root, ["2LU"], config, output_root=output_root,
                converter_channel_mode=channel_mode, conversion_velocity_range_kms=(-100, 120),
                raw_diagnostic_directory=root / "raw-cache",
                raw_diagnostic_callback=lambda cache: events.append("full raw plots"))
        return paths, commands, events

    def test_observation_workspace_contains_fits_and_effective_config(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            raw, config = self.prepared(root)
            work = root / "observation_pipeline"
            paths, commands, _ = self.convert(root, raw, config, output_root=work)
            effective = Path(commands[0][commands[0].index("--spectrometer-config") + 1])
            self.assertEqual(paths[0].parent, work / converter.OUTPUT_DIRECTORY)
            self.assertEqual(effective.parent, paths[0].parent)
            self.assertTrue(paths[0].is_file())
            self.assertFalse((root / converter.OUTPUT_DIRECTORY).exists())

    def test_sdfits_is_written_with_selected_channels_and_raw_plots_still_precede_conversion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw, config = self.prepared(root)
            paths, commands, events = self.convert(root, raw, config)
            self.assertEqual(events, ["full raw plots", "convert"])
            self.assertEqual(len(paths), 1)
            with fits.open(paths[0]) as hdul:
                self.assertEqual(hdul[1].data["DATA"].shape, (2, 4))
            self.assertNotIn("--channel-slice", commands[0])
            self.assertIn("--vlsrk-kms-slice", commands[0])
            bounds = json.loads(commands[0][commands[0].index("--vlsrk-kms-slice") + 1])
            self.assertLess(bounds[0], -100)
            self.assertGreater(bounds[1], 120)
            self.assertLess(-100 - bounds[0], 2)
            effective = Path(commands[0][commands[0].index("--spectrometer-config") + 1])
            self.assertTrue(effective.is_file())
            self.assertNotIn("channel_slice", effective.read_text())
            self.assertEqual(config.read_text(), CONFIG)
            self.assertFalse(list(paths[0].parent.glob(".*.staging-*.fits")))

    def test_explicit_velocity_takes_precedence_over_config_channel_slices(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw, config = self.prepared(root)
            _, commands, _ = self.convert(root, raw, config, channel_mode="config")
            self.assertIn("--vlsrk-kms-slice", commands[0])
            self.assertNotIn("--channel-slice", commands[0])

    def test_missing_or_mismatched_history_and_width_do_not_replace_previous_output(self):
        for failure in ("history", "width", "missing"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                raw, config = self.prepared(root)
                output = root / converter.OUTPUT_DIRECTORY / "observation-2LU.fits"
                output.parent.mkdir(parents=True)
                output.write_bytes(b"previous valid product")
                def run(command):
                    if failure == "missing":
                        write_fits(Path(command[command.index("--out") + 1]), include_history=False)
                    else:
                        write_slice(command, width=5 if failure == "width" else 4,
                                    corrupt_history=failure == "history")
                with self.assertRaises(RuntimeError):
                    self.convert(root, raw, config, runner=run)
                self.assertEqual(output.read_bytes(), b"previous valid product")
                self.assertFalse(list(output.parent.glob(".*.staging-*.fits")))

    def test_effective_config_changes_are_detected_before_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw, config = self.prepared(root)
            def run(command):
                write_slice(command)
                effective = Path(command[command.index("--spectrometer-config") + 1])
                effective.write_text(effective.read_text() + "\n# changed\n")
            with self.assertRaisesRegex(RuntimeError, "config"):
                self.convert(root, raw, config, runner=run)
            self.assertFalse((root / converter.OUTPUT_DIRECTORY / "observation-2LU.fits").exists())

    def test_manifest_reuse_requires_the_same_explicit_velocity_range(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw, config = self.prepared(root)
            paths, _, _ = self.convert(root, raw, config)
            args = pipeline.parse_args([str(raw), "--converter-config", str(config), "--stream", "2LU",
                                        "--velocity-range", "-100", "120"])
            with contextlib.redirect_stdout(io.StringIO()):
                manifest = pipeline.write_conversion_run_manifest(args=args, output_paths=paths, working_directory=root)
                self.assertEqual(pipeline.load_conversion_run_manifest(args=args, working_directory=root), tuple(paths))
            document = json.loads(manifest.read_text())
            self.assertEqual(document["schema_version"], 9)
            self.assertEqual(document["converter_channel_mode"], "velocity")
            self.assertEqual(document["conversion_spectral_policy"]["velocity_range_kms"], [-100, 120])
            self.assertEqual(document["products"][0]["velocity_slice"]["output_channel_count"], 4)
            for requested in (None, [-90, 120], [-110, 120]):
                args.velocity_range = requested
                with self.subTest(requested=requested), self.assertRaisesRegex(RuntimeError, "velocity-range"):
                    pipeline.load_conversion_run_manifest(args=args, working_directory=root)

    def test_pipeline_forwards_range_to_conversion_and_preserves_analysis_range(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw, config = self.prepared(root)
            output = root / converter.OUTPUT_DIRECTORY / "observation-2LU.fits"
            with patch.object(pipeline.Path, "cwd", return_value=root), \
                 patch.object(converter, "convert_all", return_value=[output]) as convert, \
                 patch.object(pipeline, "write_conversion_run_manifest", return_value=root / "run.json"), \
                 patch.object(analyzer, "main", return_value=0) as analyze, \
                 contextlib.redirect_stdout(io.StringIO()):
                result = pipeline.main([str(raw), "--converter-config", str(config),
                                        "--velocity-range", "-100", "120"])
            self.assertEqual(result, 0)
            self.assertEqual(convert.call_args.kwargs["conversion_velocity_range_kms"], (-100, 120))
            self.assertEqual(analyzer.parse_args(analyze.call_args.args[0]).velocity_range, [-100, 120])

    def test_invalid_velocity_is_rejected_before_raw_reads_or_conversion(self):
        for bounds in ([0, 0], [1, -1], [float("nan"), 120], [-100, float("inf")]):
            with self.subTest(bounds=bounds), patch.object(converter, "convert_all") as convert, \
                 contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(pipeline.main(["/raw", "--velocity-range", *map(str, bounds)]), 2)
            convert.assert_not_called()

    def test_reusing_cropped_sdfits_recollects_full_raw_diagnostics_without_conversion(self):
        for mode in ("full", "velocity"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                raw, config = self.prepared(root)
                output = root / converter.OUTPUT_DIRECTORY / "observation-2LU.fits"
                args = pipeline.parse_args([str(raw), "--converter-config", str(config)])
                manifest = pipeline.conversion_run_manifest_path(args=args, working_directory=root)
                manifest.parent.mkdir(parents=True)
                manifest.write_text(json.dumps({"converter_channel_mode": mode}))
                product = analyzer.ConversionProduct("12CO(1-0)", "2LU", output)
                with patch.object(pipeline.Path, "cwd", return_value=root), \
                     patch.object(pipeline, "load_conversion_run_manifest", return_value=(output,)), \
                     patch.object(converter, "resolve_converter_command_prefix", return_value=("converter",)), \
                     patch.object(converter, "inspect_available_spectral_tables") as inspect, \
                     patch.object(converter, "convert_all") as convert, \
                     patch.object(rawdiag, "load_diagnostics", return_value=([product], {})), \
                     patch.object(analyzer, "save_if_diagnostic_plots") as plot, \
                     patch.object(analyzer, "main", return_value=0) as analyze, \
                     contextlib.redirect_stdout(io.StringIO()):
                    result = pipeline.main([str(raw), "--converter-config", str(config),
                        "--skip-conversion", "--velocity-range", "-100", "120"])
                self.assertEqual(result, 0)
                convert.assert_not_called()
                if mode == "velocity":
                    inspect.assert_called_once()
                    self.assertTrue(plot.call_args.kwargs["main_plots_only"])
                    self.assertIsNotNone(analyze.call_args.kwargs["raw_diagnostic_cache"])
                else:
                    inspect.assert_not_called()
                    plot.assert_not_called()

    def test_converter_only_cli_also_forwards_manual_velocity(self):
        with patch.object(converter, "convert_all", return_value=[Path("cropped.fits")]) as convert, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(converter.main(["/raw", "--velocity-range", "-100", "120"]), 0)
        self.assertEqual(convert.call_args.kwargs["conversion_velocity_range_kms"], (-100, 120))

    def test_c18o_margin_uses_its_own_rest_frequency(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "multi.conf"
            config.write_text(CONFIG.replace('"2LU"', '"2LL"'))
            c18o = next(group for group in converter.CONVERSION_GROUPS if group.line_name == "C18O(1-0)")
            bounds = converter.padded_conversion_velocity_range(config, c18o, "2LL", (-100, 120))
            expected_margin = 0.8 + 2 * 299792.458 * 24414.0625 / (c18o.restfreq_ghz * 1e9)
            self.assertAlmostEqual(bounds[0], -100 - expected_margin)
            self.assertAlmostEqual(bounds[1], 120 + expected_margin)

    def test_native_slice_preserves_requested_range_after_existing_edge_guard(self):
        conv = converter_module()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "multi.conf"
            config.write_text(CONFIG)
            group = next(group for group in converter.CONVERSION_GROUPS if group.line_name == "12CO(1-0)")
            padded = converter.padded_conversion_velocity_range(config, group, "2LU", (-100, 120))
            stream = conv.load_spectrometer_config(config)["streams"][0]
            spec = conv._parse_vlsrk_kms_slice_spec(json.dumps(padded))
            bounds, _ = conv._channel_slice_bounds_from_vlsrk_kms_slice(stream.wcs_full, spec, 1.0)
            freq = conv._channel_centers_from_wcs(stream.wcs_full)[slice(*bounds)]
            self.assertLess(len(freq), stream.wcs_full.nchan // 5)
            for correction in (0.95, 1.0, 1.05):
                velocity = 299792.458 * (1 - freq / conv._relativistic_doppler_factor(correction) / stream.wcs_full.restfreq_hz)
                self.assertLess(velocity.min() + 0.6, -100)
                self.assertGreater(velocity.max() - 0.6, 120)

    def test_real_velocity_preflight_and_regrid_match_full_band_input(self):
        from sd_radio_spectral_fits import fitsio, regrid_vlsrk

        conv = converter_module()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "multi.conf"
            config.write_text(CONFIG)
            group = next(group for group in converter.CONVERSION_GROUPS if group.line_name == "12CO(1-0)")
            padded = converter.padded_conversion_velocity_range(config, group, "2LU", (-100, 120))
            stream = conv.load_spectrometer_config(config)["streams"][0]
            bounds, _ = conv._channel_slice_bounds_from_vlsrk_kms_slice(
                stream.wcs_full, conv._parse_vlsrk_kms_slice_spec(json.dumps(padded)), 1.0)
            wcs = stream.wcs_full
            frequency = conv._channel_centers_from_wcs(wcs)
            native_velocity = 299792.458 * (1 - frequency / wcs.restfreq_hz)
            data = np.array([2 + 8 * np.exp(-0.5 * ((native_velocity - 8 - shift) / 3)**2)
                             for shift in (0, 0.2, -0.2)])
            table = pd.DataFrame({"OBSMODE": ["ON"] * 3, "FLAGROW": False,
                "EXPOSURE": 1.0, "VFRAME": [950.0, 1000.0, 1050.0]})
            meta = {"CTYPE1": "FREQ", "CUNIT1": "Hz", "CRVAL1": wcs.crval1_hz,
                "CRPIX1": wcs.crpix1, "CDELT1": wcs.cdelt1_hz,
                "RESTFREQ": wcs.restfreq_hz, "SPECSYS": "TOPOCENT", "VELDEF": "RADIO"}
            full = fitsio.Scantable(meta=meta, data=data, table=table)
            sliced_wcs = conv._slice_stream_wcs(wcs, bounds)
            cropped = fitsio.Scantable(meta={**meta, "CRVAL1": sliced_wcs.crval1_hz,
                "CRPIX1": sliced_wcs.crpix1}, data=data[:, slice(*bounds)], table=table.copy())
            product = analyzer.ConversionProduct("12CO(1-0)", "2LU", Path("synthetic.fits"))
            with patch.object(fitsio, "read_scantable", return_value=cropped), \
                 contextlib.redirect_stdout(io.StringIO()):
                configs = analyzer.resolve_observation_velocity_configs([product])
                runtime = analyzer.apply_requested_velocity_range(configs, (-100, 120))
                expected = regrid_vlsrk.run_velocity_regrid(
                    input_data=full, vmin_kms=-100, vmax_kms=120, dv_kms=0.2)
                actual = regrid_vlsrk.run_velocity_regrid(
                    input_data=cropped, vmin_kms=-100, vmax_kms=120, dv_kms=0.2)
            self.assertEqual(analyzer.resolved_velocity_bounds(runtime[product.line_name]), (-100, 120))
            self.assertEqual(actual.data.shape, (3, 1101))
            self.assertTrue(np.isfinite(actual.data).all())
            # Reanchoring WCS can change float32 interpolation by a few ULPs.
            precision = 8 * np.finfo(np.float32).eps
            np.testing.assert_allclose(actual.data, expected.data, rtol=precision, atol=precision)


if __name__ == "__main__":
    unittest.main()
