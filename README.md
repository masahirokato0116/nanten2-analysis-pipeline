# NANTEN2 観測クイックルック・パイプライン

このパイプラインは、詳細なサイエンス解析ではなく、NANTEN2観測直後の品質確認を目的とする。rawデータから利用可能なIFを検出し、SDFITS変換、Ta* 較正、ビーム相対応答補正、IF合成、ベースライン処理、診断図、OTF cube、moment-0/RMSマップを作る。

**手元のPCで解析する場合は、[GitHubから取得してPoetryで構築する手順](KIBELA_V52_LOCAL_SETUP.md) を参照してください。** v52の解析コードとPoetry設定をまとめたタグは `v52-poetry` です。

## 正式版 v52（2026-12-22）

統合入口は `2026-12-22-selected-raw-v52`、解析は v78、変換ラッパーは v28。
安定版は `nanten2-pipeline`、試験版は `nanten2-pipeline-pre` で起動する。

`--stream 2LU` を指定すると、RAW事前検査ではconfigから解決した2LUの物理テーブルだけを読み込む。
複数の `--stream` に対応するテーブルも1つずつ読む。未指定なら従来の全候補検査を行う。
指定されたIFの全帯域バンキャラ・TP集計、速度指定時のSDFITS切り出し、変換時の再読込みは従来どおり。
`--plan-only`、座標検査、速度指定での既存SDFITSのRAW再診断でも指定IFを適用する。
入力変更の検出用に観測全体のファイル名・サイズ・更新時刻は引き続き調べる。
ログの「RAW検査対象IF」「RAW検査で読み込んだテーブル」で実際の対象を確認できる。
[共通環境の構築](ACRUX_SHARED_SETUP.md) と [v52の検証・切り替え・復旧手順](ACRUX_V52_RELEASE.md) を参照。

### 統合入口 v51 の出力先

`nanten2-pipeline /mnt/data/orion-kl` を実行した場所に次の構成で保存する。
入力や設定ファイルの相対パスは従来どおりコマンドの実行場所から解決する。

```text
orion-kl_pipeline/
  data_test/
    fits_data/
    diagnostics/
    processed_sdfits/
    maps/
  completed/
    analysis_complete.json
    reports/
    diagnostics/
    maps/
    （完成版のSDFITS）
```

`--plan-only` は出力予定のパスを表示し、ディレクトリを作成しない。
`completed/` が存在すると通常解析は変換前に停止する。別の条件で結果を残す場合は別の作業場所から起動する。
`--overwrite-final-fits` は既存完成版を退避して置き換える。
`--skip-conversion` は観測別フォルダから再利用し、同フォルダがなく旧形式の中間生成物がある場合は旧配置を使う。
`--final-fits-dir`（別名 `--final-output-dir`）を明示した場合は従来どおり中間生成物は実行場所の
`data_test/`、完成版は指定先に保存する。バックグラウンド・計測用の専用入口は従来の配置を維持する。

v50 から更新する場合は `nanten2_pipeline.py`、`nanten2_sdfits_converter.py`、
`analyze_existing_sdfits_test.py` を必ず一緒に更新する。計測時は `profile_nanten2_pipeline.py` も更新する。

現在の改修箇所、検証結果、未着の実データは `DEVELOPMENT_STATUS.md` に記録する。
Acruxで利用者ごとの専用仮想環境を作る手順は [ACRUX_ENVIRONMENT_SETUP.md](ACRUX_ENVIRONMENT_SETUP.md) を参照。
Orion KLの全IFを試験するコマンドと確認項目は [V76_TEST.md](V76_TEST.md) を参照。
工程別の時間計測と、SDFITS変換時に速度範囲を切り出す比較実験は [PIPELINE_TIMING.md](PIPELINE_TIMING.md) を参照。
通常の変換・解析・完成版検証をバックグラウンドで実行する入口は `start_nanten2_pipeline_background.py`。初めて使う人向けに、Acrux上の具体的なパスでフォルダ移動・起動・ログ確認を行う手順を [BACKGROUND_RUN.md](BACKGROUND_RUN.md) に記載している。環境作成済みなら、変数の設定なしでこの手順から実行できる。
工程別計測を含む全チャンネル版のバックグラウンド入口は `start_full_channel_timing_background.py`。

### v77: raw TP図のエラーバーを外す

解析スクリプトv77／統合入口v46では、rawの相対TP・カウント変動量を
10秒ごとの点と太い0線で表示し、エラーバーを外す。
平均値版・中央値版の主PDFと個別IF PNGへ適用する。
各binの `mad_sigma_counts` と観測全体のばらつきはQC JSONへ引き続き保存し、
`raw_total_power_display.scatter_bars_shown` は `false` とする。
平均値・中央値の計算、凡例、0線の基準、processed図、出力ファイル名は維持する。
既存PDFは変更せず、再生成した出力へ反映する。
転送対象は `analyze_existing_sdfits_test.py` と `nanten2_pipeline.py`。
診断単独入口を使う場合は `inspect_sdfits_diagnostics.py` も更新する。
v76の成果を再利用し、較正・マップを省いてraw診断だけ試験する手順は
[V77_REPLOT.md](V77_REPLOT.md) を参照。

### v76: 較正後PDFの説明・候補表を補足PDFへ移動

解析スクリプトv76／統合入口v45では、較正後の主PDF
`*-processed-if-diagnostics.pdf` は各輝線のスペクトル・TP一覧だけにする。
先頭にあったIFごとの原因確認ヒント、IF間比較の候補表や段差表は
`*-processed-if-diagnostics-aux-review.pdf` へ移動する。
候補がない場合も「候補なし」の表は補足PDFへ置く。
両PDFを完成版 `reports/` とmanifestへ保存し、観測レビューに補足PDFのパスも記載する。
診断単独入口の `--stage processed` も同じ構成とする。
既存PDFは変更せず、次回の再実行から反映する。描画データ・QC・検出処理は維持する。
転送対象は `analyze_existing_sdfits_test.py` と `nanten2_pipeline.py`。
診断単独入口を使う場合は `inspect_sdfits_diagnostics.py` も更新する。

### v75: マップ一覧と個別詳細のPDFを分離

解析スクリプトv75／統合入口v44では、moment-0/RMSマップを次の2ファイルへ分ける。

- `*-moment0-maps-summary.pdf`: 全輝線の個別IF比較だけを収録。1ページ最大4IF、上段moment-0・下段RMSとし、輝線ごとにページ間でも共通の色スケールを使う。
- `*-moment0-maps-details.pdf`: 各輝線の個別IFとCOMBINEDを、moment-0・RMSの各1ページで収録。

