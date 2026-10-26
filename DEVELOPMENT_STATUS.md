# 開発状況

更新日: 2026-10-25

## 現在の改修箇所

バックグラウンド実行の案内を初めて使う人向けに更新。
`BACKGROUND_RUN.md` は環境変数の設定をなくし、Acruxの具体的なパスで
フォルダ移動・ファイル確認・起動・ログ/終了結果確認・停止を順に実行できる形にした。
仮想環境作成済みの前提、各パスの用途、別利用者・別観測での変更箇所、
複数行入力の方法、再接続時の操作、2LU試験の完全なコマンドも記載。
起動スクリプトの表示を日本語にし、終了結果を確認するコマンドを追加した。
検証: バックグラウンド実行の既存7テスト成功。手順書のシェル例11個の構文と、
全IF・2LUの起動例2個の引数を実際のパーサで確認した。

通常パイプライン用の `start_nanten2_pipeline_background.py` を追加。
現在のPython/venvを保って新しいセッションへ切り離し、raw変換・解析後に完成版検証を自動実行する。
起動時にraw/config/変換器を確認し、新規ジョブ配下へwork・completed・ログ・PID・起動JSON・
状態JSON・終了JSONを分離して保存する。変換器未指定時は同じvenvのbin内を優先する。
管理プロセスへのSIGTERM/SIGINTは実行中の子プロセス群にも伝え、interruptedを保存する。
パイプライン失敗時はverifierを実行せず、verifier失敗時もcompleteにはしない。
模擬パイプラインを実プロセスとして起動し、端末切離し・stdin閉鎖・ログ・終了結果・
検証失敗・子孫プロセス停止・既存ジョブ保護を確認。関連4モジュール31/31テスト成功。
通常実行用の追加配布ファイルは起動スクリプト1本。手順は `BACKGROUND_RUN.md`。
Acruxでの実観測データのバックグラウンド実行は未実施。

2026-10-25受領ログ: 新規Acrux venvでOrion KLの12CO(1-0) 2LU試験が全工程完了。
全32,768 channelのraw変換後SDFITSは17,006行（ON 15,506、HOT 248、OFF 1,252）。
手動速度範囲 -100..120 km/sで1,101 channelへ再格子化し、Ta*較正・ビーム補正・
自動line-free/行baseline・raw/processed診断・OTF cube/moment-0/RMS・完成版保存が成功した。
2LUと1 IF由来COMBINEDの2製品。verifierはverified、bundle 32ファイル、SHA-256 30、
size-only 2、外部入力SDFITS 1件検証・欠落0。保存先は
`/media/ControlTeamHDD1/1p85comissioning/Analysis/kuroyanagi/pipeline_test/test_runs/environment-check-h5iTfnx2/completed`。
品質レビューの未確認点: UNKNOWN position 11,571行の変換時除外、330ピクセルのmask警告、
All-NaN警告。RMS有限ピクセルは1,475。図の目視評価・複数IF合成・他輝線・全IF試験は未実施。

plan-onlyの無表示待ちを調査。raw IF一覧・行数の取得は変換器の全stream時刻診断を呼び、
変換器はスペクトル本体を読んでから結果JSONを返すため、容量計画でも長い読込みが生じ得る。
`nanten2_sdfits_converter.py` に工程名のstderr表示、IF検査中30秒ごとの経過秒・子PID表示を追加。
通常変換の事前IF検査にも同じ待ち表示を使う。計画JSONは引き続きstdoutへ単独出力する。
中断時は検査用子プロセスを終了・回収する。科学処理・計画schema・revisionは維持。
実子プロセスでの分割JSON・大きなstderr・中断回収と、plan-onlyの非破壊性・stdout JSONを検証。
関連4モジュール147/147テスト成功。2026-10-25受領のAcruxログで、
rawファイル179個の一覧は0秒、変換器起動後2秒からIF検査、205秒にIF検査・計画が完了した。
30秒ごとの経過秒・PID表示が機能し、計画はready。23製品・各32,768 channel、
推定90.3 GiB、安全余裕込み94.8 GiB、空き1.9 TiB、3LLはconfig未定義のため対象外。
新環境でのraw変換・較正・マップ作成は、上記の2LU試験で完了を確認した。

Acruxの新規環境構築ログから、全量freezeのVCS再取得では元環境の実体を再現できないことを確認。
公開コミットのneclib/Astropyとnecstdb/NumPy・pandasの依存条件が衝突する一方、
元環境のnecstdbはNumPy 2系・pandas 2.2.2以上3未満へ更新済みで、元環境のpip checkは成功した。
`export_acrux_wheels.py` を追加し、necstdb・解析ライブラリ・toolsの実体をwheelへ保存する。
通常のpure-Python導入は実ファイルとmetadataを保存し、editable導入は元ソースをコピーしてbuildする。
版・依存条件・console entry pointが元環境と一致することを確認し、provenanceとconstraintsを出力する。
新環境は3つのwheelだけを明示導入し、間接依存の版は元環境のconstraintsで指定する。
手順書をこの方式へ更新。通常導入の再パッケージ化、editableソースのwheel作成をローカルで確認した。
2026-10-25受領ログ: Acruxで3パッケージのwheel書出し・元metadataとの照合に成功。
`environment-acrux-wheels-b5O5joO9` から新規venv `/home/controlteam/.venvs/nanten2-quicklook` へ導入した。
Python 3.11.4、sd-radio-spectral-fits 1.4.4、necstdb 0.2.9、tools 0.2.1、
NumPy 2.4.4、pandas 2.3.3、Astropy 7.2.0、Matplotlib 3.10.9を確認。
pip checkは成功、解析API22件は互換、新venv内の変換器CLI起動も成功し、環境検査はready。
新環境でのraw変換・較正・マップ作成・完成版検証は、続く2LU試験で成功した。

