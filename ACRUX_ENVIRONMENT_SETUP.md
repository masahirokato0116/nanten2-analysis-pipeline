# Acruxで利用者ごとの仮想環境を作る

更新日: 2026-10-25

対象は、既存の実データ試験と同じ計算機Acrux。テスト担当者が依存情報を一度書き出し、各利用者が自分のホーム以下に専用のvenvを作る。Python・パッケージの版とソースの取得元は、Acruxのテスト済み環境から採用する。

**環境作成が済んでいて、解析を起動したい場合は [バックグラウンド実行の手順](BACKGROUND_RUN.md) へ進む。** そちらは具体的なパスを直接入力する形式で、以前の端末での変数設定を前提としない。

端末には、コード枠の中身だけを入力する。コード枠を囲むバッククォート3個の記号は入力しない。この記号を端末に入力して `>` のまま待つ状態になった場合は、Ctrl+Cで入力を取り消して通常のプロンプトへ戻る。

このMacからAcruxへの直接接続は行っていない。2026-10-25に受領した実行ログで、本手順による3パッケージのwheel保存と新環境への導入成功を確認した。新環境はPython 3.11.4、`pip check` は成功、解析API22件は互換、変換器CLIも起動でき、環境検査は `status: ready`。Orion KLの変換計画も205秒で `status: ready` となり、23製品・全32,768 channel・推定90.3 GiBを確認した。

続く2LUの1 IF試験では、raw→SDFITS変換、Ta*較正、ベースライン処理、診断図・OTF cube・moment-0/RMSマップ作成、完成版保存と検証まで完了し、`status: verified` を確認した。新環境での1 IF実行は確認済み。複数IFの合成、他輝線、全IFでの実行と、今回の図の目視評価は未確認。

Acruxの元環境では `pip check` が成功し、`necstdb 0.2.9` の依存条件はNumPy 2系・pandas 2.2.2以上3未満に更新されていることを確認済み。公開Gitコミットを取り直すと、この変更を含まない古い依存条件が戻り、全量freezeからの導入では `neclib` とAstropyも衝突した。以下では、元環境の実体をwheelとして保存し、その3パッケージから必要な依存だけを導入する。

## 必要な構成

| 構成要素 | Acruxで確認できた版・役割 |
| --- | --- |
| Python | 元環境と同じPython本体からvenvを作る。 |
| NumPy・pandas・Astropy・Matplotlib | 元環境の版をconstraintsへ記録して使う。 |
| `necstdb 0.2.9` | raw読込み。Acruxに導入済みの依存条件を含めて保存する。 |
| `sd-radio-spectral-fits 1.4.4` | 較正、速度再格子化、ベースライン、IF合成、gridding。 |
| `sd-radio-spectral-fits-tools 0.2.1` | `necst_v4_sdfits_converter` コマンドを登録する。 |

SciPy・spectral-cubeなどの間接依存はpipが解決する。`constraints-acrux.txt` は元環境の版を指定するためのファイルで、そこに書かれた全パッケージの導入を要求するものではない。

## 1. テスト担当者：元環境の3パッケージをwheelへ保存する

環境配布の準備用に `export_acrux_wheels.py` をAcruxのスクリプト配置先へコピーする。この補助スクリプトは準備時だけ使い、通常のパイプライン実行には不要。

以下は、今回の利用者の配置先 `~/1p85comissioning/Analysis/kuroyanagi/pipeline_test` に補助スクリプトを置いた例。元環境のPythonは従来のKato配下を使う。bashで実行する。

```bash
export N2_CODE="$HOME/1p85comissioning/Analysis/kuroyanagi/pipeline_test"
export N2_TEST_PY="$HOME/1p85comissioning/Analysis/Kato/sd-analysis-nanten2-test/.venv/bin/python"
export N2_ENV_EXPORT="$(mktemp -d "$N2_CODE/environment-acrux-wheels-XXXXXXXX")"

(
  set -e
  "$N2_TEST_PY" -m pip check
  "$N2_TEST_PY" "$N2_CODE/export_acrux_wheels.py" \
    --output-dir "$N2_ENV_EXPORT"
)
```

最後に `Export complete:` と保存先が表示されることを確認する。元環境のパッケージを変更せず、次を保存する。

```text
environment-acrux-wheels-XXXXXXXX/
  EXPORT_COMPLETE
  base-python.txt
  constraints-acrux.txt
  package-provenance.json
  wheels/
    necstdb-0.2.9-....whl
    sd_radio_spectral_fits-1.4.4-....whl
    sd_radio_spectral_fits_tools-0.2.1-....whl
```

