# v76 実データ試験：Orion KLの全IF

対象：解析v76／統合入口v45／診断単独入口v13（2026-10-15）。
v77を試験する場合も実行オプションは共通。バージョン確認は解析v77／統合入口v46とし、
試験先のprefixは `v77-all-if-XXXXXXXX` に変更する。
rawのTPは平均値版・中央値版ともエラーバーなしの点と太い0線になり、MADはQC JSONに残る。
最新版の自動テストは145/145成功済み。実データの全IF試験は解析機で実行する。
このMacではraw入力と変換器CLIが利用できないため、実観測の全IF再処理は未実施。

前回の1LU・2LU・2LL試験から `--stream` を外し、rawに存在する全対象IFを変換・解析する。
`--velocity-range -100 120` と `--spur-mode flag` は前回と同じ条件にする。
以前の作業ディレクトリ・変換manifest・完成版は再利用せず、新しい試験先へ保存する。

## 1. 解析機へ最新版を配置する

同じディレクトリへ、少なくとも次のスクリプトを更新する。

- `nanten2_pipeline.py`（統合入口v45）
- `analyze_existing_sdfits_test.py`（解析v76）
- `nanten2_sdfits_converter.py`（変換ラッパーv24）
- `check_pipeline_environment.py`
- `verify_completed_analysis.py`

自動テストを解析機でも実行する場合は、`test_total_power_statistics.py`、
`test_diagnostic_pdf.py`、`test_pipeline_options.py`、`test_profile_nanten2_pipeline.py` と
`profile_nanten2_pipeline.py`、`inspect_flag_counts.py`、`inspect_sdfits_diagnostics.py`、
`analyze_existing_sdfits_1LU_test.py`、`analyze_existing_sdfits_2LU_test.py` も同じディレクトリへ配置する。
診断単独入口も使う場合は `inspect_sdfits_diagnostics.py`（v13）を更新する。

以下のコマンドはbashまたはzshで実行する。
`N2_CODE` はAcruxのスクリプト配置先を明示し、以前の試験ディレクトリからも設定し直せる。
既存の解析用Poetry環境を使う例で、変換器CLIも利用できる環境が必要。
Poetryを使わない場合は、解析用venvを有効化して `N2_PY` にそのPythonの絶対パスを設定する。

## 2. パスと新しい試験先を設定する

rawとconfigは従来のOrion KL試験を使う。configの配置が異なる場合は変更する。

```bash
N2_CODE="$HOME/1p85comissioning/Analysis/Kato/sd-analysis-nanten2-test"
cd "$N2_CODE"
N2_RAW="/mnt/HDPH-UT/data/necst_otf_20260321_201209_orion-kl"
N2_CONFIG="$N2_CODE/12co-NANTEN2-multi_260331TO.conf"
N2_PY="$(poetry run python -c 'import sys; print(sys.executable)')"

mkdir -p "$N2_CODE/test_runs"
N2_RUN="$(mktemp -d "$N2_CODE/test_runs/v76-all-if-XXXXXXXX")"
mkdir -p "$N2_RUN/tmp/matplotlib"
export MPLBACKEND=Agg
export MPLCONFIGDIR="$N2_RUN/tmp/matplotlib"

printf '試験先: %s\n' "$N2_RUN"
```

`mktemp` で毎回新しい試験先を作る。Pythonの絶対パスを先に取得するので、
作業ディレクトリを変えても同じ解析環境を使える。
`N2_CODE` を以前の試験先での `$PWD` にすると、`check_pipeline_environment.py` が
見つからず最初の環境確認で停止する。その場合は上の設定をやり直す。
全channelの中間SDFITS、処理後SDFITS、cube、完成版コピーを作るため、保存先の空き容量を確認する。

## 3. バージョン・環境・変換計画を確認する

```bash
"$N2_PY" -c 'import analyze_existing_sdfits_test as a; import nanten2_pipeline as p; print(a.PIPELINE_REVISION); print(p.PIPELINE_ENTRY_REVISION)'

"$N2_PY" "$N2_CODE/check_pipeline_environment.py" \
  --working-directory "$N2_RUN"
```

次のバージョンと環境検査の `status: ready` を確認する。

```text
2026-10-15-processed-review-companion-v76
2026-10-15-processed-review-companion-v45
```

解析機でも自動テストを実行する場合は、次を使う。

```bash
(
  cd "$N2_CODE"
  "$N2_PY" -m unittest test_total_power_statistics test_diagnostic_pdf \
    test_pipeline_options test_profile_nanten2_pipeline
)
```

変換計画は解析オプションを付けずに実行する。

```bash
(
  set -e
  set -o pipefail
  cd "$N2_RUN"
  "$N2_PY" "$N2_CODE/nanten2_pipeline.py" "$N2_RAW" \
    --converter-config "$N2_CONFIG" \
    --converter-channel-mode full \
    --plan-only 2>&1 | tee "$N2_RUN/plan.log"
)
```

