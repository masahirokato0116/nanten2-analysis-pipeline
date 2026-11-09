"""Direct raw statistics, one-read inspection and pre-conversion plot tests."""

import contextlib
from dataclasses import replace
import importlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

import analyze_existing_sdfits_test as analyzer
import nanten2_pipeline as pipeline
import nanten2_raw_diagnostics as rawdiag
import nanten2_sdfits_converter as wrapper
import verify_completed_analysis as verifier


def converter_module():
    """Use the installed converter; no necstdb installation or real DB needed."""
    # Restore only the optional reader stub. Restoring the entire sys.modules
    # mapping would unload lazy Astropy imports but leave their class registries
    # alive, breaking subsequent real coordinate transformations.
    missing = object()
    saved = sys.modules.get("necstdb", missing)
    if saved is missing:
        sys.modules["necstdb"] = types.ModuleType("necstdb")
    try:
        for name in ("necst.necst_v4_sdfits_converter", "tools.necst.necst_v4_sdfits_converter"):
            try:
                return importlib.import_module(name)
            except ModuleNotFoundError as error:
                if error.name not in ("necst", "tools", name):
                    raise
    finally:
        if saved is missing:
            sys.modules.pop("necstdb", None)
        else:
            sys.modules["necstdb"] = saved
    raise unittest.SkipTest("The NECST converter is not installed")


def sample_array():
    arr = np.zeros(11, dtype=[("time", "d"), ("timestamp", "S32"),
                              ("id", "S8"), ("position", "S12"), ("data", "f8", (32,))])
    arr["time"] = 1700000000 + np.array([4, 0, 1, 2, 10, 12, 14, 20, 25, 30, 40])
    arr["timestamp"] = b"NaN"
    arr["id"] = [b"a", b"a", b"a", b"a", b"b", b"b", b"b", b"c", b"c", b"d", b"d"]
    arr["position"] = [b"ON", b"ON", b"ON", b"UNKNOWN", b"HOT", b"HOT", b"HOT",
                        b"OFF", b"OFF", b"", b"ON"]
    arr["data"] = np.arange(arr.size * 32).reshape(arr.size, 32) / 7 + 100
    arr["data"][5, 4] = np.nan
    arr["data"][8, :] = np.nan
    return arr


def sample_stream():
    wcs = types.SimpleNamespace(nchan=32, crval1_hz=115.3e9, cdelt1_hz=-250000,
                                crpix1=1.5, specsys="TOPOCENT")
    return types.SimpleNamespace(name="2LU", wcs_full=wcs, wcs=wcs)


def sample_options(**kwargs):
    return types.SimpleNamespace(collapse=False, use_modes="ON,HOT,OFF",
        include_unknown=False, skip_nonstandard_position=False, scan_key="id_mode", **kwargs)


RUNTIME = dict(spectral_time_source="auto", xffts_timestamp_scale="auto",
               xffts_gps_suffix_means="utc", spectrometer_time_offset_sec=-0.145)


class RawStatisticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conv = converter_module()

    def test_matches_existing_diagnostics_for_modes_weights_nan_and_descending_frequency(self):
        arr, stream, conv = sample_array(), sample_stream(), self.conv
        values, meta = rawdiag.aggregate_table(conv, arr, stream, RUNTIME, sample_options())
        # Independently reproduce the converter's row selection and exposures.
        order = np.argsort(arr["time"])
        modes = np.array([value.decode().strip() for value in arr["position"]])
        order = order[np.isin(modes[order], ["ON", "HOT", "OFF"])]
        times = arr["time"][order] - 0.145
        exposure = np.array([2, 2, 2, 2, 2, 2, 5, 5, 0.1])
        self.assertEqual(len(order), exposure.size)
        table = pd.DataFrame({"OBSMODE": modes[order], "EXPOSURE": exposure,
                              "TIME": times - times.min(), "FLAGROW": False})
        scantable = types.SimpleNamespace(data=arr["data"][order].astype(np.float32),
            table=table, meta={"CTYPE1": "FREQ", "CUNIT1": "Hz", "CRVAL1": stream.wcs.crval1_hz,
                "CRPIX1": stream.wcs.crpix1, "CDELT1": stream.wcs.cdelt1_hz}, history={})
        reference = analyzer.calculate_if_diagnostics(scantable, raw_detector_values=True)
        np.testing.assert_allclose(values["spectral_axis"], reference.spectral_axis)
        np.testing.assert_allclose(values["elapsed_seconds"], reference.elapsed_seconds)
        np.testing.assert_array_equal(values["modes"], reference.modes)
        np.testing.assert_allclose(values["raw_total_counts"], reference.raw_total_counts, equal_nan=True)
        np.testing.assert_allclose(values["spectral_integrated_intensity"],
                                   reference.spectral_integrated_intensity, equal_nan=True)
        for mode, spectrum in zip(values["mean_modes"], values["mean_spectra"]):
            np.testing.assert_allclose(spectrum, reference.weighted_mean_spectra[mode], equal_nan=True)
        self.assertEqual(meta["excluded_row_count"], 2)

    def test_xffts_timestamp_selection_matches_converter_and_does_not_apply_host_offset(self):
        arr = sample_array()
        arr["timestamp"] = [f"2026-03-21T00:00:{i:02d}.000UTC".encode() for i in range(len(arr))]
        arrays, metadata = rawdiag.aggregate_table(self.conv, arr, sample_stream(), RUNTIME, sample_options())
        self.assertEqual(metadata["time"]["selected_time_source"], "xffts-timestamp")
        self.assertFalse(metadata["time"]["spectrometer_time_offset_applied"])
        self.assertEqual(arrays["elapsed_seconds"][0], 0)

    def test_invalid_time_or_channel_shape_fails_instead_of_silently_changing_statistics(self):
        arr = sample_array()
        arr["time"][0] = np.nan
        with self.assertRaisesRegex(RuntimeError, "時刻"):
            rawdiag.aggregate_table(self.conv, arr, sample_stream(), RUNTIME, sample_options())
        stream = sample_stream()
        stream.wcs.nchan = 31
        with self.assertRaisesRegex(RuntimeError, "形状"):
            rawdiag.aggregate_table(self.conv, sample_array(), stream, RUNTIME, sample_options())

    def test_object_spectrum_rows_match_fixed_width_necstdb_arrays(self):
        original = sample_array()
        arr = np.empty(len(original), dtype=[("time", "d"), ("timestamp", "S32"),
            ("id", "S8"), ("position", "S12"), ("data", object)])
        for field in arr.dtype.names:
            arr[field] = list(original[field]) if field == "data" else original[field]
        expected, _ = rawdiag.aggregate_table(self.conv, original, sample_stream(), RUNTIME, sample_options())
        actual, _ = rawdiag.aggregate_table(self.conv, arr, sample_stream(), RUNTIME, sample_options())
        for field in ("mean_spectra", "raw_total_counts", "spectral_integrated_intensity"):
            np.testing.assert_allclose(actual[field], expected[field], equal_nan=True)

    def test_inspection_reads_each_table_once_and_shared_lower_line_reuses_summary(self):
        conv = self.conv
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "observation"
            raw.mkdir()
            (raw / "raw.bin").write_bytes(b"stable input")
            config = root / "multi.conf"
            config.write_text("[global]\n")
            stream = sample_stream()
            stream.name = "2LL"
            options = sample_options()
            naming = {**RUNTIME, "db_namespace": "necst", "telescope": "NANTEN2"}
            table = "necst-NANTEN2-data-spectral-xffts-board2"
            with patch.object(conv, "parse_args", return_value=options), \
                 patch.object(conv, "load_spectrometer_config", return_value={"streams": [stream]}), \
                 patch.object(conv, "_resolve_runtime_naming", return_value=naming), \
                 patch.object(conv, "_resolve_spec_table_name", return_value=table), \
                 patch.object(conv.necstdb, "opendb", return_value=object(), create=True), \
                 patch.object(conv, "_discover_spectral_time_tables_for_inspection",
                              return_value=([{"table": table, "keys": []}], [])), \
                 patch.object(conv, "_read_structured_array_tolerant", return_value=sample_array()) as read:
                report = rawdiag.inspect_and_collect(conv, raw=raw, config=config,
                    cache=root / "cache", selected_streams=["2LL"], converter_arguments=[])
            read.assert_called_once()
            self.assertNotIn("error", report["streams"][0])
            self.assertEqual(report["streams"][0]["nrow_total"], 11)
            products, series = rawdiag.load_diagnostics(root / "cache", data_dir=raw, working_directory=root)
            self.assertEqual(len(products), 2)
            self.assertIs(series[("13CO(1-0)", "2LL")], series[("C18O(1-0)", "2LL")])
            self.assertEqual(series[("13CO(1-0)", "2LL")].row_count, 9)
            (raw / "raw.bin").write_bytes(b"changed input")
            with self.assertRaisesRegex(RuntimeError, "一致"):
                rawdiag.load_diagnostics(root / "cache", data_dir=raw, working_directory=root)

    def test_real_worker_process_uses_converter_config_and_reads_no_sdfits(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "observation"
            raw.mkdir()
            np.save(raw / "spectral.npy", sample_array(), allow_pickle=False)
            config = root / "multi.conf"
            config.write_text('''[global]
db_namespace = "necst"
telescope = "NANTEN2"
spectrometer_time_offset_sec = -0.145
[[spectrometers]]
name = "2LU"
polariza = "XX"
db_stream_name = "xffts-board1"
[spectrometers.frequency_axis]
definition_mode = "first_center_and_delta"
nchan = 32
first_channel_center_hz = 115300000000.0
channel_spacing_hz = -250000.0
restfreq_hz = 115271201800.0
''')
            (root / "necstdb.py").write_text('''import numpy as np
from pathlib import Path
class Table:
    def __init__(self, root):
        self.root = root
        self.header = {"data": [{"key": key} for key in np.load(root / "spectral.npy", mmap_mode="r").dtype.names]}
    def close(self): pass
    def read(self, astype="array"):
        with (self.root.parent / "reads.log").open("a") as f: f.write("read\\n")
        return np.load(self.root / "spectral.npy", allow_pickle=False)
class DB:
    def __init__(self, root): self.root = Path(root)
    def list_tables(self): return ["necst-NANTEN2-data-spectral-xffts-board1"]
    def open_table(self, name): return Table(self.root)
def opendb(path): return DB(path)
''')
            environment = os.environ.copy()
            environment["PYTHONPATH"] = str(root) + os.pathsep + environment.get("PYTHONPATH", "")
            rows = wrapper.inspect_available_spectral_tables(raw, root, environment,
                command_prefix=[sys.executable, "-m", self.conv.__name__],
                raw_diagnostic_directory=root / "cache", config_path=config,
                selected_streams=["2LU"], progress=lambda message: None)
            self.assertEqual(list(rows.values()), [11])
            self.assertEqual((root / "reads.log").read_text(), "read\n")
            products, series = rawdiag.load_diagnostics(root / "cache", data_dir=raw, working_directory=root)
            self.assertEqual(len(products), 1)
            self.assertEqual(series[("12CO(1-0)", "2LU")].row_count, 9)
            self.assertFalse((root / wrapper.OUTPUT_DIRECTORY).exists())


class EarlyPlotTests(unittest.TestCase):
    def series(self):
        return analyzer.IfDiagnosticSeries(channel=np.arange(32), spectral_axis=np.linspace(115, 116, 32),
            spectral_axis_unit="GHz", elapsed_seconds=np.arange(6), modes=np.array(["ON", "HOT", "OFF"] * 2),
            weighted_mean_spectra={mode: np.arange(32) + 100 for mode in ("ON", "HOT", "OFF")},
            spectral_integrated_intensity=np.arange(6) + 10, raw_total_counts=np.arange(6) + 100,
            intensity_unit="raw detector units", integrated_intensity_unit="raw detector units GHz", row_count=6)

    def test_primary_plots_exist_before_sdfits_and_are_not_recomputed_later(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            product = analyzer.ConversionProduct("12CO(1-0)", "2LU", root / "not-yet-created.fits")
            series = {(product.line_name, product.stream_name): self.series()}
            with patch.object(analyzer, "read_diagnostic_scantable", side_effect=AssertionError("SDFITS read")), \
                 patch.object(analyzer, "write_diagnostic_qc_json", side_effect=AssertionError("premature QC")):
                pdf, pngs, qc = analyzer.save_if_diagnostic_plots([product], root, "observation",
                    stage="raw-precalibration", precomputed_diagnostics=series, main_plots_only=True)
            self.assertFalse(product.path.exists())
            self.assertTrue(pdf.is_file())
            self.assertEqual(len(pngs), 5)
            self.assertTrue(all(path.is_file() for path in pngs))
            self.assertFalse(qc.exists())
            timestamps = {path: path.stat().st_mtime_ns for path in [pdf, *pngs]}
            with patch.object(analyzer, "read_diagnostic_scantable", side_effect=AssertionError("SDFITS read")), \
                 patch.object(analyzer, "create_if_diagnostic_figure", side_effect=AssertionError("redraw")), \
                 patch.object(analyzer, "create_line_diagnostic_summary_pages", side_effect=AssertionError("redraw")), \
                 patch.object(analyzer, "write_diagnostic_review_pages"), \
                 patch.object(analyzer, "write_diagnostic_qc_json", return_value=qc):
                analyzer.save_if_diagnostic_plots([product], root, "observation", stage="raw-precalibration",
                    precomputed_diagnostics=series, reuse_main_plots=True)
            self.assertEqual(timestamps, {path: path.stat().st_mtime_ns for path in timestamps})

    def test_converter_invokes_plot_callback_before_conversion_and_propagates_cache(self):
        # A small synthetic conversion exercises the real callback placement.
        from test_profile_velocity_slice import write_fits
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "observation"
            raw.mkdir()
            config = root / "multi.conf"
            config.write_text('[[spectrometers]]\nname="2LU"\ndb_stream_name="xffts-board1"\n'
                              '[spectrometers.frequency_axis]\nnchan=4\n')
            events = []
            def convert(command, **kwargs):
                events.append("convert")
                path = Path(command[command.index("--out") + 1])
                write_fits(path, width=4, include_history=False)
                return ""
            with patch.object(wrapper, "resolve_converter_command_prefix", return_value=(sys.executable,)), \
                 patch.object(wrapper, "preflight_converter_command"), \
                 patch.object(wrapper, "inspect_available_spectral_tables", return_value={"necst-NANTEN2-data-spectral-xffts-board1": 2}) as inspect, \
                 patch.object(wrapper, "preflight_conversion_disk_space"), \
                 patch.object(wrapper, "run_converter_with_live_log", side_effect=convert), \
                 patch.object(wrapper, "validate_converter_site_provenance"):
                wrapper.convert_all(raw, root, ["2LU"], config, raw_diagnostic_directory=root / "cache",
                    raw_diagnostic_callback=lambda path: events.append("raw plots"))
            self.assertEqual(events, ["raw plots", "convert"])
            self.assertEqual(inspect.call_args.kwargs["raw_diagnostic_directory"], root / "cache")

    def test_raw_provenance_and_verifier_accept_full_band_diagnostics_with_sliced_sdfits(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "observation"
            raw.mkdir()
            (raw / "spectral.bin").write_bytes(b"raw data")
            config = root / "multi.conf"
            config.write_text("[global]\n")
            source = {"raw_data_directory": str(raw), "raw_table": "board1",
                "raw_dataset_inventory": wrapper.raw_dataset_inventory(raw),
                "converter_config": wrapper.converter_config_fingerprint(config)}
            product = analyzer.ConversionProduct("12CO(1-0)", "2LU", root / "converted.fits")
            product.path.write_bytes(b"synthetic SDFITS metadata")
            identity = {"row_count": 6, "channel_count": 8}
            diagnostic = replace(self.series(), raw_source=source)
            with patch.object(analyzer, "sdfits_input_identity", return_value=identity):
                record = analyzer.diagnostic_qc_record(product, diagnostic)
                document = {"status": "diagnostics_complete", "stage": "raw-precalibration",
                    "pipeline_revision": analyzer.PIPELINE_REVISION, "observation_name": raw.name,
                    "product_count": 1, "products": [record]}
                expected = analyzer.validate_diagnostic_qc_product_provenance(
                    document=document, expected_products=[product], label="raw")
            self.assertEqual(record["channel_count"], 32)
            self.assertEqual(record["source_sdfits_channel_count"], 8)
            self.assertEqual(record["data_source"], "necstdb")
            verifier._validate_qc_binding(document, expected_records=list(expected.values()),
                expected_stage="raw-precalibration", observation_name=raw.name,
                pipeline_revision=analyzer.PIPELINE_REVISION, path_field="path")
            (raw / "spectral.bin").write_bytes(b"changed raw data")
            with patch.object(analyzer, "sdfits_input_identity", return_value=identity), \
                 self.assertRaisesRegex(RuntimeError, "変更"):
                analyzer.validate_diagnostic_qc_product_provenance(
                    document=document, expected_products=[product], label="raw")


class LauncherTests(unittest.TestCase):
    def command(self, prefix):
        return rawdiag.worker_command(prefix, raw=Path("/raw"), config=Path("/config"),
                                      cache=Path("/cache"), selected_streams=["2LU"])

    def test_module_python_and_poetry_preserve_converter_environment(self):
        command = self.command(["/env/bin/python", "-m", "necst.necst_v4_sdfits_converter"])
        self.assertEqual(command[0], "/env/bin/python")
        self.assertIn("necst.necst_v4_sdfits_converter", command)
        command = self.command(["/bin/poetry", "run", "necst_v4_sdfits_converter"])
        self.assertEqual(command[:3], ["/bin/poetry", "run", "python"])

    def test_console_script_uses_its_shebang_python(self):
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "necst_v4_sdfits_converter"
            script.write_text("#!/env/bin/python\nfrom necst.converter import main\n")
            command = self.command([str(script)])
            self.assertEqual(command[0], "/env/bin/python")
            self.assertIn(str(script.resolve()), command)

    def test_console_script_loads_the_actual_converter_module(self):
        conv = converter_module()
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "necst_v4_sdfits_converter"
            script.write_text(f"#!{sys.executable}\nfrom {conv.__name__} import main\n")
            with patch.dict(sys.modules, {conv.__name__: conv, "necstdb": conv.necstdb}):
                module = rawdiag.load_converter(types.SimpleNamespace(
                    converter_module=None, converter_entry=None, converter_script=script))
            self.assertIs(module, conv)


if __name__ == "__main__":
    unittest.main()