通常インストールされているpure-Pythonパッケージは、導入済みファイルと実際のmetadataからwheelを作る。editableで導入されている場合は、実際のソースを一時ディレクトリへコピーしてからbuildする。ローカル変更を含むソースを使い、元のソースにbuildファイルを書かない。

wheelの版・依存条件・コマンド登録が元環境と一致しなければエラーで停止し、`EXPORT_COMPLETE` は作られない。未完了の保存先は導入に使わず、表示されたエラーを確認する。editableソースのwheel作成には、build用パッケージを取得するためのネット接続が必要になる場合がある。

`package-provenance.json` に元環境のPython、取得元、出力wheelのSHA-256を記録する。配布するのはこのフォルダ全体。以前の `environment-acrux-nb7TWWRc/requirements-acrux.txt` など、全量freezeを導入する旧手順は使わない。

今回、書出しと新環境への導入に成功した一式は次の場所にある。移動していなければ、同じAcruxの他の利用者もこの一式を使い、手順3-2で保存先を指定できる。

```text
/media/ControlTeamHDD1/1p85comissioning/Analysis/kuroyanagi/pipeline_test/environment-acrux-wheels-b5O5joO9
```

## 2. 各利用者：パイプラインのファイルを置く

自分のコード配置先に、次の5本を同じディレクトリへ配置する。

```text
nanten2-analysis-pipeline/
  nanten2_pipeline.py
  nanten2_sdfits_converter.py
  analyze_existing_sdfits_test.py
  check_pipeline_environment.py
  verify_completed_analysis.py
```

前の3本が実行本体、後の2本が実行前後の検査用。観測に対応した `.conf` と、観測指示書 `*.obs` を含むrawデータの場所も確認する。

## 3. 各利用者：専用venvを作り、パッケージを導入する

ここでは、まず「スクリプトの置き場所」「依存情報の置き場所」「これから作る仮想環境の置き場所」を指定し、その後に環境を作る。以下の操作もAcruxの端末で行う。

### 3-1. スクリプトの置き場所を指定する：`N2_CODE`

`N2_CODE` には、`nanten2_pipeline.py` などの5本を直接置いたディレクトリを指定する。`export` は場所を変数に覚えさせる操作で、ディレクトリの作成やファイルのコピーは行わない。

今回の利用者のスクリプト配置先を使う場合は、次のように指定する。

```bash
export N2_CODE="$HOME/1p85comissioning/Analysis/kuroyanagi/pipeline_test"
ls "$N2_CODE/nanten2_pipeline.py"
```

`ls` でファイルのパスが表示されれば、指定できている。別の場所へ5本をコピーした場合は、そのディレクトリに変更する。たとえば自分のホーム直下の `nanten2-analysis-pipeline` に置いた場合だけ、`export N2_CODE="$HOME/nanten2-analysis-pipeline"` を使う。

`$HOME` はAcruxにログイン中の利用者のホームディレクトリ。別アカウントのファイルを参照する場合は、その所有者から案内された絶対パスを使う。スクリプトを置いたディレクトリへ移動済みなら、`export N2_CODE="$PWD"` として現在の場所を指定してもよい。

### 3-2. 手順1で保存した依存情報の場所を指定する：`N2_DEPENDENCIES`

手順1の最後に `Export complete:` に続けて表示された保存先を指定する。同じ端末で手順1から続けている場合は、保存先が既に `N2_ENV_EXPORT` に入っているので、その値を使える。

```bash
export N2_DEPENDENCIES="$N2_ENV_EXPORT"
ls "$N2_DEPENDENCIES/EXPORT_COMPLETE" "$N2_DEPENDENCIES/constraints-acrux.txt" "$N2_DEPENDENCIES/base-python.txt"
```

別の端末や別の利用者が作業する場合は、上の右辺を `export N2_DEPENDENCIES="実際の保存先の絶対パス"` に変更する。手順1で新たに作った `environment-acrux-wheels-...` を指定し、以前の全量freezeの保存先と取り違えない。

`ls` で3つのファイルが表示されることを確認する。手順1をまだ実行していない場合は、先にテスト担当者がwheel一式を用意する必要がある。

### 3-3. 新しい仮想環境の場所を指定して作成する：`N2_ENV`

以下の `N2_ENV` は、これから作る仮想環境の保存先。通常はこの値のままでよい。`N2_CODE` とは別のディレクトリに作る。

