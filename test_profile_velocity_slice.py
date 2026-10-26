"""Conversion-time slicing tests with tiny synthetic FITS, not observation data."""

import contextlib
import io
import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import nanten2_pipeline as pipeline
import profile_nanten2_pipeline as profiler
import profile_nanten2_pipeline_velocity_slice as sliced
from test_profile_nanten2_pipeline import fake_pipeline


CONFIG = '''
[global]
time_sort = true
channel_slice = [0, 20]
note = "test Japanese 日本語"
[[spectrometers]]
name = "2LU"
db_stream_name = "xffts-board1"
channel_slice_spec = "[1,20)"
[spectrometers.frequency_axis]
nchan = 32
channel_slice = "[2,21)"
restfreq_hz = 115271201800.0
'''


def history(label="[-150,150]", bounds="(10, 14)", mode="ON"):
    return {"vlsrk_kms_slice_cli": label,
            "vlsrk_slice_0": f"stream=2LU;label={label};bounds={bounds};ref_mode={mode};t_unix=123;vcorr_kms=1.0"}


def write_fits(path, *, width=4, include_history=True, site=None):
    import numpy as np
    from astropy.io import fits
    converter = pipeline.converter
    site = site or converter.NANTEN2_SITE
    primary = fits.PrimaryHDU()
    primary.header["SITELAT"], primary.header["SITELON"], primary.header["SITEELEV"] = site
    primary.header["RESTFREQ"] = 115271201800.0
    columns = [fits.Column(name="DATA", format=f"{width}E", array=np.ones((2, width))),
               fits.Column(name="RA", format="D", array=[83.8, 83.8]),
               fits.Column(name="DEC", format="D", array=[-5.4, -5.4]),
               fits.Column(name="OBSMODE", format="3A", array=["ON", "OFF"]),
               fits.Column(name="FDNUM", format="J", array=[0, 0]),
               fits.Column(name="IFNUM", format="J", array=[0, 0]),
               fits.Column(name="PLNUM", format="J", array=[0, 0]),
               fits.Column(name="POLARIZA", format="2A", array=["XX", "XX"])]
    hdus = [primary, fits.BinTableHDU.from_columns(columns)]
    if include_history:
        values = history()
        hdus.append(fits.BinTableHDU.from_columns([
            fits.Column(name="KEY", format="80A", array=list(values)),
            fits.Column(name="VALUE", format="256A", array=list(values.values())),
        ], name="HISTORY"))
    fits.HDUList(hdus).writeto(path)


class SlicePolicyTests(unittest.TestCase):
    def test_config_copy_removes_only_slice_keys_and_round_trips_values(self):
        text, removed = sliced.config_without_channel_slices(CONFIG.encode())
        result = tomllib.loads(text)
        self.assertEqual(len(removed), 3)
        self.assertEqual(result["global"], {"time_sort": True, "note": "test Japanese 日本語"})
        self.assertEqual(result["spectrometers"][0]["frequency_axis"],
                         {"nchan": 32, "restfreq_hz": 115271201800.0})
        self.assertEqual(tomllib.loads(CONFIG)["global"]["channel_slice"], [0, 20])

    def test_multiline_and_quoted_slice_values_do_not_damage_other_config(self):
        source = b'''"channel_slice" = [1, 5]\ntext = """keep\nchannel_slice = test\n"""\nwhen = 2026-10-16T09:00:00+09:00\n'''
        text, _ = sliced.config_without_channel_slices(source)
        parsed = tomllib.loads(text)
        self.assertEqual(parsed["text"], "keep\nchannel_slice = test\n")
        self.assertEqual(parsed["when"].isoformat(), "2026-10-16T09:00:00+09:00")

    def test_history_must_prove_range_on_reference_and_channel_count(self):
        self.assertEqual(sliced.slice_channel_count(history(), "2LU", (-150, 150), 32), 4)
        for document in ({}, history(label="[-100,100]"), history(mode="FIRST_FINITE"),
                         history(bounds="(1, 99)"), history(bounds="(10, 10)")):
            with self.subTest(document=document), self.assertRaises(RuntimeError):
                sliced.slice_channel_count(document, "2LU", (-150, 150), 32)

    def test_validate_bounds_and_incompatible_options(self):
        options = pipeline.parse_args(["/raw", "--velocity-range", "-100", "120"])
        sliced.validate_options(options, (-150, 150))
        for bounds in ((-100, 120), (150, -150), (float("nan"), 150)):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                sliced.validate_options(options, bounds)
        for option in ("--skip-conversion", "--plan-only", "--coordinate-qc-only", "--overwrite-final-fits"):
            bad = pipeline.parse_args(["/raw", "--velocity-range", "-100", "120", option])
            with self.subTest(option=option), self.assertRaises(ValueError):
                sliced.validate_options(bad, (-150, 150))
        with self.assertRaises(ValueError):
            sliced.validate_options(pipeline.parse_args(["/raw"]), (-150, 150))


