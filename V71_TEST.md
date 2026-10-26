# v71 実データ試験：3 IFで4輝線 → 全IF

対象：解析v71／統合入口v40（2026-10-15）。
関連する自動テスト141件は成功済み。以下は実データでの確認手順です。

## 1. 試験するIFと輝線

| 指定するIF | 解析対象 |
| --- | --- |
| 1LU | 12CO(2-1) |
| 2LU | 12CO(1-0) |
| 2LL | 13CO(1-0)とC18O(1-0) |

`--stream 1LU --stream 2LU --stream 2LL` で、3 IF・4輝線のSDFITSを処理します。
2LLの13CO/C18Oは別々に解析・QC記録を作りますが、全帯域raw図は共通化します。

## 2. 実行環境とパスを設定する

解析機でスクリプト一式を現行版へ更新し、そのディレクトリへ移動してください。
以下は従来の実機試験と同じOrion KLデータを使う例です。
raw・configのパスは実際の配置に合わせて変更してください。
`--velocity-range -100 120` はOrion KL用の例で、別天体では適切な範囲に変更します。

```bash
# スクリプト一式のあるディレクトリで実行
N2_CODE="$PWD"
N2_RAW="/mnt/HDPH-UT/data/necst_otf_20260321_201209_orion-kl"
N2_CONFIG="$N2_CODE/12co-NANTEN2-multi_260331TO.conf"
N2_SMOKE="$N2_CODE/test_runs/v71-3if-run01"
N2_FULL="$N2_CODE/test_runs/v71-all-if-run01"

poetry run python "$N2_CODE/check_pipeline_environment.py"
```

環境検査の `status: ready` を確認します。
Poetryを使っていない環境では、解析用venvを有効にして `poetry run python` を
`python` に置き換えてください。Poetryの例は、ソースまたはその親に既存の
Poetry projectがある構成を想定しています。

中間成果物は実行ディレクトリの `data_test/` に作られます。
少数IF試験と全IF試験で作業ディレクトリを分け、両方の変換入力・診断図・完成版を保持します。
再試験では `run02` など新しい名前に変更してください。

## 3. 1LU・2LU・2LLで試験する

```bash
mkdir -p "$N2_SMOKE/tmp/matplotlib"
cd "$N2_SMOKE"

# 変換計画と容量の確認（変換・解析はしない）
poetry run python "$N2_CODE/nanten2_pipeline.py" "$N2_RAW" \
  --converter-config "$N2_CONFIG" \
  --converter-channel-mode full \
  --stream 1LU --stream 2LU --stream 2LL \
  --plan-only
```

計画の `ready: true` と、上表の4製品を確認したら、次を実行します。
rawに指定IFがない場合は、その試験条件を満たしていないため入力を確認してください。
`--plan-only` と解析用オプションは同時指定しません。

```bash
MPLBACKEND=Agg MPLCONFIGDIR="$N2_SMOKE/tmp/matplotlib" \
poetry run python "$N2_CODE/nanten2_pipeline.py" "$N2_RAW" \
  --converter-config "$N2_CONFIG" \
  --converter-channel-mode full \
  --stream 1LU --stream 2LU --stream 2LL \
  --velocity-range -100 120 \
  --spur-mode flag \
  --final-fits-dir "$N2_SMOKE/completed"
```

完了後、完成版を検証します。

```bash
poetry run python "$N2_CODE/verify_completed_analysis.py" \
  "$N2_SMOKE/completed/analysis_complete.json" \
  --require-input-sdfits
```

検証結果の `status: verified` を確認します。

## 4. 少数IF試験で確認する点

完成版の `completed/reports/observation-review-summary.txt` から確認します。

- 起動表示が解析v71／統合入口v40になっている。
- raw QC JSONの `product_count` が4で、4輝線の記録がある。
- `reports/*-raw-precalibration-if-diagnostics-10s-median.pdf` と
  `reports/*-raw-precalibration-if-diagnostics-10s-mean.pdf` がある。
  どちらも、12CO(2-1)、12CO(1-0)、13CO/C18O共通の3グループ×3種類＝9ページ。
- `diagnostics/raw/*-13CO_C18O_1-0-2LL-*.png` が5枚ある。
  バンキャラ1枚、相対TP・カウント変動量の中央値版／平均値版が各1枚。
- raw QCの `raw_plot_groups` が3グループになっている。
  13CO/C18O共通グループの `source_lines` に両輝線がある。
- TP図の全体タイトルが `10 s median`／`10 s mean` で区別され、0線が太い。
- processedの診断・SDFITS・マップでは、13COとC18Oがそれぞれ出力される。

共通IFの描画値・周波数軸・有効dumpなどが異なる場合は、ログに差を表示して
輝線別のraw図を保存します。その場合は入力SDFITSの違いを確認してください。

各輝線1 IFのため、この段階では複数IFの配置、IF間比較、IF合成を十分に確認できません。
これらは次の全IF試験で確認します。

## 5. 全IFで試験する

別の作業ディレクトリへ移動し、`--stream` を省略します。
少数IFだけの変換manifestを再利用せず、全IFを変換するため
`--skip-conversion` は付けません。

```bash
mkdir -p "$N2_FULL/tmp/matplotlib"
cd "$N2_FULL"

poetry run python "$N2_CODE/nanten2_pipeline.py" "$N2_RAW" \
  --converter-config "$N2_CONFIG" \
  --converter-channel-mode full \
  --plan-only
```

計画の `ready: true` と、raw・configに存在する対象IF一覧を確認して実行します。

```bash
MPLBACKEND=Agg MPLCONFIGDIR="$N2_FULL/tmp/matplotlib" \
poetry run python "$N2_CODE/nanten2_pipeline.py" "$N2_RAW" \
  --converter-config "$N2_CONFIG" \
  --converter-channel-mode full \
  --velocity-range -100 120 \
  --spur-mode flag \
  --final-fits-dir "$N2_FULL/completed"

poetry run python "$N2_CODE/verify_completed_analysis.py" \
  "$N2_FULL/completed/analysis_complete.json" \
  --require-input-sdfits
```

全4輝線があれば、rawの両PDFは全IF試験でも各9ページです。
各ページにそのグループの全IFが配置されます。
rawにないIFはスキップされるため、予定と実際の対象IFを照合してください。

全IF試験では、8IFなどの配置・IF間比較・IF合成・全IFマップ一覧を確認し、
同じ1LU・2LU・2LLについて少数IF試験とスペクトル・TP・QCを比較します。
合成製品やIF間候補は、対象IF数が増えるため少数IF試験と一致する必要はありません。