同じ `controlteam` アカウントを複数人で使う場合は、利用者ごとに保存先を変える。たとえば `export N2_ENV="$N2_CODE/.venv"` とすれば、それぞれのスクリプト配置先の下に専用環境を作れる。今回の成功ログでは `/home/controlteam/.venvs/nanten2-quicklook` を使用している。

`N2_BASE_PY` と `N2_PY` は設定済みの場所から自動で決まるので、通常は書き換えない。`base-python.txt` に記録されたPythonを使うことで、テスト環境と同じPythonから新しいvenvを作る。

```bash
export N2_ENV="$HOME/.venvs/nanten2-quicklook"
export N2_PY="$N2_ENV/bin/python"
unset PYTHONPATH

(
  set -e
  : "${N2_DEPENDENCIES:?N2_DEPENDENCIESが未設定です。手順3-2で依存情報の場所を設定してください。}"
  if [ ! -f "$N2_DEPENDENCIES/EXPORT_COMPLETE" ] || [ ! -r "$N2_DEPENDENCIES/constraints-acrux.txt" ]; then
    printf '完了したwheel一式がありません: %s\n手順1と手順3-2の保存先を確認してください。\n' "$N2_DEPENDENCIES" >&2
    exit 1
  fi
  if [ -e "$N2_ENV" ]; then
    if [ ! -f "$N2_ENV/pyvenv.cfg" ] || [ ! -x "$N2_PY" ]; then
      printf '指定先は実行可能なvenvではありません: %s\nN2_ENVに新しい保存先を指定してください。\n' "$N2_ENV" >&2
      exit 1
    fi
    printf '作成済みのvenvにパッケージを導入します: %s\n' "$N2_ENV"
  else
    if [ -z "${N2_BASE_PY:-}" ]; then
      if [ ! -r "$N2_DEPENDENCIES/base-python.txt" ]; then
        printf 'Python本体の記録を読めません: %s/base-python.txt\n' "$N2_DEPENDENCIES" >&2
        exit 1
      fi
      N2_BASE_PY="$(cat "$N2_DEPENDENCIES/base-python.txt")"
    fi
    if [ ! -x "$N2_BASE_PY" ]; then
      printf 'Python本体を実行できません: %s\nN2_BASE_PYのパスと実行権限を確認してください。\n' "$N2_BASE_PY" >&2
      exit 1
    fi
    printf '新しいvenvを作成します: %s\n' "$N2_ENV"
    "$N2_BASE_PY" -m venv "$N2_ENV"
  fi
  printf '元環境のwheelから導入を開始します: %s/wheels\n' "$N2_DEPENDENCIES"
  "$N2_PY" -m pip install \
    --constraint "$N2_DEPENDENCIES/constraints-acrux.txt" \
    "$N2_DEPENDENCIES"/wheels/*.whl
  "$N2_PY" -m pip check
)
```

`N2_ENV` に有効なvenvが既にある場合は、そのvenvへパッケージの導入を再試行する。venvを作った後にpipが失敗した場合も、同じブロックを再実行できる。別の環境を新規に作るときは `N2_ENV` を新しい名前に変える。Python本体が他ユーザーの非公開ディレクトリにある場合は、管理者が用意した同じ版のPythonの絶対パスを `N2_BASE_PY` に指定する。

元環境から保存した3つのwheelを新しいvenvへ導入する。間接依存は元環境の版に制約してpipが取得する。既存ソースを直接読む `PYTHONPATH` は解除し、必要なパッケージを新環境へ導入できているか検査する。既存の `.venv` ディレクトリをコピーする操作は行わない。作成した環境では、以下のコマンドにもPoetryは不要。

## 4. 新しい環境だけで解析と変換器を検査する

新しい環境の変換器を絶対パスで指定する。これによりPATHに残った既存環境の変換器を使ってしまうことを防ぐ。

