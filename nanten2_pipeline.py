#!/usr/bin/env python3
"""Run the NANTEN2 raw-to-quick-look workflow from one command.

The converter and analyzer remain importable as separate short-cycle test
entry points. During IF inspection, raw diagnostics are collected from necstdb
and plotted before conversion. This entry point then converts every selected IF
and invokes the same SDFITS analysis used by the standalone analyzer, reusing
the raw plots and statistics.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from typing import Sequence

import analyze_existing_sdfits_test as analyzer
import nanten2_sdfits_converter as converter


PIPELINE_ENTRY_REVISION = "2026-12-22-selected-raw-v52"
CONVERSION_RUN_SCHEMA_VERSION = 9
SUPPORTED_CONVERSION_RUN_SCHEMAS = (
    4,
    5,
    6,
    7,
    8,
    CONVERSION_RUN_SCHEMA_VERSION,
)


def raw_dataset_inventory(data_dir: Path) -> dict[str, object]:
    """Fingerprint raw file identity using paths and cheap stable metadata."""
    return converter.raw_dataset_inventory(data_dir)


def converter_config_fingerprint(
    requested: Path | None,
    *,
    working_directory: Path,
) -> dict[str, object]:
    """Capture the exact small config whose content controls conversion."""
    config_path = converter.resolve_converter_config_path(
        requested,
        working_directory=working_directory,
    )
    if not config_path.is_file():
        raise FileNotFoundError(
            "変換用spectrometer configがありません: "
            f"{config_path}"
        )
    fingerprint = converter.converter_config_fingerprint(config_path)
    return {**fingerprint, "filename": config_path.name}


def converter_output_config_manifest_record(
    sdfits_path: Path,
) -> dict[str, object] | None:
    """Record the converter-emitted config provenance sidecar when present."""
    path = converter.converter_output_config_manifest_path(sdfits_path)
    if not path.is_file():
        return None
    stat = path.stat()
    return {
        "path": str(path.resolve()),
        "filename": path.name,
        "size_bytes": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "NANTEN2 rawを利用可能なIFごとのSDFITSへ変換し、Ta*較正、"
            "IF合成、HOT/ON/OFF・スプリア診断、moment-0/RMSマップまで"
            "一括作成します。"
        )
    )
    parser.add_argument(
        "data_dir",
        type=Path,
        help="rawデータと観測指示書が格納されたディレクトリ",
    )
    parser.add_argument(
        "--stream",
        dest="stream_names",
        action="append",
        default=None,
        help=(
            "RAW検査・変換・解析するIF名（例: --stream 2LU）。複数回指定可能。"
            "省略時はrawにある全IFを処理します。"
        ),
    )
    parser.add_argument(
        "--skip-conversion",
        action="store_true",
        help=(
            "raw→SDFITS変換を省略し、data_test/fits_dataの既存SDFITSを"
            "解析します。"
        ),
    )
    parser.add_argument(
        "--converter-config",
        "--config",
        dest="converter_config",
        type=Path,
        default=None,
        help=(
            "raw→SDFITS変換に使うspectrometer config。"
            f"省略時は実行ディレクトリの{converter.CONFIG_FILENAME}。"
        ),
    )
    parser.add_argument(
        "--converter-runner",
        choices=("auto", "path", "poetry"),
        default="auto",
        help=(
            "raw変換器の起動方法。autoは有効環境の実行ファイルを"
            "優先し、次にPoetry projectを使います。"
        ),
    )
    parser.add_argument(
        "--converter-channel-mode",
        choices=("full", "config"),
        default="full",
        help=(
            "raw→SDFITSのスペクトル帯域。fullは各IFの"
            "frequency_axis.nchan全体を保持します（既定）。"
            "configはconfig内channel_sliceを使う明示的な"
            "縮小帯域モードです。"
        ),
    )
    parser.add_argument(
        "--conversion-workers", type=converter.positive_conversion_workers, default=1,
        help="SDFITS変換を同時実行するIF数（既定: 1）。同一IFの13CO/C18Oは1枠で共有変換。",
    )
    parser.add_argument(
        "--converter-command",
        default=None,
        help=(
            "変換器の明示的なコマンドprefix。例: "
            "'/path/to/python -m necst.necst_v4_sdfits_converter'。"
            "shellは介さず、--converter-runnerより優先します。"
        ),
    )
    parser.add_argument(
        "--plan-only",
        action="store_true",
        help=(
            "変換・解析・manifest作成を行わず、raw table、対象IF、"
            "出力channel数、推定容量、空き容量、実行可否をJSONで表示します。"
        ),
    )
    parser.add_argument(
        "--allow-unmanifested-sdfits",
        action="store_true",
        help=(
            "--skip-conversion時に変換run manifestを使わず、"
            "data_test/fits_dataを従来どおり走査します。"
            "古い欠測IFが混入し得るため、従来データの移行用です。"
        ),
    )
    parser.add_argument(
        "--coordinate-qc-only",
        action="store_true",
        help="SDFITS変換後に観測中心座標の検査だけを実行します。",
    )
    parser.add_argument(
        "--velocity-range",
        nargs=2,
        type=float,
        metavar=("MIN_KMS", "MAX_KMS"),
        default=None,
        help="手動のLSRK速度範囲[km/s]。指定時はSDFITS変換もこの帯域（端の余白付き）に限定。省略時は全帯域変換後に自動決定。",
    )
    raw_diagnostic_range_group = parser.add_mutually_exclusive_group()
    raw_diagnostic_range_group.add_argument(
        "--raw-diagnostic-velocity-range",
        nargs=2,
        type=float,
        metavar=("MIN_KMS", "MAX_KMS"),
        default=None,
        help=(
            "全チャンネルのrawバンキャラとは別に、指定LSRK速度範囲"
            "[km/s]の拡大PNG/PDFを作成。解析帯域には影響しません。"
        ),
    )
    raw_diagnostic_range_group.add_argument(
        "--raw-diagnostic-frequency-range",
        nargs=2,
        type=float,
        metavar=("MIN_GHZ", "MAX_GHZ"),
        default=None,
        help=(
            "全チャンネルのrawバンキャラとは別に、指定周波数範囲"
            "[GHz]の拡大PNG/PDFを作成。解析帯域には影響しません。"
        ),
    )
    parser.add_argument(
        "--line-free-range",
        dest="linefree_ranges",
        nargs=2,
        type=float,
        action="append",
        metavar=("MIN_KMS", "MAX_KMS"),
        default=None,
        help="手動line-free速度範囲[km/s]。複数回指定可能。",
    )
    parser.add_argument(
        "--spur-mode",
        choices=("off", "flag", "repair"),
        default="flag",
        help=(
            "スプリア処理: off=未処理、flag=異常を記録し値は補間しない"
            "（既定）、repair=既知1LUディップを補間。"
        ),
    )
    parser.add_argument(
        "--beam-scale-config",
        type=Path,
        default=None,
        help=(
            "beam 2基準のL/R・beam 2--5相対応答比JSON。"
            "省略時は解析器の内蔵値を使います。"
        ),
    )
    parser.add_argument(
        "--final-fits-dir",
        "--final-output-dir",
        dest="final_fits_dir",
        type=Path,
        default=None,
        help="完成版の保存先。省略時は実行場所の<観測名>_pipeline/に中間生成物(data_test/)と完成版(completed/)をまとめます。",
    )
    parser.add_argument(
        "--overwrite-final-fits",
        action="store_true",
        help="既存完成版をpreviousへ退避し、新しい版を公開します。",
    )
    return parser.parse_args(argv)


def _append_repeated_option(
    arguments: list[str],
    option: str,
    values: Sequence[object] | None,
) -> None:
    if values is None:
        return
    arguments.append(option)
    arguments.extend(str(value) for value in values)


def analysis_arguments(
    args: argparse.Namespace,
    *,
    input_sdfits_paths: Sequence[Path] | None = None,
    provenance_artifact_paths: Sequence[Path] | None = None,
) -> list[str]:
    """Translate unified arguments without bypassing analyzer validation."""
    arguments = [str(args.data_dir)]
    for stream_name in args.stream_names or ():
        arguments.extend(["--stream", str(stream_name)])
    for input_path in input_sdfits_paths or ():
        arguments.extend(["--input-sdfits", str(input_path)])
    for provenance_path in provenance_artifact_paths or ():
        arguments.extend(
            ["--provenance-artifact", str(provenance_path)]
        )
    if args.coordinate_qc_only:
        arguments.append("--coordinate-qc-only")
    _append_repeated_option(
        arguments,
        "--velocity-range",
        args.velocity_range,
    )
    _append_repeated_option(
        arguments,
        "--raw-diagnostic-velocity-range",
        args.raw_diagnostic_velocity_range,
    )
    _append_repeated_option(
        arguments,
        "--raw-diagnostic-frequency-range",
        args.raw_diagnostic_frequency_range,
    )
    for linefree_range in args.linefree_ranges or ():
        _append_repeated_option(
            arguments,
            "--line-free-range",
            linefree_range,
        )
    arguments.extend(["--spur-mode", args.spur_mode])
    if args.beam_scale_config is not None:
        arguments.extend(
            ["--beam-scale-config", str(args.beam_scale_config)]
        )
    if args.final_fits_dir is not None:
        arguments.extend(["--final-fits-dir", str(args.final_fits_dir)])
    if args.overwrite_final_fits:
        arguments.append("--overwrite-final-fits")
    return arguments


def conversion_product_spec(
    path: Path,
    *,
    args: argparse.Namespace,
    working_directory: Path,
) -> tuple[str, str]:
    """Resolve one converter output path to its unique line and stream."""
    resolved = path.expanduser().resolve()
    output_directory = (working_directory / analyzer.OUTPUT_DIRECTORY).resolve()
    base_name = args.data_dir.expanduser().resolve().name
    matches = [
        (group.line_name, stream_name)
        for group in analyzer.CONVERSION_GROUPS
        for stream_name in group.stream_names
        if resolved
        == (
            output_directory
            / f"{base_name}-{stream_name}{group.output_suffix}.fits"
        ).resolve()
    ]
    if len(matches) != 1:
        raise ValueError(
            "変換出力ファイル名から輝線・IFを一意に判定できません: "
            f"{resolved}"
        )
    return matches[0]


def write_conversion_run_manifest(
    *,
    args: argparse.Namespace,
    output_paths: Sequence[Path],
    working_directory: Path,
) -> Path:
    """Atomically record the exact converter products allowed downstream."""
    if not output_paths:
        raise RuntimeError("変換run manifestに記録できるSDFITSがありません。")
    output_directory = (working_directory / analyzer.OUTPUT_DIRECTORY).resolve()
    output_directory.mkdir(parents=True, exist_ok=True)
    manifest_path = conversion_run_manifest_path(
        args=args,
        working_directory=working_directory,
    )
    generated_at = dt.datetime.now(dt.timezone.utc)
    products = []
    spectral_policy = {"mode": args.converter_channel_mode,
                       "full_mode_channel_slice": "[0, frequency_axis.nchan)"}
    requested_velocity = converter.validated_conversion_velocity_range(getattr(args, "velocity_range", None))
    if requested_velocity is not None and args.converter_channel_mode in {"full", "config"}:
        spectral_policy.update(mode="velocity", velocity_range_kms=list(requested_velocity),
                               reference="first ON per stream", edge_guard="2 native channels + 4 output channels")
    for path in output_paths:
        resolved = path.expanduser().resolve()
        if not resolved.is_file():
            raise FileNotFoundError(
                f"変換完了ファイルがmanifest作成時にありません: {resolved}"
            )
        if resolved.parent != output_directory:
            raise ValueError(
                "変換出力が予定のSDFITSディレクトリ外です: "
                f"{resolved}"
            )
        line_name, stream_name = conversion_product_spec(
            resolved,
            args=args,
            working_directory=working_directory,
        )
        identity = analyzer.sdfits_input_identity(
            resolved,
            expected_line_name=line_name,
            expected_stream_name=stream_name,
        )
        row_count = int(identity["row_count"])
        if row_count <= 0:
            raise RuntimeError(
                f"変換完了SDFITSの行数が0です: {resolved}"
            )
        velocity_policy = None
        if spectral_policy["mode"] == "velocity":
            velocity_policy = converter.velocity_slice_product_policy(
                resolved, config_path=converter.resolve_converter_config_path(
                    args.converter_config, working_directory=working_directory),
                line_name=line_name, stream_name=stream_name, requested=requested_velocity,
            )
            if velocity_policy["output_channel_count"] != int(identity["channel_count"]):
                raise RuntimeError(f"速度切り出し履歴とDATA channel数が一致しません: {resolved}")
        products.append(
            {
                "line_name": line_name,
                "stream_name": stream_name,
                "path": str(resolved),
                "filename": resolved.name,
                "row_count": row_count,
                "channel_count": int(identity["channel_count"]),
                "rest_frequency_hz": float(identity["rest_frequency_hz"]),
                "stream_identity_status": str(
                    identity["stream_identity_status"]
                ),
                "fdnum": int(identity["fdnum"]),
                "ifnum": int(identity["ifnum"]),
                "plnum": int(identity["plnum"]),
                "polariza": str(identity["polariza"]),
                "size_bytes": int(resolved.stat().st_size),
                "mtime_ns": int(resolved.stat().st_mtime_ns),
                "converter_config_manifest": (
                    converter_output_config_manifest_record(resolved)
                ),
                **({"velocity_slice": velocity_policy} if velocity_policy is not None else {}),
            }
        )
    document = {
        "schema_version": CONVERSION_RUN_SCHEMA_VERSION,
        "status": "conversion_complete",
        "generated_at_utc": generated_at.isoformat(),
        "unified_entry_revision": PIPELINE_ENTRY_REVISION,
        "converter_revision": converter.CONVERTER_WRAPPER_REVISION,
        "converter_runner": args.converter_runner,
        "converter_command": getattr(args, "converter_command", None),
        "conversion_execution_policy": "share lower-IF RAW reads and identical common calculations",
        "conversion_workers": getattr(args, "conversion_workers", 1),
        "converter_channel_mode": spectral_policy["mode"],
        "conversion_spectral_policy": spectral_policy,
        "raw_data_directory": str(args.data_dir.expanduser().resolve()),
        "raw_dataset_inventory": raw_dataset_inventory(args.data_dir),
        "converter_config": converter_config_fingerprint(
            args.converter_config,
            working_directory=working_directory,
        ),
        "selected_streams": args.stream_names,
        "product_count": len(products),
        "products": products,
    }
    staging = manifest_path.with_name(
        f".{manifest_path.name}.staging-{os.getpid()}"
    )
    staging.write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    staging.replace(manifest_path)
    print(f"Conversion run manifest: {manifest_path}", flush=True)
    return manifest_path


def conversion_run_manifest_path(
    *,
    args: argparse.Namespace,
    working_directory: Path,
) -> Path:
    """Return the one manifest name associated with this raw directory name."""
    output_directory = (working_directory / analyzer.OUTPUT_DIRECTORY).resolve()
    return output_directory / (
        f"{args.data_dir.expanduser().resolve().name}-conversion-run.json"
    )


def load_conversion_run_manifest(
    *,
    args: argparse.Namespace,
    working_directory: Path,
) -> tuple[Path, ...]:
    """Validate a prior conversion checkpoint and return only its exact FITS."""
    manifest_path = conversion_run_manifest_path(
        args=args,
        working_directory=working_directory,
    )
    if not manifest_path.is_file():
        raise FileNotFoundError(
            "--skip-conversionに必要な変換run manifestがありません: "
            f"{manifest_path}。変換を実行するか、旧形式を意図的に使う場合は"
            "--allow-unmanifested-sdfitsを指定してください。"
        )
    try:
        document = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError(
            f"変換run manifestを読めません: {manifest_path}"
        ) from error
    if not isinstance(document, dict):
        raise RuntimeError(f"変換run manifestがJSON objectではありません: {manifest_path}")
    schema_version = document.get("schema_version")
    if schema_version not in SUPPORTED_CONVERSION_RUN_SCHEMAS:
        raise RuntimeError(
            f"未対応の変換run manifest schemaです: "
            f"{document.get('schema_version')!r}"
        )
    if document.get("status") != "conversion_complete":
        raise RuntimeError(
            f"変換run manifestが完了状態ではありません: "
            f"{document.get('status')!r}"
        )
    if document.get("converter_revision") != converter.CONVERTER_WRAPPER_REVISION:
        raise RuntimeError(
            "変換run manifestの変換器リビジョンが現在版と一致しません: "
            f"manifest={document.get('converter_revision')!r}, "
            f"current={converter.CONVERTER_WRAPPER_REVISION!r}"
        )
    if document.get("converter_runner") not in {"auto", "path", "poetry"}:
        raise RuntimeError(
            "変換run manifestのconverter_runnerが不正です: "
            f"{document.get('converter_runner')!r}"
        )
    if schema_version >= 6:
        manifest_channel_mode = document.get("converter_channel_mode")
        if manifest_channel_mode not in {"full", "config", "velocity"}:
            raise RuntimeError(
                "変換run manifestのconverter_channel_modeが不正です: "
                f"{manifest_channel_mode!r}"
            )
        if manifest_channel_mode != "velocity" and manifest_channel_mode != args.converter_channel_mode:
            raise RuntimeError(
                "変換run manifestのspectral channel modeが今回指定と"
                f"一致しません: manifest={manifest_channel_mode!r}, "
                f"requested={args.converter_channel_mode!r}"
            )
        spectral_policy = document.get("conversion_spectral_policy")
        if (
            not isinstance(spectral_policy, dict)
            or spectral_policy.get("mode") != manifest_channel_mode
            or spectral_policy.get("full_mode_channel_slice")
            != "[0, frequency_axis.nchan)"
        ):
            raise RuntimeError(
                "変換run manifestのconversion_spectral_policyが不正です。"
            )
        if manifest_channel_mode == "velocity":
            requested = converter.validated_conversion_velocity_range(getattr(args, "velocity_range", None))
            if (schema_version < 9 or requested is None
                    or spectral_policy.get("velocity_range_kms") != list(requested)):
                raise RuntimeError("速度切り出しSDFITSの再利用には、変換時と同じ--velocity-rangeが必要です。")
    expected_raw = args.data_dir.expanduser().resolve()
    try:
        manifest_raw = Path(str(document["raw_data_directory"])).expanduser().resolve()
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError("変換run manifestのraw_data_directoryが不正です。") from error
    if manifest_raw != expected_raw:
        raise RuntimeError(
            "変換run manifestのrawデータが今回指定と一致しません: "
            f"manifest={manifest_raw}, requested={expected_raw}"
        )
    manifest_config = document.get("converter_config")
    if not isinstance(manifest_config, dict):
        raise RuntimeError(
            "変換run manifestにconverter_configがありません。"
        )
    current_config = converter_config_fingerprint(
        args.converter_config,
        working_directory=working_directory,
    )
    config_keys = ("path", "filename", "size_bytes", "mtime_ns", "sha256")
    changed_config_fields = [
        key
        for key in config_keys
        if manifest_config.get(key) != current_config.get(key)
    ]
    if changed_config_fields:
        raise RuntimeError(
            "変換用spectrometer configが変換run manifestと一致しません: "
            f"changed={changed_config_fields}, "
            f"manifest={manifest_config}, current={current_config}"
        )
    manifest_inventory = document.get("raw_dataset_inventory")
    if not isinstance(manifest_inventory, dict):
        raise RuntimeError(
            "変換run manifestにraw_dataset_inventoryがありません。"
        )
    current_inventory = raw_dataset_inventory(expected_raw)
    if manifest_inventory != current_inventory:
        changed_fields = sorted(
            key
            for key in set(manifest_inventory) | set(current_inventory)
            if manifest_inventory.get(key) != current_inventory.get(key)
        )
        raise RuntimeError(
            "rawデータのファイル構成・サイズ・更新時刻が"
            "変換run manifest作成後に変わっています: "
            f"changed={changed_fields}, manifest={manifest_inventory}, "
            f"current={current_inventory}"
        )

    manifest_streams_value = document.get("selected_streams")
    if manifest_streams_value is not None and not isinstance(
        manifest_streams_value,
        list,
    ):
        raise RuntimeError("変換run manifestのselected_streamsが配列ではありません。")
    manifest_streams = (
        None
        if manifest_streams_value is None
        else {
            str(value).strip().upper()
            for value in manifest_streams_value
            if str(value).strip()
        }
    )
    requested_streams = {
        str(value).strip().upper()
        for value in (args.stream_names or ())
        if str(value).strip()
    }
    if (
        requested_streams
        and manifest_streams is not None
        and not requested_streams.issubset(manifest_streams)
    ):
        raise RuntimeError(
            "--streamに、変換run manifestで生成対象でなかったIFが"
            f"含まれます: {sorted(requested_streams - manifest_streams)}"
        )

    product_records = document.get("products")
    if not isinstance(product_records, list) or not product_records:
        raise RuntimeError("変換run manifestに変換済みSDFITSがありません。")
    if document.get("product_count") != len(product_records):
        raise RuntimeError(
            "変換run manifestのproduct_countとproducts数が一致しません。"
        )

    expected_output_directory = (
        working_directory / analyzer.OUTPUT_DIRECTORY
    ).resolve()
    output_paths: list[Path] = []
    seen_paths: set[Path] = set()
    for index, record in enumerate(product_records):
        if not isinstance(record, dict):
            raise RuntimeError(
                f"変換run manifestのproducts[{index}]がobjectではありません。"
            )
        try:
            output_path = Path(str(record["path"])).expanduser().resolve()
            filename = str(record["filename"])
            expected_size = int(record["size_bytes"])
            expected_mtime_ns = int(record["mtime_ns"])
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(
                f"変換run manifestのproducts[{index}]に必要な"
                "path/filename/size_bytes/mtime_nsがありません。"
            ) from error
        expected_line_name, expected_stream_name = conversion_product_spec(
            output_path,
            args=args,
            working_directory=working_directory,
        )
        expected_identity = None
        expected_rows = None
        expected_channel_count = None
        if schema_version >= 5:
            try:
                manifest_line_name = str(record["line_name"])
                manifest_stream_name = str(record["stream_name"]).upper()
                expected_rows = int(record["row_count"])
                expected_identity = {
                    "rest_frequency_hz": float(record["rest_frequency_hz"]),
                    "stream_identity_status": str(
                        record["stream_identity_status"]
                    ),
                    "fdnum": int(record["fdnum"]),
                    "ifnum": int(record["ifnum"]),
                    "plnum": int(record["plnum"]),
                    "polariza": str(record["polariza"]).strip().upper(),
                }
            except (KeyError, TypeError, ValueError) as error:
                raise RuntimeError(
                    f"変換run manifestのproducts[{index}]の"
                    "SDFITS identity metadataが不正です。"
                ) from error
            if (
                manifest_line_name != expected_line_name
                or manifest_stream_name != expected_stream_name
            ):
                raise RuntimeError(
                    "変換run manifestの輝線・IFとファイル名が"
                    f"一致しません: {output_path}; "
                    f"manifest={manifest_line_name}/{manifest_stream_name}, "
                    f"expected={expected_line_name}/{expected_stream_name}"
                )
            if expected_rows <= 0:
                raise RuntimeError(
                    f"変換run manifestのproducts[{index}]のrow_countが"
                    "0以下です。"
                )
            if (
                not math.isfinite(expected_identity["rest_frequency_hz"])
                or expected_identity["rest_frequency_hz"] <= 0.0
            ):
                raise RuntimeError(
                    f"変換run manifestのproducts[{index}]の"
                    "rest_frequency_hzが不正です。"
                )
            if expected_identity["stream_identity_status"] not in {
                "verified",
                "legacy_unverified_zero_metadata",
            }:
                raise RuntimeError(
                    f"変換run manifestのproducts[{index}]の"
                    "stream_identity_statusが不正です。"
                )
        if schema_version >= 7:
            try:
                expected_channel_count = int(record["channel_count"])
            except (KeyError, TypeError, ValueError) as error:
                raise RuntimeError(
                    f"変換run manifestのproducts[{index}]の"
                    "channel_countが不正です。"
                ) from error
            if expected_channel_count <= 0:
                raise RuntimeError(
                    f"変換run manifestのproducts[{index}]の"
                    "channel_countが0以下です。"
                )
        if output_path.parent != expected_output_directory:
            raise RuntimeError(
                "変換run manifestのSDFITSが解析入力ディレクトリ外です: "
                f"{output_path}"
            )
        if filename != output_path.name:
            raise RuntimeError(
                f"変換run manifestのpathとfilenameが一致しません: "
                f"path={output_path}, filename={filename!r}"
            )
        if output_path in seen_paths:
            raise RuntimeError(
                f"変換run manifestに同じSDFITSが重複しています: {output_path}"
            )
        seen_paths.add(output_path)
        if not output_path.is_file():
            raise FileNotFoundError(
                f"変換run manifestに記録されたSDFITSがありません: "
                f"{output_path}"
            )
        stat = output_path.stat()
        if int(stat.st_size) != expected_size:
            raise RuntimeError(
                f"変換済みSDFITSのサイズがmanifest作成後に変わっています: "
                f"{output_path}; manifest={expected_size}, current={stat.st_size}"
            )
        if int(stat.st_mtime_ns) != expected_mtime_ns:
            raise RuntimeError(
                f"変換済みSDFITSの更新時刻がmanifest作成後に変わっています: "
                f"{output_path}; manifest={expected_mtime_ns}, "
                f"current={stat.st_mtime_ns}"
            )
        if schema_version >= 8:
            expected_config_manifest_path = (
                converter.converter_output_config_manifest_path(output_path)
                .expanduser()
                .resolve()
            )
            config_manifest_record = record.get(
                "converter_config_manifest"
            )
            if config_manifest_record is None:
                if expected_config_manifest_path.exists():
                    raise RuntimeError(
                        "変換run manifest作成後に未登録のconverter config "
                        f"manifestが追加されています: "
                        f"{expected_config_manifest_path}"
                    )
            elif not isinstance(config_manifest_record, dict):
                raise RuntimeError(
                    f"変換run manifestのproducts[{index}]の"
                    "converter_config_manifestがobject/nullではありません。"
                )
            else:
                try:
                    recorded_manifest_path = Path(
                        str(config_manifest_record["path"])
                    ).expanduser().resolve()
                    recorded_manifest_filename = str(
                        config_manifest_record["filename"]
                    )
                    recorded_manifest_size = int(
                        config_manifest_record["size_bytes"]
                    )
                    recorded_manifest_mtime_ns = int(
                        config_manifest_record["mtime_ns"]
                    )
                    recorded_manifest_sha256 = str(
                        config_manifest_record["sha256"]
                    )
                except (KeyError, TypeError, ValueError) as error:
                    raise RuntimeError(
                        f"変換run manifestのproducts[{index}]のconverter "
                        "config manifest metadataが不正です。"
                    ) from error
                if (
                    recorded_manifest_path != expected_config_manifest_path
                    or recorded_manifest_filename
                    != expected_config_manifest_path.name
                ):
                    raise RuntimeError(
                        "converter config manifestのpath/filenameがSDFITS"
                        f"と対応しません: {config_manifest_record}"
                    )
                if not expected_config_manifest_path.is_file():
                    raise FileNotFoundError(
                        "変換run manifestに記録されたconverter config "
                        f"manifestがありません: {expected_config_manifest_path}"
                    )
                current_manifest_stat = expected_config_manifest_path.stat()
                current_manifest_sha256 = hashlib.sha256(
                    expected_config_manifest_path.read_bytes()
                ).hexdigest()
                if (
                    int(current_manifest_stat.st_size)
                    != recorded_manifest_size
                    or int(current_manifest_stat.st_mtime_ns)
                    != recorded_manifest_mtime_ns
                    or current_manifest_sha256 != recorded_manifest_sha256
                ):
                    raise RuntimeError(
                        "converter config manifestが変換run manifest作成後に"
                        f"変更されています: {expected_config_manifest_path}"
                    )
        current_identity = analyzer.sdfits_input_identity(
            output_path,
            expected_line_name=expected_line_name,
            expected_stream_name=expected_stream_name,
        )
        current_rows = int(current_identity["row_count"])
        current_channel_count = int(current_identity["channel_count"])
        if document.get("converter_channel_mode") == "velocity":
            current_slice = converter.velocity_slice_product_policy(
                output_path, config_path=Path(current_config["path"]),
                line_name=expected_line_name, stream_name=expected_stream_name,
                requested=converter.validated_conversion_velocity_range(args.velocity_range),
            )
            if (current_slice != record.get("velocity_slice")
                    or current_slice["output_channel_count"] != current_channel_count):
                raise RuntimeError(f"速度切り出し履歴が変換run manifestと一致しません: {output_path}")
        if current_rows <= 0:
            raise RuntimeError(
                f"変換済みSDFITSの行数が0です: {output_path}"
            )
        if expected_rows is not None and current_rows != expected_rows:
            raise RuntimeError(
                f"変換済みSDFITSの行数がmanifest作成後に"
                f"変わっています: {output_path}; "
                f"manifest={expected_rows}, current={current_rows}"
            )
        if (
            expected_channel_count is not None
            and current_channel_count != expected_channel_count
        ):
            raise RuntimeError(
                "変換済みSDFITSのDATA channel数がmanifest作成後に"
                f"変わっています: {output_path}; "
                f"manifest={expected_channel_count}, "
                f"current={current_channel_count}"
            )
        if expected_identity is not None:
            current_comparable = {
                "rest_frequency_hz": float(
                    current_identity["rest_frequency_hz"]
                ),
                "stream_identity_status": str(
                    current_identity["stream_identity_status"]
                ),
                "fdnum": int(current_identity["fdnum"]),
                "ifnum": int(current_identity["ifnum"]),
                "plnum": int(current_identity["plnum"]),
                "polariza": str(current_identity["polariza"]).strip().upper(),
            }
            if current_comparable != expected_identity:
                raise RuntimeError(
                    "変換済みSDFITSの物理identity metadataが"
                    f"manifest作成後に変わっています: {output_path}; "
                    f"manifest={expected_identity}, current={current_comparable}"
                )
        output_paths.append(output_path)

    print(
        f"Validated conversion run manifest: {manifest_path} "
        f"({len(output_paths)} SDFITS)",
        flush=True,
    )
    return tuple(output_paths)


def _run(args: argparse.Namespace, resources: ExitStack) -> int:
    try:
        requested_velocity = converter.validated_conversion_velocity_range(args.velocity_range)
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    if args.allow_unmanifested_sdfits and not args.skip_conversion:
        print(
            "Error: --allow-unmanifested-sdfitsは--skip-conversionと"
            "同時に指定してください。",
            file=sys.stderr,
        )
        return 2
    # Keep all input paths and converter processes relative to the launch directory.
    source = Path.cwd()
    raw = args.data_dir.expanduser().resolve()
    work = source
    if args.final_fits_dir is None:
        work = source / f"{raw.name}_pipeline"
        # Older conversions may still live directly under the launch directory.
        if args.skip_conversion and not work.exists() and (source / analyzer.OUTPUT_DIRECTORY).is_dir():
            work = source
        else:
            if (work.is_symlink() or work.is_relative_to(raw) or raw.is_relative_to(work)
                    or (work.exists() and not work.is_dir())):
                print(f"Error: 出力先を利用できません: {work}", file=sys.stderr)
                return 2
            if not args.plan_only:
                args.final_fits_dir = work / "completed"
                if not args.coordinate_qc_only:
                    try:
                        analyzer.validate_final_sdfits_target(
                            args.final_fits_dir, working_directory=work, overwrite=args.overwrite_final_fits,
                        )
                    except ValueError as error:
                        print(f"Error: {error}", file=sys.stderr)
                        return 2
    args.converter_config = converter.resolve_converter_config_path(
        args.converter_config, working_directory=source,
    )
    if args.plan_only:
        incompatible_options: list[str] = []
        if args.skip_conversion:
            incompatible_options.append("--skip-conversion")
        if args.allow_unmanifested_sdfits:
            incompatible_options.append("--allow-unmanifested-sdfits")
        if args.coordinate_qc_only:
            incompatible_options.append("--coordinate-qc-only")
        if args.velocity_range is not None:
            incompatible_options.append("--velocity-range")
        if args.raw_diagnostic_velocity_range is not None:
            incompatible_options.append(
                "--raw-diagnostic-velocity-range"
            )
        if args.raw_diagnostic_frequency_range is not None:
            incompatible_options.append(
                "--raw-diagnostic-frequency-range"
            )
        if args.linefree_ranges is not None:
            incompatible_options.append("--line-free-range")
        if args.spur_mode != "flag":
            incompatible_options.append("--spur-mode")
        if args.beam_scale_config is not None:
            incompatible_options.append("--beam-scale-config")
        if args.final_fits_dir is not None:
            incompatible_options.append("--final-fits-dir")
        if args.overwrite_final_fits:
            incompatible_options.append("--overwrite-final-fits")
        if incompatible_options:
            print(
                "Error: --plan-onlyは変換計画専用のため、解析・既存SDFITS"
                "オプションと同時指定できません: "
                + ", ".join(incompatible_options),
                file=sys.stderr,
            )
            return 2
        try:
            plan = converter.build_conversion_plan(
                args.data_dir,
                source,
                output_root=work,
                selected_stream_names=args.stream_names,
                converter_config_path=args.converter_config,
                converter_runner=args.converter_runner,
                converter_command=args.converter_command,
                converter_channel_mode=args.converter_channel_mode,
            )
        except (
            FileNotFoundError,
            NotADirectoryError,
            RuntimeError,
            ValueError,
        ) as error:
            print(f"Error: {error}", file=sys.stderr)
            return 2
        except KeyboardInterrupt:
            print("\nInterrupted.", file=sys.stderr)
            return 130
        plan["pipeline_entry_revision"] = PIPELINE_ENTRY_REVISION
        plan["conversion_workers"] = args.conversion_workers
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0 if plan["ready"] else 2
    print(
        f"Unified entry revision: {PIPELINE_ENTRY_REVISION}; "
        f"analyzer: {analyzer.PIPELINE_REVISION}; "
        f"converter: {converter.CONVERTER_WRAPPER_REVISION}",
        flush=True,
    )
    print(f"Output root: {work}", flush=True)
    converted_paths: list[Path] | None = None
    used_conversion_manifest: Path | None = None
    raw_cache: Path | None = None

    def render_raw_diagnostics(cache: Path) -> None:
        from nanten2_raw_diagnostics import load_diagnostics

        products, series = load_diagnostics(
            cache, data_dir=args.data_dir.expanduser().resolve(),
            working_directory=work, selected_streams=args.stream_names,
        )
        print("Saving full-band RAW bandpass/TP from necstdb ...", flush=True)
        analyzer.save_if_diagnostic_plots(
            products, work / analyzer.DIAGNOSTIC_DIRECTORY,
            args.data_dir.expanduser().resolve().name, stage="raw-precalibration",
            precomputed_diagnostics=series, main_plots_only=True,
        )

    if not args.skip_conversion:
        try:
            raw_options = {}
            if not args.coordinate_qc_only:
                raw_cache = Path(resources.enter_context(
                    tempfile.TemporaryDirectory(prefix="nanten2-raw-diagnostics-")
                )) / "inspection"

                raw_options = dict(raw_diagnostic_directory=raw_cache,
                                   raw_diagnostic_callback=render_raw_diagnostics)
            converted_paths = converter.convert_all(
                args.data_dir,
                source,
                output_root=work,
                selected_stream_names=args.stream_names,
                converter_config_path=args.converter_config,
                converter_runner=args.converter_runner,
                converter_command=args.converter_command,
                converter_channel_mode=args.converter_channel_mode,
                **({"conversion_workers": args.conversion_workers} if args.conversion_workers != 1 else {}),
                **raw_options,
                **({"conversion_velocity_range_kms": requested_velocity} if requested_velocity is not None else {}),
            )
            if not converted_paths:
                raise RuntimeError(
                    "rawに解析可能なIFが一つもありません。"
                )
            used_conversion_manifest = write_conversion_run_manifest(
                args=args,
                output_paths=converted_paths,
                working_directory=work,
            )
        except (
            FileNotFoundError,
            NotADirectoryError,
            RuntimeError,
            ValueError,
        ) as error:
            print(f"Error: {error}", file=sys.stderr)
            return 2
        except subprocess.CalledProcessError as error:
            print(
                "Error: SDFITS変換に失敗したため解析を実行しません "
                f"(終了コード: {error.returncode})",
                file=sys.stderr,
            )
            return error.returncode or 1
        except KeyboardInterrupt:
            print("\nInterrupted.", file=sys.stderr)
            return 130
    else:
        if args.allow_unmanifested_sdfits:
            print(
                "Warning: skipping conversion and scanning unmanifested "
                f"{analyzer.OUTPUT_DIRECTORY}; stale IF files may be selected.",
                file=sys.stderr,
                flush=True,
            )
        else:
            try:
                converted_paths = list(
                    load_conversion_run_manifest(
                        args=args,
                        working_directory=work,
                    )
                )
                manifest = (json.loads(conversion_run_manifest_path(
                    args=args, working_directory=work).read_text(encoding="utf-8"))
                    if requested_velocity is not None else {})
                if manifest.get("converter_channel_mode") == "velocity" and not args.coordinate_qc_only:
                    # Cropped SDFITS cannot reproduce full-band raw diagnostics.
                    # Recollect them directly, without repeating FITS conversion.
                    raw_cache = Path(resources.enter_context(tempfile.TemporaryDirectory(
                        prefix="nanten2-raw-diagnostics-"))) / "inspection"
                    config = converter.resolve_converter_config_path(
                        args.converter_config, working_directory=work)
                    prefix = converter.resolve_converter_command_prefix(
                        working_directory=source, runner=args.converter_runner,
                        explicit_command=args.converter_command)
                    environment = os.environ.copy()
                    environment["TELESCOPE"] = "NANTEN2"
                    converter.inspect_available_spectral_tables(
                        raw, source, environment,
                        command_prefix=prefix, raw_diagnostic_directory=raw_cache,
                        config_path=config, selected_streams=args.stream_names,
                        progress=lambda message: print(message, file=sys.stderr, flush=True),
                    )
                    render_raw_diagnostics(raw_cache)
            except (
                FileNotFoundError,
                RuntimeError,
                ValueError,
            ) as error:
                print(f"Error: {error}", file=sys.stderr)
                return 2
            print(
                "Skipping raw-to-SDFITS conversion by request; using only "
                "the validated conversion-run manifest products.",
                flush=True,
            )
            used_conversion_manifest = conversion_run_manifest_path(
                args=args,
                working_directory=work,
            )
    provenance_artifact_paths: list[Path] = []
    if used_conversion_manifest is not None:
        provenance_artifact_paths.extend(
            [
                used_conversion_manifest,
                converter.resolve_converter_config_path(
                    args.converter_config,
                    working_directory=work,
                ),
            ]
        )
        if requested_velocity is not None:
            effective_config = converter.velocity_slice_config_path(
                converter.resolve_converter_config_path(args.converter_config, working_directory=work),
                work / converter.OUTPUT_DIRECTORY, args.data_dir.expanduser().resolve().name,
            )
            if effective_config.is_file():
                provenance_artifact_paths.append(effective_config.resolve())
        for converted_path in converted_paths or ():
            config_manifest_path = (
                converter.converter_output_config_manifest_path(
                    converted_path
                )
            )
            if config_manifest_path.is_file():
                provenance_artifact_paths.append(
                    config_manifest_path.resolve()
                )
    return analyzer.main(
        analysis_arguments(
            args,
            input_sdfits_paths=converted_paths,
            provenance_artifact_paths=provenance_artifact_paths,
        ),
        working_directory=work,
        **({"raw_diagnostic_cache": raw_cache} if raw_cache is not None else {}),
    )


def main(argv: Sequence[str] | None = None) -> int:
    with ExitStack() as resources:
        return _run(parse_args(argv), resources)


if __name__ == "__main__":
    raise SystemExit(main())
