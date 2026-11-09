from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence

import analyze_existing_sdfits_test as analyzer


VERIFIER_REVISION = "2026-08-15-completed-bundle-verifier-v1"


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "analysis_complete.jsonを起点に、移動・共有後のNANTEN2完成版"
            "SDFITS、診断、マップ、provenanceを再検証します。"
        )
    )
    parser.add_argument(
        "manifest",
        type=Path,
        help="完成版ディレクトリ内のanalysis_complete.json",
    )
    parser.add_argument(
        "--require-input-sdfits",
        action="store_true",
        help=(
            "完成版外にある変換直後入力SDFITSも存在・identity一致を必須に"
            "します。省略時も存在する入力は検証します。"
        ),
    )
    parser.add_argument(
        "--allow-extra-files",
        action="store_true",
        help=(
            "bundle inventoryにない非hiddenファイルが完成版内にあっても"
            "エラーにしません。"
        ),
    )
    return parser.parse_args(argv)


def _bundle_path(root: Path, value: object, *, label: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError(f"{label}のbundle相対パスが空または非文字列です。")
    text = str(value)
    relative = Path(text)
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise RuntimeError(f"{label}のbundle相対パスが不正です: {text!r}")
    resolved = (root / relative).resolve()
    if not resolved.is_relative_to(root):
        raise RuntimeError(f"{label}がbundle外を指しています: {resolved}")
    return resolved


def _read_json(path: Path, *, label: str) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise RuntimeError(f"{label}をJSONとして読めません: {path}") from error
    if not isinstance(document, dict):
        raise RuntimeError(f"{label}の最上位はobjectである必要があります: {path}")
    return document


def _validate_artifact_record(
    record: object,
    *,
    root: Path,
    inventory: Mapping[str, Mapping[str, Any]],
    label: str,
) -> str:
    if not isinstance(record, Mapping):
        raise RuntimeError(f"{label}がobjectではありません。")
    try:
        relative_text = str(record["path"])
        size_bytes = int(record["size_bytes"])
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(f"{label}のpath/size_bytesが不正です。") from error
    _bundle_path(root, relative_text, label=label)
    inventory_record = inventory.get(relative_text)
    if inventory_record is None:
        raise RuntimeError(f"{label}がbundle inventoryにありません: {relative_text}")
    if int(inventory_record["size_bytes"]) != size_bytes:
        raise RuntimeError(
            f"{label}のサイズがbundle inventoryと一致しません: "
            f"record={size_bytes}, inventory={inventory_record['size_bytes']}"
        )
    return relative_text


def _validate_inventory(
    document: Mapping[str, Any],
    *,
    manifest_path: Path,
    allow_extra_files: bool,
) -> dict[str, dict[str, Any]]:
    root = manifest_path.parent.resolve()
    policy = document.get("bundle_integrity_policy")
    if not isinstance(policy, Mapping):
        raise RuntimeError("analysis_complete.jsonにbundle_integrity_policyがありません。")
    if (
        policy.get("hash_algorithm") != "sha256"
        or policy.get("large_file_verification")
        != "size_only_with_processed_sdfits_semantic_qc"
        or policy.get("manifest_excluded_from_inventory")
        != "analysis_complete.json"
    ):
        raise RuntimeError("bundle_integrity_policyが未対応または不正です。")
    try:
        hash_max_bytes = int(policy["hash_max_bytes"])
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError("bundle_integrity_policyのhash_max_bytesが不正です。") from error
    if hash_max_bytes <= 0:
        raise RuntimeError("bundle_integrity_policyのhash_max_bytesが0以下です。")

    records = document.get("bundle_inventory")
    if not isinstance(records, list) or not records:
        raise RuntimeError("analysis_complete.jsonにbundle_inventoryがありません。")
    if document.get("bundle_file_count") != len(records):
        raise RuntimeError("bundle_file_countとbundle_inventory数が一致しません。")

    inventory: dict[str, dict[str, Any]] = {}
    for index, record in enumerate(records):
        if not isinstance(record, Mapping):
            raise RuntimeError(f"bundle_inventory[{index}]がobjectではありません。")
        try:
            relative_text = str(record["path"])
            size_bytes = int(record["size_bytes"])
            verification = str(record["verification"])
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(
                f"bundle_inventory[{index}]の必須metadataが不正です。"
            ) from error
        if relative_text in inventory:
            raise RuntimeError(f"bundle inventoryのpathが重複しています: {relative_text}")
        path = _bundle_path(root, relative_text, label=f"bundle_inventory[{index}]")
        if not path.is_file():
            raise FileNotFoundError(f"完成版成果物がありません: {path}")
        actual_size = int(path.stat().st_size)
        if size_bytes < 0 or actual_size != size_bytes:
            raise RuntimeError(
                f"完成版成果物のサイズが一致しません: {path}; "
                f"manifest={size_bytes}, current={actual_size}"
            )
        expected_sha256 = record.get("sha256")
        if verification == "sha256":
            if size_bytes > hash_max_bytes:
                raise RuntimeError(
                    f"hash上限を超えた成果物がsha256対象です: {relative_text}"
                )
            if not isinstance(expected_sha256, str) or not re.fullmatch(
                r"[0-9a-f]{64}",
                expected_sha256,
            ):
                raise RuntimeError(
                    f"bundle_inventory[{index}]のSHA-256が不正です。"
                )
            actual_sha256 = analyzer.sha256_file(path)
            if actual_sha256 != expected_sha256:
                raise RuntimeError(
                    f"完成版成果物のSHA-256が一致しません: {path}; "
                    f"manifest={expected_sha256}, current={actual_sha256}"
                )
        elif verification == "size_only":
            if size_bytes <= hash_max_bytes or expected_sha256 is not None:
                raise RuntimeError(
                    f"large-file verification recordが不正です: {relative_text}"
                )
        else:
            raise RuntimeError(
                f"bundle_inventory[{index}]のverificationが未対応です: "
                f"{verification!r}"
            )
        inventory[relative_text] = dict(record)

    actual_relative_paths = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if (
            path.is_file()
            and path.resolve() != manifest_path
            and not any(part.startswith(".") for part in path.relative_to(root).parts)
        )
    }
    extra_paths = sorted(actual_relative_paths - set(inventory))
    if extra_paths and not allow_extra_files:
        raise RuntimeError(
            "完成版にbundle inventory未登録ファイルがあります: "
            f"{extra_paths}"
        )
    return inventory


