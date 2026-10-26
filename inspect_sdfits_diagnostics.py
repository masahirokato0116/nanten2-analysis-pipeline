#!/usr/bin/env python3
"""Create NANTEN2 IF diagnostics from arbitrary existing SDFITS files.

This is intentionally separate from the operational raw-to-map pipeline.  It
does not require a raw directory, an observation ``.obs`` file, converter-run
manifest, calibration, or gridding.  Its purpose is rapid investigation of
already converted IFs, especially the 13CO/C18O IF 2 and IF 4 anomalies noted
in the 2026-07-24 control-system meeting.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Sequence

import analyze_existing_sdfits_test as analyzer


DIAGNOSTICS_ENTRY_REVISION = "2026-10-15-raw-tp-without-errorbars-v14"
DIAGNOSTIC_RUN_SCHEMA_VERSION = 4
SUPPORTED_DIAGNOSTIC_RUN_SCHEMAS = (2, 3, DIAGNOSTIC_RUN_SCHEMA_VERSION)
SUPPORTED_LINES = {
    config.line_name: config for config in analyzer.LINE_REDUCTION_CONFIGS
}
PRODUCT_FILENAME_SPECS = tuple(
    (
        group.line_name,
        stream_name,
        f"-{stream_name}{group.output_suffix}.fits",
    )
    for group in analyzer.CONVERSION_GROUPS
    for stream_name in group.stream_names
)
PRODUCT_ORDER = {
    (line_name, stream_name): index
    for index, (line_name, stream_name, _) in enumerate(PRODUCT_FILENAME_SPECS)
}


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "任意の変換済みNANTEN2 SDFITSから、較正やマップ作成を行わず"
            "HOT/ON/OFF診断PNG・PDF・QC JSONだけを作成します。"
        )
    )
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--input",
        dest="input_records",
        action="append",
        nargs=3,
        metavar=("LINE", "STREAM", "SDFITS"),
        help=(
            "輝線名、IF名、SDFITSパスの組。例: "
            "--input '13CO(1-0)' 2LL /path/to/2LL.fits。"
            "IF間比較には複数回指定します。"
        ),
    )
    action.add_argument(
        "--verify-run",
        type=Path,
        default=None,
        help=(
            "既存の*-diagnostic-run.jsonを検証して終了します。"
            "入力SDFITSの行数・サイズ・更新時刻、成果物のサイズ・"
            "SHA-256、QC JSONとの対応を確認します。"
        ),
    )
    action.add_argument(
        "--discover-directory",
        type=Path,
        default=None,
        help=(
            "標準名の変換済みSDFITSを直下から自動発見するディレクトリ。"
            "異なる観測名のファイルが混在していれば停止します。"
        ),
    )
    parser.add_argument(
        "--line",
        dest="selected_lines",
        action="append",
        choices=tuple(SUPPORTED_LINES),
        default=None,
        help=(
            "--discover-directoryから選ぶ輝線。複数回指定可能。"
            "省略時は発見した全輝線を使います。"
        ),
    )
    parser.add_argument(
        "--stream",
        dest="selected_streams",
        action="append",
        default=None,
        help=(
            "--discover-directoryから選ぶIF名。例: --stream 2LL。"
            "複数回指定可能です。"
        ),
    )
    parser.add_argument(
        "--stage",
        choices=("raw-precalibration", "processed"),
        default="raw-precalibration",
        help=(
            "診断段階。raw-precalibrationは検出器値をモード別に規格化して"
            "表示します（既定）。"
        ),
    )
    parser.add_argument(
        "--observation-name",
        default=None,
        help="出力名に使う観測名。省略時は最初のSDFITS名から作ります。",
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=Path("data_test") / "standalone_diagnostics",
        help=(
            "完成した診断ディレクトリを置く親ディレクトリ。"
            "既定: data_test/standalone_diagnostics"
        ),
    )
    return parser.parse_args(argv)


def safe_filename_component(value: object, *, label: str) -> str:
    """Normalize one user-facing name without allowing path traversal."""
    text = str(value).strip()
    if not text:
        raise ValueError(f"{label}が空です。")
    normalized = re.sub(r"[^\w.-]+", "-", text, flags=re.UNICODE).strip(
        "-._"
    )
    if not normalized or normalized in {".", ".."}:
        raise ValueError(f"{label}を安全な出力名へ変換できません: {text!r}")
    return normalized


def products_from_args(
    args: argparse.Namespace,
) -> tuple[list[analyzer.ConversionProduct], str]:
    """Validate explicit line/stream/path triples before reading full DATA."""
    if args.input_records is None:
        if args.discover_directory is None:
            raise ValueError("--inputまたは--discover-directoryが必要です。")
        return discover_products(
            args.discover_directory,
            selected_lines=args.selected_lines,
            selected_streams=args.selected_streams,
            requested_observation_name=args.observation_name,
        )
    if args.selected_lines or args.selected_streams:
        raise ValueError(
            "--line/--streamは--discover-directoryと同時に指定してください。"
        )
    products: list[analyzer.ConversionProduct] = []
    seen_products: set[tuple[str, str]] = set()
    seen_paths: set[Path] = set()

    for index, record in enumerate(args.input_records):
        if len(record) != 3:
            raise ValueError(
                f"--input #{index + 1}はLINE STREAM SDFITSの3要素が必要です。"
            )
        raw_line, raw_stream, raw_path = record
        line_name = str(raw_line).strip()
        stream_name = str(raw_stream).strip().upper()
        if line_name not in SUPPORTED_LINES:
            raise ValueError(
                "未対応の輝線名です: "
                f"{line_name!r}; supported={sorted(SUPPORTED_LINES)}"
            )
        allowed_streams = set(SUPPORTED_LINES[line_name].stream_names)
        if stream_name not in allowed_streams:
            raise ValueError(
                f"{line_name}に未定義のIFです: {stream_name!r}; "
                f"supported={sorted(allowed_streams)}"
            )
        path = Path(raw_path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"SDFITSがありません: {path}")
        product_key = (line_name, stream_name)
        if product_key in seen_products:
            raise ValueError(
                "同じ輝線・IFが重複しています: "
                f"{line_name}/{stream_name}"
            )
        if path in seen_paths:
            raise ValueError(f"同じSDFITSパスが重複しています: {path}")
        row_count = analyzer.sdfits_table_row_count(
            path,
            expected_line_name=line_name,
            expected_stream_name=stream_name,
        )
        if row_count <= 0:
            raise RuntimeError(f"SDFITSのbinary tableが0行です: {path}")
        products.append(
            analyzer.ConversionProduct(
                line_name=line_name,
                stream_name=stream_name,
                path=path,
            )
        )
        seen_products.add(product_key)
        seen_paths.add(path)

    first_stem = products[0].path.stem
    observation_name = safe_filename_component(
        args.observation_name if args.observation_name is not None else first_stem,
        label="observation name",
    )
    return products, observation_name


def discover_products(
    directory: Path,
    *,
    selected_lines: Sequence[str] | None = None,
    selected_streams: Sequence[str] | None = None,
    requested_observation_name: str | None = None,
) -> tuple[list[analyzer.ConversionProduct], str]:
    """Discover one observation's standard converter products safely."""
    directory = directory.expanduser().resolve()
    if not directory.is_dir():
        raise NotADirectoryError(
            f"SDFITS discoveryディレクトリがありません: {directory}"
        )
    line_filter = None if not selected_lines else set(map(str, selected_lines))
    known_streams = {
        stream_name for _, stream_name, _ in PRODUCT_FILENAME_SPECS
    }
    stream_filter = (
        None
        if not selected_streams
        else {
            str(stream_name).strip().upper()
            for stream_name in selected_streams
            if str(stream_name).strip()
        }
    )
    if selected_streams and not stream_filter:
        raise ValueError("--streamが空です。")
    if stream_filter is not None:
        unknown_streams = sorted(stream_filter - known_streams)
        if unknown_streams:
            raise ValueError(
                "未定義の--streamです: " + ", ".join(unknown_streams)
            )

    discovered: dict[tuple[str, str], tuple[Path, str]] = {}
    observation_prefixes: set[str] = set()
    for candidate in sorted(directory.iterdir(), key=lambda path: path.name):
        if not candidate.is_file():
            continue
        matches = [
            (line_name, stream_name, filename_tail)
            for line_name, stream_name, filename_tail in PRODUCT_FILENAME_SPECS
            if candidate.name.endswith(filename_tail)
        ]
        if not matches:
            continue
        if len(matches) != 1:
            raise RuntimeError(
                f"SDFITS名を一意な輝線・IFへ対応付けられません: {candidate}"
            )
        line_name, stream_name, filename_tail = matches[0]
        if line_filter is not None and line_name not in line_filter:
            continue
        if stream_filter is not None and stream_name not in stream_filter:
            continue
        observation_prefix = candidate.name[: -len(filename_tail)]
        if not observation_prefix:
            raise RuntimeError(f"SDFITS名に観測名prefixがありません: {candidate}")
        product_key = (line_name, stream_name)
        if product_key in discovered:
            previous = discovered[product_key][0]
            raise RuntimeError(
                "同じ輝線・IFのSDFITSが複数あります。観測を混在させず"
                f"ディレクトリを分けてください: {previous}, {candidate}"
            )
        resolved = candidate.resolve()
        row_count = analyzer.sdfits_table_row_count(
            resolved,
            expected_line_name=line_name,
            expected_stream_name=stream_name,
        )
        if row_count <= 0:
            raise RuntimeError(f"SDFITSのbinary tableが0行です: {resolved}")
        discovered[product_key] = (resolved, observation_prefix)
        observation_prefixes.add(observation_prefix)

    if not discovered:
        detail = []
        if line_filter is not None:
            detail.append(f"line={sorted(line_filter)}")
        if stream_filter is not None:
            detail.append(f"stream={sorted(stream_filter)}")
        suffix = "" if not detail else " (" + ", ".join(detail) + ")"
        raise RuntimeError(
            f"標準名の解析対象SDFITSがありません: {directory}{suffix}"
        )
    if len(observation_prefixes) != 1:
        raise RuntimeError(
            "異なる観測名のSDFITSが混在しています: "
            + ", ".join(sorted(observation_prefixes))
        )
    products = [
        analyzer.ConversionProduct(
            line_name=line_name,
            stream_name=stream_name,
            path=path,
        )
        for (line_name, stream_name), (path, _) in sorted(
            discovered.items(),
            key=lambda item: PRODUCT_ORDER[item[0]],
        )
    ]
    inferred_observation_name = next(iter(observation_prefixes))
    observation_name = safe_filename_component(
        (
            requested_observation_name
            if requested_observation_name is not None
            else inferred_observation_name
        ),
        label="observation name",
    )
    print(
        f"Discovered {len(products)} SDFITS product(s) for "
        f"observation {inferred_observation_name!r} in {directory}",
        flush=True,
    )
    return products, observation_name


