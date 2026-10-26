#!/usr/bin/env python3
"""Run the existing-SDFITS analysis pipeline for 12CO(2-1) / 1LU only.

This short-runtime entry point validates the post-row-QC weighted-mean spur
repair without overwriting full-analysis products.  Converted input is read
from ``data_test/fits_data`` as usual; all new work, figures, maps, and final
processed SDFITS are written below ``data_test_1LU_quick``.
Keep ``analyze_existing_sdfits_test.py`` in the same directory.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from typing import Sequence

import analyze_existing_sdfits_test as pipeline


TEST_STREAM = "1LU"
TEST_LINE = "12CO(2-1)"
REQUIRED_PIPELINE_FEATURES = (
    "sdfits_input_identity",
    "build_observation_review_summary",
    "publish_completed_sdfits",
)
TEST_OUTPUT_ROOT = Path("data_test_1LU_quick")


def configure_1lu_only() -> None:
    """Restrict the imported pipeline to 1LU and isolate every new output."""
    missing_features = [
        name for name in REQUIRED_PIPELINE_FEATURES if not hasattr(pipeline, name)
    ]
    if missing_features:
        raise RuntimeError(
            "同じディレクトリの analyze_existing_sdfits_test.py が"
            "1LU短周期試験に必要な現行機能を持っていません。"
            f" missing={missing_features}, "
            f"actual_revision={getattr(pipeline, 'PIPELINE_REVISION', None)!r}"
        )

    conversion_group = next(
        (
            group
            for group in pipeline.CONVERSION_GROUPS
            if group.line_name == TEST_LINE
            and TEST_STREAM in group.stream_names
        ),
        None,
    )
    if conversion_group is None:
        raise RuntimeError(
            f"{TEST_LINE}/{TEST_STREAM} の変換グループが通常版にありません。"
        )

    line_config = next(
        (
            config
            for config in pipeline.LINE_REDUCTION_CONFIGS
            if config.line_name == TEST_LINE
            and TEST_STREAM in config.stream_names
        ),
        None,
    )
    if line_config is None:
        raise RuntimeError(
            f"{TEST_LINE}/{TEST_STREAM} の解析設定が通常版にありません。"
        )

    only_group = replace(
        conversion_group,
        stream_names=(TEST_STREAM,),
    )
    only_config = replace(
        line_config,
        stream_names=(TEST_STREAM,),
        make_combined=False,
    )

    pipeline.CONVERSION_GROUPS = (only_group,)
    pipeline.LINE_REDUCTION_CONFIGS = (only_config,)
    pipeline.LINE_REDUCTION_CONFIG_BY_NAME = {
        only_config.line_name: only_config
    }
    pipeline.GRID_DEBUG_ONLY = False
    pipeline.MAP_BASELINE_MODE = "auto_3d"

    pipeline.PROCESSED_DIRECTORY = (
        TEST_OUTPUT_ROOT / "processed_sdfits"
    )
    pipeline.FINAL_SDFITS_ROOT = TEST_OUTPUT_ROOT / "final_sdfits"
    pipeline.DIAGNOSTIC_DIRECTORY = TEST_OUTPUT_ROOT / "diagnostics"
    pipeline.MAP_DIRECTORY = TEST_OUTPUT_ROOT / "maps"


def main(argv: Sequence[str] | None = None) -> int:
    try:
        configure_1lu_only()
    except RuntimeError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    print(
        f"Quick verification mode: {TEST_LINE}/{TEST_STREAM} only; "
        "gross-row QC followed by weighted-mean negative-spur repair; "
        f"pipeline={pipeline.PIPELINE_REVISION}; "
        f"isolated outputs -> {TEST_OUTPUT_ROOT}",
        flush=True,
    )
    arguments = list(sys.argv[1:] if argv is None else argv)
    if "--spur-mode" not in arguments:
        arguments.extend(["--spur-mode", "repair"])
    return pipeline.main(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