class AdapterTests(unittest.TestCase):
    def prepared(self, root):
        raw = root / "observation"
        raw.mkdir()
        source = root / "multi.conf"
        source.write_text(CONFIG)
        reports = root / "timing"
        reports.mkdir()
        adapter = sliced.VelocitySliceConversion(pipeline, (-150, 150), reports)
        args = adapter.prepare([str(raw), "--stream", "2LU", "--converter-config", str(source),
                                "--velocity-range", "-100", "120"])
        return adapter, args, raw, source

    def test_converter_receives_velocity_cli_and_restfreq_override_without_channel_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter, _, raw, source = self.prepared(root)
            original = pipeline.converter.build_converter_command
            adapter.install()
            try:
                command = pipeline.converter.build_converter_command(
                    data_dir=raw, config_path=adapter.effective, stream_name="2LU",
                    output_path=root / "out.fits", channel_slice="[0,32)", restfreq_ghz=109.7821734)
                self.assertNotIn("--channel-slice", command)
                self.assertEqual(command[command.index("--vlsrk-kms-slice") + 1], "[-150,150]")
                self.assertEqual(command[command.index("--restfreq-ghz") + 1], "109.7821734")
                self.assertEqual(source.read_text(), CONFIG)
                self.assertEqual(adapter.snapshot.read_bytes(), source.read_bytes())
                source.write_text(CONFIG + "\n# changed\n")
                with self.assertRaisesRegex(RuntimeError, "元config"):
                    pipeline.converter.build_converter_command(
                        data_dir=raw, config_path=adapter.effective, stream_name="2LU", output_path=root / "out.fits")
            finally:
                adapter.restore()
            self.assertIs(pipeline.converter.build_converter_command, original)

    def test_slice_validation_preserves_real_channel_and_site_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter, _, _, _ = self.prepared(root)
            adapter.install()
            try:
                for filename, kwargs in (("good.fits", {}), ("bad-width.fits", {"width": 5}),
                                         ("no-history.fits", {"include_history": False}),
                                         ("bad-site.fits", {"site": (0, 0, 0)})):
                    target = root / filename
                    write_fits(target, **kwargs)
                    if filename == "good.fits":
                        with contextlib.redirect_stdout(io.StringIO()):
                            pipeline.converter.inspect_converted_sdfits_coordinates(
                                target, stream_name="2LU", line_name="12CO(1-0)",
                                expected_site=pipeline.converter.NANTEN2_SITE, expected_channel_count=32)
                    else:
                        with self.subTest(filename=filename), self.assertRaises(RuntimeError):
                            pipeline.converter.inspect_converted_sdfits_coordinates(
                                target, stream_name="2LU", line_name="12CO(1-0)",
                                expected_site=pipeline.converter.NANTEN2_SITE, expected_channel_count=32)
                self.assertEqual(adapter.slice_records[0]["output_channel_count"], 4)
            finally:
                adapter.restore()

    def test_original_transactional_batch_writes_cropped_fits_and_distinct_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter, arguments, raw, _ = self.prepared(root)
            converter = pipeline.converter
            commands = []

            def run(command, **kwargs):
                commands.append(command)
                write_fits(Path(command[command.index("--out") + 1]))
                return ""

            with patch.object(converter, "resolve_converter_command_prefix", return_value=("converter",)), \
                 patch.object(converter, "preflight_converter_command"), \
                 patch.object(converter, "inspect_available_spectral_tables", return_value={"observation-xffts-board1": 2}), \
                 patch.object(converter.shutil, "disk_usage", return_value=SimpleNamespace(free=10 << 30)), \
                 patch.object(converter, "run_converter_with_live_log", side_effect=run), \
                 contextlib.redirect_stdout(io.StringIO()):
                adapter.install()
                try:
                    outputs = converter.convert_all(raw, root, selected_stream_names=["2LU"],
                                                    converter_config_path=adapter.effective)
                    args = pipeline.parse_args(arguments)
                    manifest = pipeline.write_conversion_run_manifest(args=args, output_paths=outputs, working_directory=root)
                    analysis_args = pipeline.analysis_arguments(args, input_sdfits_paths=outputs)
                finally:
                    adapter.restore()
            self.assertTrue(outputs[0].is_file())
            self.assertNotIn("--channel-slice", commands[0])
            self.assertFalse(any(outputs[0].parent.glob("*.staging-*")))
            document = json.loads(manifest.read_text())
            self.assertEqual(document["schema_version"], "velocity-slice-benchmark-v1")
            self.assertEqual(document["products"][0]["channel_count"], 4)
            self.assertEqual(document["conversion_spectral_policy"]["velocity_range_kms"], [-150, 150])
            self.assertFalse(document["normal_pipeline_reuse_supported"])
            self.assertIn(str(adapter.snapshot), analysis_args)
            with self.assertRaisesRegex(RuntimeError, "schema"):
                pipeline.load_conversion_run_manifest(args=args, working_directory=root)

    def test_batch_rejects_invalid_cropped_output_before_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter, _, raw, _ = self.prepared(root)
            converter = pipeline.converter
            output = root / converter.OUTPUT_DIRECTORY / "observation-2LU.fits"
            output.parent.mkdir(parents=True)
            output.write_bytes(b"previous full-band result")

            def run(command, **kwargs):
                write_fits(Path(command[command.index("--out") + 1]), width=5)
                return ""

            with patch.object(converter, "resolve_converter_command_prefix", return_value=("converter",)), \
                 patch.object(converter, "preflight_converter_command"), \
                 patch.object(converter, "inspect_available_spectral_tables", return_value={"observation-xffts-board1": 2}), \
                 patch.object(converter.shutil, "disk_usage", return_value=SimpleNamespace(free=10 << 30)), \
                 patch.object(converter, "run_converter_with_live_log", side_effect=run), \
                 contextlib.redirect_stdout(io.StringIO()):
                adapter.install()
                try:
                    with self.assertRaises(RuntimeError):
                        converter.convert_all(raw, root, selected_stream_names=["2LU"], converter_config_path=adapter.effective)
                finally:
                    adapter.restore()
            self.assertEqual(output.read_bytes(), b"previous full-band result")
            self.assertEqual(list(output.parent.glob(".*.staging-*.fits")), [])

    def test_dedicated_entry_runs_current_pipeline_and_records_slice_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.conf"
            source.write_text(CONFIG)
            fake, calls, _, _ = fake_pipeline()
            fake.write_conversion_run_manifest = lambda **kwargs: root / "unused.json"
            run = root / "sliced-run"
            with patch.object(profiler.importlib, "import_module", return_value=fake), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = sliced.main(["--run-directory", str(run), "--conversion-velocity-range", "-150", "150",
                                    "--timing-output-dir", "timing", "--", str(root / "raw"),
                                    "--converter-config", str(source), "--velocity-range", "-100", "120"])
            self.assertEqual(code, 0)
            self.assertEqual(calls[0][1], run.resolve())
            report = json.loads((run / "timing/timing.json").read_text())
            self.assertEqual(report["conversion_mode"], "velocity_slice")
            self.assertEqual(report["conversion_velocity_range_kms"], [-150, 150])
            effective = pipeline.parse_args(calls[0][0]).converter_config
            self.assertNotIn("channel_slice", tomllib.loads(effective.read_text())["global"])


if __name__ == "__main__":
    unittest.main()
