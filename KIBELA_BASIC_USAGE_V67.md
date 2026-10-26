# NANTEN2 クイックルック・パイプライン v67：基本的な使い方

対象：解析スクリプト v67／統合入口 v36（2026-09-30版）

2026-10-15追記：現行版は解析v77／統合入口v46。実行オプションは共通です。
1IFのraw一覧・個別IF PNGは文字を0.65倍にします。複数IFのraw一覧とprocessed図は従来どおりです。
raw一覧タイトルの輝線名・stage・IF数は1行にまとめ、TPの種類と10秒統計量を次の行に表示します。
通常raw診断PDFは `*-if-diagnostics-10s-median.pdf` と `*-if-diagnostics-10s-mean.pdf` の
2ファイルを自動保存します。それぞれ各輝線につき、バンキャラ・相対TP・カウント変動量の
各1ページ、計3ページです。TPの点は10秒中央値／平均値、太い0線は各mode全体の中央値です。
相対TP・カウント変動量のエラーバーは表示せず、bin内のばらつきはQC JSONに保存します。
個別IFのTP PNGも `*-10s-median.png` と `*-10s-mean.png` に分けます。
全帯域rawバンキャラ・TPは13CO/C18Oを共通図にまとめ、全4輝線が揃う場合は各PDF9ページです。
共通PNGは `*-raw-precalibration-13CO_C18O_1-0-<IF>-*.png`。QCの両輝線の記録は保ちます。
raw指定範囲PDFは各輝線1ページです。processedも全IF＋COMBINEDを各輝線1ページにまとめ、
最大3列でスペクトルとTP時系列を上下に並べます。レビュー図表は従来どおり別ページです。
図の線・点・候補帯を150 dpiで画像化して表示負荷を減らします。
文字・軸・表と元の解析値・QC統計は保持します。
既存PDFへ適用するには、新しい完成版出力先を指定して再生成してください。

## 何をするパイプラインか

NANTEN2の観測後に、スペクトルや時間変動、マップを確認するためのクイックルック用パイプラインです。rawデータを指定すると、次の処理をまとめて実行します。

1. 利用可能なIFを確認し、rawをSDFITSへ変換する。
2. 座標・入力ファイル・解析ライブラリの互換性を検査する。
3. 較正前のHOT／ON／OFFスペクトルとトータルパワーの診断図を作る。
4. Ta*較正、ビーム相対応答補正、速度再格子化、ベースライン処理、スプリアス処理、IF合成を行う。
5. 処理後の診断図、OTFキューブ、moment-0・RMSマップを作る。
6. 成功した結果を、設定・来歴と一緒に完成版ディレクトリへ保存する。

対象輝線は12CO(2–1)、12CO(1–0)、13CO(1–0)、C18O(1–0)です。実際の処理対象はrawに存在するIFに応じて決まり、欠測IFや0行のIFはスキップします。詳細なサイエンス解析の前段階で、観測品質を人が確認するために使います。

## 実行前の準備

既存のNANTEN2解析環境を使います。必要なものは次のとおりです。

- rawデータと観測指示書を含む観測ディレクトリ。
- その観測に対応するspectrometer config（`.conf`）。
- NECSTのSDFITS変換器、`sd-radio-spectral-fits`、NumPy、pandas、Astropy、Matplotlibを利用できるPython環境。
- パイプラインのスクリプト一式と、十分なディスク空き容量。

通常の入口は `nanten2_pipeline.py` です。同じディレクトリの `analyze_existing_sdfits_test.py`（v67）と `nanten2_sdfits_converter.py` も読み込むため、入口ファイルだけをコピーしても動きません。

以下の例は、スクリプトを置いた解析用ディレクトリで実行します。相対パスと `data_test/` の出力先は、実行時のカレントディレクトリを基準にします。

```bash
cd /path/to/analysis-directory
python check_pipeline_environment.py
```

JSONの `status` が `ready` なら環境検査は成功です。`incomplete` の場合は、表示された不足module・API互換性・変換器の起動エラーを確認します。

Poetryで管理している解析環境では、以下の各コマンドの `python` を `poetry run python` に置き換えます。このソース一式には `pyproject.toml` を含めていないため、既存の解析用Poetry projectで実行してください。

変換器は既定でPATH上の `necst_v4_sdfits_converter` を使い、見つからない場合はカレントまたは親ディレクトリのPoetry projectを使います。別環境の変換器を明示する場合は、環境検査とパイプライン実行の両方に次を付けられます。

```bash
--converter-command '/path/to/converter-venv/bin/python -m necst.necst_v4_sdfits_converter'
```

## 基本手順

### 1. 変換計画と容量を確認する

まず `--plan-only` で、対象IF、行数、出力チャンネル数、推定容量、空き容量を確認します。

