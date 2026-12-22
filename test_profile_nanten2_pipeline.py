"""Phase accounting and entry-point tests; no observation files are needed."""

import contextlib
import csv
import inspect
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import nanten2_pipeline as pipeline_code
import profile_nanten2_pipeline as profiler


class Clock:
    value = 0.0

    def __call__(self):
        return self.value


class TimingTests(unittest.TestCase):
    def test_exclusive_phases_sum_to_total_and_have_no_if_dimension(self):
        clock = Clock()
        timings = profiler.Timings(clock)
        with contextlib.redirect_stderr(io.StringIO()):
            with timings.measure("run"):
                clock.value = 1
                with timings.measure("reduction_other"):
                    clock.value = 3
                    with timings.measure("calibration"):
                        clock.value = 7
                    clock.value = 8
                clock.value = 10
        rows = {row["phase"]: row for row in timings.aggregates()}
        self.assertEqual(rows["calibration"]["seconds"], 4)
        self.assertEqual(rows["reduction_other"]["seconds"], 3)
        self.assertEqual(rows["other"]["seconds"], 3)
        self.assertEqual(sum(row["seconds"] for row in rows.values()), 10)
        self.assertFalse(any("stream_name" in row or "line_name" in row for row in rows.values()))

    def test_discovery_includes_provisional_calibration_and_multiple_calls_are_combined(self):
        clock = Clock()
        timings = profiler.Timings(clock)
        with contextlib.redirect_stderr(io.StringIO()):
            with timings.measure("run"):
                with timings.measure("velocity_range", pin=True):
                    with timings.measure("calibration"):
                        clock.value += 5
                for _ in range(2):
                    with timings.measure("calibration"):
                        clock.value += 2
        rows = {row["phase"]: row for row in timings.aggregates()}
        self.assertEqual(rows["velocity_range"]["seconds"], 5)
        self.assertEqual(rows["calibration"]["seconds"], 4)
        self.assertEqual(rows["calibration"]["calls"], 2)

    def test_failed_retry_is_preserved(self):
        timings = profiler.Timings()
        with contextlib.redirect_stderr(io.StringIO()):
            with timings.measure("run"):
                try:
                    with timings.measure("cube_baseline"):
                        raise ValueError("retry")
                except ValueError:
                    pass
                with timings.measure("cube_baseline"):
                    pass
        row = next(row for row in timings.aggregates() if row["phase"] == "cube_baseline")
        self.assertEqual((row["calls"], row["failed_calls"]), (2, 1))
        self.assertEqual(timings.events[0]["status"], "ok")

    def test_signatures_returns_and_restore(self):
        def original(product, *, multiplier=2):
            return multiplier * 3
        owner = SimpleNamespace(work=original)
        hooks = profiler.Instrumentation(profiler.Timings())
        hooks.patch(owner, "work", "calibration")
        wrapped = owner.work
        hooks.patch(owner, "work", "calibration")
        self.assertIs(owner.work, wrapped)
        self.assertEqual(inspect.signature(owner.work), inspect.signature(original))
        self.assertEqual(owner.work(None, multiplier=4), 12)
        hooks.restore()
        self.assertIs(owner.work, original)

    def test_latest_pipeline_function_hooks_exist(self):
        hooks = profiler.Instrumentation(profiler.Timings())
        try:
            hooks.install(pipeline_code)
            self.assertEqual(hooks.missing_hooks, [])
        finally:
            hooks.restore()


def fake_pipeline(outcome=0):
    calls = []
    noop = lambda *args, **kwargs: None
    analyzer = SimpleNamespace(**vars(pipeline_code.analyzer))
    converter = SimpleNamespace(**vars(pipeline_code.converter))
    regrid = SimpleNamespace(run_velocity_regrid=noop)
    baseline = SimpleNamespace(run_baseline_fit=noop)
    utils = SimpleNamespace(merge_scantables=noop)
    mapper = SimpleNamespace(grid_otf_family=noop, write_otf_bundle=noop)
    cube = SimpleNamespace(subtract_baseline_from_bundle=noop)
    analyzer._import_reduction_dependencies = lambda: (None, regrid, baseline, utils, None)
    analyzer._import_mapping_dependencies = lambda: (mapper, utils, None)
    analyzer._import_map_baseline_dependency = lambda: cube
    analyzer._import_map_plotting_dependencies = lambda: (SimpleNamespace(quicklook=noop), None, None)

    def calibration(*args, **kwargs):
        return "calibrated"

    analyzer.calibrate_if_product = calibration

    def reduce(*args, **kwargs):
        analyzer.calibrate_if_product(None, None)
        _, module, bsl, _, _ = analyzer._import_reduction_dependencies()
        module.run_velocity_regrid("calibrated")
        bsl.run_baseline_fit("regridded")

    analyzer.reduce_all_lines = reduce
    analyzer.save_if_diagnostic_plots = lambda products, *, stage="processed": None

    def mapping(*args, **kwargs):
        module, _, _ = analyzer._import_mapping_dependencies()
        module.grid_otf_family(None, family_label="3LU")
        analyzer._import_map_baseline_dependency().subtract_baseline_from_bundle(None)

    analyzer.create_otf_maps = mapping
    converter.resolve_converter_command_prefix = lambda **kwargs: ["mock-converter"]

    def convert(*args, **kwargs):
        if isinstance(outcome, BaseException):
            raise outcome
        return [SimpleNamespace(line_name="12CO(1-0)", stream_name="3LU")]

    converter.convert_all = convert
    pipeline = SimpleNamespace(**vars(pipeline_code))
    pipeline.analyzer, pipeline.converter = analyzer, converter

    def main(argv):
        calls.append((list(argv), Path.cwd()))
        products = converter.convert_all(None, None)
        analyzer.save_if_diagnostic_plots(products, stage="raw-precalibration")
        analyzer.reduce_all_lines(products)
        analyzer.save_if_diagnostic_plots(products, stage="processed")
        analyzer.create_otf_maps(products)
        return outcome

    pipeline.main = main
    return pipeline, calls, regrid, mapper


