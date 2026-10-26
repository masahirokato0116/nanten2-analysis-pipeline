# 工程別の時間計測と、変換時の速度切り出し比較

2026-10-16更新。現行の解析v77／統合入口v46を呼び出す計測用入口です。
パイプライン本体のファイルは変更せず、実行中だけ工程を計測します。
将来のrevisionも実行時に読み込み、`timing.json` へ記録します。

- `profile_nanten2_pipeline.py`：通常の変換・解析の工程別計測。
- `profile_nanten2_pipeline_velocity_slice.py`：SDFITS変換時にLSRK速度範囲を切り出し、以降も同じ工程別計測。

集計は**工程別のみ**で、IF・輝線ごとの行は出しません。
較正、速度再格子化、ダンプのベースライン、IF結合、OTFグリッディング、
キューブのベースライン、RMS、診断図、完成版保存などを全IF分合算します。
rawの10秒中央値／平均値PDF、processedの主図／補足PDF、マップ一覧／詳細PDFも、
現行コードが生成するものをすべて対象工程の時間に含めます。

## 実行の準備

通常の解析に使うPython環境と、変換器CLIが必要です。
速度切り出し版には `--vlsrk-kms-slice` を持つ変換器とPython 3.11以降が必要です。
同じコード配置先に、両計測スクリプトと通常のパイプライン一式を置いてください。

下記はAcruxのOrion KLの例です。実際の配置に合わせてパスを設定します。
Pythonの絶対パスを取得した上で、コードの配置先から実行します。

```bash
N2_CODE="$HOME/1p85comissioning/Analysis/Kato/sd-analysis-nanten2-test"
cd "$N2_CODE"
N2_RAW="/mnt/HDPH-UT/data/necst_otf_20260321_201209_orion-kl"
N2_CONFIG="$N2_CODE/12co-NANTEN2-multi_260331TO.conf"
N2_PY="$(poetry run python -c 'import sys; print(sys.executable)')"
export MPLBACKEND=Agg
```

`--` より前は計測用オプション、後は通常の `nanten2_pipeline.py` の引数です。
`--run-directory` は新規または空のディレクトリにします。
raw、元config、ビーム設定の相対パスは呼び出し元で解決します。
計測・完成版などの相対出力パスは `--run-directory` を基準とします。
変換器のコマンドも作業先を変更する前に元の環境で解決します。

## A：全チャンネルで変換して計測

```bash
"$N2_PY" "$N2_CODE/profile_nanten2_pipeline.py" \
  --run-directory "$N2_CODE/test_runs/timing-full-run01" \
  --timing-output-dir timing \
  -- "$N2_RAW" \
  --converter-config "$N2_CONFIG" \
  --converter-channel-mode full \
  --velocity-range -100 120 \
  --spur-mode flag
```

`timing-full-run01/data_test/` に通常の中間成果物・完成版を生成し、
`timing-full-run01/timing/` に計測結果を保存します。
完成版は通常の既定値 `data_test/final_sdfits/<観測名>/` です。

通常版では `--run-directory` を省略して従来どおり現在のディレクトリで実行することもできます。
ただし、比較実験は中間SDFITSも取り違えないよう、別の作業先を推奨します。
計測保存先を省略すると `data_test/timings/run-<UTC時刻>-<ID>/` を使います。

## Aのバックグラウンド起動（最初の全チャンネル試験）

解析機のコード配置先へ `start_full_channel_timing_background.py` もコピーします。
上の準備で設定したPython・raw・configを使い、次を実行してください。

```bash
"$N2_PY" "$N2_CODE/start_full_channel_timing_background.py" \
  --job-directory "$N2_CODE/test_runs/timing-full-bg01" \
  -- "$N2_RAW" \
  --converter-config "$N2_CONFIG" \
  --velocity-range -100 120 \
  --spur-mode flag
```

変換は明示的に `--converter-channel-mode full` とし、IF指定がなければ全対象IFを処理します。
その後の解析範囲は従来と同じ `-100..120 km/s` です。
起動用スクリプトはPIDを表示してすぐ戻り、端末・SSHセッションを閉じても処理は継続します。
`nohup` や末尾の `&` は追加しなくて構いません。
入力・config・変換器コマンドが見つからない場合は起動前に終了します。

このジョブは実際に変換・解析を実行し、次の場所へ保存します。

- `timing-full-bg01/run.log`：標準出力・エラーのログ。
- `timing-full-bg01/process.pid`：計測プロセスのPID。
- `timing-full-bg01/launch.json`：起動コマンドとPID。これは起動記録であり最終成否ではありません。
- `timing-full-bg01/work/timing/timing-summary.txt`：終了後の工程別所要時間。
- `timing-full-bg01/work/timing/timing.json`：終了後の `status` と `exit_code`。
- `timing-full-bg01/work/data_test/`：中間成果物と完成版。

```bash
# 進捗ログ（Ctrl+Cでログ表示だけ終了し、解析は継続する）
tail -f "$N2_CODE/test_runs/timing-full-bg01/run.log"

# 稼働状況
N2_PID="$(< "$N2_CODE/test_runs/timing-full-bg01/process.pid")"
ps -p "$N2_PID" -o pid,etime,command

# 終了後の工程別結果
less "$N2_CODE/test_runs/timing-full-bg01/work/timing/timing-summary.txt"
```

