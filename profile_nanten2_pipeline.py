#!/usr/bin/env python3
"""Measure the current pipeline once, aggregating wall time by processing phase."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import functools
import importlib
import inspect
import json
import os
import platform
import sys
import time
import traceback
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence


TIMING_REVISION = "2026-10-26-conversion-workers-v3"
PHASE_LABELS = {
    "startup": "スクリプト読み込み・計測準備",
    "conversion": "raw→SDFITS変換・変換後検査",
    "preflight": "入力・座標・依存API検査",
    "raw_diagnostics": "キャリブレーション前診断（図・QC・補足PDF）",
    "raw_range_diagnostics": "範囲指定のraw診断",
    "velocity_range": "解析速度範囲の確認・決定",
    "calibration": "Ta*較正",
    "beam_correction": "ビーム相対応答補正",
    "velocity_regrid": "速度再格子化",
    "linefree_detection": "ダンプの信号・line-free検出",
    "row_baseline": "ダンプごとのベースライン・行QC",
    "spur": "スプリアス処理",
    "if_merge": "IF結合",
    "reduction_other": "IF処理の準備・SDFITS保存など",
    "processed_diagnostics": "処理後診断（図・QC・補足PDF）",
    "gridding": "OTFグリッディング",
    "cube_baseline": "キューブのline-free検出・ベースライン",
    "rms": "RMSマップ計算",
    "map_output": "マップ描画・FITS保存",
    "mapping_other": "マップ準備・一覧PDF作成など",
    "publication": "完成版の検査・コピー・履歴保存",
    "other": "その他・計測オーバーヘッド",
}


class Timings:
    def __init__(self, clock: Callable[[], float] = time.perf_counter):
        self.clock = clock
        self.origin = clock()
        self.events: list[dict[str, Any]] = []
        self.stack: list[dict[str, Any]] = []
        self.journal: Any = None

    def log(self, kind: str, event: dict[str, Any]) -> None:
        if self.journal is not None:
            public = {key: value for key, value in event.items() if not key.startswith("_")}
            self.journal.write(json.dumps({"event": kind, **public}, ensure_ascii=False) + "\n")
            self.journal.flush()

    @contextmanager
    def measure(self, phase: str, *, pin: bool = False) -> Iterator[dict[str, Any]]:
        parent = self.stack[-1] if self.stack else None
        pinned = next((entry["phase"] for entry in self.stack if entry.get("_pin")), None)
        start = self.clock()
        if not self.events:
            self.origin = start
        event = {"id": len(self.events) + 1, "parent_id": parent["id"] if parent else None,
                 "phase": pinned or phase, "depth": len(self.stack), "_pin": pin,
                 "start_seconds": start - self.origin, "status": "running"}
        self.events.append(event)
        self.stack.append(event)
        self.log("start", event)
        try:
            yield event
            if event["status"] == "running":
                event["status"] = "ok"
        except BaseException as error:
            event["status"] = "interrupted" if isinstance(error, KeyboardInterrupt) else "error"
            event["error_type"] = type(error).__name__
            raise
        finally:
            duration = self.clock() - start
            event["wall_seconds"] = duration
            event["seconds"] = max(0.0, duration - event.pop("_children", 0.0))
            event.pop("_pin", None)
            self.stack.pop()
            if parent is not None:
                parent["_children"] = parent.get("_children", 0.0) + duration
            self.log("finish", event)
            if event["depth"] == 1:
                print(f"[timing] {PHASE_LABELS.get(phase, phase)}: {duration:.2f} s ({event['status']})",
                      file=sys.stderr, flush=True)

    def aggregates(self) -> list[dict[str, Any]]:
        groups: dict[str, dict[str, Any]] = {}
        for event in self.events:
            if "seconds" not in event:
                continue
            phase = "other" if event["depth"] == 0 else event["phase"]
            row = groups.setdefault(phase, {"phase": phase, "label": PHASE_LABELS[phase],
                                           "seconds": 0.0, "calls": 0, "failed_calls": 0})
            row["seconds"] += event["seconds"]
            row["calls"] += 1
            row["failed_calls"] += event["status"] != "ok"
        total = self.events[0].get("wall_seconds", 0.0)
        rows = []
        for phase in PHASE_LABELS:
            if phase in groups:
                row = groups[phase]
                row["percent"] = 100.0 * row["seconds"] / total if total else 0.0
                rows.append(row)
        return rows


class Instrumentation:
    """Wrap phase boundaries in memory; dependency imports remain lazy."""
    def __init__(self, timings: Timings):
        self.timings = timings
        self.originals: list[tuple[Any, str, Any]] = []
        self.patched: set[tuple[int, str]] = set()
        self.missing_hooks: list[str] = []

    def patch(self, owner: Any, name: str, phase: str, *, pin: bool = False) -> None:
        key = (id(owner), name)
        if key in self.patched:
            return
        original = getattr(owner, name, None)
        if not callable(original):
            self.missing_hooks.append(f"{getattr(owner, '__name__', type(owner).__name__)}.{name}")
            return
        signature = inspect.signature(original) if name == "save_if_diagnostic_plots" else None

        @functools.wraps(original)
        def timed(*args: Any, **kwargs: Any) -> Any:
            selected_phase = phase
            if signature is not None:
                stage = str(signature.bind_partial(*args, **kwargs).arguments.get("stage", "processed"))
                selected_phase = "raw_diagnostics" if stage.startswith("raw") else "processed_diagnostics"
            with self.timings.measure(selected_phase, pin=pin):
                return original(*args, **kwargs)

        self.originals.append((owner, name, original))
        self.patched.add(key)
        setattr(owner, name, timed)

    def watch_import(self, owner: Any, name: str, install: Callable[[Any], None]) -> None:
        original = getattr(owner, name)

        @functools.wraps(original)
        def load(*args: Any, **kwargs: Any) -> Any:
            result = original(*args, **kwargs)
            install(result)
            return result

        self.originals.append((owner, name, original))
        setattr(owner, name, load)

    def install(self, pipeline: Any) -> None:
        analyzer, converter = pipeline.analyzer, pipeline.converter
        for name in ("convert_all", "build_conversion_plan"):
            self.patch(converter, name, "conversion", pin=True)
        for name, phase in (("write_conversion_run_manifest", "conversion"),
                            ("load_conversion_run_manifest", "preflight")):
            self.patch(pipeline, name, phase)
        for name, phase in (
            ("build_run_options", "preflight"), ("read_observation_center", "preflight"),
            ("load_existing_sdfits_products", "preflight"), ("validate_sdfits_pointing", "preflight"),
            ("validate_analysis_dependency_api", "preflight"), ("validate_final_sdfits_target", "preflight"),
            ("validate_linefree_ranges_for_configs", "preflight"),
            ("save_if_diagnostic_plots", "raw_diagnostics"),
            ("save_raw_diagnostic_range_plots", "raw_range_diagnostics"),
            ("reduce_all_lines", "reduction_other"),
            ("calibrate_if_product", "calibration"), ("apply_manual_beam_relative_scale", "beam_correction"),
            ("detect_row_baseline_signal_windows", "linefree_detection"),
            ("repair_1lu_recurrent_spur_after_row_qc", "spur"),
            ("create_otf_maps", "mapping_other"), ("add_linefree_rms_map", "rms"),
            ("publish_completed_sdfits", "publication"),
        ):
            self.patch(analyzer, name, phase)
        for name in ("resolve_observation_velocity_configs", "refine_velocity_configs_from_detected_signal",
                     "apply_requested_velocity_range"):
            self.patch(analyzer, name, "velocity_range", pin=True)

        def reduction(result: Any) -> None:
            _, regrid, baseline, utils, _ = result
            self.patch(regrid, "run_velocity_regrid", "velocity_regrid")
            self.patch(baseline, "run_baseline_fit", "row_baseline")
            self.patch(utils, "merge_scantables", "if_merge")

        def mapping(result: Any) -> None:
            self.patch(result[0], "grid_otf_family", "gridding")
            self.patch(result[0], "write_otf_bundle", "map_output")

        self.watch_import(analyzer, "_import_reduction_dependencies", reduction)
        self.watch_import(analyzer, "_import_mapping_dependencies", mapping)
        self.watch_import(analyzer, "_import_map_baseline_dependency",
                          lambda module: self.patch(module, "subtract_baseline_from_bundle", "cube_baseline"))
        self.watch_import(analyzer, "_import_map_plotting_dependencies",
                          lambda result: self.patch(result[0], "quicklook", "map_output"))

    def restore(self) -> None:
        for owner, name, original in reversed(self.originals):
            setattr(owner, name, original)
        self.originals.clear()
        self.patched.clear()


def write_reports(output: Path, timings: Timings, metadata: dict[str, Any]) -> None:
    rows = timings.aggregates()
    total = timings.events[0]["wall_seconds"]
    events = [{key: value for key, value in event.items() if not key.startswith("_")}
              for event in timings.events]
    document = {"schema_version": 2, **metadata, "total_seconds": total,
                "phase_seconds": {row["phase"]: row["seconds"] for row in rows},
                "phases": rows, "events": events,
                "definition": "Phase seconds exclude measured children; sum(phases) equals total wall time."}
    (output / "timing.json").write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with (output / "timing-summary.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=("phase", "label", "seconds", "percent", "calls", "failed_calls"))
        writer.writeheader()
        writer.writerows(rows)
    lines = [f"Status: {metadata['status']} (exit {metadata['exit_code']})",
             f"Total: {total:.2f} s ({total / 60:.2f} min)",
             f"Conversion: {metadata['conversion_mode']}",
             f"Conversion workers: {metadata.get('conversion_workers', 1)}", "",
             "工程別の経過時間（全IF・全輝線を合算、親子工程の二重加算なし）"]
    lines.extend(f"{row['seconds']:10.2f} s ({row['percent']:5.1f}%)  {row['label']}" for row in rows)
    if metadata["missing_hooks"]:
        lines.extend(["", "未計測の関数: " + ", ".join(metadata["missing_hooks"])])
    lines.extend(["", "wall time（I/O・待ち時間を含む）。未計測処理は親工程または「その他」に含む。"])
    summary = "\n".join(lines) + "\n"
    (output / "timing-summary.txt").write_text(summary, encoding="utf-8")
    print(summary)
    print(f"Timing reports: {output}")


def prepare_arguments(pipeline: Any, options: Any, arguments: list[str], source: Path) -> list[str]:
    """Resolve input paths before switching to an isolated run directory."""
    result = list(arguments)
    result[result.index(str(options.data_dir))] = str(options.data_dir.expanduser().resolve())
    config = pipeline.converter.resolve_converter_config_path(options.converter_config, working_directory=source)
    result.extend(["--converter-config", str(config)])
    if options.beam_scale_config is not None:
        result.extend(["--beam-scale-config", str(options.beam_scale_config.expanduser().resolve())])
    if not options.skip_conversion:
        prefix = pipeline.converter.resolve_converter_command_prefix(
            working_directory=source, runner=options.converter_runner, explicit_command=options.converter_command)
        import shlex
        result.extend(["--converter-command", shlex.join(prefix)])
    return result


def main(argv: Sequence[str] | None = None, *, velocity_slice: bool = False) -> int:
    parser = argparse.ArgumentParser(description="最新パイプラインを1回実行し、工程別の所要時間を保存します。")
    parser.add_argument("--timing-output-dir", type=Path, help="計測結果の新規ディレクトリ（実行先を基準）。")
    parser.add_argument("--run-directory", type=Path, required=velocity_slice,
                        help="中間成果物も含めて新規・空のディレクトリで実行。")
    if velocity_slice:
        parser.add_argument("--conversion-velocity-range", nargs=2, type=float, required=True,
                            metavar=("MIN_KMS", "MAX_KMS"), help="変換時のLSRK速度範囲。解析速度範囲より広く指定。")
    parser.add_argument("pipeline_args", nargs=argparse.REMAINDER, help="-- の後にnanten2_pipeline.pyの引数を指定")
    args = parser.parse_args(argv)
    arguments = list(args.pipeline_args)
    if arguments[:1] == ["--"]:
        arguments.pop(0)
    if not arguments:
        parser.error("-- の後にrawディレクトリとパイプラインの引数を指定してください。")
    timings = Timings()
    hooks = Instrumentation(timings)
    source = Path.cwd()
    output = None
    adapter = None
    code = 1
    metadata = {"timing_revision": TIMING_REVISION,
                "started_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                "requested_pipeline_arguments": arguments, "source_working_directory": str(source),
                "python_executable": sys.executable, "python_version": platform.python_version(),
                "hostname": platform.node(), "platform": platform.platform()}
    try:
        with timings.measure("run") as root:
            with timings.measure("startup"):
                pipeline = importlib.import_module("nanten2_pipeline")
                options = pipeline.parse_args(arguments)
                raw = options.data_dir.expanduser().resolve()
                run = args.run_directory.expanduser().resolve() if args.run_directory else source
                if args.run_directory:
                    if run.is_relative_to(raw) or raw.is_relative_to(run):
                        raise ValueError("実行先をraw入力と重ならない場所に指定してください。")
                    if run.exists() and (not run.is_dir() or any(run.iterdir())):
                        raise ValueError("--run-directoryには新規または空のディレクトリを指定してください。")
                if velocity_slice:
                    from profile_nanten2_pipeline_velocity_slice import validate_options
                    validate_options(options, args.conversion_velocity_range)
                final = pipeline.analyzer.resolve_final_sdfits_directory(
                    options.final_fits_dir, working_directory=run, observation_name=raw.name).expanduser().resolve()
                stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                requested = args.timing_output_dir or Path("data_test/timings") / f"run-{stamp}-{uuid.uuid4().hex[:8]}"
                output = (run / requested.expanduser()).resolve()
                if output.is_relative_to(raw) or output.is_relative_to(final):
                    raise ValueError("計測結果はraw入力と完成版出力の外に保存してください。")
                output.mkdir(parents=True, exist_ok=False)
                timings.journal = (output / "timing-events.jsonl").open("x", encoding="utf-8")
                for event in timings.events:
                    timings.log("finish" if "wall_seconds" in event else "start", event)
                if args.run_directory:
                    arguments = prepare_arguments(pipeline, options, arguments, source)
                    run.mkdir(parents=True, exist_ok=True)
                    os.chdir(run)
                if options.final_fits_dir is None and not options.plan_only:
                    arguments = [*arguments, "--final-fits-dir", str(final)]
                metadata.update({"working_directory": str(run), "pipeline_arguments": arguments,
                                 "pipeline_revision": pipeline.PIPELINE_ENTRY_REVISION,
                                 "analyzer_revision": pipeline.analyzer.PIPELINE_REVISION,
                                 "converter_revision": pipeline.converter.CONVERTER_WRAPPER_REVISION,
                                 "conversion_workers": options.conversion_workers,
                                 "conversion_mode": ("velocity_slice" if velocity_slice else
                                                     "velocity" if options.velocity_range is not None else
                                                     options.converter_channel_mode)})
                if velocity_slice:
                    from profile_nanten2_pipeline_velocity_slice import VelocitySliceConversion
                    adapter = VelocitySliceConversion(pipeline, tuple(args.conversion_velocity_range), output)
                    arguments = adapter.prepare(arguments)
                    adapter.install()
                    metadata.update({"pipeline_arguments": arguments, **adapter.metadata})
                hooks.install(pipeline)
            code = pipeline.main(arguments)
            root["status"] = "ok" if code == 0 else "error"
    except SystemExit as error:
        code = error.code if isinstance(error.code, int) else 1
    except KeyboardInterrupt:
        code = 130
        print("Interrupted; saving partial timings.", file=sys.stderr)
    except Exception:
        code = 1
        traceback.print_exc()
    finally:
        hooks.restore()
        if adapter is not None:
            adapter.restore()
        os.chdir(source)
        if timings.journal is not None:
            timings.journal.close()
            timings.journal = None
            metadata.setdefault("conversion_mode", "velocity_slice" if velocity_slice else "unknown")
            metadata.update({"exit_code": code, "status": "ok" if code == 0 else "interrupted" if code == 130 else "error",
                             "missing_hooks": sorted(set(hooks.missing_hooks))})
            try:
                write_reports(output, timings, metadata)
            except OSError as error:
                print(f"計測結果の最終保存に失敗: {error}; 逐次ログ: {output}", file=sys.stderr)
                if code == 0:
                    code = 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