class EntryPointTests(unittest.TestCase):
    def test_parallel_conversion_count_is_forwarded_and_recorded(self):
        with tempfile.TemporaryDirectory() as directory:
            code, output, calls, _ = self.run_fake(directory, extra=("--conversion-workers", "2"))
            self.assertEqual(code, 0)
            self.assertEqual(pipeline_code.parse_args(calls[0][0]).conversion_workers, 2)
            report = json.loads((output / "timing.json").read_text())
            self.assertEqual(report["conversion_workers"], 2)
            self.assertAlmostEqual(sum(report["phase_seconds"].values()), report["total_seconds"])
            self.assertIn("Conversion workers: 2", (output / "timing-summary.txt").read_text())

    def run_fake(self, directory, outcome=0, *, extra=(), output=None, run=None):
        directory = Path(directory)
        output = output or directory / "timing"
        pipeline, calls, regrid, mapper = fake_pipeline(outcome)
        original_regrid, original_grid = regrid.run_velocity_regrid, mapper.grid_otf_family
        forwarded = [str(directory / "raw"), "--velocity-range", "-100", "120", *extra]
        args = ["--timing-output-dir", str(output)]
        if run is not None:
            args.extend(["--run-directory", str(run)])
        with patch.object(profiler.importlib, "import_module", return_value=pipeline), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = profiler.main([*args, "--", *forwarded])
        self.assertIs(regrid.run_velocity_regrid, original_regrid)
        self.assertIs(mapper.grid_otf_family, original_grid)
        return code, output, calls, forwarded

    def test_phase_only_reports_and_current_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            code, output, calls, forwarded = self.run_fake(directory)
            self.assertEqual(code, 0)
            self.assertEqual(calls[0][0], forwarded + ["--final-fits-dir", str(Path.cwd() / "data_test/final_sdfits/raw")])
            report = json.loads((output / "timing.json").read_text())
            self.assertEqual(report["analyzer_revision"], pipeline_code.analyzer.PIPELINE_REVISION)
            self.assertEqual(report["schema_version"], 2)
            self.assertAlmostEqual(sum(report["phase_seconds"].values()), report["total_seconds"])
            self.assertTrue({"conversion", "calibration", "velocity_regrid", "row_baseline", "gridding", "cube_baseline"}
                            <= report["phase_seconds"].keys())
            self.assertFalse(any("stream_name" in event for event in report["events"]))
            with (output / "timing-summary.csv").open(encoding="utf-8-sig") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len({row["phase"] for row in rows}), len(rows))
            journal = [json.loads(line) for line in (output / "timing-events.jsonl").read_text().splitlines()]
            self.assertEqual(journal[-1]["phase"], "run")
            self.assertEqual(journal[-1]["event"], "finish")

    def test_exceptions_interrupts_and_nonzero_exit_keep_reports(self):
        for outcome, expected in ((2, 2), (RuntimeError("failure"), 1), (KeyboardInterrupt(), 130)):
            with self.subTest(outcome=repr(outcome)), tempfile.TemporaryDirectory() as directory:
                code, output, _, _ = self.run_fake(directory, outcome)
                self.assertEqual(code, expected)
                report = json.loads((output / "timing.json").read_text())
                self.assertEqual(report["exit_code"], expected)
                self.assertFalse(any(event["status"] == "running" for event in report["events"]))

    def test_existing_output_and_input_overlap_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "timing"
            output.mkdir()
            sentinel = output / "timing.json"
            sentinel.write_text("keep")
            code, _, calls, _ = self.run_fake(directory)
            self.assertEqual((code, calls, sentinel.read_text()), (1, [], "keep"))
            code, _, calls, _ = self.run_fake(directory, output=Path(directory) / "raw" / "timing")
            self.assertEqual((code, calls), (1, []))

    def test_isolated_run_and_cwd_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            before = Path.cwd()
            run = Path(directory) / "isolated"
            code, _, calls, _ = self.run_fake(directory, run=run)
            self.assertEqual(code, 0)
            self.assertEqual(calls[0][1], run.resolve())
            self.assertEqual(Path.cwd(), before)
            args = pipeline_code.parse_args(calls[0][0])
            self.assertTrue(args.converter_config.is_absolute())
            self.assertEqual(args.converter_command, "mock-converter")

    def test_nonempty_run_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory) / "run"
            run.mkdir()
            (run / "keep.txt").write_text("old results")
            code, _, calls, _ = self.run_fake(directory, run=run)
            self.assertEqual((code, calls), (1, []))

    def test_pipeline_help_writes_no_reports(self):
        with tempfile.TemporaryDirectory() as directory:
            code, output, calls, _ = self.run_fake(directory, extra=("--help",))
            self.assertEqual((code, calls), (0, []))
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