8IF＋COMBINEDなら1輝線あたり一覧2ページ・詳細18ページとなる。
手動line-free指定時は `*-moment0-manual-summary.pdf`／`*-moment0-manual-details.pdf`。
両PDFを完成版の `reports/` とmanifestへ保存し、観測レビューの確認順も一覧→詳細とする。
grid debugは従来の `*-grid-debug.pdf` のみ。個別PNG・一覧PNG・FITSの内容は維持する。
既存PDFは変更せず、今後の再実行で新しいファイル名を使用する。
転送対象は `analyze_existing_sdfits_test.py` と `nanten2_pipeline.py`。

### v74: raw図のタイトル上段を1行にする

解析スクリプトv74／統合入口v43では、raw一覧の輝線名・stage・IF数を自動で折り返さず、
1行で表示する。TPの種類と `10 s mean`／`10 s median` はその下の行に残す。
指定範囲の説明がある場合は独立した行にする。1IFの文字を0.65倍にする設定は維持する。
2IFの共通輝線名など、横幅を超える場合だけ全体タイトルを縮小して1行に収める。
既存PDFには、新しい出力先で再生成すると反映される。
転送対象は `analyze_existing_sdfits_test.py` と `nanten2_pipeline.py`。
診断単独入口を使う場合は `inspect_sdfits_diagnostics.py` も更新する。

### v73: 1IFのraw図だけ文字を0.65倍にする

解析スクリプトv73／統合入口v42では、1IFだけのraw一覧の文字を一律0.65倍にする。
全体タイトル44→28.6 pt、IF名36→23.4 ptとし、軸ラベル・目盛り・凡例・指数表記・
上側の補助軸にも同じ倍率を適用する。個別IFのraw PNGも1IF図として0.65倍にする。
全帯域バンキャラ、相対TP、カウント変動量、raw指定範囲図に適用する。
複数IFのraw一覧とprocessed図は従来の文字サイズを使用する。
図の寸法、データ点、太い0線、統計・解析処理は維持する。
既存出力は自動更新されないため、新しい出力先で再実行する。
転送対象は `analyze_existing_sdfits_test.py` と `nanten2_pipeline.py`。
診断単独入口を使う場合は `inspect_sdfits_diagnostics.py` も更新する。

### v72: processed診断の全IFを各輝線1ページへ集約

解析スクリプトv72／統合入口v41では、processed診断の最大2IF/ページの制限を外す。
各輝線の全IFとCOMBINEDを最大3列で並べ、各IFの平均スペクトルとTP時系列を上下に配置する。
8IF＋COMBINEDの一覧は5ページから1ページになる。全4輝線が揃う場合は一覧4ページに、
従来のレビュー図表ページを加えた構成になる。`page 1/1` の表記は付けない。
線・散布点・候補帯は引き続き150 dpiで画像化し、文字・軸はベクターで保持する。
スペクトルは全channel、processed時系列は全dumpを描画し、10秒平均は適用しない。
raw図・個別IF PNG・QC統計・スプリアス処理・出力ファイル名は従来どおり。
既存の図は削除しない。新しい完成版出力先で再実行する。
転送対象は `analyze_existing_sdfits_test.py` と `nanten2_pipeline.py`。
診断単独入口を使う場合は `inspect_sdfits_diagnostics.py` も更新する。

### v71: 13CO/C18Oのraw図を共通化

解析スクリプトv71／統合入口v40では、13COとC18Oの全帯域rawバンキャラ・
相対TP・カウント変動量を `13CO/C18O(1-0)` の共通図として保存する。
中央値版・平均値版の両PDFで重複ページを省き、全4輝線が揃う場合は各12→9ページになる。
個別IF PNGの共通名は `*-raw-precalibration-13CO_C18O_1-0-<IF>-*.png`。
同じIFは1組（5枚）だけ出力し、片方の輝線にしかないIFも共通図へ含める。
片方の輝線だけを入力した場合は、その輝線名の図を作る。
共通IFの描画値・周波数軸・有効dumpが異なる場合は、差を隠さず従来の輝線別図へ戻す。
QC JSONは両輝線・元SDFITSごとの記録を保ち、`raw_plot_groups` に共通図の対応を追加する。
静止周波数が異なるため、速度軸付きの任意範囲図・補助診断・processed図は輝線別とする。
既存の図は削除しない。新しい完成版出力先で再実行する。
転送対象は `analyze_existing_sdfits_test.py` と `nanten2_pipeline.py`。
診断単独入口を使う場合は `inspect_sdfits_diagnostics.py` も更新する。
1LU・2LU・2LLで4輝線を試験してから全IFへ広げる手順は [V71_TEST.md](V71_TEST.md) を参照。

### v70: 10秒中央値版・平均値版を別ファイルで保存

解析スクリプトv70／統合入口v39では、raw TP図を10秒ごとの点に集約し、
中央値版と平均値版を追加オプションなしで両方保存する。
通常raw診断PDFは次の2ファイルになり、それぞれ各輝線につき
全帯域バンキャラ・相対TP・カウント変動量の3ページを収録する。

- `*-raw-precalibration-if-diagnostics-10s-median.pdf`
- `*-raw-precalibration-if-diagnostics-10s-mean.pdf`

個別IFのPNGは `*-bandpass.png` に加え、
`*-total-power-10s-{median,mean}.png` と
`*-total-power-count-deviation-10s-{median,mean}.png` を作る（計5枚/IF）。
平均値は有効dumpの単純平均。両版とも0線は各modeの観測全体の中央値とし、
相対TPはそこからの変化率、カウント変動量は差を示す。
縦棒は同じ10秒区間の1.4826 MADを各点の上下に表示し、平均の誤差や標準偏差ではない。
1点だけの区間も描画するが縦棒は付けない。全dumpの散布点は主図に重ねない。
全体タイトルは `relative total power | 10 s mean` のように図種と統計量を同じ行にし、
MADの表記を省く。全IFの0線を濃いグレー・2.5 ptの実線にする。
QC JSONには従来の統計に加えて各binの `mean_counts` と表示方法を保存する。
両PDFと全PNGを完成版へ同梱し、補助診断PDF・指定範囲図・processed診断は従来どおり。
13COとC18Oは同じlower-sideband IFを使うため、全帯域raw図・TP図は重複するが、
輝線別の記録は保持する。速度範囲図・処理後の図は輝線ごとに異なる。
既存の図は削除しない。新しい完成版出力先で再実行する。
転送対象は `analyze_existing_sdfits_test.py` と `nanten2_pipeline.py`。
診断単独入口を使う環境では `inspect_sdfits_diagnostics.py` も更新する。

### v69: raw診断を各輝線3ページへ戻す

