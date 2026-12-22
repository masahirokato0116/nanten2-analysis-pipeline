# Acrux に NANTEN2 パイプラインを設置する

正式版は v52。安定版の設置時は、コピー元の Kato 配下にこの版の5本と観測設定を揃える。
既存の v51 からの更新は [リリース手順](ACRUX_V52_RELEASE.md) を参照。

## 開発版 v52-pre の初回設置と試験

転送先の一時ディレクトリで統合入口の版名に `-pre` を付ける。

この作業ツリーの Mac 側の端末で `bash install_acrux_pre.sh` を実行する。
SSHでAcruxにこの版の5本と構築スクリプトを転送し、設置済み安定版の設定ファイルとPythonを用いて
`Analysis/nanten2_pipeline_pre/` に独立した環境を作る。wheel保存先は手順2と同じ。
既存の開発版があれば上書きせず停止する。通常の `--install-pre` はKato配下をコピーするため、
この版の転送には使わない。

`Setup OK` を確認後、Acruxで以下を実行する。安定版の出力と同名になるため試験ごとに新しい作業場所を使う。

```bash
(
  set -eu
  base=/home/controlteam/1p85comissioning/Analysis
  export PATH="$base/nanten2_pipeline_pre/bin:$PATH"
  cd "$(mktemp -d "$base/Kato/v52-2LU-XXXXXXXX")"
  pwd
  time nanten2-pipeline-pre /mnt/HDPH-UT/data/necst_otf_20260321_201209_orion-kl \
    --stream 2LU --velocity-range -100 120
  cat necst_otf_20260321_201209_orion-kl_pipeline/completed/reports/observation-review-summary.txt
)
```

検査ログで2LUに対応するテーブルだけが読まれること、前回の安定版と同様にRAW 32,768、
変換後1,400、処理後1,101チャンネルになることを確認する。前回の実行時間は7分37秒。
この比較にはファイルキャッシュや他の処理の影響も含む。

## 設置済みの安定版に新しいコマンド名を追加する

Acrux で旧コマンド `nanten2` を使っている場合は、次の操作で同じ起動ファイルを `nanten2-pipeline` としても使える。既存の同名ファイルは上書きしない。新規設置では新しい名前だけを作成する。

```bash
bin=/home/controlteam/1p85comissioning/Analysis/nanten2_pipeline/bin
test -x "$bin/nanten2" && ln -sT nanten2 "$bin/nanten2-pipeline"
export PATH="$bin:$PATH"
command -v nanten2-pipeline
nanten2-pipeline --check
```

## 安定版だけを通常解析用に設置する

以下は Mac のターミナルで実行する。パスワードを求められたらターミナルに入力する。構築スクリプトは SSH の標準入力で渡す。Acrux に構築用ファイルを保存する必要はない。

```bash
cd /Users/masak/Documents/nanten2-analysis-pipeline
ssh controlteam@192.168.100.50 'bash -s -- --check-stable' < setup_acrux_pair.sh
```

`Preflight OK` が出たら同じ Mac の端末で実行する。

```bash
ssh controlteam@192.168.100.50 'bash -s -- --install-stable' < setup_acrux_pair.sh
```

`Analysis/Kato/sd-analysis-nanten2-test` から次の5本と設定だけを `Analysis/nanten2_pipeline/` にコピーする。コピー元の .venv は Python 3.11 の起動に使う。新規の .venv には手順2の保存先から necstdb、sd-radio-spectral-fits、sd-radio-spectral-fits-tools の wheel と必要な依存パッケージを導入する。original_packages.txt は導入に使わない。

- `nanten2_pipeline.py`
- `nanten2_sdfits_converter.py`
- `analyze_existing_sdfits_test.py`（通常解析の本体）
- `nanten2_raw_diagnostics.py`
- `check_pipeline_environment.py`
- `12co-NANTEN2-multi_260331TO.conf`

既存の設置先があれば停止する。`Setup OK` の後、Acrux の端末で次を実行する。

```bash
export PATH="/home/controlteam/1p85comissioning/Analysis/nanten2_pipeline/bin:$PATH"
nanten2-pipeline --check
nanten2-pipeline --help
cat /home/controlteam/1p85comissioning/Analysis/nanten2_pipeline/packages.txt
```