def _validate_qc_binding(
    qc_document: Mapping[str, Any],
    *,
    expected_records: Sequence[Mapping[str, Any]],
    expected_stage: str,
    observation_name: str,
    pipeline_revision: str,
    path_field: str,
) -> None:
    expected_fields = {
        "status": "diagnostics_complete",
        "pipeline_revision": pipeline_revision,
        "observation_name": observation_name,
        "stage": expected_stage,
    }
    mismatches = {
        key: {"expected": expected, "actual": qc_document.get(key)}
        for key, expected in expected_fields.items()
        if qc_document.get(key) != expected
    }
    if mismatches:
        raise RuntimeError(
            f"{expected_stage} QCのrun identityが完成manifestと"
            f"一致しません: {mismatches}"
        )
    products = qc_document.get("products")
    if not isinstance(products, list) or qc_document.get("product_count") != len(
        products
    ):
        raise RuntimeError(f"{expected_stage} QCのproducts数が不正です。")

    def normalized_expected(record: Mapping[str, Any]) -> tuple[object, ...]:
        return (
            str(record["line_name"]),
            str(record["stream_name"]).upper(),
            str(Path(str(record[path_field])).expanduser().resolve()),
            int(record["size_bytes"]),
            int(record["mtime_ns"]),
            int(record["row_count"]),
            int(record["channel_count"]),
        )

    def normalized_qc(record: Mapping[str, Any]) -> tuple[object, ...]:
        return (
            str(record["line_name"]),
            str(record["stream_name"]).upper(),
            str(Path(str(record["source_sdfits"])).expanduser().resolve()),
            int(record["source_size_bytes"]),
            int(record["source_mtime_ns"]),
            int(record["row_count"]),
            int(record["source_sdfits_channel_count"]
                if record.get("data_source") == "necstdb" else record["channel_count"]),
        )

    try:
        expected = {
            normalized_expected(record)
            for record in expected_records
            if isinstance(record, Mapping)
        }
        actual = {
            normalized_qc(record)
            for record in products
            if isinstance(record, Mapping)
        }
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(
            f"{expected_stage} QCまたは完成manifestのprovenanceが不正です。"
        ) from error
    if len(expected) != len(expected_records) or len(actual) != len(products):
        raise RuntimeError(f"{expected_stage} QCのSDFITS provenanceが重複しています。")
    if actual != expected:
        raise RuntimeError(
            f"{expected_stage} QCと完成manifestのSDFITS provenanceが"
            "一致しません。"
        )


