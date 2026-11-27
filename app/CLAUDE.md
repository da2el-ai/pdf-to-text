# pdf-to-text（本番）

PDF の文字起こし。テキスト層があるページはそのまま取り出し、画像のページは OCR して LLM でまとめる。
技術検証版（公開していない）の 03 を土台にする。検証の経緯と結果は技術検証版の仕様書にある（本番の作業では、必要なときだけ読む）。

- ユーザーが触るものはプロジェクトのルートに置く。プログラム本体（uv プロジェクト）は `app/` に置く

| 場所 | 中身 |
|---|---|
| `run.sh` | 実行用のスクリプト（`uv run --project app pdf-to-text` を呼ぶ。どのフォルダからでも動く） |
| `config/setting.yaml` | 既定の設定 |
| `config/<設定名>.yaml` | 別の設定（`--config <設定名>` で選ぶ） |
| `config/dict.yaml` | プロジェクトの用語辞書 |
| `.env` | LLM の接続先と API キー（git に入れない。`.env.example` を参照） |
| `output/` | 出力（git に入れない） |
| `sample/` | テスト用の PDF（git に入れない） |
| `app/` | プログラム本体（`pdf_to_text/`・`pyproject.toml`・`.venv`） |

## 流れ

1. 入力（ファイルかフォルダ）から PDF を集める。フォルダなら直下の `*.pdf` 全部（サブフォルダは見ない）
2. ページごとにテキスト層の有無を判定する
   - 空白を除いた文字数が `min_chars` 未満、またはページの面積のうち画像が `image_ratio` 以上なら、画像のページとみなして OCR にかける
   - テキスト層があるページはそのまま取り出す。基本は pdfminer.six、縦書きのページ（行の半分以上が1文字）は pypdfium2 で取り出し直す。康熙部首・CJK 部首補助・縦書き用の記号は普通の字にする（全体に NFKC はかけない）
   - ルビはテキスト層のとおりに出す（何もしない）
3. 画像のページは `dpi` で画像にし、NDLOCR-Lite でレイアウトを解析する（行の座標・縦書きか・読み順・NDLOCR の読み）
4. 同じ行の座標を YomiToku の `TextRecognizer` に渡して読ませる（行単位の読み）
5. 行の補い（`fill_missing.enabled`）: YomiToku の `DocumentAnalyzer` でページ全体を解析し、見つけた行のうち NDLOCR の行と重なる面積が `fill_missing.threshold` 未満のものを足す。枠どうしの距離がいちばん近い NDLOCR の行のすぐあとに入れる
   - 足した行のうち、空白を除いて `fill_missing.keep_chars` 文字以上で、NDLOCR の行と重なる面積が 20% 未満のものは「必ず残す行」にする。LLM には読みを直させるだけにし、空で返したり答えなかったりしたときは YomiToku の読みを使う（status: kept）
   - 短い行（ロゴ・図の中の断片が多い）は、LLM が残すか捨てるかを決める
   - 理由: 残すか捨てるかを LLM に決めさせると、同じ入力でも答えが揺れる（サンプル A（画像だけの PDF）の p.4 で、同じ入力を3回動かして残した行が 2・1・0 行。本文の行も捨てた）
6. ページ画像と行ごとの表を LLM に渡し、同じ番号で行ごとに1つ返させる（JSON）
   - 表: `L001<TAB>NDLOCR: …<TAB>YomiToku: …`、2つが同じ行は `L001<TAB>一致: …`、足した行は `Y001<TAB>YomiToku だけ: …`（必ず残す行は `YomiToku だけ（残す）`）
   - 行を足す・分ける・つなげる・並べ替えることはさせない。図の中の装飾の文字・意味のない断片・重複は空文字にさせる
   - 用語辞書の正解の用語も渡す
7. 答えにない番号の行は YomiToku の読みを使う（足した行は出さない）。LLM が失敗したページは NDLOCR の読みで埋める
8. 用語辞書の類似を正解に置き換える（OCR したページだけ）
9. NDLOCR の読み順で行を並べて出力する（空の行は出さない）

## 設定

優先順位: CLI のオプション → 設定ファイル → 既定値

### .env（接続先と秘密の情報）

```
LLM_BASE_URL=http://xxxxx
LLM_API_KEY=sk-xxxxxx
LLM_MODEL_NAME=モデル名（空ならサーバーの先頭のモデル）
```

- `.env.example` を置く。`.env` は git に入れない

### 設定ファイル（`config/setting.yaml`）