```bash
python nanten2_pipeline.py /path/to/necst-raw \
  --converter-config /path/to/observation.conf \
  --plan-only
```

`status: ready` なら変換計画上は実行可能です。このコマンドではSDFITSや解析成果物を作りません。速度範囲、line-free、完成版保存先などの解析オプションは付けず、実行コマンドとは分けて使います。

変換は既定で全チャンネルを保持します。configに狭い `channel_slice_spec` が書かれていても、既定の `full` モードでは全帯域を出力します。大容量になるため、初回は計画を確認してください。完成版にはキューブなどもコピーするため、変換に加えて解析・完成版保存用の容量も必要です。

### 2. 速度範囲を指定して実行する

以下はOrion KLで使用した解析速度範囲 `-100～120 km/s` の例です。別天体では、対象の輝線とベースライン用の帯域を含む適切なLSRK速度範囲へ変更してください。

```bash
python nanten2_pipeline.py /path/to/necst-raw \
  --converter-config /path/to/observation.conf \
  --velocity-range -100 120 \
  --final-fits-dir data_test/final_sdfits/orikl-v67-run01
```

`--stream` を省略すると、rawにある全対象IFを処理します。line-free領域は自動推定、スプリアス処理は既定の `flag` モードです。

`--velocity-range` を省略する自動選択機能もありますが、広帯域中の複数の強い候補を天体線と装置由来の異常に安全に分ける課題が残っています。現状の運用では、診断図と既知の天体速度をもとに手動範囲を指定します。

完成版保存先は実行ごとに新しい名前を指定すると、結果を比較しやすくなります。未指定時は `data_test/final_sdfits/<観測ディレクトリ名>/` です。既存の完成版がある場合は通常停止します。`--final-fits-dir` で変更するのは完成版の保存先で、中間成果物は引き続き `data_test/` 内に生成されます。

### 3. 結果を確認する

完成版ディレクトリの `reports/observation-review-summary.txt` を最初に開きます。要確認の輝線・IF、候補、フラグ数、マップの状況、PDFの推奨確認順がまとまっています。

続いて、次の成果物を確認します。`*` の部分は観測名などによって変わります。

| 成果物 | 確認する内容 |
| --- | --- |
| `reports/*-raw-precalibration-if-diagnostics.pdf` | 較正前の全帯域バンキャラ、相対TP、TPカウント変動量 |
| `reports/*-raw-precalibration-if-diagnostics-aux-review.pdf` | 異常候補表、HOT／OFF時系列、同時段差、原因確認ヒント |
| `reports/*-processed-if-diagnostics.pdf` | 較正・ベースライン処理後のスペクトルと時系列、スプリアス候補 |
| `maps/summaries/` | 全IFのmoment-0・RMS比較図。1ページ最大4IF、輝線ごとに共通の色範囲 |
| `maps/` | 個別IF・合成IFのOTFキューブとmoment-0・RMS・走査領域の図 |
| `reports/*-diagnostic-qc.json` | 行数、チャンネル数、フラグ数、候補・時間変動などの詳細値 |

候補表や原因確認ヒントは、人が元の図を確認するための案内です。「候補なし」は検出閾値を超えた候補がないという意味で、観測の自動合否判定ではありません。

## v67のトータルパワー図の読み方

以下はv67当時の表示です。現行v77では10秒中央値版・平均値版を別ファイルにし、
各dumpの薄い点とエラーバーを外して、10秒ごとの代表点と太い0線を表示します。

rawのTPは、各dumpの全チャンネルの生カウント和です。周波数幅や積分時間は掛けません。HOT／ON／OFFそれぞれの観測全体の中央値を基準に、次の2種類を表示します。

| 図 | 表示する値 |
| --- | --- |
| `*-total-power.png` | `(TP − 各modeの中央値) / abs(各modeの中央値) × 100`：相対変動（%） |
| `*-total-power-count-deviation.png` | `TP − 各modeの中央値`：カウント単位の変動量 |

v67のカウント図では、0が各modeの通常レベル、正負がそこからの増減を表します。HOTとON／OFFは、それぞれ別の中央値を基準にしています。元のカウント中央値は凡例とQC JSONに残ります。

- 薄い点：元の各dump。短時間の変動を確認できます。
- 濃い点：10秒binごとの中央値。
- 棒：bin内のばらつき（1.4826 MAD）。平均値の誤差ではありません。

FLAGROWが立った行と、非有限チャンネルを含む行はTP統計から除外します。変動には天候・走査・装置の影響が含まれるため、値だけで装置の安定性を判定しません。

v67の通常raw PDFは、輝線ごとの基本図3種類を収録します。異常候補表やHOT／OFF専用時系列は補助PDFへ分けています。旧版の `*-total-power-absolute.png` は削除されないため、v67の確認には `*-total-power-count-deviation.png` を使ってください。