解析時は各自の作業ディレクトリに移動する。後日同じ構成の試験版を追加する場合は Mac 側で `--install-stable` を `--install-pre` に替える。単独設置ではバックグラウンド起動と完成版の独立検証は含めない。以下の手順1〜5は両版とこれらの追加機能をまとめて初回設置する場合専用。

## 安定版と試験版を同時に新規設置する場合

共有アカウント `controlteam` で Bash を使う。初回設置担当者が手順1〜4を実施する。既存の個人環境は残す。別アカウントでの利用には、設置先までのディレクトリの通過権限と、各ファイルの読み取り・実行権限が必要になる。

## 1. Mac から構築スクリプトを転送する

手元のリポジトリで実行する。SSH の接続先は普段の指定に合わせる。ファイル転送ソフトでホームに置いてもよい。

```bash
scp setup_acrux_pair.sh controlteam@Acrux:~/
```

## 2. Acrux でコピー元を確認する

以降は Acrux 上で実行する。コピー元は Acrux の既存の配置で、Mac のファイルは自動同期されない。

```bash
bash "$HOME/setup_acrux_pair.sh"
```

Python 3.11、必要なファイル、以下の3行（旧版の1行目は `2026-10-26-parallel-if-conversion-v50`）と `Preflight OK` を確認する。

```text
2026-12-22-selected-raw-v52
2026-10-26-necstdb-raw-diagnostics-v78
2026-10-26-parallel-if-conversion-v28
```

設置先の親は `/home/controlteam/1p85comissioning/Analysis`。スクリプト冒頭の設定を実際の配置に合わせる。

- `src` は親の下の `Kato/sd-analysis-nanten2-test`。Python 7本と観測用の `12co-NANTEN2-multi_260331TO.conf` が必要。旧版ならこのコピー元の7本を現行版に揃える。別の場所に揃えた場合は `src` を変更する。
- `python` は親の下の `Kato/sd-analysis-nanten2-test/.venv/bin/python`。新しい2環境を作るための Python 3.11。導入後は各環境の Python を使う。
- `deps` は `/media/ControlTeamHDD1/1p85comissioning/Analysis/kuroyanagi/pipeline_test/environment-acrux-wheels-b5O5joO9`。移動済みならパスを修正する。再作成は [環境配布手順](ACRUX_ENVIRONMENT_SETUP.md) の手順1を参照する。間接依存の取得にはネット接続が必要な場合がある。

## 3. 両方を構築する

```bash
bash "$HOME/setup_acrux_pair.sh" --install
```

次の処理を安定版、試験版の順に行う。手作業で先にディレクトリを作る必要はない。

1. 親の下に `nanten2_pipeline` と `nanten2_pipeline_pre` を作り、それぞれの `scripts/` に7本、`config/` に設定ファイルをコピーする。
2. 各設置先で `python -m venv .venv` に相当する処理を行う。各環境の Python で `pip install --constraint` を使い、同じ3つのwheelと依存パッケージを導入する。
3. `pip check` を行い、パッケージ名と版を `packages.txt` に記録する。
4. [構築スクリプト](setup_acrux_pair.sh) の `LAUNCH` で囲んだ部分を `bin/nanten2-pipeline` または `bin/nanten2-pipeline-pre` として保存し、実行権限を付ける。起動時に自分の設置先を調べ、専用の Python と変換器、設定ファイルを指定する。呼び出し元の作業場所は変えない。
5. 各環境の検査とヘルプ表示を試し、両方のパッケージ一覧・コード・設定を比較する。

各環境で `No broken requirements found.`、環境検査の最上位で `"status": "ready"`、最後に `Setup OK` を確認する。失敗した場合は PATH 登録を保留する。既存の設置先が片方でもあると停止する。途中で失敗した場合は原因を修正し、今回新規作成した未使用のディレクトリだけを別名に退避してから再実行する。退避した仮想環境は移動先では使わない。

## 4. コマンドを登録する

まず今回の端末だけで試す。

```bash
export PATH="/home/controlteam/1p85comissioning/Analysis/nanten2_pipeline/bin:/home/controlteam/1p85comissioning/Analysis/nanten2_pipeline_pre/bin:$PATH"
type -a nanten2-pipeline nanten2-pipeline-pre
nanten2-pipeline --check
nanten2-pipeline-pre --check
```

先頭候補がそれぞれ新設した bin のコマンドで、検査の Python がそれぞれの `.venv/bin/python` になっていることを確認する。共有アカウントの利用者全員に反映してよい場合だけ、次を実行する。

