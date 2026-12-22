# Acrux で v51 を保存し、v52-pre を試験して v52 に切り替える

対象は 2026-03-21 の Orion KL。Acrux の `Analysis/Kato/` と `Analysis/Kato/v52_test/` にある既存の2LU結果を使う。両方の `data_test/` と `completed/` を元の場所に残しておく。試験中はコードや設定を変更しない。切り替えと復旧の間は、共有版を使う解析を停止し新規ジョブを起動しない。

## 1. Mac から試験ツールを送る

この作業ツリーで実行する。転送先は管理用の専用フォルダ。既存の同名ファイルがあれば更新される。

```bash
cd "$(git rev-parse --show-toplevel)"
ssh controlteam@192.168.100.50 'mkdir -p "/home/controlteam/1p85comissioning/Analysis/Kato/n2-release-v52"'
scp acrux_v52_release.py verify_completed_analysis.py controlteam@192.168.100.50:/home/controlteam/1p85comissioning/Analysis/Kato/n2-release-v52/
```

## 2. Acrux でバックアップ・比較・全IF試験を実行する

```bash
cd "/home/controlteam/1p85comissioning/Analysis/Kato/n2-release-v52"
base=/home/controlteam/1p85comissioning/Analysis
py="$base/nanten2_pipeline/.venv/bin/python"
df -h "$base/Kato"
"$py" -I -B -u acrux_v52_release.py test
```

端末を開いたまま待つ。切断の可能性がある場合は、事前に tmux などを利用する。以前の全IF・4並列は約29分。試験中は別の端末で、出力された RUN のパスを使い `tail -f "$RUN/all-if.log"` で進捗を確認できる。

- `RUN =` のパスを控える。毎回 `Analysis/nanten2_pipeline_archive/v51-日時-識別子/` が新規作成される。`v51/` に仮想環境・シンボリックリンクを含む安定版一式をコピーする。bin・config・scripts の内容を照合。退避した仮想環境は別の場所で起動しない。
- 既存の2LU結果について入力SDFITSを含めて両版の完成版検証を実行し、入力1本、完成版2本、キューブ2本を比較する。FITSの数値・論理列、画像、NaN位置、主要WCSを照合。作成日時や履歴など全ヘッダー・文字列の同一性は求めない。OTFキューブの履歴表 `PROVSTEP` の `DSEC` だけは実行ごとの有限値の差を `PROVENANCE ONLY` として記録する。ほかの数値差やNaN位置の違いは停止する。比較だけ再実行する場合は `"$py" -I -B -u acrux_v52_release.py compare` を使う。
- 合格すると `Analysis/Kato/v52-all-識別子/` に新しい試験場所を作り、開発版で下記と同じ解析を行う。コマンドを別途入力する必要はない。

```bash
nanten2-pipeline-pre /mnt/HDPH-UT/data/necst_otf_20260321_201209_orion-kl \
  --velocity-range -100 120 --conversion-workers 4
```

- この観測では設定にない3LLを除き16 IF、変換23製品、処理後26製品と26マップを想定する。1LUは合成なし、ほかの3輝線にCOMBINEDが付く。違う構成や観測にはこの判定を流用しない。全IFの検査は開発版の完成版・変換記録・製品構成の検証であり、全IFのv51との数値比較は含まない。
- 失敗時は昇格しない。出力されたエラーまたは `all-if.log` を確認する。再試験は別の保存先になる。

## 3. 結果を確認する

`TESTS PASSED` が表示されたら、同じAcrux端末に以下を入力し、求められたら RUN の等号右側の絶対パスだけを貼り付ける。

```bash
read -r -p 'RUN directory > ' RUN
work=$("$py" -c 'import sys,json; print(json.load(open(sys.argv[1]))["work"])' "$RUN/passed.json")
out="$work/necst_otf_20260321_201209_orion-kl_pipeline"
cat "$out/completed/reports/observation-review-summary.txt"
du -sh "$out"
diff -u "$RUN/nanten2_pipeline.txt" "$RUN/nanten2_pipeline_pre.txt"
```

パッケージ差分、警告や候補のあるIFの診断PDF、moment-0/RMSマップを確認する。候補の有無だけで合否を判断しない。異常の理由を説明できない場合はここで止める。

## 4. 共有版を切り替える

全員のジョブ停止を確認してから実行する。再ログインした場合は手順2の cd、base、py と手順3の RUN を再設定する。

```bash
"$py" -I -B -u acrux_v52_release.py promote "$RUN"
```

試験済みの版とファイルが一致するか、全IFの完成版と2LU比較が再度合格するかを確認する。切り替え対象は scripts 内の統合入口、変換ラッパー、RAW診断の3本。統合入口の版を v52 にする。安定版の仮想環境・設定・起動コマンドと開発版は維持する。`ACTIVE 2026-12-22-selected-raw-v52` が成功の目印。切り替え後の起動検査が失敗すると旧 scripts を戻す。切り替え中に強制終了しない。

## 5. 必要な場合に v51 へ戻す

同じ RUN を使用する。昇格後に scripts を別途編集した場合、その内容は退避される。復旧は今回変更した scripts が対象。

```bash
"$py" -I -B -u acrux_v52_release.py rollback "$RUN"
```

`ACTIVE 2026-12-21-observation-output-v51` を確認する。
