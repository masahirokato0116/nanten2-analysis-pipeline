#!/usr/bin/env python3
"""Run the existing-SDFITS analysis pipeline for 12CO(1-0) / 2LU only.

This is a short-runtime verification entry point for the OTF map fix.  It
uses target-independent automatic line-free detection: local 3-D detection
first, followed by an aggregated global-1D automatic fallback only when the
3-D result has no usable signal.  No fixed signal or line-free velocity window
is used.  Keep
``analyze_existing_sdfits_test.py`` in the same directory because all analysis
steps are imported from that file.  Converted input is read from
``data_test/fits_data`` as usual, while this test writes its products below
``data_test_2LU_quick`` so that full-analysis outputs are not
overwritten.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from typing import Sequence

import analyze_existing_sdfits_test as pipeline


TEST_STREAM = "2LU"
TEST_LINE = "12CO(1-0)"
REQUIRED_PIPELINE_FEATURES = (
    "sdfits_input_identity",
    "build_observation_review_summary",
    "publish_completed_sdfits",
)
TEST_OUTPUT_ROOT = Path("data_test_2LU_quick")


def configure_2lu_only() -> None:
    """Restrict the imported pipeline to one IF and disable IF combination."""
    missing_features = [
        name for name in REQUIRED_PIPELINE_FEATURES if not hasattr(pipeline, name)
    ]
    if missing_features:
        raise RuntimeError(
            "同じディレクトリの analyze_existing_sdfits_test.py が"
            "2LU短周期試験に必要な現行機能を持っていません。"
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

    # Input remains data_test/fits_data; only newly produced test artifacts
    # are isolated below data_test_2LU.
    pipeline.PROCESSED_DIRECTORY = (
        TEST_OUTPUT_ROOT / "processed_sdfits"
    )
    pipeline.FINAL_SDFITS_ROOT = TEST_OUTPUT_ROOT / "final_sdfits"
    pipeline.DIAGNOSTIC_DIRECTORY = TEST_OUTPUT_ROOT / "diagnostics"
    pipeline.MAP_DIRECTORY = TEST_OUTPUT_ROOT / "maps"


def main(argv: Sequence[str] | None = None) -> int:
    try:
        configure_2lu_only()
    except RuntimeError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    print(
        f"Quick verification mode: {TEST_LINE}/{TEST_STREAM} only; "
        "instruction-center pointing preflight; "
        "automatic 3-D -> global-1D fallback baseline; "
        f"pipeline={pipeline.PIPELINE_REVISION}; "
        f"outputs -> {TEST_OUTPUT_ROOT}",
        flush=True,
    )
    return pipeline.main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