- 指定しなければ `config/setting.yaml` を読む（なければ既定値だけで動く）
- `--config <設定名>` で `config/<設定名>.yaml` を選ぶ。パス（`.yaml` で終わるもの）を書いてもよい
- 書かなかった項目は既定値になる。知らない項目を書くと止まる（書き間違いに気づくため）
- 設定ファイルのパス（`input`・`output`）はプロジェクトのルートを基準にする。CLI で書いたパスは今のフォルダを基準にする

```yaml
input: sample               # PDF ファイルかフォルダ（下の「input の書き方」）。CLI の引数があればそちら
output: output              # 出力フォルダ
dpi: 300                    # OCR 用の画像の解像度
device: cpu                 # OCR の実行デバイス（cpu / cuda / mps）
text_layer:
  min_chars: 10             # テキスト層の文字数（空白を除く）がこれ未満なら OCR にかける
  image_ratio: 0.9          # ページの面積のうち画像がこの割合以上なら OCR にかける
  force_ocr: false          # テキスト層があっても全ページ OCR にかける
fill_missing:
  enabled: true             # NDLOCR が見つけなかった行を、YomiToku のページ全体の解析で補う
  threshold: 0.5            # NDLOCR の行と重なる面積がこの割合未満の YomiToku の行を足す
  keep_chars: 10            # 足した行のうち、この文字数（空白を除く）以上でほとんど重ならないものは必ず残す
llm:
  think: false              # LLM の推論を使う（とても遅い）
  image_side: 2048          # LLM に渡す画像の長辺のピクセル数
dict:
  project: true             # プロジェクトの辞書（config/dict.yaml）を使う
  folder: true              # PDF と同じフォルダの dict.yaml を使う
  file: true                # PDF と同じフォルダの <PDF名>_dict.yaml を使う
  mode: merge               # 後から読んだ辞書の合わせ方（merge / overwrite）
```

### input の書き方

```yaml
input: sample                 # 1つ（ファイルかフォルダ。フォルダなら直下の *.pdf 全部）

input: [foo.pdf, sample2]     # 複数

input:                        # ページを指定する
  - path: foo.pdf             # path の代わりに file・folder と書いてもよい（どれもファイルかフォルダかは自動で判定）
    pages: 1-10
  - path: sample2             # フォルダなら、中の全 PDF に同じページを使う
    pages: last3
  - bar.pdf                   # 文字列と混ぜてよい（全ページ）
```

pages の書き方（CLI の `--pages` も同じ）:

| 書き方 | 意味 |
|---|---|
| `7` | 7ページだけ |
| `1-10` | 1〜10ページ |
| `-10` | 最初〜10ページ |
| `10-` | 10ページ〜最後 |
| `last3` | 最後の3ページ |
| `1,3,5-8,last1` | 組み合わせ |

- PDF のページ数を超えた分は、警告を出して飛ばす（あるページだけ処理する）
- 書き方が正しくなければ（`5-2`・`0-3`・`last0` など）、PDF を読む前にエラーで止まる
- CLI の `--pages` があれば、全部の PDF でそちらを使う（設定ファイルの pages は使わない）
- 1回の実行で同じ名前の PDF を2回以上処理するときは、2つ目以降の出力の名前に `_2`・`_3` … をつける（`<PDF名>_2.txt` など。警告を出す）。上書きしないため

### CLI

```bash
./run.sh                                   # config/setting.yaml の input を処理する
./run.sh sample/xxx.pdf                    # 入力を指定する
./run.sh --config novel --pages 2-5
./run.sh --help                            # オプションの一覧
```

- 引数: 入力（ファイルかフォルダ。何個でも書ける）
- オプション: `--config`・`--output`・`--pages`（上の「pages の書き方」）・`--dpi`・`--device`・`--force-ocr / --no-force-ocr`・`--fill-missing / --no-fill-missing`・`--think / --no-think`・`--reuse-raw`（保存済みの OCR の結果を使い回す）
- `--reuse-raw` は CLI だけ（やり直し用のもの）。ページの指定は、設定ファイルでは input の項目ごとに書く

## 用語辞書

正解の用語をキーにし、類似（OCR の誤記）をリストで並べる YAML。類似がなければ空リスト。

```yaml
サンプル用語:
  - サンプノレ用語
  - サンブル用語
キット: []
```

- 正解の用語の一覧は LLM への指示に含める（似た誤記を直させる）
- 類似は、LLM のあとに正解へ機械的に置き換える（長い類似から先に置き換える。OCR したページだけ）
- 類似には、ほかの言葉の一部に当たらないものだけを書く

### 読む順番と合わせ方

