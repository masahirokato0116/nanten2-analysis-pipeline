"""One-read lower-IF conversion must preserve both independent line products."""

import contextlib
import copy
import dataclasses
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from astropy.io import fits
from astropy.utils import iers

import nanten2_raw_diagnostics as rawdiag
import nanten2_sdfits_converter as converter
from test_manual_velocity_conversion import write_slice
from test_profile_velocity_slice import write_fits
from test_raw_necstdb_diagnostics import converter_module


class CacheTests(unittest.TestCase):
    def test_read_once_exact_argument_cache_and_caller_mutation_isolation(self):
        source = np.zeros(3, dtype=[("time", "d"), ("data", "f", (8,))])
        source["time"] = [1, 2, 3]
        calls = {"read": 0, "pointing": 0, "radec": 0}
        def read(db, table):
            calls["read"] += 1
            return source
        def pointing(t_spec, arr_enc, offset=0.0):
            calls["pointing"] += 1
            return {"value": np.asarray(t_spec) + offset}
        def radec(time, *, obswl_um=2600):
            calls["radec"] += 1
            return np.asarray(time) / obswl_um
        conv = SimpleNamespace(_read_structured_array_tolerant=read,
            normalize_pointing=pointing, _radec_from_azel=radec)
        with rawdiag.SharedConversionCache(conv) as cache:
            a = conv._read_structured_array_tolerant(object(), "same-if")
            b = conv._read_structured_array_tolerant(object(), "same-if")
            self.assertIs(a, b)
            self.assertFalse(a.flags.writeable)
            first = conv.normalize_pointing(a["time"], a, offset=1.0)
            first["value"][:] = -999  # Must not poison the next line's metadata.
            second = conv.normalize_pointing(b["time"].copy(), b, 1.0)
            np.testing.assert_equal(second["value"], [2, 3, 4])
            conv.normalize_pointing(b["time"], b, offset=2.0)
            low = conv._radec_from_azel([1, 2], obswl_um=2700)
            high = conv._radec_from_azel([1, 2], obswl_um=2730)
            self.assertFalse(np.array_equal(low, high))
            self.assertEqual(calls, {"read": 1, "pointing": 2, "radec": 2})
            self.assertEqual(cache.statistics["calculation_hits"]["normalize_pointing"], 1)
        self.assertIs(conv.normalize_pointing, pointing)
        self.assertIs(conv._read_structured_array_tolerant, read)
        self.assertFalse(cache.tables)

    def test_restores_functions_and_releases_raw_tables_on_failure(self):
        def read(db, name):
            return np.ones(10)
        conv = SimpleNamespace(_read_structured_array_tolerant=read)
        with self.assertRaisesRegex(RuntimeError, "second line"):
            with rawdiag.SharedConversionCache(conv) as cache:
                conv._read_structured_array_tolerant(None, "raw")
                raise RuntimeError("second line")
        self.assertIs(conv._read_structured_array_tolerant, read)
        self.assertFalse(cache.tables)

    def test_distinct_streams_and_conditions_cannot_share_a_pair(self):
        def parse(argv):
            return SimpleNamespace(rawdata="/raw", spectrometer_config="/config",
                out=argv[0], stream_names=[argv[1]], restfreq_ghz=None, channel_slice=None)
        conv = SimpleNamespace(parse_args=parse)
        with self.assertRaisesRegex(ValueError, "IF"):
            rawdiag.convert_line_pair(conv, [{"arguments": ["/a.fits", "2LL"]},
                                             {"arguments": ["/b.fits", "4LL"]}])


CONFIG = '''[global]
db_namespace = "necst"
telescope = "NANTEN2"
time_sort = true
[[spectrometers]]
name = "2LL"
fdnum = 2
ifnum = 1
plnum = 1
polariza = "LL"
db_stream_name = "xffts-board2"
[spectrometers.frequency_axis]
definition_mode = "explicit_wcs"
nchan = 4096
crval1_hz = 108671201980.0
cdelt1_hz = 488400.4884004884
crpix1 = 1.0
restfreq_hz = 110201353000.0
specsys = "TOPOCENT"
'''