```bash
export MPLBACKEND=Agg
export MPLCONFIGDIR="$HOME/.cache/nanten2-quicklook/matplotlib"
unset PYTHONPATH
mkdir -p "$MPLCONFIGDIR"
export N2_CONVERTER="$N2_ENV/bin/necst_v4_sdfits_converter"

(
  set -e
  : "${N2_ENV:?N2_ENVが未設定です。手順3-3の保存先を設定してください。}"
  : "${N2_PY:?N2_PYが未設定です。手順3-3のPythonのパスを設定してください。}"
  : "${N2_CODE:?N2_CODEが未設定です。手順3-1のスクリプト配置先を設定してください。}"
  printf 'Python: %s\n変換器: %s\nコード: %s\n' "$N2_PY" "$N2_CONVERTER" "$N2_CODE"
  if [ ! -x "$N2_PY" ]; then
    printf 'Pythonを実行できません: %s\n手順3でvenvを作成できたか確認してください。\n' "$N2_PY" >&2
    exit 1
  fi
  if [ ! -f "$N2_CODE/check_pipeline_environment.py" ]; then
    printf '環境検査スクリプトがありません: %s/check_pipeline_environment.py\nN2_CODEを確認してください。\n' "$N2_CODE" >&2
    exit 1
  fi
  if [ ! -x "$N2_CONVERTER" ]; then
    printf '変換器を実行できません: %s\n新しいvenvに変換器コマンドが導入されているか確認してください。\n' "$N2_CONVERTER" >&2
    exit 1
  fi
  printf '環境検査を開始します。\n'
  "$N2_PY" "$N2_CODE/check_pipeline_environment.py" \
    --converter-command "$N2_CONVERTER"
)
```

全体が `status: ready` なら、解析APIと変換器CLIの起動確認は成功。rawデータを扱う確認は次の手順で行う。

変換器コマンドが存在しない場合は、手順3でtools側を含む3つのwheelの導入が完了したか確認する。`No module named necstdb` の場合も、wheel一式の導入結果を確認する。

パスや導入状態が分からない場合は、次の出力で確認する。

```bash
printf 'N2_ENV=%s\nN2_PY=%s\nN2_CODE=%s\nN2_CONVERTER=%s\n' "$N2_ENV" "$N2_PY" "$N2_CODE" "$N2_CONVERTER"
ls -l "$N2_PY" "$N2_CONVERTER" "$N2_CODE/check_pipeline_environment.py"
"$N2_PY" -m pip show sd-radio-spectral-fits sd-radio-spectral-fits-tools necstdb
```

以前の手順の `test -x "$N2_CONVERTER"` は、変換器が存在しない・実行できない場合にメッセージを出さず終了していた。現在の手順では、変数未設定・Python不在・スクリプト不在・変換器不在を明示する。

## 5. 新しい作業先で、変換計画を確認する

以下は既存のOrion KL試験を使う例。`N2_CONFIG` は配布されたconfigの実際の配置先にする。
`export N2_CONFIG=...` はファイルを作る操作ではない。観測に対応したconfigをその場所へ配置するか、既存configの絶対パスを指定する。

```bash
export N2_RAW="/mnt/HDPH-UT/data/necst_otf_20260321_201209_orion-kl"
export N2_CONFIG="$N2_CODE/12co-NANTEN2-multi_260331TO.conf"
mkdir -p "$N2_CODE/test_runs"
export N2_RUN="$(mktemp -d "$N2_CODE/test_runs/environment-check-XXXXXXXX")"

(
  set -e
  if [ ! -r "$N2_CONFIG" ]; then
    printf '観測configを読めません: %s\nconfigを配置するかN2_CONFIGを実際の場所へ変更してください。\n' "$N2_CONFIG" >&2
    exit 1
  fi
  cd "$N2_RUN"
  "$N2_PY" "$N2_CODE/nanten2_pipeline.py" "$N2_RAW" \
    --converter-config "$N2_CONFIG" \
    --converter-command "$N2_CONVERTER" \
    --plan-only
)
```

`status: ready` と対象IF・推定容量を確認する。この段階では変換・較正・マップ作成は実行しない。

計画作成では、rawのテーブル一覧・行数を調べるためにスペクトルデータを読み込む。現在の変換器の検査は全IFを対象にするため、解析対象を `--stream 2LU` に絞っても、この検査の読込み量は減らない。ディスク速度やデータ量によって待ち時間が生じる。

更新した `nanten2_sdfits_converter.py` では、工程名をstderrへ表示し、IF検査中は30秒ごとに経過時間と子プロセスのPIDを表示する。最終的な計画JSONはstdoutへ出す。

```text
[plan +0s] 変換計画を開始します。rawとconfigの場所を確認しています。
[plan +0s] rawファイルの一覧・サイズ・更新時刻を確認しています。
...
[plan +3s] raw IF検査を起動しました (PID=12345)。結果は検査完了後に取得します。
[plan +33s] raw IF検査の完了待ち: 経過 30 秒, PID=12345。全IFのrawスペクトル読込みには時間がかかる場合があります。
```

