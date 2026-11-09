#!/usr/bin/env python3
"""Check NANTEN2 pipeline dependencies without requiring observation data."""

from __future__ import annotations

import argparse
import importlib
import json
import platform
import sys
from pathlib import Path
from typing import Any, Sequence

import analyze_existing_sdfits_test as analyzer
import nanten2_sdfits_converter as converter


CHECK_REVISION = "2026-10-26-necstdb-raw-diagnostics-v3"
REQUIRED_ANALYSIS_MODULES = (
    "numpy",
    "pandas",
    "astropy",
    "matplotlib",
    "sd_radio_spectral_fits",
    "nanten2_raw_diagnostics",
)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "rawデータを読まずに、NANTEN2解析APIと変換器CLIを"
            "起動できる環境か検査します。"
        )
    )
    parser.add_argument(
        "--working-directory",
        type=Path,
        default=Path.cwd(),
        help=(
            "converter runnerのPATH/Poetry projectを解決する基準"
            "ディレクトリ（既定: 現在のディレクトリ）。"
        ),
    )
    parser.add_argument(
        "--converter-runner",
        choices=("auto", "path", "poetry"),
        default="auto",
        help="変換器CLIの起動方法（既定: auto）。",
    )
    parser.add_argument(
        "--converter-command",
        default=None,
        help=(
            "変換器の明示的なコマンドprefix。shellは介さず、"
            "--converter-runnerより優先します。"
        ),
    )
    parser.add_argument(
        "--analysis-only",
        action="store_true",
        help="変換器CLIを検査せず、Python解析依存だけを検査します。",
    )
    return parser.parse_args(argv)


def module_record(module_name: str) -> dict[str, Any]:
    try:
        module = importlib.import_module(module_name)
    except Exception as error:
        return {
            "available": False,
            "error_type": type(error).__name__,
            "error": str(error),
        }
    return {
        "available": True,
        "version": str(getattr(module, "__version__", "unknown")),
        "path": str(getattr(module, "__file__", "unknown")),
    }


def check_environment(args: argparse.Namespace) -> dict[str, Any]:
    working_directory = args.working_directory.expanduser().resolve()
    modules = {
        name: module_record(name) for name in REQUIRED_ANALYSIS_MODULES
    }
    missing_modules = [
        name for name, record in modules.items() if not record["available"]
    ]
    analysis_api: dict[str, Any]
    if missing_modules:
        analysis_api = {
            "ready": False,
            "status": "not_checked_missing_modules",
            "missing_modules": missing_modules,
        }
    else:
        try:
            analyzer.validate_analysis_dependency_api()
        except Exception as error:
            analysis_api = {
                "ready": False,
                "status": "incompatible",
                "error_type": type(error).__name__,
                "error": str(error),
            }
        else:
            analysis_api = {
                "ready": True,
                "status": "compatible",
            }

    if args.analysis_only:
        converter_cli = {
            "ready": None,
            "status": "not_checked_by_request",
        }
    else:
        try:
            prefix = converter.resolve_converter_command_prefix(
                working_directory=working_directory,
                runner=args.converter_runner,
                explicit_command=getattr(args, "converter_command", None),
            )
            converter.preflight_converter_command(
                prefix,
                working_directory=working_directory,
            )
        except Exception as error:
            converter_cli = {
                "ready": False,
                "status": "unavailable",
                "runner": args.converter_runner,
                "explicit_command": getattr(
                    args, "converter_command", None
                ),
                "error_type": type(error).__name__,
                "error": str(error),
            }
        else:
            converter_cli = {
                "ready": True,
                "status": "available",
                "runner": args.converter_runner,
                "explicit_command": getattr(
                    args, "converter_command", None
                ),
                "command_prefix": list(prefix),
            }

    ready = bool(analysis_api["ready"]) and (
        args.analysis_only or bool(converter_cli["ready"])
    )
    return {
        "status": "ready" if ready else "incomplete",
        "check_revision": CHECK_REVISION,
        "pipeline_revision": analyzer.PIPELINE_REVISION,
        "converter_revision": converter.CONVERTER_WRAPPER_REVISION,
        "python": {
            "version": platform.python_version(),
            "executable": sys.executable,
        },
        "working_directory": str(working_directory),
        "modules": modules,
        "analysis_api": analysis_api,
        "converter_cli": converter_cli,
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    report = check_environment(args)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["status"] == "ready" else 2


if __name__ == "__main__":
    raise SystemExit(main())
