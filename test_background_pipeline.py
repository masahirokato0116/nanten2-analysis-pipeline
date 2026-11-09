"""Background jobs with real short-lived workers, without observation data."""

import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import start_nanten2_pipeline_background as background


class BackgroundPipelineTests(unittest.TestCase):
    def arguments(self, root, *extra, explicit_converter=True):
        raw, config = root / "raw observation", root / "spectrometer.conf"
        raw.mkdir(exist_ok=True)
        config.write_text("[global]\ntime_sort = true\n")
        arguments = [str(raw), "--converter-config", str(config), "--velocity-range", "-100", "120"]
        if explicit_converter:
            arguments.extend(["--converter-command", shlex.join([sys.executable, "-c", "pass"])])
        return ["--job-directory", str(root / "job"), "--", *arguments, *extra]

    def wait_result(self, job, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if (job / "result.json").is_file():
                return json.loads((job / "result.json").read_text())
            time.sleep(0.02)
        log = (job / "run.log").read_text() if (job / "run.log").exists() else ""
        self.fail(f"Worker did not finish: {log}")

    def launch(self, root, *, pipeline_code, verification_code, extra=()):
        analysis = root / "dummy_pipeline.py"
        verifier = root / "dummy_verifier.py"
        analysis.write_text(pipeline_code)
        verifier.write_text(verification_code)
        processes = []
        real_popen = subprocess.Popen

        def launch(*args, **kwargs):
            process = real_popen(*args, **kwargs)
            processes.append(process)
            return process

        with (
            patch.object(background, "PIPELINE_SCRIPT", analysis),
            patch.object(background, "VERIFIER_SCRIPT", verifier),
            patch.object(background.pipeline.converter, "preflight_converter_command"),
            patch.object(background.subprocess, "Popen", side_effect=launch),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(background.main(self.arguments(root, *extra)), 0)
        self.assertEqual(len(processes), 1)
        self.addCleanup(self.cleanup_process, processes[0])
        return root / "job", processes[0]

    def cleanup_process(self, process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
        process.wait(timeout=5)

    def test_real_job_detaches_and_verifies_in_its_own_workspace(self):
        worker = """
import json, os, pathlib, sys
args = sys.argv[1:]
final = pathlib.Path(args[args.index('--final-fits-dir') + 1])
final.mkdir(parents=True)
(final / 'analysis_complete.json').write_text('{}')
print('PIPELINE_TEST', json.dumps({'pid': os.getpid(), 'sid': os.getsid(0),
    'stdin': sys.stdin.read(), 'cwd': os.getcwd(), 'backend': os.getenv('MPLBACKEND'),
    'cache': os.getenv('MPLCONFIGDIR')}), flush=True)
"""
        verifier = """
import pathlib, sys
assert pathlib.Path(sys.argv[1]).is_file()
assert '--require-input-sdfits' in sys.argv
print('VERIFIER_TEST', flush=True)
"""
        with tempfile.TemporaryDirectory(prefix="background job ") as directory:
            root = Path(directory)
            job, process = self.launch(root, pipeline_code=worker, verification_code=verifier,
                                       extra=("--conversion-workers", "2"))
            result = self.wait_result(job)
            self.assertEqual(process.wait(timeout=5), 0)
            self.assertEqual(result["status"], "complete")
            self.assertEqual(result["pipeline_exit_code"], 0)
            self.assertEqual(result["verification_exit_code"], 0)
            self.assertEqual(result["session_id"], process.pid)
            self.assertEqual(json.loads((job / "status.json").read_text()), result)
            self.assertEqual(int((job / "process.pid").read_text()), process.pid)
            log = (job / "run.log").read_text()
            values = json.loads(next(line.split(" ", 1)[1] for line in log.splitlines() if line.startswith("PIPELINE_TEST ")))
            self.assertEqual(values["pid"], values["sid"])
            self.assertEqual(values["stdin"], "")
            self.assertEqual(Path(values["cwd"]).resolve(), (job / "work").resolve())
            self.assertEqual(values["backend"], "Agg")
            self.assertEqual(Path(values["cache"]).resolve(), (job / "matplotlib").resolve())
            self.assertIn("VERIFIER_TEST", log)
            request = json.loads((job / "launch.json").read_text())
            options = background.pipeline.parse_args(request["pipeline_command"][3:])
            self.assertIsNone(options.stream_names)
            self.assertEqual(options.converter_channel_mode, "full")
            self.assertEqual(options.conversion_workers, 2)
            self.assertEqual(options.final_fits_dir, (job / "completed").resolve())

    def test_pipeline_failure_prevents_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            job, process = self.launch(
                Path(directory), pipeline_code="import sys; print('PIPELINE_FAILED'); sys.exit(7)",
                verification_code="raise AssertionError('verification must not run')",
            )
            result = self.wait_result(job)
            self.assertEqual(process.wait(timeout=5), 7)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["phase"], "pipeline")
            self.assertEqual(result["pipeline_exit_code"], 7)
            self.assertIsNone(result["verification_exit_code"])

    def test_verification_failure_is_not_reported_as_success(self):
        with tempfile.TemporaryDirectory() as directory:
            job, process = self.launch(
                Path(directory), pipeline_code="print('pipeline finished')",
                verification_code="import sys; print('VERIFICATION_FAILED'); sys.exit(9)",
            )
            result = self.wait_result(job)
            self.assertEqual(process.wait(timeout=5), 9)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["phase"], "verification")
            self.assertEqual(result["pipeline_exit_code"], 0)
            self.assertEqual(result["verification_exit_code"], 9)

    def test_sigterm_stops_converter_descendants_and_records_interruption(self):
        worker = """
import pathlib, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-c',
    "import signal,sys,time; signal.signal(signal.SIGTERM, lambda *a: (print('DESCENDANT_STOPPED', flush=True), sys.exit(0))); print('DESCENDANT_READY', flush=True); time.sleep(60)"])
print('DUMMY_READY', flush=True)
time.sleep(60)
"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            job, process = self.launch(root, pipeline_code=worker, verification_code="print('must not run')")
            deadline = time.monotonic() + 10
            while "DESCENDANT_READY" not in (job / "run.log").read_text():
                if time.monotonic() > deadline:
                    self.fail((job / "run.log").read_text())
                time.sleep(0.02)
            os.kill(process.pid, signal.SIGTERM)
            result = self.wait_result(job)
            self.assertEqual(process.wait(timeout=5), 143)
            self.assertEqual(result["status"], "interrupted")
            self.assertEqual(result["exit_code"], 143)
            self.assertIsNone(result["verification_exit_code"])
            self.assertIn("DESCENDANT_STOPPED", (job / "run.log").read_text())

    def test_bad_inputs_modes_and_existing_jobs_fail_before_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for option in ("--skip-conversion", "--allow-unmanifested-sdfits", "--plan-only", "--coordinate-qc-only"):
                with self.subTest(option=option), patch.object(background.subprocess, "Popen") as launch, contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(background.main(self.arguments(root, option)), 2)
                    launch.assert_not_called()
                    self.assertFalse((root / "job").exists())
            arguments = self.arguments(root)
            (root / "job").mkdir()
            sentinel = root / "job/run.log"
            sentinel.write_text("previous result")
            with patch.object(background.pipeline.converter, "preflight_converter_command"), patch.object(background.subprocess, "Popen") as launch, contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(background.main(arguments), 2)
                launch.assert_not_called()
                self.assertEqual(sentinel.read_text(), "previous result")
            (root / "spectrometer.conf").unlink()
            with patch.object(background.subprocess, "Popen") as launch, contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(background.main(arguments), 2)
                launch.assert_not_called()

    def test_launch_failure_is_visible_in_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(background.pipeline.converter, "preflight_converter_command"), patch.object(background.subprocess, "Popen", side_effect=OSError("launch failed")), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(background.main(self.arguments(root)), 2)
            self.assertEqual(json.loads((root / "job/status.json").read_text())["status"], "launch_failed")
            self.assertFalse((root / "job/process.pid").exists())

    def test_matching_venv_converter_is_selected_without_activation(self):
        with tempfile.TemporaryDirectory(prefix="matching venv ") as directory:
            root = Path(directory)
            arguments = self.arguments(root, explicit_converter=False)
            python = root / "venv/bin/python"
            python.parent.mkdir(parents=True)
            python.write_text("")
            converter = python.with_name("necst_v4_sdfits_converter")
            converter.write_text("#!/bin/sh\nexit 0\n")
            converter.chmod(0o755)
            with patch.object(background.sys, "executable", str(python)), patch.object(background.pipeline.converter, "preflight_converter_command"):
                job, request = background.prepare_job(arguments[3:], root / "job")
            options = background.pipeline.parse_args(request["pipeline_command"][3:])
            self.assertEqual(shlex.split(options.converter_command), [str(converter)])
            self.assertEqual(request["pipeline_command"][0], str(python))


if __name__ == "__main__":
    unittest.main()