Acruxで各利用者が専用venvを作る手順を `ACRUX_ENVIRONMENT_SETUP.md` に追加。
テスト担当者がAcruxの依存情報・Python本体のパス・パッケージ取得元を保存し、
利用者は同じPythonで新環境を作り、通常インストールしたパッケージと新環境の変換器を検査する。
変換計画、Orion KLの1 IF試験、完成版検証までを記載し、READMEからリンクした。
シェル6ブロック・埋込みPythonの構文と、依存情報の書出し処理をローカルで検証した。
手順準備時はAcrux未実行。その後の受領ログで、wheel一式の取得・新環境構築・2LU実データ試験の成功を確認した。

変換ラッパーを `nanten2_sdfits_converter.py` へ改名。
統合入口・環境検査のimport、変換ラッパー自身の案内、手順書のファイル名を更新した。
READMEに配布時の必須3本と確認用2本を明記した。変換処理・CLI引数・revisionは維持する。
検証: 統合入口・変換・工程計測・速度切り出し・バックグラウンド起動の関連144テストが成功。
必須3本だけを一時ディレクトリへ配置し、統合入口と変換単独入口の `--help` 起動を確認した。
全トップレベルPythonの構文検査、解析依存API22件の互換性検査も成功。実データ変換は未実行。

全チャンネル時間計測のバックグラウンド入口 `start_full_channel_timing_background.py` を追加。
同じPython環境の計測プロセスを新しいセッションで起動し、stdinを閉じてrun.logへ出力する。
ログ・PID・起動JSONはジョブ直下、解析・計測結果は新しいwork配下へ保存する。
raw/config/変換器のパスを起動前に解決し、全channel変換を明示する。既存ジョブは拒否。
実際の短い模擬プロセスで独立session・ログ・PIDを確認し、関連24テストが成功。
本番rawはこのMacにないため、実測ジョブは解析機で上記入口から起動する。

時間計測v2: `profile_nanten2_pipeline.py` を工程別のみの集計へ変更。
全IF・全輝線を合算し、較正・速度再格子化・ダンプbaseline・IF結合・gridding・
cube baseline・RMS・診断・保存を重複なしで配賦する。timing JSONはschema 2。
解析v77／統合入口v46を実行時に呼び出し、revisionと実行条件を記録する。
新しい `profile_nanten2_pipeline_velocity_slice.py` は変換器の `--vlsrk-kms-slice` を使う。
元configからchannel sliceだけを除いたコピーを作り、HISTORYの速度指定・最初のON・
切り出し幅とDATA channel数を検査する。通常の変換staging・座標・入力安定性検査は維持。
新規・空の作業先を必須とし、変換manifestも別schemaで通常の全帯域再利用と区別する。
手順と全帯域／速度切り出しの比較コマンドは `PIPELINE_TIMING.md`。
工程計測と速度切り出しの専用テスト20件が成功。既存を含む関連5モジュール154/154成功。
実環境の依存API22件も互換で、計測フック欠落なし・工程合計と全体時間の一致を確認。
実観測の計測は解析機で行う。

v77 / unified v46 / standalone v14: raw TPのエラーバーを外す。
相対TP・カウント変動量の平均値版・中央値版を10秒ごとの点と太い0線で表示する。
主PDF・個別IF PNGの両方へ適用。MADの計算・QC保存、凡例・基準中央値・processedは維持する。
QCの `raw_total_power_display.scatter_bars_shown` に `false` を記録する。
既存の出力は保持し、新しい出力へ再生成して反映する。
検証: 関連4モジュールの145/145テストが成功。両統計量・両単位で点の座標と0線を
確認し、エラーバーがなくてもQCに `mad_sigma_counts` が残ることを確認した。
実データv76の保存済み10秒統計から、8IFの4図（各2,680点）と1IFの相対TP（335点）を
新規PDF・PNGへ描画し、全点の座標一致とエラーバーなしを検査して目視確認した。
元のQCは未変更。元dumpの再解析は行っていない。
v76の変換済みSDFITSからraw診断だけを再生成する実機手順を `V77_REPLOT.md` に追加。
既存の診断単独入口を使い、変換・較正・baseline・IF合成・マップを省く。
受領来歴のv76作業先（23製品）を使い、診断run manifestで新規出力を検証する。
この入口ではraw SDFITS読込みとraw診断統計は再計算する。実データ実行はAcruxで行う。