解析スクリプトv69／統合入口v38では、通常raw診断PDFの全帯域バンキャラ・相対TP・
TPカウント変動量を、各輝線につきそれぞれ1ページへまとめる。
各ページにその輝線の全IFを最大3列で配置し、4輝線が揃う場合は計12ページとする。
raw一覧の全体タイトルは44 pt（従来22 ptの2倍）とし、長いタイトルは折り返す。
診断一覧の縦軸タイトルは各段の左端だけに表示し、目盛りの数値は全IFで表示する。
rawの各小図のタイトルは `2LL` のようにIF名だけを36 ptで表示する。
relative total power／total-power count deviationと統計の説明は全体タイトルに1回だけ表示する。
raw指定範囲PDFも各輝線1ページとする。
v68の150 dpiでの描画画像化を維持し、processedの最大2IF/ページとraw補助PDFは従来どおり。
転送対象は `analyze_existing_sdfits_test.py` と `nanten2_pipeline.py`。

### v68: 診断PDFの表示を軽量化

解析スクリプトv68／統合入口v37では、raw・processed・raw指定範囲の診断PDFを
1ページ最大2IFへ分割する。rawの各図は最大16.5×8.5 inch、processedは
最大16.5×11.7 inchとし、ページ番号を付ける。COMBINEDも通常の1製品として数える。
線・散布点・候補帯だけを150 dpiで画像化し、文字・軸・表はベクターで保持する。
raw補助PDFの候補時系列にも同じ保存処理を適用する。
全channel・全dumpを描画に渡し、解析値・QC統計・個別IF PNG・出力ファイル名は維持する。
非常に拡大したときのデータ図形の解像度は150 dpiとなる。
既存PDFは自動更新されないため、新しい完成版出力先で再実行する。
転送対象は `analyze_existing_sdfits_test.py` と `nanten2_pipeline.py`。

### v67: TP変動量をカウントで表示

従来の絶対TP図を、各mode（HOT/ON/OFF）の観測全体の中央値からの差
`TP(t) - median(TP_mode)` に変更した。0は各modeの通常レベル、正負は増減カウントを示す。
全dumpと10秒bin中央値を同じ基準で表示し、binのばらつきは1.4826 MADのカウント値で示す。
図名は `*-total-power-count-deviation.png`、縦軸は `Change from each mode median [raw counts]`。
相対TP（%）と併用し、凡例とQC JSONには元のカウント中央値を保持する。
通常raw PDFは全帯域バンキャラ・相対TP・TP変動量の3種類、補助図表は別PDF。
転送対象は解析スクリプトv67と統合入口v36。旧絶対TP図は削除しないため、新しい出力先で再実行する。

### v66: raw補助診断の分離

通常のraw診断PDFは、輝線ごとの全帯域バンキャラ・相対TP・カウント図のみ（v67で中央値からの差へ変更）。
原因確認ヒント、IF間/同一IF内HOT–OFF同時段差表、異常候補表、
HOT/OFF専用時系列、候補チャンネル時系列はすべて
`*-raw-precalibration-if-diagnostics-aux-review.pdf` にまとめる。
完成版では `reports/` に同梱する。候補なしも候補表で明示する。
QC JSONの検出結果、processed PDF、指定範囲raw PDFは変更しない。
以下の旧説明にあるraw PDF先頭の診断図表は、この補助PDFを指す。
転送対象は解析スクリプトv66と統合入口v35。旧v65の補助PDFは削除しないため、再実行は新しい出力先を推奨。

### v64: 全IFマップのページ分割

moment0/RMSの一覧はPNG・PDFとも1ページ最大4IF（上段moment0、下段RMS）にし、文字を拡大した。PNGは `*-all-if-moment0-rms-summary-page01.png` のようにページ番号付きで保存する。色範囲はページ間でも輝線ごとに共通。カラーバーは各段に分離し、K km/sとKを明記する。診断図タイトルのFLAGROWは非表示とし、件数はQC JSONへ保持する。転送対象は解析スクリプトv64と統合入口v33。再実行時は新しい完成版出力ディレクトリを指定する。

### 2026-09-30: トータルパワー診断（解析v63 / 統合入口v32）

v63ではバンキャラ、相対トータルパワー（%）、絶対トータルパワーを別PNG・PDFページへ分離した。v67ではカウント図を全channelの生カウント和から各mode中央値を引いた変動量へ変更した。相対値は同じ差を中央値基準の%で示す。元の各dumpを残し、10秒ごとの中央値と1.4826 MADを重ね、観測全体の代表変動率もmode別に表示する。元のカウント統計はQC JSONの `raw_total_power` に保存する。FLAGROW行・非有限channelを含む行は除外する。

転送ファイル、実行コマンド、統計の定義は [ACRUX_V63_TEST.md](ACRUX_V63_TEST.md) を参照。フラグ数0の調査には独立した読み取り専用の `inspect_flag_counts.py` を使用する。

## 標準の実行方法

実行に必須のスクリプトは `nanten2_pipeline.py`、`nanten2_sdfits_converter.py`、`analyze_existing_sdfits_test.py` の3本。同じディレクトリへ配置する。`nanten2_sdfits_converter.py` は、指定したrawディレクトリと観測configを使うNANTEN2用の変換ラッパーで、Orion KL以外の天体にも使用できる。試用環境には `check_pipeline_environment.py` と `verify_completed_analysis.py` も配置し、実行前後の確認に使う。

変換器と `sd-radio-spectral-fits`、NumPy、pandas、Astropy、Matplotlibを使えるPython環境で実行する。既定では実行ディレクトリの `12co-NANTEN2-multi_260331TO.conf` を変換configとして使う。

```bash
poetry run python nanten2_pipeline.py /path/to/necst-raw
```

このソースディレクトリ自体には、非公開・観測所側パッケージのバージョンを推測した `pyproject.toml` を置いていない。元の解析環境を有効化済みなら、次のように直接実行してよい。

```bash
python nanten2_pipeline.py /path/to/necst-raw
```

変換器の起動は既定の `--converter-runner auto` で、現在のPATHにある `necst_v4_sdfits_converter` を最初に使う。見つからない場合だけ、実行ディレクトリまたは親ディレクトリに `pyproject.toml` があるPoetry projectを使う。どちらもなければraw検査より前に停止する。明示的に限定する場合は `--converter-runner path` または `--converter-runner poetry` を指定する。

変換器がentry pointとして未インストールでも、変換器を起動できるPython環境とmoduleが分かっている場合は、複数要素のprefixを `--converter-command` で明示できる。値はshellへ渡さず `shlex` 規則で分割するため、`python -m ...` をそのまま安全に指定できる。venvの `bin/python` がsymlinkでもリンク先へ置換せず、そのvenvのsite-packagesを保つ。

```bash
PYTHONPATH=/path/to/nercst:/path/to/sd-radio-spectral-fits/src:/path/to/sd-radio-spectral-fits/src/tools \
python nanten2_pipeline.py /path/to/necst-raw \
  --converter-command '/path/to/converter-venv/bin/python -m necst.necst_v4_sdfits_converter'
```

