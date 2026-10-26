# v63 実機試験（2026-09-30）

転送対象：`analyze_existing_sdfits_test.py`、`nanten2_pipeline.py`、`inspect_flag_counts.py`。
解析v63 / 統合入口v32。自動帯域検出の課題は別件のため、今回も既知の手動速度範囲で表示を評価する。

## 3LUの実行

```bash
cd ~/1p85comissioning/Analysis/Kato/sd-analysis-nanten2-test
MPLCONFIGDIR="$PWD/tmp/matplotlib" poetry run python nanten2_pipeline.py \
  /mnt/HDPH-UT/data/necst_otf_20260321_201209_orion-kl \
  --stream 3LU \
  --converter-config '12co-NANTEN2-multi_260331TO.conf' \
  --converter-channel-mode full \
  --spur-mode flag \
  --velocity-range -100 120 \
  --raw-diagnostic-velocity-range -100 120 \
  --final-fits-dir "$PWD/data_test/final_sdfits-smoke/orikl-3LU-v63-total-power"
```

3LUを含む有効な変換run manifestがある場合は `--skip-conversion` を追加して既存SDFITSを使える。3LUが生成対象外というエラーなら、そのオプションを外して上のコマンドで再変換する。完成版の保存先は新規。中間成果物は従来の `data_test/diagnostics` 等へ生成する。

## 見る図と数値の定義

- `*-bandpass.png`：全帯域、下Channel・上GHz。
- v67以降は `*-total-power-count-deviation.png`：全チャンネルの生カウント和から、HOT/ON/OFFそれぞれの観測全体の中央値を引いた変動量。周波数幅や積分時間は掛けない。旧v63の `*-total-power-absolute.png` は生カウント和そのものを表示していた。
- `*-total-power.png`：同じカウント和から、HOT/ON/OFF各modeの観測全体の中央値を引き、その絶対値で割った%変動。
- raw summary PDFにも相対値と絶対値を別ページとして追加。
- 薄い点：元の各dump（0.1秒なら0.1秒ごと）。間引かない。
- 濃い点と棒：観測開始を基準とした10秒binの中央値と1.4826 MAD。mode別に計算し、2点未満のbinには棒を描かない。空binを補間しない。
- 凡例のrobust sigma：観測全体の各modeの1.4826 MAD / |中央値| × 100。天候・走査・装置変動を含み、装置だけの安定性の判定値ではない。
- FLAGROW行、非有限channelを含む行はカウント和から除外。中央値がほぼ0のmodeは相対値をN/Aとして扱う。
- QC JSONの各modeの `raw_total_power` に絶対中央値、代表変動率、binごとの点数・中央値・MADを保存。

10秒幅は今回の既定固定値。元dumpを残すため、短時間の変動も確認できる。processedの積分強度の単位K km/sは維持し、文字サイズを拡大した。

## フラグ数0の独立検査

rawとprocessedの同じIFを指定する。以下のFITSパスを実際のファイルへ置き換える。

```bash
poetry run python inspect_flag_counts.py --stream 3LU \
  /path/to/raw-3LU.fits /path/to/processed-3LU.fits
```

標準出力にJSONを表示するだけでFITSは変更しない。検出処理も再実行しない。入力IF名は利用者指定なのでファイルのIFと一致させる。

確認点：FLAGROW列の有無と行数、post-QC候補履歴の有無、候補channel数、補間channel数、mode、生の関連履歴。

コードから確認済みの点：追加post-QC検出は1LU専用。2LU/3LUでこの検出の履歴がないことは起こり得る。flagモードは候補を記録するだけでFLAGROWは設定しない。表示のspur=0は「候補が空」と「履歴がない」の両方で生じる。従ってFLAGROW=0だけからスプリアスなしとは判断できない。実ファイルの報告を見て未実行・検出なし・履歴欠落を切り分ける。