v76 / unified v45 / standalone v13: processed診断の文字中心の説明・候補表を
`*-processed-if-diagnostics-aux-review.pdf` へ移動する。
主PDF `*-processed-if-diagnostics.pdf` は各輝線の全IF＋COMBINEDの
スペクトル・TP一覧だけとする。原因確認ヒント、IF比較候補、段差表は補足へ集約。
候補なしの表も補足へ置く。描画データ・個別PNG・QC・候補検出・rawの構成は維持する。
補足PDFを完成版reports・manifest・観測レビューへ含め、欠落時は完成版公開を拒否する。
診断単独入口のprocessedでも両PDFを要求し、原子的公開前に確認する。
既存の完成版・過去の出力は変更せず、再実行で新構成を適用する。
検証: 関連4モジュールの145/145テストが成功。候補あり・候補なしのprocessed主PDFが
図のみとなること、候補ありの原因ヒント・候補表とQC候補が補足側へ保持されることを確認。
補足PDFの完成版コピー・bundle検証・欠落時の公開拒否、診断単独入口の原子的公開も確認した。
保存済みOriKL v67の6ページPDFは主図4ページ・補足2ページへ別名で分割。
各ページのテキスト保持と元PDFのSHA-256不変を検査し、全ページを描画して目視確認済み。
実観測データ全体の再処理は未実施。

v76の全IF実機試験手順を `V76_TEST.md` に追加。前回と同じOrion KL・手動速度範囲・
flagモードで、IF指定を外して新しい作業先へ全変換・解析し、完成版verifierまで実行する。
最新版のPDF分離、1IF文字サイズ、raw共通化も確認項目に含める。
手順準備時に関連145/145テストを再実行して成功。Macの解析APIは互換だが、
raw入力と変換器CLIがないため、実データ試験はユーザーの解析機で実行する。

v75 / unified v44: moment-0/RMSマップ一覧と個別詳細を別PDFへ分離する。
通常は `*-moment0-maps-summary.pdf` と `*-moment0-maps-details.pdf`、
手動line-free指定時は `*-moment0-manual-summary.pdf` と `*-moment0-manual-details.pdf`。
一覧は全輝線の個別IF比較のみ（最大4IF/ページ）、詳細は各IFとCOMBINEDの
moment-0/RMS各1ページとする。8IF＋COMBINEDなら一覧2ページ・詳細18ページ/輝線。
両PDFを完成版reports・manifestへ保存し、一覧PDFの欠落・同一ファイル指定は公開前に拒否する。
観測レビューの確認順を一覧→詳細へ更新。grid debugは従来の単一PDFを維持。
個別PNG・一覧PNG・FITS・色スケールは維持し、過去の出力は変更しない。
検証: 関連4モジュールの143/143テストが成功。通常・手動line-free・grid debugの
ページ振り分け、COMBINEDの詳細への収録、両PDFの完成版コピーとbundle検証を確認した。
保存済みOriKL v67の59ページPDFも一覧7ページ・詳細52ページへ別名で分割し、
全ページのテキスト保持と元PDFのSHA-256不変を検査。全ページを描画して目視確認済み。
実観測データ全体の再処理は未実施。

v74 / unified v43: raw一覧タイトルの輝線名・stage・IF数を1行にまとめ、
自動折り返しを外す。TP図種と10秒統計量は次の行、指定範囲の説明は独立した行にする。
1IFの0.65倍、IF名や軸・processedの文字サイズ、描画値は維持する。
横幅を超える場合だけ全体タイトルを縮小する（2IFの長い共通輝線名も1行に収める）。
検証: 関連4モジュールの141/141テストが成功。1IF・2IF・8IFのPDFを描画して確認した。

v73 / unified v42: 1IFのraw一覧と個別IF PNGの文字だけを一律0.65倍にする。
全体タイトル44→28.6 pt、IF名36→23.4 pt。軸ラベル・目盛り・凡例・指数表記・
上側の補助軸も縮小し、描画時に追加される目盛りにも縮小サイズを引き継ぐ。
全帯域・TP・raw指定範囲に適用。複数IF一覧・processed・ページ寸法・データ・線幅は維持。
既存のv71出力は変更せず、今後の再実行で適用する。
検証: 関連4モジュールの141/141テストが成功。1IFのタイトル・凡例・目盛り・
補助軸・指数表記と、後から追加される目盛りへの適用、複数IF・processedの維持を確認。
合成データのバンキャラ・相対TP・カウント図をPDFへ保存して目視確認し、PDF内の
フォントが1IFで28.6/23.4 pt、8IFで44/36 ptであることも検査した。

v72 / unified v41: processed診断の最大2IF/ページ制限を廃止する。
全IF＋COMBINEDを各輝線1ページ、最大3列に配置し、各IFのスペクトル・TPを上下に並べる。
8IF＋COMBINEDは5→1ページ。1ページのみの一覧にpage番号は付けない。
150 dpiでの描画部分の画像化、文字・軸のベクター保持は維持する。
processedの全channel・全dump、QC・検出処理、個別IF PNG、raw図の構成は維持する。
過去の5ページ版ダミー図を残し、同一データで1ページ版を別ファイルへ生成して確認する。
検証: `test_total_power_statistics test_diagnostic_pdf test_pipeline_options test_profile_nanten2_pipeline`
が141/141成功。9製品の全channel・全dumpが1ページに入ることを確認した。
同一の8IF＋COMBINED合成データで5→1ページ、PDFサイズ689,741→667,904 bytes。
過去の図とPDFのSHA-256を照合し、未変更を確認した。新PDFを72 dpiで描画して目視確認済み。
参考測定では先頭ページのPNG描画が0.356→1.175秒。ページ面積が増えるため単ページの描画は
増えるが、これはローカルPopplerの測定であり、デスクトップPDFビューアの起動時間ではない。
実観測データ全体の再処理は未実施。