```bash
line='export PATH="/home/controlteam/1p85comissioning/Analysis/nanten2_pipeline/bin:/home/controlteam/1p85comissioning/Analysis/nanten2_pipeline_pre/bin:$PATH"'
grep -Fqx "$line" ~/.bashrc || printf '\n%s\n' "$line" >> ~/.bashrc
```

再ログイン後に `type -a nanten2-pipeline nanten2-pipeline-pre` で確認する。ログイン時に .bashrc が読み込まれない場合は、端末で上の export を実行する。

## 5. Orion KL で確認する

以下は黒柳さんの作業場所の例。各自の書き込み可能な場所に変更する。実行ごとに新しい場所を作り、同じ `data_test/` への書き込みを避ける。

```bash
(
  set -eu
  base=/home/controlteam/1p85comissioning/Analysis
  raw=/mnt/HDPH-UT/data/necst_otf_20260321_201209_orion-kl
  run=$(mktemp -d "$base/kuroyanagi/pair-test-XXXXXXXX")
  echo "$run"
  for cmd in nanten2-pipeline nanten2-pipeline-pre; do
    mkdir "$run/$cmd"
    cd "$run/$cmd"
    "$cmd" "$raw" --stream 2LU --velocity-range -100 120 --plan-only
  done
)
```

計画だけでも RAW の読み込みに数分かかることがある。両方で実行可能と空き容量を確認したら、実際の変換・解析を試す。

```bash
(
  set -eu
  base=/home/controlteam/1p85comissioning/Analysis
  raw=/mnt/HDPH-UT/data/necst_otf_20260321_201209_orion-kl
  run=$(mktemp -d "$base/kuroyanagi/pair-2LU-XXXXXXXX")
  echo "$run"
  unset PYTHONPATH PYTHONHOME
  for cmd in nanten2-pipeline nanten2-pipeline-pre; do
    root="$base/nanten2_pipeline"
    if [[ "$cmd" == nanten2-pipeline-pre ]]; then root="$base/nanten2_pipeline_pre"; fi
    mkdir "$run/$cmd"
    cd "$run/$cmd"
    "$cmd" "$raw" --stream 2LU --velocity-range -100 120 --final-fits-dir "$PWD/completed"
    "$root/.venv/bin/python" "$root/scripts/verify_completed_analysis.py" \
      "$PWD/completed/analysis_complete.json" --require-input-sdfits
  done
)
```

両方の検証で `verified` を確認する。これは各成果物の整合性検査で、両版の数値の一致までは検査しない。通常実行は端末を開いたままにする。バックグラウンド実行には [専用スクリプト](BACKGROUND_RUN.md) を使い、各版の Python、scripts 内の起動ファイル、config 内の設定、個人の新規ジョブ保存先を指定する。

## 6. パッケージと Python の版を記録する

初回構築時に各設置先の `packages.txt` に仮想環境内の全パッケージ名と版を保存する。直接・間接依存、pip などの管理ツール、未使用の導入済みパッケージも含む。標準ライブラリの版は Python 本体の版で管理する。

初回構築時と次のコマンドを実行したときに、各設置先の `versions/UTC日時-識別子/` に記録を追加する。構築済みの場合は最新版の構築スクリプトだけをホームへ転送し、次を実行する。再インストールは不要。

```bash
bash "$HOME/setup_acrux_pair.sh" --record-versions
```

安定版、試験版の順に `Versions saved` と表示されたディレクトリが保存先。更新前後に実行すると以前の記録も残る。初回の一覧は上書きしない。

- `environment.txt` に記録日時（UTC）、Python の版とパス、OS 情報、統合入口・解析・変換ラッパーの版を保存する。
- `packages.txt` に各パッケージを `名前==バージョン` の形式で保存する。

次の例で各環境の最新記録を表示し、初回との差分を確認できる。

```bash
base=/home/controlteam/1p85comissioning/Analysis
for root in "$base/nanten2_pipeline" "$base/nanten2_pipeline_pre"; do
  latest=$(ls -1dt "$root"/versions/*/ | head -1)
  cat "$latest/environment.txt" "$latest/packages.txt"
  diff -u "$root/packages.txt" "$latest/packages.txt"
done
```

差分がなければ diff は何も表示しない。版の一覧は確認用。Acrux 固有の変更があるため、再構築には元の3つのwheelと constraints-acrux.txt も保管して使う。