`ready: true`、`selected_streams: null`、`products`、`missing_streams`、容量見積もりを確認する。
全IFが揃う場合の変換製品数は次のとおり。欠測IFがあれば、その分少なくなる。
特に3LLはrawにない観測もあるため、25製品を一律の成功条件にはしない。

| 輝線 | 対象IF | 最大製品数 |
| --- | --- | ---: |
| 12CO(2-1) | 1LU | 1 |
| 12CO(1-0) | 2LU・2RU・3LU・3RU・4LU・4RU・5LU・5RU | 8 |
| 13CO(1-0) | 2LL・2RL・3LL・3RL・4LL・4RL・5LL・5RL | 8 |
| C18O(1-0) | 13COと同じlower IF | 8 |

## 4. 全IFを実行し、完成版を検証する

計画が正常であることを確認してから実行する。`--stream` と `--skip-conversion` は付けない。
以下の括弧内では、パイプラインが失敗した場合に検証へ進まず停止する。
通常の中間成果物は `$N2_RUN/data_test/`、完成版は `$N2_RUN/completed/` へ保存する。

```bash
(
  set -e
  set -o pipefail
  cd "$N2_RUN"

  "$N2_PY" -u "$N2_CODE/nanten2_pipeline.py" "$N2_RAW" \
    --converter-config "$N2_CONFIG" \
    --converter-channel-mode full \
    --velocity-range -100 120 \
    --spur-mode flag \
    --final-fits-dir "$N2_RUN/completed" \
    2>&1 | tee "$N2_RUN/pipeline.log"

  "$N2_PY" "$N2_CODE/verify_completed_analysis.py" \
    "$N2_RUN/completed/analysis_complete.json" \
    --require-input-sdfits \
    2>&1 | tee "$N2_RUN/verification.log"
)
```

完成版検証の `status: verified` を確認する。単にPDFがあることだけでは完了としない。
`--velocity-range -100 120` はこのOrion KL試験用であり、別天体では適切な範囲を指定する。

## 5. 最新の出力で確認する点

まず `completed/reports/observation-review-summary.txt` を開き、
計画にあった全輝線・全IFが処理されたか、欠測・フラグ・要確認候補を確認する。
`analysis_complete.json` とraw/processed QC JSONの製品一覧も照合する。

| 確認する出力 | v76で期待する構成 |
| --- | --- |
| `*-raw-precalibration-if-diagnostics-10s-median.pdf` | 10秒中央値版。全4輝線があり13CO/C18Oを共通化できれば9ページ |
| `*-raw-precalibration-if-diagnostics-10s-mean.pdf` | 10秒平均値版。同じく9ページ |
| `*-raw-precalibration-if-diagnostics-aux-review.pdf` | rawの原因確認ヒント・比較候補・補助時系列 |
| `*-processed-if-diagnostics.pdf` | 各輝線1ページ、全IF＋該当するCOMBINEDのスペクトル・TP。全4輝線なら4ページ |
| `*-processed-if-diagnostics-aux-review.pdf` | processedの原因確認ヒント・比較候補・段差表 |
| `*-moment0-maps-summary.pdf` | 個別IFの比較一覧。1ページ最大4IF |
| `*-moment0-maps-details.pdf` | 個別IFとCOMBINEDの詳細。moment-0・RMSを各1ページ |

追加で次を目視確認する。

- rawは各グループの全IFが各図種1ページに入り、共通の縦軸ラベルは左列だけにある。
- rawの上段タイトルは1行、TPの図種と `10 s median`／`10 s mean` は次の行にある。
- rawの1IF図（1LU）は文字が0.65倍。相対TP・カウント変動量には太い0線がある。
- 13CO/C18Oの共通raw図では同じIFを重複して表示しない。解析・QC・processed図は輝線別に残る。
- processed主PDFには文字中心の説明・候補表が入らず、補足PDFに保存されている。
- マップ一覧と詳細が別PDFになり、一覧の色スケールは輝線ごとにページ間で共通である。
- 1LU・2LU・2LLの個別結果を前回の3IF試験と比較する。IF合成・IF間候補は全IF化により変わり得る。

`flag` モードなので候補チャンネルは橙色で表示するが、スペクトル値は補間しない。
赤い補間済み帯の検証には別試験で `--spur-mode repair` が必要。
除外dumpの時刻を示す印は現行図にはなく、`FLAGROW` 行は平均・TPから除外される。
詳細は処理後SDFITSの `FLAGROW` とQC JSONを確認する。

13CO/C18Oの描画データが一致しない場合は、差をログへ出して輝線別raw図へ戻すため、
raw PDFが9ページになる条件を満たすかも確認する。
候補ゼロ・フラグゼロだけを正常の根拠にはせず、元の図も確認する。

## 6. 試験結果を共有する場合

`pipeline.log`、`verification.log`、`completed/analysis_complete.json`、
`completed/reports/` を保存する。元データを再処理する必要がある失敗調査では、
`data_test/` も保持する。完成版の中にログなどを追加するとinventory検証に影響するため、
実行ログはこの手順どおり完成版の外に置く。