v71 / unified v40: 13CO/C18Oの全帯域rawバンキャラ・TPを共通化する。
両輝線を入力した場合、主PDFの共通タイトルを `13CO/C18O(1-0)`、
PNGのline labelを `13CO_C18O_1-0` とする。中央値・平均値の両版に適用。
同じIFは一度だけ描画し、片方だけのIFも落とさずに含める。
全4輝線が揃う場合は各PDFを12→9ページへ削減する。
片方の輝線だけの場合は従来の輝線名を維持。描画配列・軸・FLAGROW件数が
異なるIFがあれば、その観測の両輝線は別図とし、差を隠さない。
QC・IF間比較・来歴は元の両輝線を保持し、QC JSONの `raw_plot_groups` で図の対応を記録する。
速度軸付き任意範囲図・補助診断・processed図は輝線別。既存の出力図は削除しない。
検証: `test_total_power_statistics test_diagnostic_pdf test_pipeline_options test_profile_nanten2_pipeline`
が141/141成功。共通PNG・両PDFの9ページ出力、両輝線のQC保持、欠測IF・片輝線入力、
描画値が異なる場合の別図出力、processed非共通化を確認。合成8IFの共通PDFも描画確認済み。
実観測データ全体の再処理は未実施。

v70 / unified v39: raw TPの10秒中央値版・平均値版を常時別ファイルで保存する。
通常raw PDFは `*-if-diagnostics-10s-median.pdf` と `*-if-diagnostics-10s-mean.pdf`。
各PDFに各輝線のバンキャラ・相対TP・カウント変動量を各1ページ、計3ページ収録する。
raw PNGはバンキャラ1枚＋2統計量×TP2種類の計5枚/IF。全dumpの点は主図から外す。
平均値は有効dumpの単純平均。0線・規格化の基準は両版とも各modeの観測全体の中央値。
縦棒の1.4826 MADは維持し、1点binも点だけ表示する。全IFの0線を濃い実線2.5 ptとする。
タイトルは図種と `10 s median` / `10 s mean` を同じ行にし、MADの文字は省く。
QC JSONへbinの `mean_counts` と表示定義を追加。完成版reports・manifest・QC要約へ平均値PDFも含める。
診断単独入口も両PDFを保存し、原子的公開前に平均値PDFの存在を検査する。
旧図・既存完成版は削除せず、新しい出力先で再生成する。
13CO/C18Oのraw全帯域・TP図は共通IFデータのため重複するが、今回は輝線別出力を維持する。
検証: `test_total_power_statistics test_diagnostic_pdf test_pipeline_options test_profile_nanten2_pipeline`
が138/138成功。短時間のスパイクに対する平均・中央値の差、無効dump除外、1点bin、
%・カウント表示、両PDF/PNG/QC JSON生成、平均値PDFの完成版へのコピーを確認した。
過去QCを参考にした同一の合成データで1IF・8IFの両PDFと個別IF PNGを描画確認した。
実観測データ全体の再処理は未実施。

v69 / unified v38: 通常raw診断PDFは各輝線につき、バンキャラ・相対TP・
カウント変動量の各1ページ（計3ページ）へ戻す。全IFを最大3列で配置し、
4輝線が揃う場合は計12ページ。raw指定範囲PDFも各輝線1ページへ戻す。
raw一覧の全体タイトルは22→44 ptへ拡大し、長いタイトルは折り返す。
診断一覧の共通縦軸タイトルは各段の左端だけに表示し、全IFの目盛り数値は維持する。
rawの小図タイトルはIF名だけに短縮して36 ptへ拡大。図の種類と全dump・10秒中央値・MADの説明は
全体タイトルにまとめて1回だけ表示する。
v68の描画部分の150 dpi画像化は維持する。processedの最大2IF/ページと
raw補助PDFの構成は維持する。

v68 / unified v37: 診断PDFの線・散布点・候補帯だけを150 dpiで画像化。
文字・軸・表はベクターで保持し、全channel・全dumpとQC統計を維持する。
raw・processed・raw指定範囲の診断一覧は最大2IF/ページへ分割し、
ページサイズを最大16.5×8.5 inch（raw）／16.5×11.7 inch（processed）に抑える。
raw補助PDFの時系列も画像化する。PDF保存後は描画属性を復元し、個別IF PNGを維持。
既存PDF・完成版bundleの書き換えは行わず、新しい出力先で再生成する。

v67 / unified v36: カウントTP図を各modeの観測全体の中央値からの差へ変更。
全dump・10秒binの中央値を同じ基準で描画し、ばらつきはカウント単位の1.4826 MAD。
0基準線と `Change from each mode median [raw counts]` を表示し、PNGを
`*-total-power-count-deviation.png` へ改名。凡例とQCには元の中央値を保持する。

v66 / unified v35: raw通常PDFはバンキャラ・相対TP・カウント図のみ（v67で中央値差へ変更）。
原因ヒント、同時段差表2種、候補表、HOT/OFF専用時系列、候補チャンネル時系列を
`*-if-diagnostics-aux-review.pdf` に統合し、完成版reportsへ同梱する。
検出・QC・processed PDF・指定範囲PDFは維持。旧補助PDFの原本は削除しない。

