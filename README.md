# pdf-to-text

PDF を文字起こしするツールです。文字の情報があるページはそのまま取り出し、画像だけのページは OCR で文字にします。日本語の横書き・縦書きに対応しています。

## 必要なもの

- [uv](https://docs.astral.sh/uv/)（Python 3.12 は uv が用意します）
- OpenAI 互換 API の LLM サーバー（画像を読めるモデル）
  - 画像だけのページで使います。文字の情報があるページだけなら使いません

## インストール

```bash
git clone https://github.com/da2el-ai/pdf-to-text.git
cd pdf-to-text
cp .env.example .env
```

`.env` に LLM サーバーの接続先を書きます。

```
LLM_BASE_URL=http://localhost:8080/v1
LLM_API_KEY=sk-xxxxxx
LLM_MODEL_NAME=
```

| 項目 | 内容 |
|---|---|
| `LLM_BASE_URL` | LLM サーバーの URL |
| `LLM_API_KEY` | API キー（サーバーがキーを使わないときも、何か文字を入れてください） |
| `LLM_MODEL_NAME` | 使うモデルの名前。空ならサーバーの先頭のモデル |

ライブラリは、初めて `./run.sh` を動かしたときに自動で入ります。OCR のモデルもこのときにダウンロードするので、1回目は時間がかかります。

## 使い方

```bash
./run.sh sample/foo.pdf          # PDF を1つ文字起こしする
./run.sh sample                  # フォルダの中の PDF を全部（サブフォルダは見ない）
./run.sh foo.pdf --pages 2-5     # ページを指定する
./run.sh                         # config/setting.yaml の input を処理する
./run.sh --help                  # オプションの一覧
```

結果は `output/<PDF名>.txt` に出ます。ページごとに次の区切りが入ります。

```
===== p.3 (ocr:merge) =====
```

| 区切りの表示 | 意味 |
|---|---|
| `text` | PDF の文字の情報をそのまま取り出した |
| `ocr:merge` | OCR で読んだ |
| `ocr:ndlocr, merge失敗` | LLM でまとめられず、OCR の読みを1つだけ使った（間違いが多いかもしれません） |

`output/` には、ほかに確認用のファイル（`.lines.json`・`.stats.json`・`raw/`）も出ます。

OCR の結果には読み間違いが残ることがあります。人の目で確かめてから使ってください。

### ページの書き方

`--pages` と設定ファイルの `pages` で使えます。

| 書き方 | 意味 |
|---|---|
| `7` | 7ページだけ |
| `1-10` | 1〜10ページ |
| `-10` | 最初〜10ページ |
| `10-` | 10ページ〜最後 |
| `last3` | 最後の3ページ |
| `1,3,5-8,last1` | 組み合わせ |

### オプション

| オプション | 内容 |
|---|---|
| `--config <名前>` | 設定ファイルを選ぶ（`config/<名前>.yaml`） |
| `-o`, `--output <フォルダ>` | 出力フォルダ |
| `--pages <ページ>` | 処理するページ（全部の PDF に使う） |
| `--dpi <数>` | OCR 用に画像にするときの解像度 |
| `--device <cpu / cuda / mps>` | OCR を動かすデバイス |
| `--force-ocr` / `--no-force-ocr` | 文字の情報があるページも OCR にかける |
| `--fill-missing` / `--no-fill-missing` | OCR が見落とした行を補う |
| `--think` / `--no-think` | LLM に推論させる（とても遅くなる） |
| `--reuse-raw` | 前に保存した OCR の結果を使い回す（同じ PDF をやり直すとき） |

## 設定ファイル

`./run.sh` は `config/setting.yaml` を読みます。項目の意味はファイルの中のコメントにあります。オプションを付けたときは、オプションのほうが優先されます。

別の設定を使いたいときは `config/<名前>.yaml` を作り、`./run.sh --config <名前>` で選びます。書かなかった項目は既定値になります。

PDF ごとにページを決めておくこともできます。

```yaml
input:
  - path: foo.pdf
    pages: 1-10
  - path: sample2        # フォルダなら、中の PDF 全部に同じページを使う
    pages: last3
  - bar.pdf              # 全ページ
```

設定ファイルに書くパスは、このフォルダ（`pdf-to-text/`）からの相対パスです。

## 用語辞書

作品の固有名詞など、OCR が読み間違えやすい言葉を登録できます。正しい言葉と、よくある読み間違いを書きます。

```yaml
サンプル用語:
  - サンプノレ用語
  - サンブル用語
キット: []
```

- 読み間違いは、正しい言葉に置き換えます。ほかの言葉の一部に当たらないものだけを書いてください
- 読み間違いがわからないときは `[]` にします

辞書は次の3か所に置けます。上から順に読み、同じ言葉の読み間違いはつなげます。

| 場所 | 使う PDF |
|---|---|
| `config/dict.yaml` | すべての PDF |
| PDF と同じフォルダの `dict.yaml` | そのフォルダの PDF |
| PDF と同じフォルダの `<PDF名>_dict.yaml` | その PDF だけ |

どの辞書を使うか、読み間違いをつなげるか置き換えるかは、`config/setting.yaml` の `dict` で変えられます。

## ライセンス

[MIT](LICENSE)