観測データなしで環境だけを検査するには次を使う。必要Python moduleの配置・version、解析ライブラリの全API signature、変換器の実際の `--help` 起動を検査し、JSONで結果を表示する。不足があれば終了コード2になる。

```bash
python check_pipeline_environment.py
python check_pipeline_environment.py --analysis-only
python check_pipeline_environment.py \
  --converter-command '/path/to/converter-venv/bin/python -m necst.necst_v4_sdfits_converter'
```

大容量のfull-channel変換を始める前に、対象rawだけを読み取って変換計画を確認できる。`--plan-only` は変換器CLIの起動可否とraw spectral tableを検査し、対象IF・輝線、raw行数、full/configそれぞれの実効channel数、製品別と合計の推定容量、出力先の空き容量、既存出力の有無をschema 2の単一JSON文書で表示する。rawの相対パス・サイズ・更新時刻fingerprintも含め、計画作成中にrawまたはconfigが変わった場合は安定した入力での再実行を要求する。SDFITS、出力ディレクトリ、変換run manifest、解析成果物は作らない。`status=ready` のとき終了コード0、容量不足または対象製品なしのとき2になる。

```bash
python nanten2_pipeline.py /path/to/necst-raw \
  --converter-config /path/to/observation.conf \
  --converter-command '/path/to/converter-venv/bin/python -m necst.necst_v4_sdfits_converter' \
  --plan-only
```

configの縮小帯域を比較する場合は `--converter-channel-mode config` も加える。変換だけの入口 `nanten2_sdfits_converter.py` でも同じ `--plan-only` を使用できる。統合入口のplanでは解析を開始しないため、速度範囲、line-free、スプリア、完成版公開などの解析オプションとの同時指定は拒否する。

計画作成でもIF一覧・行数の検査にrawスペクトルの読込みが必要となる。工程名と、IF検査中30秒ごとの経過時間・子プロセスPIDはstderrへ表示し、最終的な単一JSON文書はstdoutへ出力する。`--stream` を指定しても事前のIF検査自体は全streamを対象とする。

既定値では、raw→SDFITS変換で各IFの `frequency_axis.nchan` 全channelを保持する。config内に `channel_slice_spec` があっても、変換器CLIへ `--channel-slice [0,nchan)` を明示して上書きし、固定の速度sliceは使わない。出力容量はraw tableの実行数と実効channel数からfull/config両モードで変換前に見積り、5%または1 GiBの大きい方を安全余裕として空き容量が足りなければ開始しない。各FITS生成後は `DATA` 列の実channel数を再計数し、full modeではconfigの `nchan`、config modeでは `channel_slice_spec` から求めた整数channel数と一致しなければ、そのファイルを解析へ渡さない。実channel数は変換run manifestにも保存し、`--skip-conversion` で再利用するときに現在のSDFITSから再計数して照合する。

変換器は完成名へ直接書かず、同じ出力ディレクトリの一意な隠しstaging名へ全対象IFを変換する。channel・座標・観測地点provenanceを製品ごとに検証し、バッチ終了時にraw fingerprintとconfig SHA-256が開始時から変わっていないことを確認した後だけ、各stagingを完成名へ原子的に置換する。途中失敗、検証失敗、raw/config変更時は今回のstaging FITSとstaging converter manifestを削除し、同名の既存完成SDFITSは保持する。formal converterが地点探索用に作る `config.toml` / `*.obs` は、元TOMLとbyte単位で同一の派生コピーだけraw fingerprintから除外し、内容が異なれば変更として検出する。SDFITS出力先をrawディレクトリ内へ置く構成は拒否する。

formal converterがSDFITSごとに出力する `*.fits.config_manifest.json` もstagingから完成名へ移し、SDFITS HISTORY内の参照先を完成パスへ更新する。統合変換run manifestと完成版provenanceの両方でこの原本を追跡する。

容量制限のためconfigの狭い `channel_slice_spec` を意図的に使う場合だけ、次の明示モードを使う。この場合は観測輝線とline-free候補に必要な帯域がconfig slice内にあることを事前に確認する。

```bash
python nanten2_pipeline.py /path/to/necst-raw \
  --converter-channel-mode config
```

SDFITS変換後の解析速度帯域とline-free channelは別途自動決定し、スプリアは検出情報を残すが値を補間しない `flag` モードで処理する。rawにないIFと0行のIFは自動的にスキップされる。

raw-precalibrationのバンキャラはemission検出結果で切らず、変換済みSDFITSに入っている分光計の全チャンネルを常に表示する。全帯域バンキャラは下側をChannel、上側をFrequency [GHz]とする。バンキャラとトータルパワーは個別IF PNGでもline summary PDFでも別図・別ページに分け、raw図の軸ラベル・目盛り・凡例・タイトルは従来のおよそ2倍にする。同じ全帯域図を残したまま、確認したい範囲だけを別PNG/PDFにも出す場合は、LSRK速度または周波数のどちらか一方を指定する。指定範囲版は下側にFrequency [GHz]、上側にLSRK velocity [km/s]を表示する。この指定はraw診断の表示だけに使い、解析本体の `--velocity-range` や自動emission検出には影響しない。

```bash
python nanten2_pipeline.py /path/to/necst-raw \
  --raw-diagnostic-velocity-range -100 120

python nanten2_pipeline.py /path/to/necst-raw \
  --raw-diagnostic-frequency-range 115.20 115.34
```

自動速度帯域は、広帯域の較正済みON平均スペクトル上で候補ごとの極性を決め、その極性で6 sigma以上が連続する実チャンネル数を評価する。5 channel未満の候補は、検出窓の見かけ幅やピーク強度にかかわらず狭い固定チャンネルartifactとして除外する。残った候補の優先度は `peak * sqrt(significant_run)` で決めるため、幅を持つ天体線を単一チャンネルスパイクより優先できる。候補がartifactしかない場合は誤った広帯域処理を続行せず停止するので、診断図を確認して `--velocity-range` を明示する。幅を持つ複数の強い同極性候補が広帯域内に離れて存在する場合、それらが別天体速度成分か装置由来かを汎用的に自動判定する方法は未確立であるため、現時点では実行ログと診断図を確認して手動速度範囲を使う。

統合実行では、「その実行で変換・座標検査に成功したSDFITS」の絶対パスだけを解析本体へ渡す。同じ観測ディレクトリ名の古いFITSが出力先に残っていても、今回欠測したIFとして誤って読まない。変換したIFが0件の場合は、解析を始めずにエラーにする。