v64実機FB: 診断PNG/PDFタイトルのFLAGROWを非表示化（QC JSON・行除外は維持）。moment0/RMS一覧を1ページ最大4IFへ分割し、PNGを `*-summary-page01.png` 等で出力。全ページで輝線ごとに同じ色スケールを使用し、ラベル・目盛りを拡大、カラーバーへ単位を追加。従来の複数段にまたがるカラーバー重なりを解消した。受領したreports/summaries原本は変更していない。

9月17日議事録の時間安定性診断を実装。v63で追加した全channelのカウント和の図は、v67で各mode中央値からの差へ変更した。相対図も同じ差を中央値基準の%で示す。全ダンプを残し、10秒binの中央値±1.4826 MADを併記する。観測全体の代表変動率もmode別に1.4826 MAD / |中央値| × 100で表示し、QC JSONへ統計を保存する。平均の誤差ではない。行FLAGROWと欠損channelを含むdumpはカウント統計から除外する。

フラグ数0は独立した `inspect_flag_counts.py` で調査可能。コード上、追加post-QC検出は1LU限定・負極性・幅1–2channelであり、flagモードは履歴記録のみでFLAGROWを立てない。また表示は履歴未記録を0として扱う。Acruxの当該FITS未取得のため、個別観測の原因は未確定。実機試験手順は `ACRUX_V63_TEST.md`。

実機FBを反映し、raw-precalibrationバンキャラとトータルパワーを別図・別ページへ拡大した。全帯域バンキャラは下側にChannel、上側にFrequencyを併記し、任意範囲版の縦軸は表示範囲内の値から再調整する。