次の順に読む（設定で無効にしたもの・ないものは飛ばす）。

1. プロジェクトの辞書（`config/dict.yaml`）
2. PDF と同じフォルダの `dict.yaml`
3. PDF と同じフォルダの `<PDF名>_dict.yaml`

後から読んだ辞書の合わせ方（`dict.mode`）。用語ごとに合わせる（前の辞書にしかない用語は残る）。

- `merge`（既定）: 同じ用語の類似をつなげる（`item = [...item, ...newitem]`。重複は1つにする）
- `overwrite`: 同じ用語の類似を、後から読んだもので置き換える（`item = newitem`）

- 同じ類似が別々の用語に書かれていたら、後から読んだほうを使う
- 正解の用語そのものは置き換えの対象から外す（別の用語の類似に書かれていても壊さない）

## 出力

- 出力の名前は PDF の名前。1回の実行で名前がぶつかったら、2つ目以降に `_2`・`_3` … をつける（OCR の結果 `raw/` も同じ名前）
- `output/<PDF名>.txt`: ページごとに `===== p.3 (ocr:merge) =====` の区切り
  - 方式: `text`（テキスト層）・`ocr:merge`（OCR して LLM でまとめた）・`ocr:ndlocr, merge失敗`（LLM が失敗して NDLOCR の読みで埋めた）
- `output/<PDF名>.lines.json`: OCR したページの行ごとの座標・2つの読み・採用した読み・状態（llm / kept / missing / fallback）・LLM の答えそのもの。人の目で確かめるときに、どの行を LLM が直したかを追うため
- `output/<PDF名>.stats.json`: 処理時間・行の内訳
- `output/raw/<PDF名>.json`・`output/raw/<PDF名>.yomipage.json`: OCR の結果（`--reuse-raw` で使い回す）

## 構成

uv プロジェクト（Python 3.12）。ndlocr-lite と yomitoku の依存の食い違いは `override-dependencies` で上書きする（networkx・reportlab を新しい方に）。

| ファイル | 役割 | 元（技術検証版。公開していない） |
|---|---|---|
| `pdf_to_text/config.py` | 設定ファイル・.env・CLI のオプションを合わせる。プロジェクトのルートは `app/` の1つ上 | 新しく作る |
| `pdf_to_text/pdf.py` | テキスト層の取り出し・画像化 | 03 の `pdf.py`（採点用の正解は外す） |
| `pdf_to_text/layout.py` | NDLOCR-Lite のレイアウト解析 | 03 |
| `pdf_to_text/engines.py` | YomiToku（行単位・ページ全体） | 03 |
| `pdf_to_text/fill.py` | 行の補い | 03 |
| `pdf_to_text/llm.py` | LLM で行ごとにまとめる | 03（.env の名前を `LLM_MODEL_NAME` に） |
| `pdf_to_text/glossary.py` | 用語辞書 | 03 を直す（読む順番・合わせ方） |
| `pdf_to_text/cli.py` | CLI（`pdf-to-text`） | 03 |

- 性能テストは本番には入れない（技術検証版で行う）
- LLM は外部のサービスには送らない。自分の LLM サーバー（OpenAI 互換 API）を使う

## わかっている限界

- NDLOCR が見つけず、YomiToku も見つけない行は抜ける
- NDLOCR が2行を1つの枠にすると、片方が抜けることがある
- 読み順は NDLOCR のまま。横に並んだ名前と経歴は、経歴が先に来ることがある。足した行は近くの塊に入るが、塊の中の順番は前後することがある
- LLM が誤って書き換えることがある（手書きの文字など）。出力は人の目で確かめる前提
- LLM の答えは、同じ入力でも毎回少し変わる（temperature 0 でも）。足した行のうち短い行（図の中のラベルなど）を残すか捨てるかは揺れる。サンプル A の p.7 の図のラベルは、必ず残す行を入れてからは捨てるようになった（小説には関係しない）
- CPU で動かすと、YomiToku がモデルを ONNX に変換するときに `Traceback`（onnx の version_converter）や `[torch.onnx]` を表示するが、警告で処理は続く

## 状態

- 2026-11-27: 実装した。サンプル A の p.4（画像のページ）とサンプル B（縦書きのテキスト層の PDF）の p.1で動くことを確かめた。辞書の merge・overwrite も確かめた
- 2026-11-27: 必ず残す行を入れた。サンプル A の p.4・p.7・p.16 を2回動かし、長い4行（p.4 のスタッフの名前と経歴の行2つ、p.7 の図の説明の行2つ）が2回とも残ることを確かめた