座標QCの後、較正・マップ作成を始める前に、現在のパイプラインが使う `sd-radio-spectral-fits` の較正、速度再グリッド、行ベースライン、VFRAME計算、Scantable結合、OTF gridding、3次元line-free推定、map baseline、quicklookの各APIと必要keywordをsignature検査する。ライブラリ世代が合わなければ、長時間処理の途中ではなく開始前に停止する。`--coordinate-qc-only` ではこの解析API検査を必要としない。

`convert_orikl.py` も互換エントリとして同じ統合パイプラインへ委譲する。新規運用では `nanten2_pipeline.py` を使う。

## ベースライン処理の固定方針

現行 `sd-radio-spectral-fits` 1.4.3の正式なmanual/auto仕様に合わせ、次の意味で呼び出す。

- `--line-free-range` 指定時は `linefree_mode='manual'` とし、指定窓だけを厳密なline-freeとして使う。auto maskとのORにはしない。
- 省略時は `mask_kind='voxel_3d'`、`auto_method='local_3d_poly'` で自動検出し、信号を得られない場合だけglobal 1Dへフォールバックする。
- `lf3d_detect_spatial_fwhm_arcsec` は最終目標beamではなく、detection cubeへ追加するGaussian kernelのFWHMとして扱う。現在は各輝線のbeam FWHM相当のkernelを指定する。
- detectionの速度方向5 channel指定はbinningではなくboxcar smoothingであり、最終fitはunsmoothed cubeへ行う。
- 最終baselineは低次多項式、selective robust、voxel QRを使い、ripple項は現状 `False` とする。強い定在波を確認した場合は自動検出へ暗黙に任せず、safe windowと周波数候補を診断してから有効化する。

## 任意SDFITSの異常IF診断

議事録で挙がった13CO/C18O IF 2・IF 4の調査など、変換済みSDFITSだけを受け取った場合は `inspect_sdfits_diagnostics.py` を使う。この入口はrawディレクトリ、観測指示書、変換manifest、所定のファイル名を要求せず、較正・ベースライン・マップ作成も行わない。指定したSDFITSのHOT/ON/OFF平均、1dump時系列、IF間スペクトル比較、急変・二群候補、候補チャンネル時系列だけを生成する。

```bash
python inspect_sdfits_diagnostics.py \
  --input '13CO(1-0)' 2LL /path/to/13co-2LL.fits \
  --input '13CO(1-0)' 2RL /path/to/13co-2RL.fits \
  --input '13CO(1-0)' 4LL /path/to/13co-4LL.fits \
  --input '13CO(1-0)' 4RL /path/to/13co-4RL.fits \
  --input 'C18O(1-0)' 2LL /path/to/c18o-2LL.fits \
  --input 'C18O(1-0)' 2RL /path/to/c18o-2RL.fits \
  --input 'C18O(1-0)' 4LL /path/to/c18o-4LL.fits \
  --input 'C18O(1-0)' 4RL /path/to/c18o-4RL.fits \
  --observation-name orion-kl-if2-if4
```

変換器が作る標準名のSDFITSが同じディレクトリ直下に揃っている場合は、
23本を個別に列挙せず自動発見できる。13CO/C18OのIF2・IF4だけを選ぶ例は
次のとおり。

```bash
python inspect_sdfits_diagnostics.py \
  --discover-directory data_test/fits_data \
  --line '13CO(1-0)' \
  --line 'C18O(1-0)' \
  --stream 2LL \
  --stream 2RL \
  --stream 4LL \
  --stream 4RL \
  --observation-name orion-kl-if2-if4
```

自動発見は `<観測名>-<IF>.fits` を13CO、
`<観測名>-<IF>_C18O.fits` をC18Oとして対応付ける。指定した輝線・IF以外と
無関係なファイルは読み込まない。同じ輝線・IFが複数ある場合、または抽出後の
観測名prefixが揃わない場合は、別観測の混入を避けるため診断開始前に停止する。
探索対象は指定ディレクトリの直下だけで、サブディレクトリは再帰探索しない。

`--input LINE STREAM SDFITS` は複数回指定できる。輝線名は `12CO(2-1)`、`12CO(1-0)`、`13CO(1-0)`、`C18O(1-0)` のいずれかを正確に指定する。raw SDFITSの既定stageは `raw-precalibration` で、処理済みSDFITSなら `--stage processed` を指定する。解析開始前に、FITS内のbinary tableを順に調べてスペクトル `DATA` 列を持つ表だけをSDFITSとして採用する。`PROVSTEP` などの来歴表だけを持つ格子化済み画像キューブを渡した場合は、画像キューブまたは解析成果物の可能性を示して停止し、出力ディレクトリを作らない。成果物は既定で `data_test/standalone_diagnostics/<観測名>-<stage>/` に一時生成後まとめて公開し、同名の既存結果は上書きしない。schema 4の `*-diagnostic-run.json` には入力ごとの輝線・IF・絶対パス・行数・`DATA` channel数・サイズ・更新時刻に加え、実測 `rest_frequency_hz`、`fdnum`、`ifnum`、`plnum`、`polariza`、`stream_identity_status` を保存する。生成したPDF・PNG・QC JSONについては相対パス・サイズ・SHA-256を保存する。

明示入力、自動発見、統合解析、run manifest再検証では、SDFITSの `RESTFREQ` または `RESTFRQ` を指定輝線の基準値（12CO(2-1): 230.5380000 GHz、12CO(1-0): 115.2712018 GHz、13CO(1-0): 110.2013540 GHz、C18O(1-0): 109.7821734 GHz）と照合する。古い変換器の丸めを許容するため差が5 MHz以内なら受理し、それを超える誤ラベル、または静止周波数を確認できないSDFITSは重い診断・解析を始める前に停止する。特に同じlower-sideband rawから作る13COとC18Oの取り違えを防ぐ。

同じ4入口では、現行multi-stream converterが行ごとに保存する `FDNUM`、`IFNUM`、`PLNUM`、`POLARIZA` も指定IFと照合する。`<beam><polarization><sideband>` というIF名に対し、beam番号を `FDNUM`、U/Lを `IFNUM=0/1`、L/R偏波を `PLNUM=1/0` および `POLARIZA=LL/RR` として検査する。値が指定IFと違う場合や、1ファイル内に複数のstream識別値が混在する場合は開始前に停止する。legacy単一stream converterの既定値 `FDNUM/IFNUM/PLNUM=0/0/0`、`POLARIZA=XX` は既存データ互換のため受理するが、この旧形式からIF名自体を証明することはできない。IF間原因比較には現行multi-stream metadataを持つSDFITSを優先する。

診断結果を移動・共有した後は、run manifestを指定して入力SDFITSと全成果物を再検証できる。入力は行数・`DATA` channel数・サイズ・更新時刻と物理identity metadata、成果物はサイズ・SHA-256、QC JSONは完了状態・analyzer revision・輝線/IF/元パス/channel数の対応まで検査する。不一致や欠落があれば終了コード2になる。新規runはschema 4で保存し、既存成果物の確認用にschema 3/2も引き続き検証できる。