FAKE_DB = '''import numpy as np
import pandas as pd
from pathlib import Path
from astropy.utils import iers
iers.conf.auto_download = False
class Table:
    def __init__(self, root, name):
        self.root, self.name = Path(root), name
        self.path = self.root / (name + ".npy")
        if not self.path.is_file(): raise KeyError(name)
    def read(self, astype="array"):
        with (self.root.parent / "reads.log").open("a") as f: f.write(self.name + "\\n")
        data = np.load(self.path, allow_pickle=False)
        return pd.DataFrame.from_records(data) if astype == "pandas" else data
class DB:
    def __init__(self, root): self.root = Path(root)
    def open_table(self, name): return Table(self.root, name)
    def list_tables(self): return [p.stem for p in self.root.glob("*.npy")]
def opendb(root): return DB(root)
'''


class RealPairTests(unittest.TestCase):
    def prepared(self, root):
        raw = root / "observation"
        raw.mkdir()
        config = root / "multi.conf"
        config.write_text(CONFIG)
        (root / "necstdb.py").write_text(FAKE_DB)
        rows, channels = 18, 4096
        times = 1700000000 + np.arange(rows) * 0.5
        data = np.zeros(rows, dtype=[("time", "d"), ("timestamp", "S32"),
            ("id", "S8"), ("position", "S8"), ("data", "f4", (channels,))])
        data["time"], data["timestamp"] = times, b"NaN"
        data["id"] = [b"hot"] * 3 + [b"off"] * 3 + [b"on"] * 12
        data["position"] = [b"HOT"] * 3 + [b"OFF"] * 3 + [b"ON"] * 12
        data["data"] = 100 + np.arange(channels)[None, :] + np.arange(rows)[:, None]
        np.save(raw / "necst-NANTEN2-data-spectral-xffts-board2.npy", data)
        enc = np.zeros(2, dtype=[("time", "d"), ("lon", "d"), ("lat", "d")])
        enc["time"], enc["lon"], enc["lat"] = [times.min()-10, times.max()+10], 180, 60
        np.save(raw / "necst-NANTEN2-ctrl-antenna-encoder.npy", enc)
        alt = np.zeros(2, dtype=enc.dtype.descr + [("dlon", "d"), ("dlat", "d")])
        for field in enc.dtype.names:
            alt[field] = enc[field]
        np.save(raw / "necst-NANTEN2-ctrl-antenna-altaz.npy", alt)
        return raw, config

    def commands(self, conv, raw, config, outputs, *, velocity, refraction="off"):
        import sys
        prefix = [sys.executable, "-m", conv.__name__, "--refraction", refraction, "--met-source", "fallback"]
        commands = []
        for group, output in zip([g for g in converter.CONVERSION_GROUPS
                                  if g.line_name in {"13CO(1-0)", "C18O(1-0)"}], outputs):
            bounds = converter.padded_conversion_velocity_range(config, group, "2LL", (-100, 120)) if velocity else None
            commands.append(converter.build_converter_command(data_dir=raw, config_path=config,
                stream_name="2LL", output_path=output, command_prefix=prefix,
                restfreq_ghz=group.restfreq_ghz,
                vlsrk_kms_slice=json.dumps(bounds) if velocity else None,
                channel_slice=None if velocity else "[0,4096)"))
        return prefix, commands

    def compare_outputs(self, expected, actual):
        with fits.open(expected) as left, fits.open(actual) as right:
            for key in ("RESTFREQ", "SITELAT", "SITELON", "SITEELEV"):
                self.assertEqual(left[0].header[key], right[0].header[key])
            self.assertEqual(left[1].columns.names, right[1].columns.names)
            for name in left[1].columns.names:
                a, b = left[1].data[name], right[1].data[name]
                if np.issubdtype(a.dtype, np.number):
                    np.testing.assert_allclose(a, b, rtol=0, atol=0, equal_nan=True, err_msg=name)
                else:
                    np.testing.assert_array_equal(a, b, err_msg=name)
            self.assertEqual(converter._history_from_hdul(left).get("vlsrk_kms_slice_cli"),
                             converter._history_from_hdul(right).get("vlsrk_kms_slice_cli"))

    def test_real_worker_matches_independent_converters_and_reads_each_table_once(self):
        import importlib.util

        conv = converter_module()
        iers.conf.auto_download = False
        for velocity, refraction in ((False, "off"), (True, "off"), (True, "on")):
            with self.subTest(velocity=velocity, refraction=refraction), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                raw, config = self.prepared(root)
                spec = importlib.util.spec_from_file_location("_pair_test_db", root / "necstdb.py")
                db = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(db)
                expected = [root / "expected-13.fits", root / "expected-18.fits"]
                actual = [root / "actual-13.fits", root / "actual-18.fits"]
                prefix, reference_commands = self.commands(conv, raw, config, expected,
                                                           velocity=velocity, refraction=refraction)
                fixed = ["--refraction", refraction, "--met-source", "fallback"]
                with patch.object(conv, "necstdb", db), contextlib.redirect_stdout(io.StringIO()):
                    for command in reference_commands:
                        conv.main([*fixed, *command[len(prefix):]])
                previous_reads = (root / "reads.log").read_text().splitlines()
                for name in db.DB(raw).list_tables():
                    self.assertEqual(previous_reads.count(name), 2, name)
                (root / "reads.log").unlink()
                _, commands = self.commands(conv, raw, config, actual,
                                             velocity=velocity, refraction=refraction)
                environment = os.environ.copy()
                environment["PYTHONPATH"] = str(root) + os.pathsep + environment.get("PYTHONPATH", "")
                with contextlib.redirect_stdout(io.StringIO()):
                    log = converter.run_paired_converter_with_live_log(commands, command_prefix=prefix,
                        data_dir=raw, config_path=config, working_directory=root, environment=environment)
                reads = (root / "reads.log").read_text().splitlines()
                for name in db.DB(raw).list_tables():
                    self.assertEqual(reads.count(name), 1, name)
                statistics = json.loads(next(line.split(": ", 1)[1] for line in log.splitlines()
                    if line.startswith("Shared RAW conversion: ")))
                self.assertGreater(statistics["calculation_hits"].get("normalize_pointing", 0), 0)
                self.assertGreater(statistics["calculation_hits"].get("_select_spectral_time_from_structured", 0), 0)
                for reference, result in zip(expected, actual):
                    self.compare_outputs(reference, result)
                with fits.open(actual[0]) as first, fits.open(actual[1]) as second:
                    self.assertNotEqual(first[0].header["RESTFREQ"], second[0].header["RESTFREQ"])
                    if velocity:
                        self.assertLess(first[1].data["DATA"].shape[1], 4096 // 5)
                        self.assertNotEqual(first[1].data["CRVAL1"][0], second[1].data["CRVAL1"][0])

    def test_operational_batch_validates_and_publishes_both_real_line_products(self):
        import nanten2_pipeline as pipeline

        conv = converter_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw, config = self.prepared(root)
            prefix, _ = self.commands(conv, raw, config, [root / "a.fits", root / "b.fits"], velocity=True)
            environment = os.environ.copy()
            environment["PYTHONPATH"] = str(root) + os.pathsep + environment.get("PYTHONPATH", "")
            with patch.dict(os.environ, environment), \
                 patch.object(converter, "resolve_converter_command_prefix", return_value=tuple(prefix)), \
                 patch.object(converter, "preflight_converter_command"), \
                 patch.object(converter, "inspect_available_spectral_tables",
                              return_value={"necst-NANTEN2-data-spectral-xffts-board2": 18}), \
                 contextlib.redirect_stdout(io.StringIO()):
                outputs = converter.convert_all(raw, root, ["2LL"], config,
                                                 conversion_velocity_range_kms=(-100, 120))
                args = pipeline.parse_args([str(raw), "--stream", "2LL", "--converter-config", str(config),
                                            "--velocity-range", "-100", "120"])
                manifest = pipeline.write_conversion_run_manifest(args=args, output_paths=outputs,
                                                                  working_directory=root)
                self.assertEqual(pipeline.load_conversion_run_manifest(args=args, working_directory=root), tuple(outputs))
            self.assertEqual([p.name for p in outputs], ["observation-2LL.fits", "observation-2LL_C18O.fits"])
            records = json.loads(manifest.read_text())["products"]
            self.assertNotEqual(records[0]["rest_frequency_hz"], records[1]["rest_frequency_hz"])
            self.assertTrue(all(record["channel_count"] < 4096 // 5 for record in records))
            for path in outputs:
                self.assertTrue(converter.converter_output_config_manifest_path(path).is_file())
            self.assertFalse(list(outputs[0].parent.glob(".*.staging-*.fits")))


class PairPlanningTests(unittest.TestCase):
    def test_interrupt_reaps_converter_process_and_closes_stdout(self):
        import sys

        processes = []
        launch = converter.subprocess.Popen
        def start(*args, **kwargs):
            process = launch(*args, **kwargs)
            processes.append(process)
            return process
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(converter.subprocess, "Popen", side_effect=start), \
             patch("builtins.print", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            converter.run_converter_with_live_log(
                [sys.executable, "-u", "-c", "import time; print('ready', flush=True); time.sleep(60)"],
                working_directory=Path(directory), environment=os.environ.copy())
        self.assertIsNotNone(processes[0].poll())
        self.assertTrue(processes[0].stdout.closed)

    def test_only_matching_lower_ifs_are_grouped_and_single_products_still_work(self):
        groups = {group.line_name: group for group in converter.CONVERSION_GROUPS}
        plans = [dict(group=groups[line], stream_name=stream) for line, stream in (
            ("12CO(1-0)", "2LU"), ("13CO(1-0)", "2LL"), ("13CO(1-0)", "4LL"),
            ("C18O(1-0)", "2LL"))]
        jobs = converter.conversion_jobs(plans)
        self.assertEqual([len(job) for job in jobs], [1, 2, 1])
        self.assertEqual([item["stream_name"] for item in jobs[1]], ["2LL", "2LL"])

    def test_pair_failure_does_not_publish_first_or_second_product(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "observation"
            raw.mkdir()
            config = root / "multi.conf"
            config.write_text(CONFIG)
            output = root / converter.OUTPUT_DIRECTORY
            output.mkdir(parents=True)
            previous = [output / f"observation-2LL{suffix}.fits" for suffix in ("", "_C18O")]
            for path in previous:
                path.write_bytes(b"previous validated result")
            def run(commands, **kwargs):
                write_slice(commands[0])
                raise RuntimeError("second product failed")
            with patch.object(converter, "resolve_converter_command_prefix", return_value=("converter",)), \
                 patch.object(converter, "preflight_converter_command"), \
                 patch.object(converter, "inspect_available_spectral_tables",
                              return_value={"necst-NANTEN2-data-spectral-xffts-board2": 18}), \
                 patch.object(converter, "preflight_conversion_disk_space"), \
                 patch.object(converter, "run_paired_converter_with_live_log", side_effect=run), \
                 contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, "second"):
                converter.convert_all(raw, root, ["2LL"], config, conversion_velocity_range_kms=(-100, 120))
            self.assertTrue(all(path.read_bytes() == b"previous validated result" for path in previous))
            self.assertFalse(list(output.glob(".*.staging-*.fits")))


if __name__ == "__main__":
    unittest.main()