def diagnostic_destination(
    *,
    output_root: Path,
    observation_name: str,
    stage: str,
) -> Path:
    """Return a deterministic, non-overwriting completed-run directory."""
    root = output_root.expanduser()
    if not root.is_absolute():
        root = Path.cwd() / root
    root = root.resolve()
    stage_component = safe_filename_component(stage, label="stage")
    return root / f"{observation_name}-{stage_component}"


def write_diagnostic_run_manifest(
    *,
    staging: Path,
    products: Sequence[analyzer.ConversionProduct],
    observation_name: str,
    stage: str,
) -> Path:
    """Record exact diagnostic inputs and staged artifacts before publish."""
    artifact_records = []
    for path in sorted(staging.rglob("*"), key=lambda item: item.as_posix()):
        if not path.is_file():
            continue
        artifact_records.append(
            {
                "relative_path": path.relative_to(staging).as_posix(),
                "size_bytes": int(path.stat().st_size),
                "sha256": sha256_file(path),
            }
        )
    input_records = []
    for product in products:
        stat = product.path.stat()
        identity = analyzer.sdfits_input_identity(
            product.path,
            expected_line_name=product.line_name,
            expected_stream_name=product.stream_name,
        )
        input_records.append(
            {
                "line_name": product.line_name,
                "stream_name": product.stream_name,
                "path": str(product.path),
                "row_count": int(identity["row_count"]),
                "channel_count": int(identity["channel_count"]),
                "rest_frequency_hz": float(identity["rest_frequency_hz"]),
                "stream_identity_status": str(
                    identity["stream_identity_status"]
                ),
                "fdnum": int(identity["fdnum"]),
                "ifnum": int(identity["ifnum"]),
                "plnum": int(identity["plnum"]),
                "polariza": str(identity["polariza"]),
                "size_bytes": int(stat.st_size),
                "mtime_ns": int(stat.st_mtime_ns),
            }
        )
    document = {
        "schema_version": DIAGNOSTIC_RUN_SCHEMA_VERSION,
        "status": "standalone_diagnostics_complete",
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "diagnostics_entry_revision": DIAGNOSTICS_ENTRY_REVISION,
        "analyzer_revision": analyzer.PIPELINE_REVISION,
        "observation_name": observation_name,
        "stage": stage,
        "input_count": len(input_records),
        "inputs": input_records,
        "artifact_count": len(artifact_records),
        "artifacts": artifact_records,
    }
    stage_component = safe_filename_component(stage, label="stage")
    manifest_path = staging / (
        f"{observation_name}-{stage_component}-diagnostic-run.json"
    )
    temporary = manifest_path.with_name(f".{manifest_path.name}.staging")
    temporary.write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    temporary.replace(manifest_path)
    return manifest_path


