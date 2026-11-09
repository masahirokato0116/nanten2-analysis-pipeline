#!/usr/bin/env python3
"""Start the NANTEN2 pipeline and completed-bundle verification in the background."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import time
import traceback
import uuid
from typing import Sequence

import nanten2_pipeline as pipeline


SCRIPT = Path(__file__).resolve()
PIPELINE_SCRIPT = SCRIPT.with_name("nanten2_pipeline.py")
VERIFIER_SCRIPT = SCRIPT.with_name("verify_completed_analysis.py")
STOP_GRACE_SECONDS = 10


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def write_json(path: Path, document: dict) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


class JobInterrupted(Exception):
    def __init__(self, signum: int):
        self.signum = signum


def stop_process_group(process: subprocess.Popen) -> None:
    """Stop a pipeline/verifier session, including converter subprocesses."""
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def run_worker(job: Path) -> int:
    request = json.loads((job / "launch.json").read_text(encoding="utf-8"))
    started = time.monotonic()
    state = {
        "schema_version": 1, "status": "running", "phase": "pipeline",
        "pid": os.getpid(), "session_id": os.getsid(0), "started_at_utc": utc_now(),
        "job_directory": str(job), "working_directory": request["working_directory"],
        "completed_directory": request["completed_directory"],
        "manifest": request["manifest"], "pipeline_exit_code": None,
        "verification_exit_code": None,
    }
    stop_signal = None

    def interrupted(signum, frame):
        nonlocal stop_signal
        stop_signal = signum

    previous = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGTERM, signal.SIGINT)}

    def run_command(command: list[str], phase: str) -> int:
        if stop_signal is not None:
            raise JobInterrupted(stop_signal)
        state.update({"phase": phase, "child_pid": None, "updated_at_utc": utc_now()})
        write_json(job / "status.json", state)
        print(f"[{phase}] {shlex.join(command)}", flush=True)
        process = subprocess.Popen(
            command, cwd=request["working_directory"], stdin=subprocess.DEVNULL,
            start_new_session=True, close_fds=True,
        )
        try:
            state.update({"phase": phase, "child_pid": process.pid, "updated_at_utc": utc_now()})
            state[phase + "_pid"] = process.pid
            write_json(job / "status.json", state)
            while True:
                if stop_signal is not None:
                    raise JobInterrupted(stop_signal)
                try:
                    code = process.wait(timeout=0.5)
                    if stop_signal is not None:
                        raise JobInterrupted(stop_signal)
                    return code
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                stop_process_group(process)

    code = 1
    try:
        print(f"Background job started: {job}", flush=True)
        write_json(job / "status.json", state)
        code = run_command(request["pipeline_command"], "pipeline")
        state["pipeline_exit_code"] = code
        if code == 0:
            state["status"] = "verifying"
            code = run_command(request["verification_command"], "verification")
            state["verification_exit_code"] = code
        state["status"] = "complete" if code == 0 else "failed"
    except JobInterrupted as error:
        code = 128 + error.signum
        state.update({"status": "interrupted", "signal": error.signum})
        print(f"Background job interrupted by signal {error.signum}.", flush=True)
    except BaseException as error:
        code = 1
        state.update({"status": "failed", "error_type": type(error).__name__, "error": str(error)})
        traceback.print_exc()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    code = code if code >= 0 else 128 - code
    finished = utc_now()
    state.update({"exit_code": code, "finished_at_utc": finished, "updated_at_utc": finished,
                  "elapsed_seconds": round(time.monotonic() - started, 3), "child_pid": None})
    write_json(job / "result.json", state)
    write_json(job / "status.json", state)
    print(f"Background job finished: status={state['status']}, exit_code={code}", flush=True)
    return code


def prepare_job(arguments: list[str], requested_job: Path | None) -> tuple[Path, dict]:
    options = pipeline.parse_args(arguments)
    source = Path.cwd()
    for name in ("skip_conversion", "allow_unmanifested_sdfits", "plan_only", "coordinate_qc_only"):
        if getattr(options, name):
            raise ValueError(f"新規の変換・解析ジョブでは --{name.replace('_', '-')} は使えません。")
    raw = options.data_dir.expanduser().resolve()
    config = pipeline.converter.resolve_converter_config_path(options.converter_config, working_directory=source)
    pipeline.converter.validate_inputs(raw, config)
    for script in (PIPELINE_SCRIPT, VERIFIER_SCRIPT):
        if not script.is_file():
            raise FileNotFoundError(f"実行に必要なスクリプトがありません: {script}")
    if options.beam_scale_config is not None:
        options.beam_scale_config = options.beam_scale_config.expanduser().resolve()
        if not options.beam_scale_config.is_file():
            raise FileNotFoundError(f"ビーム係数ファイルがありません: {options.beam_scale_config}")
    # Calling the venv's Python by absolute path need not activate its bin directory.
    # Prefer the matching converter unless the user explicitly selected a runner.
    explicit = options.converter_command
    sibling = Path(sys.executable).parent / pipeline.converter.CONVERTER_EXECUTABLE
    if explicit is None and options.converter_runner == "auto" and sibling.is_file() and os.access(sibling, os.X_OK):
        explicit = shlex.join([str(sibling)])
    prefix = pipeline.converter.resolve_converter_command_prefix(
        working_directory=source, runner=options.converter_runner, explicit_command=explicit,
    )
    pipeline.converter.preflight_converter_command(prefix, working_directory=source)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    job = (requested_job or SCRIPT.parent / "pipeline_runs" / f"run-{stamp}-{uuid.uuid4().hex[:8]}").expanduser().resolve()
    work = job / "work"
    final = pipeline.analyzer.resolve_final_sdfits_directory(
        options.final_fits_dir or job / "completed", working_directory=work, observation_name=raw.name,
    )
    if job.is_relative_to(raw) or raw.is_relative_to(job):
        raise ValueError("ジョブ保存先はrawディレクトリと重ならない場所にしてください。")
    if final.is_relative_to(raw) or raw.is_relative_to(final) or job.is_relative_to(final):
        raise ValueError("完成版の保存先はraw入力・ジョブ管理ファイルと分離してください。")
    cache = job / "matplotlib"
    if final.is_relative_to(cache) or cache.is_relative_to(final):
        raise ValueError("完成版の保存先は描画キャッシュと分離してください。")
    pipeline.analyzer.validate_final_sdfits_target(final, working_directory=work, overwrite=options.overwrite_final_fits)
    options.data_dir, options.final_fits_dir = raw, final
    forwarded = pipeline.analysis_arguments(options)
    forwarded.extend(["--converter-config", str(config), "--converter-command", shlex.join(prefix),
                      "--converter-channel-mode", options.converter_channel_mode,
                      "--conversion-workers", str(options.conversion_workers)])
    manifest = final / "analysis_complete.json"
    # Preserve sys.executable's venv symlink, rather than resolving the base interpreter.
    request = {
        "schema_version": 1, "status": "prepared", "created_at_utc": utc_now(),
        "launch_directory": str(source), "working_directory": str(work),
        "job_directory": str(job), "completed_directory": str(final), "manifest": str(manifest),
        "pipeline_command": [sys.executable, "-u", str(PIPELINE_SCRIPT), *forwarded],
        "verification_command": [sys.executable, "-u", str(VERIFIER_SCRIPT), str(manifest), "--require-input-sdfits"],
        "log": str(job / "run.log"),
    }
    return job, request


def launch_job(job: Path, request: dict) -> int:
    job.mkdir(parents=True, exist_ok=False)
    (job / "work").mkdir()
    (job / "matplotlib").mkdir()
    write_json(job / "launch.json", request)
    write_json(job / "status.json", {"status": "launching", "created_at_utc": utc_now()})
    environment = os.environ.copy()
    environment.update({"MPLBACKEND": "Agg", "MPLCONFIGDIR": str(job / "matplotlib"), "PYTHONUNBUFFERED": "1"})
    process = None
    try:
        with (job / "run.log").open("x", encoding="utf-8") as log:
            process = subprocess.Popen(
                [sys.executable, "-u", str(SCRIPT), "--worker-job", str(job)],
                cwd=job / "work", env=environment, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True, close_fds=True,
            )
        (job / "process.pid").write_text(f"{process.pid}\n", encoding="ascii")
        request.update({"status": "launched", "pid": process.pid})
        write_json(job / "launch.json", request)
    except OSError as error:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=STOP_GRACE_SECONDS + 5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        request.update({"status": "launch_failed", "error": str(error)})
        write_json(job / "launch.json", request)
        write_json(job / "status.json", {"status": "launch_failed", "error": str(error)})
        raise
    print(f"バックグラウンド処理を起動しました。管理プロセス番号: {process.pid}")
    print(f"実行結果の保存先: {job}")
    print(f"完成版の保存先: {request['completed_directory']}")
    print("端末やSSH接続を閉じても処理は続きます。起動した段階では、解析はまだ完了していません。")
    print("途中経過を見る（Ctrl+Cでログ表示を閉じても解析は続きます）:")
    print(f"  tail -f {shlex.quote(str(job / 'run.log'))}")
    print("現在の状態を見る:")
    print(f"  cat {shlex.quote(str(job / 'status.json'))}")
    print("終了結果を見る（result.jsonは終了時に作成されます）:")
    print(f"  cat {shlex.quote(str(job / 'result.json'))}")
    print('  "status": "complete" なら、解析と完成版検証が成功しています。')
    print("実行中の解析を停止する:")
    print(f"  kill -TERM {process.pid}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NANTEN2の変換・解析・完成版検証を端末から切り離して実行します。")
    parser.add_argument("--job-directory", type=Path, help="新規ジョブの保存先。省略時はスクリプト配置先のpipeline_runs以下へ自動作成。")
    parser.add_argument("--worker-job", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("pipeline_args", nargs=argparse.REMAINDER, help="-- の後にrawディレクトリと通常の解析引数を指定。")
    args = parser.parse_args(argv)
    try:
        if os.name != "posix":
            raise RuntimeError("この起動スクリプトはAcrux/Linux・macOS向けです。")
        if args.worker_job is not None:
            return run_worker(args.worker_job.expanduser().resolve())
        arguments = list(args.pipeline_args)
        if arguments[:1] == ["--"]:
            arguments.pop(0)
        if not arguments:
            parser.error("-- の後にrawディレクトリと解析引数を指定してください。")
        job, request = prepare_job(arguments, args.job_directory)
        return launch_job(job, request)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