- unified entry revision: `2026-10-15-raw-tp-without-errorbars-v46`
- converter wrapper revision: `2026-08-15-atomic-conversion-batch-v24`
- analyzer revision: `2026-10-15-raw-tp-without-errorbars-v77`
- standalone entry revision: `2026-10-15-raw-tp-without-errorbars-v14`
- completed bundle verifier revision: `2026-08-15-completed-bundle-verifier-v1`
- 自動信号候補ごとに、候補極性で6 sigma以上となる最大連続runを計数する。5 channel未満は狭い固定チャンネルartifactとしてログ付きで除外し、残る候補のscoreを `peak * sqrt(significant_run)` とする。
- 狭いartifactしか残らない場合は安全に停止し、手動 `--velocity-range` を要求する。手動速度範囲と、較正後・負極性・幅1--2 channelを対象にする既存1LUスプリアス検出の挙動は変更していない。
- 幅を持つ遠隔候補を最強候補からの距離だけで除外する案は、他天体の実在速度成分を失う危険があるため採用しない。複数の強い離隔候補を安全に識別する方法は未解決であり、現状は手動 `--velocity-range` を使う。
- per-IF PNGとline summary PDFのタイトルではraw/processedともFLAGROWを非表示とする。rawはspur candidate/repaired件数、候補値の×印、候補・補間済みチャンネルの橙/赤の帯も表示しない。processedはspur表示を維持する。
- raw-precalibrationバンキャラの主図はemission検出を行わず、SDFITS内のchannel 0から最終channelまでを表示する。横軸下側をChannel、上側をFrequency [GHz]とする。任意範囲版は下側をFrequency [GHz]、上側を行WCS/`VFRAME`由来のLSRK velocity [km/s]とする。
- `--raw-diagnostic-velocity-range MIN MAX` と `--raw-diagnostic-frequency-range MIN MAX` を排他オプションとして追加した。主図の全帯域表示は残し、指定範囲だけのper-IF PNGとline summary PDFを別名で生成する。速度指定は行WCSと `VFRAME` を使うLSRK軸へ変換し、解析用 `--velocity-range` と自動emission検出は変更しない。
- rawのper-IF PNGは `*-bandpass.png` と `*-total-power.png` に分割し、line summary PDFでも各1ページへ分離した。raw図のタイトル・軸ラベル・目盛り・凡例は従来のおよそ2倍にした。
- 任意速度／周波数範囲の拡大バンキャラは、全帯域の縦軸を引き継がず、指定範囲に含まれるHOT/ON/OFF値の最小・最大へ6%余白を加えて縦軸を決める。
- processedスペクトルとraw任意範囲版は、ChannelではなくLSRK velocity [km/s]とFrequency [GHz]を併記する。rawでLSRK補正情報を作れないlegacy入力だけは、警告付きで未補正radio velocityへフォールバックする。
- 統合入口と変換単体入口に `--plan-only` を追加した。変換器CLIの起動検査とraw spectral table inspectionだけを行い、SDFITS、出力ディレクトリ、変換manifest、解析成果物を作らず、計画全体を単一JSON文書で返す。
- 計画JSONは対象輝線・IF・raw table・行数・full channel数・実効出力channel数・製品別/合計推定容量・既存出力の有無・空き容量・安全余裕・実行可否を保持する。容量不足と変換可能製品なしは終了コード2にする。
- config modeの `channel_slice_spec` は開閉端を含めて整数channel数へ変換し、slice未指定streamはfull `nchan` として計算する。標準TOML parserとPython 3.10用fallbackの両経路を検証する。
- 変換後のSDFITS `DATA` channel数は、full modeでは `frequency_axis.nchan`、config modeでは上記の実効slice幅と照合し、不一致なら解析へ渡さない。
- 統合入口のplanでは速度範囲、line-free、スプリア、ビーム係数、完成版公開などの解析オプションを同時指定できないようにし、変換・解析・manifest作成の未呼び出しをテストで保証する。
- 変換計画JSONをschema 2へ更新し、raw metadata fingerprintを保存する。plan作成中のraw/config変更と、raw内にSDFITS出力を作る構成を拒否する。
- full/config両モードで実効channel数からバッチ全体のstaging容量を見積り、安全余裕込みの空き容量を開始前に検査する。
- 全対象IFを同一出力ディレクトリの一意な隠しstaging FITSへ書き、channel数・座標・地点provenanceを検証する。全製品完了後にraw fingerprintとconfig SHA-256が開始時と一致した場合だけ完成名へ原子的に置換する。
- 変換・QC・入力安定性検査の失敗時は今回のstagingだけを削除し、同名の既存完成SDFITSを保持する。formal converterがrawへ作るTOML由来コピーはbyte同一の場合だけfingerprintから除外し、異なる内容は変更として拒否する。
- converterが生成する `*.fits.config_manifest.json` はstaging参照を完成パスへ書き換えてSDFITSと共に公開する。統合変換run manifestをschema 8へ更新してsidecarのpath/size/mtime/SHA-256を再検証し、完成版 `reports/provenance/` にも原本を保存する。schema 7/6/5/4の読み込み互換を維持する。
- 変換の既定値を `--converter-channel-mode full` とし、config内の狭い `channel_slice_spec` を `--channel-slice [0,frequency_axis.nchan)` で上書きする。固定の `--vlsrk-kms-slice` は使わない。
- configの狭いsliceを科学的に確認済みの場合だけ `--converter-channel-mode config` で明示利用できる。
- raw spectral tableの実行数とIFごとの実効channel数からfull/config SDFITS出力量を変換前に見積り、5%または1 GiBの安全余裕を加えて空き容量不足を開始前に拒否する。
- 変換後SDFITSは来歴tableの位置に依存せず `DATA/RA/DEC` 列を持つspectral tableを選び、`DATA` の実channel数がfull `nchan` またはconfig slice幅と一致しなければ解析へ渡さない。
- `--converter-command` の引数名が内部のコマンド生成関数を隠し、実変換開始時に呼び出せなかった名前衝突を修正した。
- schema 8の各SDFITS記録は、schema 7で追加した実測 `channel_count` と、schema 6の物理identity・full/config spectral modeを引き続き保持する。
- `--skip-conversion` ではファイルmetadata、ファイル名から期待される輝線・IF、FITS内の物理identity、今回指定のspectral mode、再計数した `DATA` channel数、記録済みconverter sidecarを照合する。
- FITS内の最初のbinary tableではなく、スペクトル `DATA` 列を持つbinary tableをSDFITS表として選ぶ。
- `PROVSTEP` などの来歴表だけを持つ格子化済み画像キューブは、診断出力を作る前に明示的に拒否する。
- 来歴表がスペクトル表より前にあるSDFITSでも、正しいスペクトル表の行数を使う。
- 座標事前検査も同じSDFITS表選択規則を使う。
- `RESTFREQ` / `RESTFRQ` を4輝線の基準静止周波数と照合し、差が5 MHzを超える誤ラベルを開始前に拒否する。
- 静止周波数がヘッダーではなく表の列に保存されたSDFITSにも対応する。
- 明示入力、自動発見、統合解析、run manifest再検証の全入口で同じ輝線同一性検査を使う。
- 現行multi-stream SDFITSでは `FDNUM`、`IFNUM`、`PLNUM`、`POLARIZA` を指定IF名と照合し、beam・sideband・偏波の誤指定および複数stream混在を拒否する。
- legacy単一streamの `0/0/0/XX` metadataは互換受理するが、IF名を証明できない旧形式として扱う。
- standalone診断run manifestをschema 4へ更新し、実測静止周波数、4つのstream識別値、現行検証済み／legacy検証不能の状態、実測 `DATA` channel数を入力ごとに保存・再検証する。QC JSONとのchannel数対応も照合し、既存schema 3/2の検証互換性を維持する。
- 完成版 `reports/observation-review-summary.json/.txt` を追加し、raw較正前と処理後の候補、フラグ行、スプリア候補・補間、同時段差、原因確認ヒント、RMSマップ完備状態を観測単位で集約する。
- 観測レビュー要約をschema 2へ更新し、raw/processed stageごとのchannel数の最小・最大・一様性と、輝線・IF別の実数をJSON/TXTに保存する。速度再格子化で生じるstage間差はprovenanceとして提示し、自動合否には使わない。
- 完成版公開前に、raw QCと入力SDFITS、processed QCと公開対象SDFITSの輝線・IF・絶対パス集合を完全一致させる。診断時のサイズ・ナノ秒更新時刻を再照合し、各ファイルを開いて行数・`DATA` channel数・静止周波数・stream identityを検査してからコピーを始める。大容量FITS本文の再ハッシュは行わない。
- `analysis_complete.json` の `input_sdfits` に入力の行数・channel数・物理identity・サイズ・更新時刻を、`products` に処理済み元パス・行数・channel数を保存する。
- `analysis_complete.json` をschema 1へ更新し、完成版manifest自身を除く全成果物の相対パス・サイズ・検証方式をbundle inventoryへ保存する。64 MiB以下はSHA-256、超過分はサイズで検査し、処理済みSDFITSはFITS内部identityも再検証する。
- `verify_completed_analysis.py` はmanifest親をbundle rootとして、移動後の完成版でもinventoryの欠落・同サイズ改変・未登録ファイル、処理済みSDFITS identity、raw/processed QC対応、観測レビュー対応、設定原本SHA-256を検査する。外部raw SDFITSは存在時に検証し、`--require-input-sdfits` で必須化できる。
- 要約はrawだけの候補、処理後まで残る候補、処理後だけの候補を分離し、最初に見るPDFの順序を示す。候補なしは閾値超過なしとのみ表現し、自動合否判定にはしない。
- 1LU/2LU短周期ラッパーの旧v47固定revision照合を廃止し、物理identity検査・観測QC要約・完成版公開の必要機能を起動時に検査する。出力先は `data_test_1LU_quick/` と `data_test_2LU_quick/` に更新した。