def verify_completed_analysis_manifest(
    manifest_path: Path,
    *,
    require_input_sdfits: bool = False,
    allow_extra_files: bool = False,
) -> dict[str, Any]:
    manifest_path = manifest_path.expanduser().resolve()
    if not manifest_path.is_file():
        raise FileNotFoundError(f"analysis_complete.jsonがありません: {manifest_path}")
    document = _read_json(manifest_path, label="analysis_complete.json")
    if document.get("schema_version") != analyzer.ANALYSIS_COMPLETE_SCHEMA_VERSION:
        raise RuntimeError(
            "未対応のanalysis_complete schemaです: "
            f"{document.get('schema_version')!r}"
        )
    if document.get("status") != "complete":
        raise RuntimeError("analysis_complete.jsonが完了状態ではありません。")
    pipeline_revision = str(document.get("pipeline_revision", "")).strip()
    observation_name = str(document.get("observation_name", "")).strip()
    if not pipeline_revision or not observation_name:
        raise RuntimeError("analysis_complete.jsonのrun identityが不正です。")

    root = manifest_path.parent.resolve()
    inventory = _validate_inventory(
        document,
        manifest_path=manifest_path,
        allow_extra_files=allow_extra_files,
    )
    referenced_paths: set[str] = set()

    products = document.get("products")
    if not isinstance(products, list) or not products:
        raise RuntimeError("analysis_complete.jsonに処理済みSDFITSがありません。")
    if document.get("product_count") != len(products):
        raise RuntimeError("product_countとproducts数が一致しません。")
    processed_keys: set[tuple[str, str]] = set()
    for index, record in enumerate(products):
        if not isinstance(record, Mapping):
            raise RuntimeError(f"products[{index}]がobjectではありません。")
        try:
            line_name = str(record["line_name"])
            stream_name = str(record["stream_name"]).upper()
            filename = str(record["filename"])
            row_count = int(record["row_count"])
            channel_count = int(record["channel_count"])
            size_bytes = int(record["size_bytes"])
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(f"products[{index}]のmetadataが不正です。") from error
        if (line_name, stream_name) in processed_keys:
            raise RuntimeError(f"処理済みSDFITSが重複しています: {line_name}/{stream_name}")
        product_path = _bundle_path(root, filename, label=f"products[{index}]")
        if len(Path(filename).parts) != 1 or filename not in inventory:
            raise RuntimeError(f"処理済みSDFITSのfilenameが不正です: {filename}")
        if int(inventory[filename]["size_bytes"]) != size_bytes:
            raise RuntimeError(f"処理済みSDFITSのサイズ記録が一致しません: {filename}")
        expected_stream_name = (
            stream_name if analyzer.stream_topology(stream_name) is not None else None
        )
        identity = analyzer.sdfits_input_identity(
            product_path,
            expected_line_name=line_name,
            expected_stream_name=expected_stream_name,
        )
        if (
            int(identity["row_count"]) != row_count
            or int(identity["channel_count"]) != channel_count
        ):
            raise RuntimeError(
                f"処理済みSDFITSの行数・channel数が完成manifestと"
                f"一致しません: {product_path}"
            )
        processed_keys.add((line_name, stream_name))
        referenced_paths.add(filename)

    input_records = document.get("input_sdfits")
    if not isinstance(input_records, list) or not input_records:
        raise RuntimeError("analysis_complete.jsonに入力SDFITSがありません。")
    if document.get("input_product_count") != len(input_records):
        raise RuntimeError("input_product_countとinput_sdfits数が一致しません。")
    verified_input_count = 0
    unavailable_inputs: list[str] = []
    for index, record in enumerate(input_records):
        if not isinstance(record, Mapping):
            raise RuntimeError(f"input_sdfits[{index}]がobjectではありません。")
        try:
            path = Path(str(record["path"])).expanduser().resolve()
            line_name = str(record["line_name"])
            stream_name = str(record["stream_name"]).upper()
            size_bytes = int(record["size_bytes"])
            mtime_ns = int(record["mtime_ns"])
            row_count = int(record["row_count"])
            channel_count = int(record["channel_count"])
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(f"input_sdfits[{index}]のmetadataが不正です。") from error
        if not path.is_file():
            unavailable_inputs.append(str(path))
            continue
        stat = path.stat()
        if int(stat.st_size) != size_bytes or int(stat.st_mtime_ns) != mtime_ns:
            raise RuntimeError(f"外部入力SDFITSのfile metadataが変わっています: {path}")
        expected_stream_name = (
            stream_name if analyzer.stream_topology(stream_name) is not None else None
        )
        identity = analyzer.sdfits_input_identity(
            path,
            expected_line_name=line_name,
            expected_stream_name=expected_stream_name,
        )
        if (
            int(identity["row_count"]) != row_count
            or int(identity["channel_count"]) != channel_count
        ):
            raise RuntimeError(f"外部入力SDFITSのidentityが変わっています: {path}")
        try:
            recorded_rest_frequency_hz = float(record["rest_frequency_hz"])
            current_rest_frequency_hz = float(identity["rest_frequency_hz"])
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(
                f"外部入力SDFITSの静止周波数記録が不正です: {path}"
            ) from error
        if not math.isclose(
            current_rest_frequency_hz,
            recorded_rest_frequency_hz,
            rel_tol=0.0,
            abs_tol=1.0e-6,
        ):
            raise RuntimeError(f"外部入力SDFITSの静止周波数が変わっています: {path}")
        if record.get("stream_identity_status") is not None:
            current_stream_identity = {
                key: identity.get(key)
                for key in (
                    "stream_identity_status",
                    "fdnum",
                    "ifnum",
                    "plnum",
                    "polariza",
                )
            }
            recorded_stream_identity = {
                key: record.get(key)
                for key in current_stream_identity
            }
            if current_stream_identity != recorded_stream_identity:
                raise RuntimeError(
                    f"外部入力SDFITSのstream identityが変わっています: {path}"
                )
        verified_input_count += 1
    if require_input_sdfits and unavailable_inputs:
        raise FileNotFoundError(
            "必須指定した外部入力SDFITSがありません: "
            + ", ".join(unavailable_inputs)
        )

    published_reports = document.get("published_reports")
    if not isinstance(published_reports, Mapping):
        raise RuntimeError("published_reportsがobjectではありません。")
    for label, record in published_reports.items():
        referenced_paths.add(
            _validate_artifact_record(
                record,
                root=root,
                inventory=inventory,
                label=f"published_reports.{label}",
            )
        )

    provenance = document.get("published_input_provenance")
    if not isinstance(provenance, list):
        raise RuntimeError("published_input_provenanceが配列ではありません。")
    for index, record in enumerate(provenance):
        relative_text = _validate_artifact_record(
            record,
            root=root,
            inventory=inventory,
            label=f"published_input_provenance[{index}]",
        )
        if not isinstance(record, Mapping):
            raise RuntimeError("published_input_provenance recordが不正です。")
        expected_sha256 = record.get("sha256")
        if not isinstance(expected_sha256, str) or analyzer.sha256_file(
            root / relative_text
        ) != expected_sha256:
            raise RuntimeError(f"入力provenanceのSHA-256が一致しません: {relative_text}")
        referenced_paths.add(relative_text)

    diagnostics = document.get("published_diagnostics")
    if not isinstance(diagnostics, Mapping):
        raise RuntimeError("published_diagnosticsがobjectではありません。")
    for stage, records in diagnostics.items():
        if not isinstance(records, list):
            raise RuntimeError(f"published_diagnostics.{stage}が配列ではありません。")
        for index, record in enumerate(records):
            referenced_paths.add(
                _validate_artifact_record(
                    record,
                    root=root,
                    inventory=inventory,
                    label=f"published_diagnostics.{stage}[{index}]",
                )
            )

    maps = document.get("published_maps")
    if not isinstance(maps, list) or document.get("published_map_count") != len(maps):
        raise RuntimeError("published_maps数が不正です。")
    for index, record in enumerate(maps):
        if not isinstance(record, Mapping):
            raise RuntimeError(f"published_maps[{index}]がobjectではありません。")
        for field in ("otf_fits", "moment0_png", "rms_png", "scan_region_png"):
            if field not in record:
                continue
            referenced_paths.add(
                _validate_artifact_record(
                    record[field],
                    root=root,
                    inventory=inventory,
                    label=f"published_maps[{index}].{field}",
                )
            )

    summaries = document.get("published_map_summaries")
    if not isinstance(summaries, list) or document.get(
        "published_map_summary_count"
    ) != len(summaries):
        raise RuntimeError("published_map_summaries数が不正です。")
    for index, record in enumerate(summaries):
        referenced_paths.add(
            _validate_artifact_record(
                record,
                root=root,
                inventory=inventory,
                label=f"published_map_summaries[{index}]",
            )
        )

    run_options = document.get("run_options")
    if not isinstance(run_options, Mapping):
        raise RuntimeError("run_optionsがobjectではありません。")
    beam_scale = run_options.get("beam_scale")
    if not isinstance(beam_scale, Mapping):
        raise RuntimeError("run_options.beam_scaleがobjectではありません。")
    published_config = beam_scale.get("published_config")
    if published_config is not None:
        relative_text = _validate_artifact_record(
            published_config,
            root=root,
            inventory=inventory,
            label="run_options.beam_scale.published_config",
        )
        expected_sha256 = beam_scale.get("source_config_sha256")
        if not isinstance(expected_sha256, str) or analyzer.sha256_file(
            root / relative_text
        ) != expected_sha256:
            raise RuntimeError("公開ビーム係数JSONのSHA-256が一致しません。")
        referenced_paths.add(relative_text)

    if referenced_paths != set(inventory):
        raise RuntimeError(
            "bundle inventoryと完成manifest内の成果物参照が一致しません: "
            f"unreferenced={sorted(set(inventory) - referenced_paths)}, "
            f"unregistered={sorted(referenced_paths - set(inventory))}"
        )

    raw_qc_record = published_reports.get("raw_diagnostic_qc_json")
    processed_qc_record = published_reports.get(
        "processed_diagnostic_qc_json"
    )
    if not isinstance(raw_qc_record, Mapping) or not isinstance(
        processed_qc_record,
        Mapping,
    ):
        raise RuntimeError("raw/processed diagnostic QC recordがありません。")
    raw_qc_path = _bundle_path(
        root,
        raw_qc_record.get("path"),
        label="raw diagnostic QC",
    )
    processed_qc_path = _bundle_path(
        root,
        processed_qc_record.get("path"),
        label="processed diagnostic QC",
    )
    _validate_qc_binding(
        _read_json(raw_qc_path, label="raw diagnostic QC"),
        expected_records=input_records,
        expected_stage="raw-precalibration",
        observation_name=observation_name,
        pipeline_revision=pipeline_revision,
        path_field="path",
    )
    _validate_qc_binding(
        _read_json(processed_qc_path, label="processed diagnostic QC"),
        expected_records=products,
        expected_stage="processed",
        observation_name=observation_name,
        pipeline_revision=pipeline_revision,
        path_field="source_path",
    )

    review_record = document.get("observation_review_summary")
    if not isinstance(review_record, Mapping):
        raise RuntimeError("observation_review_summaryがobjectではありません。")
    review_json_record = review_record.get("published_json")
    if not isinstance(review_json_record, Mapping):
        raise RuntimeError("観測レビューJSONの公開recordがありません。")
    review_path = _bundle_path(
        root,
        review_json_record.get("path"),
        label="observation review JSON",
    )
    review_document = _read_json(review_path, label="observation review JSON")
    if (
        review_document.get("schema_version")
        != analyzer.OBSERVATION_REVIEW_SUMMARY_SCHEMA_VERSION
        or review_document.get("pipeline_revision") != pipeline_revision
        or review_document.get("observation_name") != observation_name
        or review_document.get("status") != review_record.get("status")
        or review_document.get("review_recommended")
        != review_record.get("review_recommended")
    ):
        raise RuntimeError("観測レビューJSONがanalysis_complete.jsonと一致しません。")

    return {
        "status": "verified",
        "verifier_revision": VERIFIER_REVISION,
        "manifest": str(manifest_path),
        "bundle_root": str(root),
        "schema_version": document["schema_version"],
        "pipeline_revision": pipeline_revision,
        "observation_name": observation_name,
        "bundle_file_count": len(inventory),
        "sha256_verified_file_count": sum(
            record["verification"] == "sha256" for record in inventory.values()
        ),
        "size_only_file_count": sum(
            record["verification"] == "size_only"
            for record in inventory.values()
        ),
        "processed_sdfits_count": len(products),
        "external_input_sdfits_verified_count": verified_input_count,
        "external_input_sdfits_unavailable_count": len(unavailable_inputs),
        "external_input_sdfits_unavailable": unavailable_inputs,
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    print(f"Completed bundle verifier revision: {VERIFIER_REVISION}")
    try:
        report = verify_completed_analysis_manifest(
            args.manifest,
            require_input_sdfits=args.require_input_sdfits,
            allow_extra_files=args.allow_extra_files,
        )
    except (
        AttributeError,
        FileNotFoundError,
        KeyError,
        RuntimeError,
        TypeError,
        ValueError,
    ) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
