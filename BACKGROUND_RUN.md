# Acruxでパイプラインをバックグラウンド実行する

この手順では、観測データからSDFITSへの変換、較正、診断図・マップの作成、完成版の検証までを実行する。起動後はAcruxへの接続を閉じても処理が続く。

以下は、今回テストした `controlteam` アカウントの配置を使う例。**仮想環境の作成とパッケージ導入が済んでいること**を前提とする。まだ作っていない場合は [環境の作成手順](ACRUX_ENVIRONMENT_SETUP.md) を先に行う。

この手順だけで起動できる。以前の端末で設定した変数は使わない。

## 1. 使うファイルの場所を確認する

「パス」はファイルやフォルダの置き場所を表す文字列。今回使う場所は次のとおり。

| 用途 | 今回の場所 |
| --- | --- |
| パイプラインのスクリプトを置いたフォルダ | `/home/controlteam/1p85comissioning/Analysis/kuroyanagi/pipeline_test` |
| パッケージを導入済みの仮想環境にあるPython | `/home/controlteam/.venvs/nanten2-quicklook/bin/python` |
| 解析する観測データのフォルダ | `/mnt/HDPH-UT/data/necst_otf_20260321_201209_orion-kl` |
| 観測に対応する設定ファイル | スクリプトと同じフォルダの `12co-NANTEN2-multi_260331TO.conf` |

別の人が自分用の場所に配置した場合は、この後のコマンドでも対応する場所を変更する。Pythonには、**その人用にパッケージを導入した仮想環境の `bin/python`** を指定する。

スクリプトのフォルダには、次の6本と設定ファイルを置く。新しい起動スクリプトを受け取った場合も、このフォルダへコピーする。

```text
pipeline_test/
  start_nanten2_pipeline_background.py  ← バックグラウンド起動用
  nanten2_pipeline.py
  nanten2_sdfits_converter.py
  analyze_existing_sdfits_test.py
  check_pipeline_environment.py
  verify_completed_analysis.py
  12co-NANTEN2-multi_260331TO.conf
```

## 2. Acruxの端末で、スクリプトのフォルダへ移動する

以下の操作はすべて、Acruxへログインした端末で行う。枠の中身だけをコピーして実行する。枠を囲むバッククォート3個や、端末に表示される `controlteam@Acrux:...$` は入力しない。

まず次の1行を入力してEnterを押す。`cd` は作業するフォルダを移動するコマンド。

```bash
cd /home/controlteam/1p85comissioning/Analysis/kuroyanagi/pipeline_test
```

エラーが出なければ、続いて次を実行する。`ls` は指定したファイルがあるかを確認するコマンド。

```bash
ls start_nanten2_pipeline_background.py nanten2_pipeline.py nanten2_sdfits_converter.py analyze_existing_sdfits_test.py check_pipeline_environment.py verify_completed_analysis.py 12co-NANTEN2-multi_260331TO.conf
```

```bash
ls /home/controlteam/.venvs/nanten2-quicklook/bin/python /home/controlteam/.venvs/nanten2-quicklook/bin/necst_v4_sdfits_converter
```

指定したファイルの名前が表示されれば次へ進む。`そのようなファイルやディレクトリはありません` と出た場合は、そのファイルの配置先を確認する。

## 3. 全IFの解析を起動する

手順2で移動したフォルダにいる状態で、**次の枠内をまとめてコピーし、最後にEnterを押す**。

```bash
/home/controlteam/.venvs/nanten2-quicklook/bin/python start_nanten2_pipeline_background.py \
  --job-directory pipeline_runs/orion-all-if-run01 \
  -- /mnt/HDPH-UT/data/necst_otf_20260321_201209_orion-kl \
  --converter-config 12co-NANTEN2-multi_260331TO.conf \
  --velocity-range -100 120 \
  --spur-mode flag
```