```bash
python inspect_sdfits_diagnostics.py \
  --verify-run data_test/standalone_diagnostics/orion-kl-if2-if4-raw-precalibration/orion-kl-if2-if4-raw-precalibration-diagnostic-run.json
```

## 必要な場合だけ指定するオプション

速度範囲とline-free範囲を手動で与える例は次のとおり。line-free範囲は複数回指定できる。指定範囲が選択したどの輝線のSDFITS共通帯域からも外れる場合、長時間処理の前にエラーにする。

```bash
poetry run python nanten2_pipeline.py /path/to/necst-raw \
  --velocity-range -100 120 \
  --line-free-range -100 -50 \
  --line-free-range 70 120
```

Orion KL 12CO(1-0) 2LUの実機確認では、広帯域の固定チャンネル異常を避ける手動範囲として `--velocity-range -100 120` を使用し、1101 channel、Orion KL線約8.5--9 K、正常なOriKL位置・RMS map・OTF scan構造を確認した。この手動指定経路と既存の1LUスプリアス処理は、上記の自動候補フィルタとは独立している。

別観測期のspectrometer configは、ファイル名を既定名へ変更せず明示的に選ぶ。

```bash
poetry run python nanten2_pipeline.py /path/to/necst-raw \
  --converter-config /path/to/observation.conf
```

相対パスは実行ディレクトリ基準で解決する。選択したconfigの絶対パス・ファイル名・サイズ・ナノ秒精度更新時刻・SHA-256を変換manifestへ記録する。

スプリア処理は次の3モード。

- `--spur-mode off`: 参照形状QC、不良dumpフラグ、1LU狭帯域補間を行わない。処理の影響を受けない確認用。
- `--spur-mode flag`:異常行をフラグし、1LUの候補チャンネルをSDFITS historyと診断図に残すが、候補のスペクトル値は補間しない。観測QCの標準。
- `--spur-mode repair`: `flag` に加え、既知の1LU狭帯域負ディップのみ線形補間する。

ビーム相対応答比は、既定では2026年3月Orion KLで手動測定した内蔵値を使う。別観測期の測定値を使う場合は [beam_scale.example.json](/Users/masak/Documents/nanten2-analysis-pipeline/beam_scale.example.json) を複製し、`source` とL/R偏波のbeam 2--5を更新して指定する。

```bash
poetry run python nanten2_pipeline.py /path/to/necst-raw \
  --beam-scale-config /path/to/beam_scale.json
```

設定はschema version 1、基準beam 2、L/R両偏波、beam 2--5を過不足なく要求する。全係数は正の有限値、基準beam 2は1.0でなければならない。不明なキーも誤記として開始前に拒否する。指定した係数は、自動速度帯域探索の参照IFと全IFの本較正に同じものを使う。

特定IFだけの確認、または変換済みSDFITSの再解析には次を使う。

```bash
poetry run python nanten2_pipeline.py /path/to/necst-raw --stream 1LU
poetry run python nanten2_pipeline.py /path/to/necst-raw --skip-conversion
```

`--skip-conversion` は、対応する `*-conversion-run.json` を読み、rawの絶対パス、raw配下の相対パス・サイズ・更新時刻によるmetadata fingerprint、変換器リビジョン、変換configの絶対パス・metadata・SHA-256、選択IF、SDFITSファイル名、行数、`DATA` channel数、サイズ、更新時刻を検査したファイルだけを再利用する。新規schema 8はschema 7の実測 `channel_count` に加え、converterが生成したconfig manifestがある場合は、その絶対パス・サイズ・更新時刻・SHA-256を製品ごとに保存・再検証する。再利用時はファイル名規約、物理identity、今回指定のspectral mode、現在のSDFITSから再計数したchannel数も照合する。schema 7/6/5/4の読み込み互換は維持するが、変換器revisionが異なる旧manifestは再変換を促して拒否する。外部configで変換したrunを再利用するときは、同じ `--converter-config` も指定する。config sliceで作ったrunは `--converter-channel-mode config` も再度明示する。rawの大容量本文は再ハッシュせず、通常のファイル追加・削除・差し替えを検出する。manifestを作っていない従来データを意図的に走査する場合に限り、混入リスクを理解した上で次を使う。

```bash
poetry run python nanten2_pipeline.py /path/to/necst-raw \
  --skip-conversion --allow-unmanifested-sdfits
```

## 標準出力

統合入口 v51 では、通常実行で出力指定を省略すると、実行場所に `<観測名>_pipeline/` を作る。
以下の一覧の `data_test/` はその中にあり、完成版の `data_test/final_sdfits/<observation>/` は
`<観測名>_pipeline/completed/` に読み替える。詳細は冒頭の出力例を参照。

