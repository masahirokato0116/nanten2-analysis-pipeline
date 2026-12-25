# NANTEN2 v52｜GitHubから取得してPoetryで解析する

NANTEN2の観測直後に、NECSTのRAWデータから較正済みSDFITS、診断図、OTFキューブ、積分強度・RMSマップを作成します。

**必要なもの**　Git、Python 3.11、Poetry 2.x。初回はGitHubとPyPIに接続します。Acruxへの接続は不要です。

## 1. 初回だけ環境を作る

```bash
git clone --depth 1 https://github.com/masahirokato0116/nanten2-analysis-pipeline.git ~/nanten2-v52
cd ~/nanten2-v52
poetry env use python3.11
poetry install
```

- `git clone` で、解析コードとPoetry設定を取得します。
- `poetry env use` で、このフォルダ専用のPython環境を作ります。
- `poetry install` で、`poetry.lock` に記録した版の解析ライブラリと変換器を導入します。RAW読み込み用の `necstdb` は依存条件を調整して同梱しているので、手編集は不要です。

## 2. 動作を確認する

```bash
poetry run python check_pipeline_environment.py
```

解析APIと変換器を検査します。出力の最後に **`"status": "ready"`** と表示されたら準備完了です。ここまでは観測データがなくても確認できます。

## 3. 観測データを解析する（次回からはここから）

Orion KLの2LUを解析する例です。`RAW` は観測指示書を含むRAWフォルダ、`CONF` はその観測に対応する分光計設定ファイルです。どちらも別途用意し、手元のパスに変更してください。

```bash
cd ~/nanten2-v52
RAW="$HOME/data/necst_otf_20260321_201209_orion-kl"
CONF="$HOME/config/12co-NANTEN2-multi_260331TO.conf"

poetry run python nanten2_pipeline.py "$RAW" --config "$CONF" \
  --stream 2LU --velocity-range -100 120
```

初回は `--velocity-range -100 120` を `--plan-only` に替えると、変換前に対象IFと空き容量を確認できます。全IFを解析するときは `--stream 2LU` を外します。速度範囲は天体に合わせて指定してください（単位はkm/s）。

結果は `~/nanten2-v52/<観測名>_pipeline/completed/` に保存されます。まず `reports/observation-review-summary.txt` を開き、診断図とマップを確認します。中間生成物は同じ観測フォルダの `data_test/` に残ります。同じ観測を別の条件で再解析するときは、中間生成物も含めて区別できるよう、既存の観測フォルダを先に別名で保存してください。

オプション一覧は `poetry run python nanten2_pipeline.py --help` で確認できます。

> 構築・起動を確認した環境はApple Silicon搭載Mac、Python 3.11.15、Poetry 2.2.1です。

開発者向けのテスト、計測ツール、過去の運用手順は [v52-poetry タグ](https://github.com/masahirokato0116/nanten2-analysis-pipeline/tree/v52-poetry) に保存しています。