以前の版では途中の表示がなく、検査終了まで無表示だった。`Ctrl+C` の後の `Interrupted.` は利用者の中断を示す。無表示だったことだけでは、処理が固まったか、読込み待ちだったかは判断できない。調査時は、進捗表示の最後の工程と経過時間を記録する。

2026-10-25のAcrux実測では、今回のOrion KLでraw IF検査が約203秒、計画全体が205秒（3分25秒）で完了した。結果は23製品・32,768 channel、変換出力の推定90.3 GiB、安全余裕込み94.8 GiB、空き1.9 TiBで `status: ready`。3LLはconfig未定義として対象外。これは変換計画の所要時間で、実際のSDFITS変換・解析は次の手順で実行する。

## 6. 最初は1 IFで実行し、完成版を検証する

```bash
(
  set -e
  set -o pipefail
  cd "$N2_RUN"

  "$N2_PY" -u "$N2_CODE/nanten2_pipeline.py" "$N2_RAW" \
    --converter-config "$N2_CONFIG" \
    --converter-command "$N2_CONVERTER" \
    --stream 2LU \
    --velocity-range -100 120 \
    --final-fits-dir "$N2_RUN/completed" \
    2>&1 | tee "$N2_RUN/pipeline.log"

  "$N2_PY" "$N2_CODE/verify_completed_analysis.py" \
    "$N2_RUN/completed/analysis_complete.json" \
    --require-input-sdfits \
    2>&1 | tee "$N2_RUN/verification.log"
)
```

`status: verified` と出力の診断図・マップを確認する。`--velocity-range -100 120` はOrion KLの試験値なので、別天体では対象に適した範囲に変更する。

2026-10-25受領のAcruxログで、この2LU試験の完了を確認した。

- 入力SDFITSは32,768 channel・17,006行（HOT 248、ON 15,506、OFF 1,252）。手動速度範囲の処理済み製品は1,101 channel。
- 処理済みSDFITSは2LUと、同じ1 IFから作ったCOMBINEDの2製品。OTF cube・moment-0/RMSマップも各製品で作成。複数IFを組み合わせた試験は含まない。
- 完成版は `test_runs/environment-check-h5iTfnx2/completed/`。verifierは `status: verified`、登録32ファイル、SHA-256検証30ファイル、サイズ検証2ファイル、外部入力SDFITS検証1ファイル、入力欠落0件。
- 品質確認用メモ: rawの `UNKNOWN position` 11,571行が変換時に除外された。griddingでは330ピクセルのmaskと `All-NaN slice` の警告が出た。RMSは1,475ピクセルで有限値を持つ。これらのログを記録し、完成版の診断PDFとマップで内容を確認する。

完成版検証はファイルの整合性を検査する。図の科学的な解釈は、`completed/reports/` の観測レビュー、診断PDF、マップPDFを用いて確認する。

全IFを実行するときは、新しい `N2_RUN` を作り、`--stream 2LU` を外す。中間成果物は実行時のカレントディレクトリの `data_test/` に作られるため、各利用者・各実行で作業先を分ける。

## 7. 次回以降の実行

環境作成とパッケージ導入は一度でよい。次回以降は [バックグラウンド実行の手順](BACKGROUND_RUN.md) に沿って、使用する仮想環境のPythonを直接指定して起動できる。この場合、`N2_CODE` などの変数を設定し直す必要はない。

本書の手順5・6を使って前面で実行する場合は、使用する `N2_CODE`・`N2_ENV`・`N2_PY`・`N2_CONVERTER`・描画用の環境変数を設定し、新しい作業先で実行する。

`source "$N2_ENV/bin/activate"` で有効化することもできる。この手順ではPythonと変換器を絶対パスで指定しているため、有効化の操作は必須ではない。

## 8. バックグラウンドで実行する

通常の5本に `start_nanten2_pipeline_background.py` を追加すると、端末から切り離して変換・解析・完成版検証まで実行できる。初めて使う人向けの、フォルダ移動・全IFの起動・ログ確認・終了確認・停止の手順は [BACKGROUND_RUN.md](BACKGROUND_RUN.md) を参照。コマンド内にパスを直接記載しており、変数の設定は不要。

参照: [pipのconstraints](https://pip.pypa.io/en/stable/user_guide/#constraints-files)、[Python 3.11のvenv](https://docs.python.org/3.11/library/venv.html)、[pip freeze](https://pip.pypa.io/en/stable/cli/pip_freeze/)、[pipの再現可能な導入](https://pip.pypa.io/en/stable/topics/repeatable-installs/)。