## 検証済み

- v69: 関連136/136テスト成功。8IFのrawバンキャラ・相対TP・カウント変動量が
  それぞれ1ページとなること、raw指定範囲の全IF保持、processedの2IF分割と
  150 dpi画像化の維持を確認。8IF・計3ページの合成PDFを生成・レンダリングし、
  文字・凡例・タイトルの重なりがないことを目視確認。構文検査も成功。

- v68: `test_diagnostic_pdf test_total_power_statistics test_pipeline_options
  test_profile_nanten2_pipeline` 136/136成功。5製品（COMBINEDを含む）の2/2/1分割、
  全channel・全dumpの保持、raw指定範囲、画像とベクター文字の混在保存、
  保存成功・失敗の双方での描画属性復元、raw補助PDFの振り分けを確認。
  正式環境のMatplotlib 3.10.9で合成データのPDFを作り、Popplerで目視確認。
  同一の2IF・各30,885 dumpの図を比較した72 dpi描画時間は、processedで
  2.18→0.45秒（約4.8倍）、raw全帯域で0.34→0.19秒（約1.8倍）。
  rawは各32,768 channel、processedは各1,101 channel。
  ファイル容量はraw基本図3ページで1,774,218→1,179,643 byte、
  processedで595,522→352,214 byte。合成データ・同一レイアウトでの比較であり、
  実観測の全IF再解析や各PDFビューアでの計測は未実施。構文検査も成功。

- v67: 正式Python環境で `test_total_power_statistics test_pipeline_options` 122/122成功。
  ON中央値1000・HOT中央値10000の合成データで、各modeから独立に中央値を引いた
  dump値と10秒bin値、カウント単位のMADばらつき、%図の値を確認した。
  個別PNG・通常PDFの生成と新しいPNG名、完成版公開の回帰テストも成功。
  カウント差と%を並べた合成図を目視確認し、構文検査も成功。Acrux再試験は未実施。

- v66: 正式Python環境で既存121件成功、追加のraw/processed図表振り分けテスト1件も成功。
  合成rawの通常PDFが基本図3ページのみ、補助PDFに原因ヒント・候補表・HOT/OFF時系列・
  候補channel時系列が保存されることを確認。同時段差表2種を含む6種の補助図表の順序と
  processedの従来4種の表の維持、完成版への同梱も検証。Acruxでの再試験は未実施。

- v65: 正式Python環境で `test_pipeline_options test_total_power_statistics` 121/121成功。
  HOT/OFF専用時系列が通常PDFに含まれず補助PDFにだけ含まれること、QCの候補数維持、
  完成版reportsへの補助PDFコピーとmanifest登録を回帰テストで確認。Acruxでの再試験は未実施。

- v64: 既存120テスト成功に加え、9IF→4/4/1分割、ページ間の色範囲一致、カラーバーの非重複を確認する追加テストが成功。4IF合成PNGを目視確認。Acrux受領QCでは1LUに候補channel 7,755、mode=flag、repaired=0を確認した。FLAGROW=0と矛盾しない。

- 2026-09-30: 正式環境で `python -m unittest test_total_power_statistics test_pipeline_options` が120/120成功。生カウント和と周波数積分の区別、FLAGROW/欠損除外、%変換、10秒binの中央値・MAD、ゼロ中央値、独立フラグ検査を含む。合成データの相対PNG・絶対summary PNGを目視確認。Acruxの今回の実機試験は未実施。