- `data_test/fits_data/`: 既定でconfigの `frequency_axis.nchan` 全channelを保持する変換直後SDFITS。削除しない。全対象のstaging検証と入力安定性確認が成功した後だけ完成名へ公開する。
- `data_test/fits_data/*.fits.config_manifest.json`: formal converterが実際に解決した設定原本・取得元のmanifest。対応SDFITS HISTORY、変換run manifest、完成版provenanceから追跡する。
- `data_test/fits_data/*-conversion-run.json`: 今回のraw絶対パスとmetadata fingerprint、変換configの絶対パス・metadata・SHA-256、converter runner方針と明示コマンド（指定時）、全channel/config sliceの変換mode、選択IF、変換器リビジョン、実際に変換・検査できたSDFITSの輝線・IF、絶対パス、行数、`DATA` channel数、サイズ、ナノ秒精度更新時刻、実測静止周波数、4つのstream識別値と検証状態、converter config manifestのmetadata・SHA-256（生成時）。
- `data_test/final_sdfits/<observation>/reports/observation-review-summary.txt`: 完成版で最初に確認する人向け索引。raw較正前と処理後の候補mode数、フラグ行数、スプリア候補・補間数、RMSマップ数、要確認の輝線・IF、PDFの推奨確認順に加え、両stageの輝線・IF別 `DATA` channel数をまとめる。
- `data_test/final_sdfits/<observation>/reports/observation-review-summary.json`: 上記の機械可読schema 2。raw/processed stageごとにchannel数の最小・最大・一様性と輝線・IF別実数を保存する。rawだけの候補、処理後も残る候補、処理後だけの候補も分離し、候補理由と原因確認ヒントの件数を保持する。rawと処理後のchannel数差は速度再格子化で正常に生じ得るためprovenanceとして提示し、自動合否には使わない。`no_screening_candidate_detected` は設定閾値を超えた候補がないという意味だけである。
- `data_test/diagnostics/*-raw-precalibration-if-diagnostics-10s-{median,mean}.pdf`: 較正前の全帯域バンキャラ・相対TP・カウント変動量を各輝線それぞれ1ページにまとめた2ファイル。各PDFは中央値版／平均値版で、バンキャラは共通。TPは10秒区間の代表点をエラーバーなしで表示し、0はHOT/ON/OFFそれぞれの観測全体の中央値を示す。バンキャラの横軸は下側Channel・上側Frequency [GHz]、縦軸は `raw detector units`。rawの候補印・候補帯は表示しない。ばらつきの統計値・FLAGROW件数はQC JSONへ保存する。
- `data_test/diagnostics/*-raw-precalibration-if-diagnostics-aux-review.pdf`: 原因確認ヒント、IF比較の候補表、HOT/OFF同時段差表・専用時系列、候補チャンネルのdump時系列を収録する補助診断。
- `data_test/diagnostics/*-raw-precalibration-*-bandpass.png` / `*-total-power-10s-{median,mean}.png` / `*-total-power-count-deviation-10s-{median,mean}.png`: 個別IFのrawバンキャラと2種類のTPを分けたPNG（計5枚/IF）。
- `data_test/diagnostics/*-raw-precalibration-{velocity,frequency}-range-*`: `--raw-diagnostic-velocity-range` または `--raw-diagnostic-frequency-range` 指定時だけ作る別ファイルの拡大バンキャラPNG/PDF。全帯域raw図は置き換えず必ず残す。速度指定は各SDFITSのWCSと行 `VFRAME` を使ってLSRKチャンネルへ変換し、縦軸は指定範囲内のHOT/ON/OFF値だけから再調整する。
- `data_test/diagnostics/*-processed-if-diagnostics.pdf`: 較正・ベースライン処理後のスペクトル・TP一覧。全IF＋COMBINEDを各輝線1ページに収録し、文字だけの説明・候補表は入れない。スプリア候補は橙、補間済みは赤の背景で表示する。1LU候補は検出時（補間前）の重み付きON平均値も黒い×で重ね、処理後スペクトルと同じ図で比較できる。
- `data_test/diagnostics/*-processed-if-diagnostics-aux-review.pdf`: 較正後のIFごとの原因確認ヒント、IF間比較の候補表・段差表を収録する補足PDF。主PDFとともに完成版 `reports/` へ保存する。
- `data_test/diagnostics/*-diagnostic-qc.json`: 較正前と処理後の各IFについて、元SDFITS絶対パス・サイズ・ナノ秒更新時刻、全行数、`DATA` channel数、FLAGROW数・比率、スプリア候補・補間チャンネル、HOT/ON/OFFごとの行数、経過時間範囲、積分値と平均スペクトルの最小・5%点・中央値・95%点・最大・MAD換算σ・正負比率を保存する。完成版公開前にraw/processedそれぞれの輝線・IF・元パス集合を今回のSDFITS集合と完全一致させ、ファイルmetadataを再照合してからSDFITSを開き、行数・channel数・物理identityを検査する。大容量FITS本文全体の再ハッシュは行わない。`spur_candidate_before_after` には1LU候補ごとの検出時値、最終ON平均値、差分、実際に補間したかを保存する。`cross_if_comparison` には、同一輝線の他IFスペクトルを対象IFの実際の速度／周波数座標へ線形補間してから比較し、残差RMS、最大残差チャンネルとその座標、robust σ、HOT/OFF積分値時系列のMAD変動率を保存する。HOT/OFFについては、時刻順の最大段差と分布を2群に分けたときの群間ギャップも記録し、基準出力の急変や二峰性を確認候補にする。`reference_step_coincidences` は各modeの正の時刻差から求めた中央dump間隔の1.5倍を段差時刻の許容幅とし、同一輝線・同一HOT/OFF modeの2 IF以上で全許容区間に共通部分があるイベントだけを保存する。各イベントには解析対象IF数、検出割合、IFごとのbeam番号・偏波・sideband、トポロジー分類も保存する。解析対象IFの75%以上かつ複数beam・両偏波なら受信機全体系、複数beam・片偏波なら偏波共通系、単一beam・両偏波ならbeam共通系の確認候補とする。代表時刻、IF間の時刻差、許容幅、検出割合、トポロジー、対象IFはPDF先頭部のIF間同時段差表にも出力する。`cross_mode_step_coincidences` は同じ許容幅を使い、同一輝線・同一IF内のHOT段差とOFF段差の許容区間が重なる場合だけを保存し、代表時刻、HOT–OFF時刻差、共通区間幅、mode別段差時刻を専用PDF表へ出力する。`cause_hint_summaries` は候補を輝線・IF単位にまとめ、ON/HOT/OFFの候補mode、mode別ピークチャンネル、判定根拠を保持したまま、受信機全体系・偏波共通系・beam共通系、IF間同時段差、IF単独段差、HOT–OFF同時段差、HOT–OFF別時刻段差、段差以外の共通HOT/OFF変動、OFF・大気系、HOT経路、複数mode共通チャンネル、ON固有スペクトルなどの「次に確認すべき系統」を提示する。これは物理原因や合否を自動決定するものではなく、PDF先頭のcause-screening guidanceページと後続の元時系列を人が照合するための案内である。raw診断では各IFを帯域内の中央絶対レベルで割って正常な乗算利得差を除き、処理後診断ではビーム補正後の絶対強度を保って比較する。単にチャンネル数が同じだけのIFを直接比較しない。閾値を超えた項目は確認候補として列挙するが、自動合否判定には使わない。
- `data_test/diagnostics/*.png`: IFごとの詳細図。rawはバンキャラとトータルパワーを別PNGにし、processedは1枚の上下段を維持する。全帯域rawバンキャラはChannelと周波数、raw指定範囲版とprocessedスペクトルは周波数と速度を併記する。
- `data_test/processed_sdfits/`: 個別IFと合成IFの処理中SDFITS。
- `data_test/maps/*-moment0-*.png`: 個別IFと合成IFのmoment-0マップ。
- `data_test/maps/*-rms-*.png`: 実際のベースラインフィットで使ったline-free maskだけから計算した画素ごとのRMS。OTF FITSにも `RMS` と `RMS_NCHAN` extensionを保存する。
- `data_test/maps/*-all-if-moment0-rms-summary-page01.png` 等: 各輝線の個別IFを、上段moment-0・下段RMSとして最大4IFずつ配置した比較図。ページ間でも輝線ごとに共通のrobustカラースケールを使い、合成マップは混ぜない。
- `data_test/maps/*-moment0-maps-summary.pdf`: 全輝線の全IF比較ページだけをまとめた一覧PDF。手動line-free指定時は `*-moment0-manual-summary.pdf`。
- `data_test/maps/*-moment0-maps-details.pdf`: 各輝線の個別IFとCOMBINEDのmoment-0/RMS詳細PDF。手動line-free指定時は `*-moment0-manual-details.pdf`。両PDFを完成版の `reports/` にも保存する。
- `data_test/final_sdfits/<observation>/`: 全工程が成功したときだけ原子的に公開される完成版。ルートの処理済みSDFITSに加え、`reports/` に診断PDF・QC JSON（指定時はraw範囲拡大PDFも含む）、`reports/provenance/` に統合実行で使った変換manifest、spectrometer config、各入力SDFITSのconverter config manifest、外部ビーム係数を指定した場合は `reports/beam-scale/` にそのJSON、`diagnostics/raw/` と `diagnostics/processed/` に個別IF PNG、`maps/` にOTF FITS・moment-0・RMS・scan-region PNG、`maps/summaries/` に全IF比較図を保存する。OTF cubeもコピーするため、完成版公開には十分な空き容量が必要。公開前に重複を除いた成果物合計サイズと空き容量を比較し、コピー量の5%または1 GiBの大きい方を安全余裕として確保できなければ開始しない。
- `data_test/final_sdfits/<observation>/analysis_complete.json`: schema 1の完成版manifest。実際に読んだ入力SDFITSについて輝線・IF・絶対パス・行数・channel数・静止周波数・stream identity・サイズ・更新時刻を記録し、公開した処理済みSDFITSについても解析作業域の元パス・行数・channel数・完成ファイル名を保存する。加えて解析速度、raw診断の任意速度／周波数表示範囲、line-free、スプリア、ビーム係数の出典・全値・設定SHA-256の実行ポリシー、観測QC要約、完成版全成果物のbundle inventoryを記録する。64 MiB以下の成果物はSHA-256、これを超えるものはサイズを保存し、処理済みSDFITSはサイズに加えてFITS内部の輝線・stream・行数・channel数を再検証する。外部設定やQCとSDFITSの対応が解析開始後に変わった場合は公開を中止する。コピー途中で不足、名前衝突、I/Oエラーが起きた場合、既存完成版は置き換えない。