def sha256_file(path: Path) -> str:
    """Hash one small diagnostic artifact without loading it all at once."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def validate_diagnostic_run_manifest(manifest_path: Path) -> dict[str, object]:
    """Prove that one completed standalone diagnostic run is still intact."""
    manifest_path = manifest_path.expanduser().resolve()
    if not manifest_path.is_file():
        raise FileNotFoundError(f"診断run manifestがありません: {manifest_path}")
    try:
        document = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise RuntimeError(
            f"診断run manifestをJSONとして読めません: {manifest_path}"
        ) from error
    if not isinstance(document, dict):
        raise RuntimeError("診断run manifestの最上位はobjectである必要があります。")
    schema_version = document.get("schema_version")
    if schema_version not in SUPPORTED_DIAGNOSTIC_RUN_SCHEMAS:
        raise RuntimeError(
            "未対応の診断run manifest schemaです: "
            f"{schema_version!r}"
        )
    if document.get("status") != "standalone_diagnostics_complete":
        raise RuntimeError(
            "診断run manifestが完了状態ではありません: "
            f"{document.get('status')!r}"
        )

    inputs = document.get("inputs")
    if not isinstance(inputs, list) or not inputs:
        raise RuntimeError("診断run manifestに入力SDFITSがありません。")
    if document.get("input_count") != len(inputs):
        raise RuntimeError("診断run manifestのinput_countが一致しません。")
    validated_inputs: list[dict[str, object]] = []
    input_keys: set[tuple[str, str]] = set()
    input_paths: set[Path] = set()
    for index, record in enumerate(inputs):
        if not isinstance(record, dict):
            raise RuntimeError(f"inputs[{index}]がobjectではありません。")
        try:
            line_name = str(record["line_name"])
            stream_name = str(record["stream_name"]).upper()
            source_path = Path(str(record["path"]))
            expected_rows = int(record["row_count"])
            expected_size = int(record["size_bytes"])
            expected_mtime_ns = int(record["mtime_ns"])
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(
                f"inputs[{index}]の必須metadataが不正です。"
            ) from error
        expected_identity = None
        if schema_version >= 3:
            try:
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
                    f"inputs[{index}]のSDFITS identity metadataが不正です。"
                ) from error
            if (
                not math.isfinite(expected_identity["rest_frequency_hz"])
                or expected_identity["rest_frequency_hz"] <= 0.0
            ):
                raise RuntimeError(
                    f"inputs[{index}]のrest_frequency_hzが不正です。"
                )
            if expected_identity["stream_identity_status"] not in {
                "verified",
                "legacy_unverified_zero_metadata",
            }:
                raise RuntimeError(
                    f"inputs[{index}]のstream_identity_statusが不正です。"
                )
        if schema_version >= 4:
            if expected_identity is None:
                raise RuntimeError(
                    f"inputs[{index}]のSDFITS identity metadataがありません。"
                )
            try:
                expected_identity["channel_count"] = int(
                    record["channel_count"]
                )
            except (KeyError, TypeError, ValueError) as error:
                raise RuntimeError(
                    f"inputs[{index}]のchannel_countが不正です。"
                ) from error
            if expected_identity["channel_count"] <= 0:
                raise RuntimeError(
                    f"inputs[{index}]のchannel_countが0以下です。"
                )
        if line_name not in SUPPORTED_LINES:
            raise RuntimeError(f"inputs[{index}]の輝線名が未対応です: {line_name!r}")
        if stream_name not in set(SUPPORTED_LINES[line_name].stream_names):
            raise RuntimeError(
                f"inputs[{index}]のIFが{line_name}に未定義です: "
                f"{stream_name!r}"
            )
        if not source_path.is_absolute():
            raise RuntimeError(
                f"inputs[{index}]のpathが絶対パスではありません: {source_path}"
            )
        source_path = source_path.resolve()
        input_key = (line_name, stream_name)
        if input_key in input_keys or source_path in input_paths:
            raise RuntimeError(f"inputs[{index}]が重複しています。")
        if not source_path.is_file():
            raise FileNotFoundError(f"入力SDFITSがありません: {source_path}")
        stat = source_path.stat()
        if int(stat.st_size) != expected_size:
            raise RuntimeError(
                f"入力SDFITSのサイズが変わっています: {source_path}; "
                f"manifest={expected_size}, current={stat.st_size}"
            )
        if int(stat.st_mtime_ns) != expected_mtime_ns:
            raise RuntimeError(
                f"入力SDFITSの更新時刻が変わっています: {source_path}; "
                f"manifest={expected_mtime_ns}, current={stat.st_mtime_ns}"
            )
        if schema_version >= 3:
            current_identity = analyzer.sdfits_input_identity(
                source_path,
                expected_line_name=line_name,
                expected_stream_name=stream_name,
            )
            current_rows = int(current_identity["row_count"])
        else:
            current_identity = None
            current_rows = analyzer.sdfits_table_row_count(
                source_path,
                expected_line_name=line_name,
                expected_stream_name=stream_name,
            )
        if current_rows != expected_rows:
            raise RuntimeError(
                f"入力SDFITSの行数が変わっています: {source_path}; "
                f"manifest={expected_rows}, current={current_rows}"
            )
        if expected_identity is not None and current_identity is not None:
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
            if schema_version >= 4:
                current_comparable["channel_count"] = int(
                    current_identity["channel_count"]
                )
            if current_comparable != expected_identity:
                raise RuntimeError(
                    "入力SDFITSの物理identity metadataが変わっています: "
                    f"{source_path}; manifest={expected_identity}, "
                    f"current={current_comparable}"
                )
        validated_inputs.append(
            {
                "line_name": line_name,
                "stream_name": stream_name,
                "path": str(source_path),
                "row_count": current_rows,
                "channel_count": (
                    None
                    if current_identity is None
                    else int(current_identity["channel_count"])
                ),
            }
        )
        input_keys.add(input_key)
        input_paths.add(source_path)

    artifacts = document.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        raise RuntimeError("診断run manifestに成果物がありません。")
    if document.get("artifact_count") != len(artifacts):
        raise RuntimeError("診断run manifestのartifact_countが一致しません。")
    run_directory = manifest_path.parent.resolve()
    artifact_paths: set[Path] = set()
    qc_paths: list[Path] = []
    pdf_count = 0
    png_count = 0
    for index, record in enumerate(artifacts):
        if not isinstance(record, dict):
            raise RuntimeError(f"artifacts[{index}]がobjectではありません。")
        try:
            relative_text = str(record["relative_path"])
            expected_size = int(record["size_bytes"])
            expected_sha256 = str(record["sha256"])
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(
                f"artifacts[{index}]の必須metadataが不正です。"
            ) from error
        relative_path = Path(relative_text)
        if (
            relative_path.is_absolute()
            or not relative_path.parts
            or ".." in relative_path.parts
        ):
            raise RuntimeError(
                f"artifacts[{index}]の相対パスが不正です: {relative_text!r}"
            )
        artifact_path = (run_directory / relative_path).resolve()
        if not artifact_path.is_relative_to(run_directory):
            raise RuntimeError(
                f"成果物が診断runディレクトリ外を指しています: {artifact_path}"
            )
        if artifact_path in artifact_paths:
            raise RuntimeError(f"成果物パスが重複しています: {artifact_path}")
        if not artifact_path.is_file():
            raise FileNotFoundError(f"診断成果物がありません: {artifact_path}")
        actual_size = int(artifact_path.stat().st_size)
        if actual_size != expected_size:
            raise RuntimeError(
                f"診断成果物のサイズが変わっています: {artifact_path}; "
                f"manifest={expected_size}, current={actual_size}"
            )
        if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
            raise RuntimeError(
                f"artifacts[{index}]のSHA-256が不正です: {expected_sha256!r}"
            )
        actual_sha256 = sha256_file(artifact_path)
        if actual_sha256 != expected_sha256:
            raise RuntimeError(
                f"診断成果物のSHA-256が変わっています: {artifact_path}; "
                f"manifest={expected_sha256}, current={actual_sha256}"
            )
        artifact_paths.add(artifact_path)
        if relative_text.endswith("-diagnostic-qc.json"):
            qc_paths.append(artifact_path)
        elif artifact_path.suffix.lower() == ".pdf":
            pdf_count += 1
        elif artifact_path.suffix.lower() == ".png":
            png_count += 1
    if len(qc_paths) != 1 or pdf_count < 1 or png_count < 1:
        raise RuntimeError(
            "診断runに必要なQC JSON/PDF/PNGが揃っていません: "
            f"qc={len(qc_paths)}, pdf={pdf_count}, png={png_count}"
        )

    try:
        qc_document = json.loads(qc_paths[0].read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise RuntimeError(f"QC JSONを読めません: {qc_paths[0]}") from error
    if not isinstance(qc_document, dict) or qc_document.get("status") != (
        "diagnostics_complete"
    ):
        raise RuntimeError("QC JSONが診断完了状態ではありません。")
    if qc_document.get("pipeline_revision") != document.get("analyzer_revision"):
        raise RuntimeError("QC JSONとrun manifestのanalyzer revisionが一致しません。")
    qc_products = qc_document.get("products")
    if not isinstance(qc_products, list) or len(qc_products) != len(inputs):
        raise RuntimeError("QC JSONとrun manifestの入力数が一致しません。")
    qc_input_keys = {
        (
            str(record.get("line_name")),
            str(record.get("stream_name")).upper(),
            str(Path(str(record.get("source_sdfits"))).expanduser().resolve()),
        )
        for record in qc_products
        if isinstance(record, dict)
    }
    manifest_input_keys = {
        (
            str(record["line_name"]),
            str(record["stream_name"]),
            str(record["path"]),
        )
        for record in validated_inputs
    }
    if qc_input_keys != manifest_input_keys:
        raise RuntimeError("QC JSONとrun manifestの入力SDFITS対応が一致しません。")
    if schema_version >= 4:
        try:
            qc_channel_counts = {
                (
                    str(record["line_name"]),
                    str(record["stream_name"]).upper(),
                    str(
                        Path(str(record["source_sdfits"]))
                        .expanduser()
                        .resolve()
                    ),
                ): int(record["channel_count"])
                for record in qc_products
                if isinstance(record, dict)
            }
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(
                "QC JSONのchannel_countが不正です。"
            ) from error
        manifest_channel_counts = {
            (
                str(record["line_name"]),
                str(record["stream_name"]),
                str(record["path"]),
            ): int(record["channel_count"])
            for record in validated_inputs
        }
        if qc_channel_counts != manifest_channel_counts:
            raise RuntimeError(
                "QC JSONとrun manifestのDATA channel数が一致しません。"
            )

    return {
        "status": "verified",
        "manifest": str(manifest_path),
        "schema_version": schema_version,
        "input_count": len(inputs),
        "artifact_count": len(artifacts),
        "qc_json": str(qc_paths[0]),
    }


def run(args: argparse.Namespace) -> Path:
    products, observation_name = products_from_args(args)
    destination = diagnostic_destination(
        output_root=args.output_root,
        observation_name=observation_name,
        stage=args.stage,
    )
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(
            "診断出力先が既に存在します。既存結果を保護するため上書き"
            f"しません: {destination}"
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(
        tempfile.mkdtemp(
            prefix=f".{destination.name}.staging-{os.getpid()}-",
            dir=destination.parent,
        )
    )
    try:
        pdf_path, png_paths, qc_json_path = analyzer.save_if_diagnostic_plots(
            products=products,
            output_directory=staging,
            observation_name=observation_name,
            stage=args.stage,
        )
        expected = [pdf_path, qc_json_path, *png_paths]
        if pdf_path.stem.endswith("-10s-median"):
            expected.append(analyzer.total_power_statistic_pdf_path(pdf_path, "mean"))
        if not args.stage.startswith("raw"):
            expected.append(analyzer.reference_time_auxiliary_path(pdf_path))
        missing = [path for path in expected if not path.is_file()]
        if missing:
            raise RuntimeError(
                "診断生成は終了しましたが成果物が不足しています: "
                + ", ".join(map(str, missing))
            )
        manifest_path = write_diagnostic_run_manifest(
            staging=staging,
            products=products,
            observation_name=observation_name,
            stage=args.stage,
        )
        if not manifest_path.is_file():
            raise RuntimeError(
                f"診断run manifestを作成できません: {manifest_path}"
            )
        validate_diagnostic_run_manifest(manifest_path)
        staging.replace(destination)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    print(
        f"Standalone diagnostics complete: {destination} "
        f"({len(products)} IF product(s))",
        flush=True,
    )
    for path in sorted(destination.iterdir(), key=lambda item: item.name):
        print(f"Published diagnostic: {path}", flush=True)
    return destination


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    print(f"Diagnostics entry revision: {DIAGNOSTICS_ENTRY_REVISION}")
    try:
        if args.verify_run is not None:
            report = validate_diagnostic_run_manifest(args.verify_run)
            print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
        else:
            run(args)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
