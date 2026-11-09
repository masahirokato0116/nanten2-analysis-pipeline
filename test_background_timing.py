"""Background launch checks using a short-lived dummy Python worker."""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import nanten2_pipeline as pipeline
import start_full_channel_timing_background as background


class BackgroundTimingTests(unittest.TestCase):
    def arguments(self, root, *extra):
        raw = root / "raw"
        raw.mkdir(exist_ok=True)
        config = root / "spectrometer.conf"
        config.write_text("[global]\ntime_sort = true\n")
        return ["--job-directory", str(root / "job"), "--", str(raw),
                "--converter-config", str(config), "--converter-command", f"'{sys.executable}' -c pass",
                "--velocity-range", "-100", "120", *extra]

    def test_detached_command_full_channels_log_and_pid(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = self.arguments(root, "--conversion-workers", "2")
            with patch.object(background.subprocess, "Popen", return_value=SimpleNamespace(pid=4400)) as launch, \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(background.main(args), 0)
            command = launch.call_args.args[0]
            options = pipeline.parse_args(command[command.index("--") + 1:])
            self.assertEqual(options.converter_channel_mode, "full")
            self.assertIsNone(options.stream_names)
            self.assertFalse(options.skip_conversion)
            self.assertEqual(options.velocity_range, [-100, 120])
            self.assertEqual(options.conversion_workers, 2)
            self.assertTrue(launch.call_args.kwargs["start_new_session"])
            self.assertEqual(launch.call_args.kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(launch.call_args.kwargs["stderr"], subprocess.STDOUT)
            self.assertEqual(launch.call_args.kwargs["env"]["MPLBACKEND"], "Agg")
            self.assertEqual((root / "job/process.pid").read_text(), "4400\n")
            self.assertFalse((root / "job/work").exists())
            self.assertTrue((root / "job/run.log").is_file())
            record = json.loads((root / "job/launch.json").read_text())
            self.assertEqual(record["status"], "launched")
            self.assertEqual(record["process_group_id"], 4400)
            self.assertEqual(record["conversion_workers"], 2)

    def test_real_worker_has_own_session_closed_stdin_and_log_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = self.arguments(root)
            stub = root / "stub.py"
            stub.write_text("import json, os, sys\nprint(json.dumps({'pid': os.getpid(), 'sid': os.getsid(0), "
                            "'stdin': sys.stdin.read(), 'backend': os.getenv('MPLBACKEND')}), flush=True)\n")
            processes = []
            real_popen = subprocess.Popen

            def launch(*args, **kwargs):
                process = real_popen(*args, **kwargs)
                processes.append(process)
                return process

            try:
                with patch.object(background, "PROFILE_SCRIPT", stub), \
                     patch.object(background.subprocess, "Popen", side_effect=launch), \
                     contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(background.main(args), 0)
                self.assertEqual(processes[0].wait(timeout=10), 0)
                record = json.loads((root / "job/run.log").read_text())
                self.assertEqual(record["pid"], record["sid"])
                self.assertEqual(record["stdin"], "")
                self.assertEqual(record["backend"], "Agg")
                self.assertEqual(record["pid"], int((root / "job/process.pid").read_text()))
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=10)

    def test_missing_input_incompatible_modes_and_existing_job_do_not_launch(self):
        for extra in (("--skip-conversion",), ("--plan-only",), ("--converter-channel-mode", "config")):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                args = self.arguments(root, *extra)
                with patch.object(background.subprocess, "Popen") as launch, \
                     contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(background.main(args), 2)
                    launch.assert_not_called()
                self.assertFalse((root / "job").exists())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = self.arguments(root)
            (root / "job").mkdir()
            sentinel = root / "job/run.log"
            sentinel.write_text("previous")
            with patch.object(background.subprocess, "Popen") as launch, contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(background.main(args), 2)
                launch.assert_not_called()
            self.assertEqual(sentinel.read_text(), "previous")
            missing = list(args)
            missing[missing.index(str(root / "raw"))] = str(root / "missing-raw")
            with patch.object(background.subprocess, "Popen") as launch, contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(background.main(missing), 2)
                launch.assert_not_called()

    def test_launch_failure_is_saved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = self.arguments(root)
            with patch.object(background.subprocess, "Popen", side_effect=OSError("launch failed")), \
                 contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(background.main(args), 2)
            record = json.loads((root / "job/launch.json").read_text())
            self.assertEqual(record["status"], "launch_failed")
            self.assertFalse((root / "job/process.pid").exists())


if __name__ == "__main__":
    unittest.main()