完成版を移動・共有した後は、manifestの親ディレクトリをbundle rootとして全成果物を再検証できる。通常は完成版外の変換直後SDFITSが残っていれば再検証し、別計算機への共有などで存在しなければ `unavailable` として報告する。完成版内の処理済みSDFITS、診断、マップ、設定原本、観測レビュー、raw/processed QCの対応は常に検証する。

```bash
python verify_completed_analysis.py \
  data_test/final_sdfits/<observation>/analysis_complete.json
```

元の変換直後SDFITSも必須にする場合は次を使う。

```bash
python verify_completed_analysis.py \
  data_test/final_sdfits/<observation>/analysis_complete.json \
  --require-input-sdfits
```

既定ではbundle inventoryにない非hiddenファイルも混入として拒否する。共有先で追加した補助資料を意図的に残す場合だけ `--allow-extra-files` を指定する。hiddenファイルは検証対象外とする。大容量成果物の本文全体は再ハッシュしないため、64 MiB超の非SDFITS成果物はサイズ検査となる。

## 検証

実データを読まないCLI・範囲検査の回帰テストは次で実行できる。

```bash
poetry run python -m unittest -v test_pipeline_options.py
poetry run python -m py_compile *.py
```

実データでは、最初に `--stream 1LU` または `--stream 2LU` で短時間確認する。変換済みSDFITSを使う専用ラッパーは現行解析の必要機能を起動時に検査し、通常の完成版を上書きしない安定名の出力先を使う。

```bash
python analyze_existing_sdfits_1LU_test.py /path/to/necst-raw
python analyze_existing_sdfits_2LU_test.py /path/to/necst-raw
```

1LUは `data_test_1LU_quick/`、2LUは `data_test_2LU_quick/` へ出力する。1LUラッパーは既知狭帯域ディップの前後比較用に `repair` を既定とし、2LUラッパーは通常の `flag` 方針を使う。確認項目は次のとおり。

1. raw診断にHOT・ON・OFFの時間変化が表示される。
2. raw診断ではFLAGROWだけを表示し、spur candidate/repaired件数・×印・橙/赤の帯は表示しない。processed診断では`flag`の候補チャンネルを橙で表示するが、データ値は補間しない。
3. moment-0とRMSのPNGが同数作られ、OTF FITSに `RMS` / `RMS_NCHAN` がある。
4. 手動line-free指定時、行ベースラインと3次元マップの両方が同じ範囲を使う。
5. `analysis_complete.json` の `run_options` が実行引数と一致する。
6. 外部ビーム係数を指定した場合、manifestの係数・SHA-256と `reports/beam-scale/` の設定原本が一致する。
7. 統合実行では `reports/provenance/` の変換manifestとspectrometer configが揃い、`published_input_provenance` のSHA-256と一致する。
8. 各輝線の `all-if-moment0-rms-summary-page01.png` 等で個別IFが同じカラースケールになり、完成manifestの `published_map_summaries` から開ける。一覧PDFと詳細PDFは `published_reports` の `map_summary_pdf`／`map_diagnostics_pdf` から開ける。
9. raw/processed QC JSONの `cross_if_comparison.candidates` で、候補IF・HOT/ON/OFFモード・最大残差チャンネル・候補理由を確認できる。
10. 1LUの `repair` 実行時は診断図の黒い×と処理後ON平均を比較し、QC JSONの `spur_candidate_before_after` で同じチャンネルの数値差を確認できる。
11. raw診断の時系列はHOT/ON/OFFが各モードの中央値付近で重なり、絶対出力の違いに隠れず相対変動を比較できる。
12. raw診断PDFで、クロスIFスクリーニングが拾ったピークチャンネルの1dump時系列と、タイトルの速度／周波数座標をHOT/ON/OFF別に確認できる。
13. 完成版の `reports/observation-review-summary.txt` を最初に開き、rawだけ・処理後にも残る・処理後だけの候補、raw/processedの輝線・IF別channel数、RMSマップ完備状態から後続PDFの確認順を決める。
14. `analysis_complete.json` の `input_sdfits` と `products` で、QCに使ったraw/processed SDFITSの輝線・IF・行数・channel数が完成公開時にも一致していることを確認する。
15. 完成版を移動・共有した後は `verify_completed_analysis.py` を実行し、status `verified`、bundle file数、SHA-256検証数、size-only数、外部入力SDFITSのverified/unavailable数を確認する。

13COの異常IF、C18O IF 2/4の2群の時間変化については、raw診断PDFでHOT・ON・OFFを切り分け、必要に応じて受信機・観測データ側の詳細調査へ引き継ぐ。