改行末尾の `\` は「次の行へコマンドが続く」という意味。途中で端末に `>` が表示されても、最後の行まで入力すると実行される。最後の `--spur-mode flag` の行には `\` を付けない。

今回のデータと環境なら、そのまま実行できる。別の観測や配置先で使う場合は、次を変更する。

| コマンド内の指定 | 意味・変更する場面 |
| --- | --- |
| 先頭の `/home/controlteam/.venvs/nanten2-quicklook/bin/python` | 使用する仮想環境のPython。別の環境を作った人は、その `bin/python` の場所へ変更する。 |
| `--job-directory pipeline_runs/orion-all-if-run01` | 今回の実行結果を入れる、新しいフォルダの名前。再実行時は `orion-all-if-run02` などに変える。フォルダは自動作成される。 |
| `-- /mnt/HDPH-UT/data/necst_otf_20260321_201209_orion-kl` | 解析する観測データのフォルダ。別の観測では、`--` の後ろのパスを変更する。 |
| `--converter-config 12co-NANTEN2-multi_260331TO.conf` | 観測に対応する設定ファイル。別の設定を使う場合は、そのファイル名やパスへ変更する。 |
| `--velocity-range -100 120` | LSRK解析速度範囲、単位km/s。今回は−100〜120 km/s。別天体では適切な範囲へ変更する。 |
| `--spur-mode flag` | スプリアスの異常候補を記録する。値の補間は行わない。 |

`--` だけの部分は、起動スクリプトへの指定とパイプラインへの指定の区切りなので、そのまま残す。`--stream` を指定していないため、観測データと設定ファイルで利用できる全対象IFを処理する。SDFITSへの変換は全チャンネルで行う。

起動すると、次のような案内が出て、通常のコマンド入力へ戻る。

```text
バックグラウンド処理を起動しました。管理プロセス番号: ...
実行結果の保存先: .../pipeline_runs/orion-all-if-run01
完成版の保存先: .../pipeline_runs/orion-all-if-run01/completed
...
```

ここまで表示されたら、端末やSSH接続を閉じても処理は続く。**「起動しました」は解析の完了ではない**ので、終了結果は手順5で確認する。

同じ保存先は再利用できない。もう一度実行する場合は、`--job-directory` の末尾を `orion-all-if-run02` など未使用の名前に変更する。以後のログ・結果確認のコマンドも同じ名前に合わせる。

## 4. 途中経過を見る

手順2のフォルダで、次を実行する。

```bash
tail -f pipeline_runs/orion-all-if-run01/run.log
```

解析のログが追記されるたびに画面へ表示される。**Ctrl+Cはログ表示を終了する操作で、バックグラウンドの解析は続く。** ログ表示は解析が終わっても自動では閉じない。

rawデータのIF検査中は、30秒ごとに経過時間が表示される。今回のOrion KLでは、前回のIF検査に約3分25秒かかった。その後も変換・較正・マップ作成のログが続く。

接続を閉じてから確認するときは、Acruxへ再接続し、手順2の `cd` を実行してから上のコマンドを入力する。

現在の状態だけを確認したい場合は、次を実行する。`cat` はファイルの内容を表示するコマンド。

```bash
cat pipeline_runs/orion-all-if-run01/status.json
```

表示の中の `"status"` を見る。

| 表示される値 | 意味 |
| --- | --- |
| `launching` | 起動処理中 |
| `running` | 変換・較正・診断図・マップ作成を実行中 |
| `verifying` | 解析が終了し、完成版を検証中 |
| `complete` | 解析と完成版検証の両方が成功 |
| `failed` | エラーで終了。`run.log` を確認する |
| `interrupted` | 停止指示を受けて中断 |
| `launch_failed` | 管理プロセスの起動に失敗 |

## 5. 終了結果と図・マップを見る

```bash
cat pipeline_runs/orion-all-if-run01/result.json
```

`"status": "complete"` と表示されれば、解析と完成版検証の両方が成功している。`exit_code`・`pipeline_exit_code`・`verification_exit_code` もすべて0になる。`result.json` は終了時に作られるので、まだない場合は手順4の `status.json` とログを見る。

完成版は次のフォルダに保存される。

```text
/home/controlteam/1p85comissioning/Analysis/kuroyanagi/pipeline_test/pipeline_runs/orion-all-if-run01/completed
```

完成版の中の `reports` フォルダに、診断PDF、マップPDF、観測レビューが入る。ファイルの一覧は次で確認できる。

```bash
ls pipeline_runs/orion-all-if-run01/completed/reports
```

## 6. 途中で解析を止める場合

ログ表示中なら、まずCtrl+Cで通常のコマンド入力へ戻る。その後、次の1行をそのまま実行する。

```bash
kill -TERM "$(cat pipeline_runs/orion-all-if-run01/process.pid)"
```

保存された管理プロセス番号を読み取り、パイプラインと変換器へ停止を伝えるコマンド。停止処理後は状態が `interrupted` になる。途中までのファイルは残る。やり直すときは新しい保存先を指定して手順3から実行する。

## 7. 最初に2LUだけで試す場合

手順3の全IF実行の代わりに、次を実行する。保存先も全IF用とは分けている。手順2で移動したフォルダで実行する。

```bash
/home/controlteam/.venvs/nanten2-quicklook/bin/python start_nanten2_pipeline_background.py \
  --job-directory pipeline_runs/orion-2LU-run01 \
  -- /mnt/HDPH-UT/data/necst_otf_20260321_201209_orion-kl \
  --converter-config 12co-NANTEN2-multi_260331TO.conf \
  --stream 2LU \
  --velocity-range -100 120 \
  --spur-mode flag
```

ログを見る場合は次を使う。結果確認や停止のコマンドでも、フォルダ名を `orion-2LU-run01` に合わせる。

```bash
tail -f pipeline_runs/orion-2LU-run01/run.log
```

## 補足：保存されるファイルと詳しい指定

```text
pipeline_runs/orion-all-if-run01/
  process.pid          管理プロセス番号
  launch.json          起動コマンドと起動記録
  status.json          現在の工程・最終状態
  result.json          終了結果
  run.log              解析と完成版検証のログ
  matplotlib/          描画用の一時保存先
  work/data_test/      変換直後SDFITSなどの中間成果物
  completed/           完成版SDFITS・診断図・マップ・来歴
```

起動に使ったPythonと同じ `bin` フォルダにある変換器を優先するため、仮想環境を有効化する `activate` 操作は不要。変換器を明示する場合は `--converter-command` を使える。

raw・config・ビーム係数などの入力と、`--job-directory` の相対パスは、起動した端末の作業フォルダが基準となる。今回の例では手順2で移動したフォルダが基準。`--final-fits-dir` を追加する場合だけ、その相対パスは実行結果の保存先の `work` フォルダが基準となる。

この起動用スクリプトは、新しい作業先でraw変換から完成版検証までを行う。`--skip-conversion`、`--allow-unmanifested-sdfits`、`--plan-only`、`--coordinate-qc-only` は受け付けない。
