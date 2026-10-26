#!/usr/bin/env python3
"""Start the full-channel timing pipeline detached from the terminal."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shlex
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Sequence

import nanten2_pipeline as pipeline
from profile_nanten2_pipeline import prepare_arguments


PROFILE_SCRIPT = Path(__file__).with_name("profile_nanten2_pipeline.py")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="全チャンネル変換＋工程別計測をバックグラウンドで起動します。")
    parser.add_argument("--job-directory", type=Path,
                        help="ログ・PID・実行結果をまとめる新規ディレクトリ。")
    parser.add_argument("pipeline_args", nargs=argparse.REMAINDER,
                        help="-- の後にrawディレクトリと通常の解析引数を指定。")
    args = parser.parse_args(argv)
    arguments = list(args.pipeline_args)
    if arguments[:1] == ["--"]:
        arguments.pop(0)
    if not arguments:
        parser.error("-- の後にrawディレクトリと解析引数を指定してください。")
    options = pipeline.parse_args(arguments)
    try:
        for name in ("skip_conversion", "allow_unmanifested_sdfits", "plan_only",
                     "coordinate_qc_only", "overwrite_final_fits"):
            if getattr(options, name, False):
                raise ValueError(f"全チャンネル計測では --{name.replace('_', '-')} は使えません。")
        if options.converter_channel_mode != "full":
            raise ValueError("全チャンネル計測には --converter-channel-mode full を使ってください。")
        raw = options.data_dir.expanduser().resolve()
        if not raw.is_dir():
            raise FileNotFoundError(f"rawディレクトリがありません: {raw}")
        if not PROFILE_SCRIPT.is_file():
            raise FileNotFoundError(f"計測スクリプトがありません: {PROFILE_SCRIPT}")
        source = Path.cwd()
        config = pipeline.converter.resolve_converter_config_path(options.converter_config, working_directory=source)
        if not config.is_file():
            raise FileNotFoundError(f"spectrometer configがありません: {config}")
        # Preserve the current Python/Poetry environment even after changing work dirs.
        forwarded = prepare_arguments(pipeline, options, arguments, source)
        forwarded.extend(["--converter-channel-mode", "full"])
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        requested = args.job_directory or Path("test_runs") / f"timing-full-bg-{stamp}-{uuid.uuid4().hex[:8]}"
        job = requested.expanduser().resolve()
        work = job / "work"
        final = pipeline.analyzer.resolve_final_sdfits_directory(
            options.final_fits_dir, working_directory=work, observation_name=raw.name)
        if job.is_relative_to(raw) or raw.is_relative_to(job) or job.is_relative_to(final):
            raise ValueError("ジョブ保存先はraw入力・完成版出力と重ならない場所に指定してください。")
        # Keep launch files outside work: the profiler requires work to start empty.
        job.mkdir(parents=True, exist_ok=False)
        matplotlib = job / "matplotlib"
        matplotlib.mkdir()
        log = job / "run.log"
        command = [sys.executable, "-u", str(PROFILE_SCRIPT),
                   "--run-directory", str(work), "--timing-output-dir", "timing", "--", *forwarded]
        metadata = {"status": "prepared", "created_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                    "working_directory": str(source), "command": command,
                    "log": str(log), "timing_json": str(work / "timing/timing.json")}
        launch = job / "launch.json"
        launch.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        environment = os.environ.copy()
        environment.update({"MPLBACKEND": "Agg", "MPLCONFIGDIR": str(matplotlib), "PYTHONUNBUFFERED": "1"})
        with log.open("x", encoding="utf-8") as stream:
            try:
                process = subprocess.Popen(command, cwd=source, env=environment,
                                           stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                                           start_new_session=True, close_fds=True)
            except OSError as error:
                metadata.update({"status": "launch_failed", "error": str(error)})
                launch.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                raise
        (job / "process.pid").write_text(f"{process.pid}\n", encoding="ascii")
        metadata.update({"status": "launched", "pid": process.pid, "process_group_id": process.pid})
        launch.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Started full-channel timing. PID: {process.pid}")
        print(f"Job directory: {job}")
        print(f"Log: {log}")
        print(f"Follow: tail -f {shlex.quote(str(log))}")
        print(f"Result: {work / 'timing/timing-summary.txt'}")
        print("launch.json records startup only; final status is in work/timing/timing.json.")
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