- 正式解析環境 `/Users/masak/Analysis/NANTEN/.venv/bin/python`: `test_pipeline_options.py` 115/115成功。全帯域rawのChannel／周波数併記、指定範囲rawとprocessedの周波数／速度併記、範囲内y autoscale、raw PNG/PDF分割、行 `VFRAME` を使うLSRK軸、別名成果物、統合入口からのオプション転送を含む。
- Acrux v59実行ログで、Orion線 `3.4..14 km/s`（score 61.9）に加え、遠隔の正artifact `2254.2..2270.6 km/s`（score 51.1、`significant_run=83`）が同時選択され、信号範囲が `3.4..2270.6 km/s`、marginが3,400.8 km/s、最終帯域が26,008 channelへ拡大したことを確認した。
- spur historyを持つ同一の合成診断データからraw/processed図を作り、rawのper-IF/line summary双方ではFLAGROWだけが残ってspur件数・×印・帯がなく、processedでは件数・×印・候補帯・補間帯がすべて残ることを確認した。
- 合成スペクトルで30 Kの単一channelスパイクを `significant_run=1` として除外し、3 K Gaussian線の `significant_run=12` を選択して、解析帯域 `-80..0 km/s` を得た。狭いスパイクしかない場合は `channel artifact` を明記したRuntimeErrorになることも確認した。
- AcruxのPoetry環境はPython 3.11.4で、NumPy、pandas、Astropy、Matplotlib、`sd_radio_spectral_fits`、NECST converterを利用できる。
- Orion rawは約60.1 GB、179ファイル、23製品、各32,768 channelで、full-channel出力見積り約90.3 GiB、空き約2.2 TiBのplan-only `ready` を確認した。
- 12CO(1-0) 2LUのraw-precalibration診断でchannel約16,384に鋭い正の固定チャンネルスパイクを確認した。旧自動速度範囲では約26,000 channelが選ばれ、帯域端に約±1,000 K、積分強度時系列に約±数十万 K km/sの異常が生じた。
- 同じデータを `--velocity-range -100 120` で再実行し、1,101 channel、Orion KL線約8.5--9 K、正常なOriKL位置・RMS map・OTF scan構造を確認した。変換、較正、手動速度範囲、最終line-free/baseline、griddingは概ね正常であり、問題を広帯域の自動信号候補選択へ切り分けた。
- 実観測config `12co-NANTEN2-multi_260320.conf` の16 streamすべてで `frequency_axis.nchan=32768` を読み取り、既定full modeが `[0,32768)` を生成できることを確認した。
- 同じ実観測configの `channel_slice_spec` を計数し、config modeでは通常streamが1,200 channel、1LUが2,200 channelになることを標準TOML parserで確認した。
- 合成raw/configに対する変換計画で、full 32 channelとconfig 10 channelの推定差、容量不足status、出力ディレクトリ非生成、変換・解析・manifest作成の未呼び出し、単一JSON出力を確認した。
- 合成変換バッチで、正常時のstaging→完成名公開、channel QC失敗時の既存版保持、raw追加/config変更時の全staging破棄、同一派生sidecarのraw fingerprint除外と内容差検出を確認した。
- 合成FITS HISTORYとconverter config manifestでstaging参照を完成パスへ整合できること、schema 8 manifestがsidecar改変を拒否すること、解析入口へ完成版provenanceとして渡すことを確認した。
- 正式converter CLIの `--help` 起動に成功し、`--channel-slice` と `--vlsrk-kms-slice` が利用可能であることを確認した。wrapperはfull modeで前者のみを渡す。
- 解析API preflight: 22 callable互換、status `ready`。
- 実Orion KL SDFITS 30,885行: `RESTFREQ=115.271 GHz` を誤った12CO(2-1)指定では終了コード2で拒否し、正しい12CO(1-0)指定では診断PNG・PDF・QC JSON・run manifest生成成功、manifest再検証 `verified`。
- 同じ実Orion KL SDFITSのlegacy `0/0/0/XX` stream metadataを互換受理し、stream照合追加後も既存診断manifestを `verified` と再検証できた。
- 実Orion KL SDFITSの共通入力identityから30,885行、3,000 channel、115.271 GHz、`0/0/0/XX`、`legacy_unverified_zero_metadata` を取得できることを確認した。この既存ファイルは全32,768 channel変換前のlegacyデータである。
- 同じ実Orion KL SDFITSを新しい完成公開用provenance照合へ通し、`12CO(1-0)/2LU`、絶対パス、30,885行、3,000 channel、115.271 GHz、legacy stream identityが一致することを確認した。
- 合成完成版を別ディレクトリ名へ移動した後もbundle検証 `verified` を確認し、同サイズ成果物改変、inventory未登録ファイル、外部raw必須時の欠落をそれぞれ拒否できることを確認した。
- 同じ実Orion KL SDFITSを統合変換run manifest schema 5に登録し、`12CO(1-0)/2LU`、30,885行、115.271 GHz、`0/0/0/XX`、`legacy_unverified_zero_metadata` の保存と再検証成功を確認した。
- 実Orion KLの既存raw診断QC 30,885行を新規観測要約ロジックで集約し、単一IFの実HOT/ON/OFF統計構造を正常に読み取れることを確認した。
- 1LU/2LU短周期ラッパーは現行v59の必要機能検査と `--help` 起動に成功した。
- Ophiuchus格子化済み画像キューブ: `DATA` 列を持つbinary tableなしとして開始前に拒否し、出力ディレクトリを作らないことを確認。

## 実データ所在の確認結果

ローカル主要領域のFITS 514個をヘッダー内容で検査した。`DATA` 列を持つ時系列binary tableは8ファイルで、実体はOrion KLの4ファイルが2か所に重複しているものだった。外付け・共有ボリュームにも追加のSDFITSはなかった。

OphiuchusとCarinaについては解析済み画像キューブのみ確認できた。来歴から、Ophiuchusの109/110 GHzは複数入力IF、Carinaの110 GHzは複数入力IFとX/Y走査から作られていることは分かるが、元SDFITSのパスは成果物に保存されていない。

## 次の実機確認

13CO/C18O IF2・IF4問題は解決済みとして扱う。Orion 12CO(1-0) 2LUでは `--velocity-range -100 120` を使う。自動速度範囲は、単一channel artifact除外後も `3.4..14 km/s` と `2254.2..2270.6 km/s` の強い同極性候補を安全に識別できないため、他天体へ一般化できる判定根拠が得られるまで実運用しない。raw診断にspur/repaired注釈がなく、processed診断には残ることは確認済み。