## よく使う追加指定

### 特定のIFだけ実行する

初回の動作確認やIF単位の調査では `--stream` を使います。複数回指定できます。

```bash
python nanten2_pipeline.py /path/to/necst-raw \
  --converter-config /path/to/observation.conf \
  --stream 2LU \
  --velocity-range -100 120 \
  --final-fits-dir data_test/final_sdfits/orikl-2LU-v67-run01
```

この速度範囲もOrion KLの例です。複数IFなら、例えば `--stream 2LU --stream 3LU` と指定します。`--stream` はIFの選択で、輝線の選択ではありません。lower側IFでは13COとC18Oの両方が処理対象になります。

### 変換済みSDFITSを再利用する

同じraw・configで作成したSDFITSがある場合は、変換を省略できます。

```bash
python nanten2_pipeline.py /path/to/necst-raw \
  --converter-config /path/to/observation.conf \
  --stream 2LU \
  --skip-conversion \
  --velocity-range -100 120 \
  --final-fits-dir data_test/final_sdfits/orikl-2LU-v67-run02
```

`data_test/fits_data/` の変換run manifestを使って入力の対応を検査します。指定IFを含む有効なmanifestが必要です。初回変換時と同じconfig・変換帯域モードを指定し、再利用の検査で停止した場合はエラーの理由を確認してください。

### line-free領域を手動指定する

line-freeは輝線を含まないベースライン用の速度領域です。自動推定の結果を修正したい場合、実行コマンドへ次のように追加します。

```bash
--line-free-range -100 -50 \
--line-free-range 70 120
```

数値は例です。対象天体の信号を避け、解析帯域内の範囲を選びます。指定時は、その範囲だけをmanualのline-freeとして使います。

### rawスペクトルの拡大図を追加する

```bash
--raw-diagnostic-velocity-range -100 120
```

または周波数で指定します。

```bash
--raw-diagnostic-frequency-range 115.20 115.34
```

全帯域のraw図に加えて、指定範囲の拡大PNG／PDFを作ります。速度指定と周波数指定は同時には使えません。これらは表示範囲の指定で、解析帯域を決める `--velocity-range` とは別です。

### スプリアス処理を切り替える

| 指定 | 動作 |
| --- | --- |
| `--spur-mode flag`（既定） | 異常行のフラグ処理と候補の記録を行う。候補チャンネルの値は補間しない |
| `--spur-mode repair` | `flag` に加え、既知の1LU狭帯域負ディップを補間する |
| `--spur-mode off` | 参照形状QC、不良dumpフラグ、1LU狭帯域補間を行わない |

チャンネルの候補記録と行フラグ `FLAGROW` は別です。`FLAGROW=0` だけでスプリアスがないとは判断できません。件数はQC JSONで確認します。

ビーム相対応答補正には、既定で2026年3月のOrion KL測定に基づく内蔵値を使います。別観測期の係数を使う場合は `beam_scale.example.json` を参考に設定し、`--beam-scale-config /path/to/beam_scale.json` を指定します。

## 保存先と共有

作業中の出力は次の場所に保存されます。

| ディレクトリ | 内容 |
| --- | --- |
| `data_test/fits_data/` | 変換直後SDFITS、変換run manifest、変換設定の来歴 |
| `data_test/processed_sdfits/` | 個別IF・合成IFの処理済みSDFITS |
| `data_test/diagnostics/` | 診断PNG／PDF、QC JSON |
| `data_test/maps/` | OTFキューブ、各種マップ |
| `--final-fits-dir` で指定した場所 | 全工程が成功した完成版。処理済みSDFITS、診断、マップ、設定・来歴、完了manifest |

共有する場合は、完成版ディレクトリをまとめて渡します。変換直後SDFITSは完成版に同梱しないため、元の `data_test/fits_data/` も再解析用に保管してください。

完成版を作成・移動・共有した後は、次で整合性を検査できます。

```bash
python verify_completed_analysis.py \
  data_test/final_sdfits/orikl-v67-run01/analysis_complete.json
```

`status: verified` を確認します。これはファイルの整合性検査で、科学的な解析品質の合格判定ではありません。

## v67の確認状況

開発記録では、v67は正式Python環境で関連テスト122件が成功しています。TP中央値差・相対値・10秒bin統計、PNG／PDF生成、完成版保存を検証済みです。v67のAcrux再試験は未実施として記録されています。

実データの手動速度範囲による解析経路は、Orion KL 12CO(1–0) 2LUで確認されています。自動速度範囲の課題と、v67のTP表示変更の実機確認状況は分けて扱います。

参照：同梱の `README.md`、`DEVELOPMENT_STATUS.md`、`ACRUX_V63_TEST.md` およびv67／統合入口v36の実装。
