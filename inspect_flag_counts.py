#!/usr/bin/env python3
"""Read-only audit of row flags versus stored post-QC spur history.

No calibration, interpolation, flag mutation, or FITS writing is performed.
"""
import argparse
import json
from pathlib import Path

import analyze_existing_sdfits_test as analyzer


def audit(path, stream):
    scantable = analyzer.read_diagnostic_scantable(path)
    history = dict(scantable.history or {})
    candidates = analyzer._history_channel_list(scantable, "post_qc_spur_promoted_candidates")
    repaired = analyzer._history_channel_list(scantable, "post_qc_spur_repaired_channels")
    present = "post_qc_spur_promoted_candidates" in history
    notes = []
    if stream != "1LU":
        notes.append("追加のpost-QC狭幅負スプリアス検出は1LU専用。このIFでは通常実行されません。")
    if not present:
        notes.append("候補履歴がありません。未実行と履歴欠落は、このファイルだけでは区別できません。表示側は空リスト=0として扱います。")
    elif not candidates:
        notes.append("候補履歴は存在しますが、解釈された候補数は0です。下記の生履歴と照合してください。")
    mode = analyzer._history_optional_text(scantable, "post_qc_spur_mode")
    if mode == "flag":
        notes.append("post-QCのflagモードは候補を履歴に記録します。補間やFLAGROWの設定は行いません。")
    notes.append("FLAGROWは行数、spur/repairedはチャンネル数です。両者の値が一致する必要はありません。")
    return {
        "file": str(Path(path).resolve()), "declared_stream": stream,
        "stream_identity_note": "IF名は利用者指定。実際のファイルとの対応を確認してください。",
        "rows": len(scantable.table),
        "flagrow_column_present": "FLAGROW" in scantable.table.columns,
        "flagrow_count": int(analyzer._flagged_rows(scantable.table).sum()),
        "candidate_history_present": present,
        "spur_candidate_count": len(candidates), "spur_candidate_channels": candidates,
        "repaired_count": len(repaired), "repaired_channels": repaired,
        "spur_mode": mode,
        "flag_related_columns": [str(c) for c in scantable.table.columns if "flag" in str(c).lower()],
        "stored_history": {str(k): v for k, v in history.items()
                           if any(word in str(k).lower() for word in ("spur", "flag", "qc"))},
        "interpretation": notes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdfits", type=Path, nargs="+")
    parser.add_argument("--stream", required=True, help="入力ファイルのIF名。同じIFのraw/processedを同時指定可能")
    args = parser.parse_args()
    print(json.dumps([audit(path, args.stream) for path in args.sdfits],
                     ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