再試行時は `timing-full-bg02` など別のジョブ保存先を指定します。
ログは `work/` の外に置くため、計測スクリプトの「新規・空の実行先」という条件を満たします。
描画は `Agg`、Pythonログは非バッファに設定し、Matplotlibのキャッシュもジョブ内へ分離します。

## B：SDFITS変換時に速度範囲を切り出して計測

```bash
"$N2_PY" "$N2_CODE/profile_nanten2_pipeline_velocity_slice.py" \
  --run-directory "$N2_CODE/test_runs/timing-sliced-run01" \
  --timing-output-dir timing \
  --conversion-velocity-range -150 150 \
  -- "$N2_RAW" \
  --converter-config "$N2_CONFIG" \
  --velocity-range -100 120 \
  --spur-mode flag
```

変換器には `--vlsrk-kms-slice '[-150,150]'` を渡します。
全帯域SDFITSを作ってから別処理で切る方法ではなく、変換器自身の切り出し機能を使います。
指定IFごとに最初のONを基準として元チャンネル範囲を決め、同じチャンネル範囲を全行へ適用します。
13COとC18Oは、それぞれの静止周波数で範囲を決定します。

解析範囲は両実験とも `-100..120 km/s` に固定しています。
変換範囲を `-150..150 km/s` と広めにしているのは、チャンネル端の丸めと観測中の
速度補正の変化に備えるためです。別天体では、天体線とラインフリー領域を含む範囲へ変更してください。
解析範囲が変換範囲の内側に収まらない指定や、自動解析速度範囲は事前に拒否します。
実際の時刻ごとの速度範囲に収まるかは通常の解析側検査も行います。

この入口では `--run-directory` を必須にし、通常版・過去の中間成果物から分離します。
`--skip-conversion`、`--allow-unmanifested-sdfits`、`--plan-only`、`--coordinate-qc-only`、
`--overwrite-final-fits`、`--converter-channel-mode config` は使えません。
最初は両コマンドに同じ `--stream 3LU` を追加し、1 IFで確認してから全IFへ広げても構いません。

元configの `channel_slice`／`channel_slice_spec` は速度CLIと競合するため、
該当キーだけを除いたconfigを計測先へコピーして使います。
元configの内容は変更せず、コピーのTOMLを再読込みして他の値が保たれることを検査します。
元configのスナップショットと使用configは来歴として完成版にも残します。

変換後は、速度指定・最初のON・元チャンネル範囲のHISTORYがあることと、
実DATAのチャンネル数がその範囲の幅に一致することを検査します。
座標・観測地点、入力の安定性検査と、staging検証後の公開は既存変換器と同じです。
容量検査は全チャンネル分の保守的な上限見積りを使います。

速度切り出し版のmanifestは `velocity-slice-benchmark-v1` と明示します。
通常の全帯域変換としての `--skip-conversion` 再利用は拒否されます。
変換済みSDFITS自体の診断には、既存の診断単独入口を使えます。

## 出力と比較

- `timing-summary.txt`：全体時間と工程ごとの秒数・割合。
- `timing-summary.csv`：1工程1行の集計。IF・輝線列はありません。
- `timing.json`：schema 2。工程時間、実行条件、最新コードのrevision、親子関係付きの工程記録。
- `timing-events.jsonl`：開始・終了の逐次記録。失敗・中断時の追跡用。

`phase_seconds` とCSVの `seconds` は、測定した子工程を除いた時間を各工程へ配賦しています。
全工程の合計は `total_seconds` と一致し、親と子を二重加算しません。
イベントの `wall_seconds` は子工程を含むため、イベント全行の値を合計しないでください。
自動速度探索の仮較正は「解析速度範囲の確認・決定」にまとめます。
途中の失敗・Ctrl+Cでも集計を保存し、終了コードを引き継ぎます。
SIGKILLや電源断では保存済みの逐次ログだけが残る場合があります。

両方のTXTまたはCSVで、まず変換、raw診断、較正・ベースライン、マップ工程を比較します。
測定は実処理・I/O・待ち時間を含むwall timeです。初回のライブラリ・フォントキャッシュや
ディスクキャッシュの影響があるため、IF選択、解析範囲、保存先ディスク、実行順も記録します。
再試行する場合は `run02` など新しい実行先にします。

速度切り出し版のraw診断が見られるのは、変換で残した範囲だけです。
また13CO/C18Oの切り出し位置が異なるとraw図の共通化条件が変わり、図数も変わり得ます。
ここで比較するのは、それぞれの入力帯域で現行パイプラインを実行した総時間です。

## 自動検査

```bash
"$N2_PY" -m unittest -v test_background_timing test_profile_nanten2_pipeline test_profile_velocity_slice
```

工程時間の合計、最新コードのフック、分離した作業先、失敗時の保存、速度CLI、
configのコピー、合成FITSの切り出し幅・座標検査、manifestの区別を確認します。
このMacではraw入力と変換器CLIがないため、実観測の速度切り出し計測は解析機で行います。
