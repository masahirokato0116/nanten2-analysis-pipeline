"""Bounded IF conversion, real child cleanup, and serial/parallel equivalence."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np

import nanten2_pipeline as pipeline
import nanten2_sdfits_converter as converter
from test_raw_necstdb_diagnostics import converter_module
import test_shared_conversion as shared


def two_if_config():
    stream = shared.CONFIG.split("[[spectrometers]]", 1)[1]
    return shared.CONFIG + "\n[[spectrometers]]" + stream.replace(
        'name = "2LL"', 'name = "4LL"').replace('fdnum = 2', 'fdnum = 4').replace(
        'db_stream_name = "xffts-board2"', 'db_stream_name = "xffts-board4"')


class ParallelConversionTests(unittest.TestCase):
    def test_positive_worker_count_and_entry_point_forwarding(self):
        for module in (pipeline, converter):
            self.assertEqual(module.parse_args(["/raw"]).conversion_workers, 1)
            self.assertEqual(module.parse_args(["/raw", "--conversion-workers", "2"]).conversion_workers, 2)
            for value in ("0", "-1", "2.5"):
                with self.subTest(module=module.__name__, value=value), \
                     contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    module.parse_args(["/raw", "--conversion-workers", value])
        for value in (0, -1, 2.5, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                converter.convert_all(Path("/raw"), Path("/work"), conversion_workers=value)
        for module in (pipeline, converter):
            with patch.object(converter, "convert_all", return_value=[]) as convert, \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                module.main(["/raw", "--conversion-workers", "2"])
            self.assertEqual(convert.call_args.kwargs["conversion_workers"], 2)
        self.assertNotIn("--conversion-workers", pipeline.analysis_arguments(
            pipeline.parse_args(["/raw", "--conversion-workers", "2"])))

    def test_two_slots_are_reused_and_validation_stays_in_parent(self):
        jobs = [[{"id": index}] for index in range(7)]
        lock, barrier = threading.Lock(), threading.Barrier(2)
        active = peak = 0
        started, validated = [], []
        parent = threading.get_ident()

        def run(job, control):
            nonlocal active, peak
            self.assertIsNotNone(control)
            identity = job[0]["id"]
            with lock:
                started.append(identity)
                active += 1
                peak = max(peak, active)
            if identity < 2:
                barrier.wait(timeout=5)
            time.sleep(0.01)
            with lock:
                active -= 1
            return str(identity)

        def validate(job, log):
            self.assertEqual(threading.get_ident(), parent)
            self.assertEqual(log, str(job[0]["id"]))
            validated.append(job[0]["id"])

        converter.execute_conversion_jobs(jobs, conversion_workers=2, run_job=run, validate_job=validate)
        self.assertEqual(peak, 2)
        self.assertEqual(sorted(started), list(range(7)))
        self.assertEqual(sorted(validated), list(range(7)))

    def test_failure_does_not_start_waiting_jobs_and_cancel_blocks_new_children(self):
        started, controls = [], []
        barrier = threading.Barrier(2)

        def run(job, control):
            started.append(job[0]["id"])
            controls.append(control)
            barrier.wait(timeout=5)
            raise RuntimeError("failed IF")

        with self.assertRaisesRegex(RuntimeError, "failed IF"):
            converter.execute_conversion_jobs([[{"id": i}] for i in range(4)],
                conversion_workers=2, run_job=run, validate_job=lambda *args: None)
        self.assertEqual(sorted(started), [0, 1])
        with patch.object(converter.subprocess, "Popen") as launch, self.assertRaises(RuntimeError):
            controls[0].start([sys.executable, "-c", "pass"])
        launch.assert_not_called()

    def test_serial_and_two_real_paired_workers_produce_identical_products_and_read_once(self):
        fixture = shared.RealPairTests()
        conv = converter_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw, config = fixture.prepared(root)
            config.write_text(two_if_config())
            source = raw / "necst-NANTEN2-data-spectral-xffts-board2.npy"
            np.save(raw / "necst-NANTEN2-data-spectral-xffts-board4.npy", np.load(source))
            prefix, _ = fixture.commands(conv, raw, config, [root / "a", root / "b"], velocity=True)
            environment = os.environ.copy()
            environment["PYTHONPATH"] = str(root) + os.pathsep + environment.get("PYTHONPATH", "")
            processes, peaks = [], []
            launch = subprocess.Popen
            launch_lock = threading.Lock()

            def start(*args, **kwargs):
                with launch_lock:
                    process = launch(*args, **kwargs)
                    processes.append(process)
                    peaks.append(sum(p.poll() is None for p in processes))
                    return process

            results = []
            for workers in (1, 2):
                work = root / f"workers-{workers}"
                work.mkdir()
                (root / "reads.log").unlink(missing_ok=True)
                with patch.dict(os.environ, environment), \
                     patch.object(converter, "resolve_converter_command_prefix", return_value=tuple(prefix)), \
                     patch.object(converter, "preflight_converter_command"), \
                     patch.object(converter, "inspect_available_spectral_tables", return_value={
                         f"necst-NANTEN2-data-spectral-xffts-board{board}": 18 for board in (2, 4)}), \
                     patch.object(converter.subprocess, "Popen", side_effect=start), \
                     contextlib.redirect_stdout(io.StringIO()):
                    outputs = converter.convert_all(raw, work, ["2LL", "4LL"], config,
                        conversion_velocity_range_kms=(-100, 120), conversion_workers=workers)
                    args = pipeline.parse_args([str(raw), "--converter-config", str(config),
                        "--velocity-range", "-100", "120", "--conversion-workers", str(workers)])
                    manifest = pipeline.write_conversion_run_manifest(args=args, output_paths=outputs,
                        working_directory=work)
                    self.assertEqual(pipeline.load_conversion_run_manifest(args=args, working_directory=work), tuple(outputs))
                self.assertEqual(json.loads(manifest.read_text())["conversion_workers"], workers)
                self.assertEqual([p.name for p in outputs], ["observation-2LL.fits", "observation-4LL.fits",
                    "observation-2LL_C18O.fits", "observation-4LL_C18O.fits"])
                reads = (root / "reads.log").read_text().splitlines()
                for board in (2, 4):
                    self.assertEqual(reads.count(f"necst-NANTEN2-data-spectral-xffts-board{board}"), 1)
                for table in ("encoder", "altaz"):
                    self.assertEqual(reads.count(f"necst-NANTEN2-ctrl-antenna-{table}"), 2)
                self.assertTrue(all(converter.converter_output_config_manifest_path(p).is_file() for p in outputs))
                self.assertFalse(list((work / converter.OUTPUT_DIRECTORY).glob(".*.staging-*")))
                results.append(outputs)
            self.assertEqual(max(peaks), 2)
            self.assertTrue(all(p.poll() == 0 and p.stdout.closed for p in processes))
            for serial, parallel in zip(*results):
                fixture.compare_outputs(serial, parallel)

    def test_conversion_validation_failure_and_interrupt_reap_children_before_staging_cleanup(self):
        script = '''import json, pathlib, sys, time
stream, root, paths, mode = sys.argv[1], pathlib.Path(sys.argv[2]), json.loads(sys.argv[3]), sys.argv[4]
for path in paths: pathlib.Path(path).write_bytes(b"partial")
(root / (stream + ".started")).touch()
if stream == "2LL":
    deadline = time.monotonic() + 5
    while not (root / "4LL.started").exists():
        if time.monotonic() > deadline: raise RuntimeError("other worker did not start")
        time.sleep(.01)
    sys.exit(7 if mode == "process" else 0)
for i in range(240):
    for path in paths: pathlib.Path(path).write_bytes(b"still writing")
    time.sleep(.05)
'''
        for mode in ("process", "validation", "interrupt"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                raw = root / "observation"
                raw.mkdir()
                config = root / "multi.conf"
                config.write_text(two_if_config())
                output = root / converter.OUTPUT_DIRECTORY
                output.mkdir(parents=True)
                previous = [output / f"observation-{stream}{suffix}.fits"
                            for stream in ("2LL", "4LL") for suffix in ("", "_C18O")]
                previous += [converter.converter_output_config_manifest_path(p) for p in previous.copy()]
                for path in previous:
                    path.write_bytes(b"old validated result")
                processes = []
                launch = subprocess.Popen

                def start(*args, **kwargs):
                    process = launch(*args, **kwargs)
                    processes.append(process)
                    return process

                def run(commands, **kwargs):
                    stream = commands[0][commands[0].index("--stream-name") + 1]
                    paths = [Path(command[command.index("--out") + 1]) for command in commands]
                    paths += [converter.converter_output_config_manifest_path(p) for p in paths.copy()]
                    return converter.run_converter_with_live_log(
                        [sys.executable, "-c", script, stream, str(root), json.dumps(list(map(str, paths))), mode],
                        working_directory=root, environment=os.environ.copy(),
                        process_control=kwargs["process_control"], log_prefix=kwargs["log_prefix"])

                error = KeyboardInterrupt if mode == "interrupt" else (
                    subprocess.CalledProcessError if mode == "process" else RuntimeError)
                failure = KeyboardInterrupt() if mode == "interrupt" else RuntimeError("invalid product")
                started = time.monotonic()
                with patch.object(converter, "resolve_converter_command_prefix", return_value=("converter",)), \
                     patch.object(converter, "preflight_converter_command"), \
                     patch.object(converter, "inspect_available_spectral_tables", return_value={
                         f"necst-NANTEN2-data-spectral-xffts-board{board}": 18 for board in (2, 4)}), \
                     patch.object(converter, "preflight_conversion_disk_space"), \
                     patch.object(converter, "run_paired_converter_with_live_log", side_effect=run), \
                     patch.object(converter, "rebase_staged_converter_config_manifest"), \
                     patch.object(converter, "inspect_converted_sdfits_coordinates", side_effect=failure), \
                     patch.object(converter.subprocess, "Popen", side_effect=start), \
                     contextlib.redirect_stdout(io.StringIO()), self.assertRaises(error):
                    converter.convert_all(raw, root, ["2LL", "4LL"], config, conversion_workers=2)
                self.assertLess(time.monotonic() - started, 6)
                self.assertEqual(len(processes), 2)
                self.assertTrue(all(p.poll() is not None and p.stdout.closed for p in processes))
                time.sleep(.1)
                self.assertTrue(all(p.read_bytes() == b"old validated result" for p in previous))
                self.assertFalse(list(output.glob(".*.staging-*")))


if __name__ == "__main__":
    unittest.main()
