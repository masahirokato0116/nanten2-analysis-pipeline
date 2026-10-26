# v76の成果を再利用してv77のraw診断だけ試験する

v76→v77の変更はraw TPのエラーバーの表示だけ。
較正、速度再グリッド、baseline、IF合成、cube・マップ作成を再実行する必要はない。
既存の `inspect_sdfits_diagnostics.py` に、v76の変換直後SDFITSを渡してraw診断だけ再生成する。
`nanten2_pipeline.py --skip-conversion` は較正・マップを再実行するため、この表示確認には使わない。

| 再利用・再実行 | 内容 |
| --- | --- |
| 再利用 | v76の変換済みSDFITS全23製品 |
| 再実行 | SDFITS読込み、raw診断統計・比較、raw PDF・PNG・QCの出力 |
| 再実行不要 | raw→SDFITS変換、較正、baseline、IF合成、マップ、processed診断 |

診断入口は保存済みQCだけからの再描画には対応していないため、raw SDFITSは読み直す。
完成版bundleをv77へ更新する操作ではなく、raw描画の差分を別出力で確認する試験である。
v76の作業先と完成版はそのまま保持する。

## Acruxでの実行

最新版の `analyze_existing_sdfits_test.py`（v77）と
`inspect_sdfits_diagnostics.py`（v14）を、解析機のソースディレクトリへ更新する。
変換器CLIやraw観測ディレクトリは、この診断だけの実行には不要。

次のv76作業先は、受領した変換来歴JSONに記録されていた場所。
移動していなければ、このパスで変換済みの全23製品を発見できる。
このMacにはSDFITS本体がないため、以下の実データ処理はAcruxで実行する。

```bash
N2_CODE="$HOME/1p85comissioning/Analysis/Kato/sd-analysis-nanten2-test"
N2_PY="$N2_CODE/.venv/bin/python"
N2_V76="$N2_CODE/test_runs/v76-all-if-ZI7ASbft"
N2_OBS="necst_otf_20260321_201209_orion-kl"

mkdir -p "$N2_CODE/test_runs"
N2_REPLOT="$(mktemp -d "$N2_CODE/test_runs/v77-raw-replot-XXXXXXXX")"
mkdir -p "$N2_REPLOT/tmp/matplotlib"
N2_DIAG="$N2_REPLOT/diagnostics/$N2_OBS-raw-precalibration"

(
  set -e
  set -o pipefail
  export MPLBACKEND=Agg
  export MPLCONFIGDIR="$N2_REPLOT/tmp/matplotlib"

  test -d "$N2_V76/data_test/fits_data"
  "$N2_PY" -u "$N2_CODE/inspect_sdfits_diagnostics.py" \
    --discover-directory "$N2_V76/data_test/fits_data" \
    --stage raw-precalibration \
    --observation-name "$N2_OBS" \
    --output-root "$N2_REPLOT/diagnostics" \
    2>&1 | tee "$N2_REPLOT/diagnostics.log"

  "$N2_PY" "$N2_CODE/inspect_sdfits_diagnostics.py" \
    --verify-run "$N2_DIAG/$N2_OBS-raw-precalibration-diagnostic-run.json" \
    2>&1 | tee "$N2_REPLOT/verification.log"
)

printf '新しいraw診断: %s\n' "$N2_DIAG"
```

起動表示の `Diagnostics entry revision` がv14、
新しいQC JSONの `pipeline_revision` がv77であることを確認する。
発見数は前回と同じ23製品、最後の検証は `status: verified` が期待値。

## 比較する内容

- 平均値版・中央値版のraw PDFが各9ページあり、バンキャラ・相対TP・カウント変動量を収録する。
- 相対TP・カウント変動量の点と太い0線は残り、エラーバーがなくなる。
- 個別IFのTP PNGからもエラーバーがなくなる。
- QCの各binに `mean_counts`、`median_counts`、`mad_sigma_counts` が残る。
- `raw_total_power_display.scatter_bars_shown` が `false` になる。

13CO/C18Oのraw共通化や補助診断も同じ描画経路で生成される。
SDFITSが変更されていなければ、binの数値と0線の基準は前回と同じになる。
補助PDFの候補情報は含まれるが、較正やスプリアス除去は実行しない。

この試験では元の完成版へファイルを差し替えない。
そのため、v76の `analysis_complete.json` のinventoryもそのまま維持できる。
