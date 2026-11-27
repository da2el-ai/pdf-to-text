"""LLM による行ごとのまとめ

ページ画像と、NDLOCR の行ごとの2つの読み（NDLOCR・YomiToku）を OpenAI 互換 API の LLM に渡し、
同じ行の番号で、行ごとに正しい読みを1つ返させる。行の数と順番は NDLOCR のまま変えない。
接続先はプロジェクトのルートの .env の LLM_BASE_URL / LLM_API_KEY / LLM_MODEL_NAME で指定する（config.py が読む）。
"""

import base64
import io
import json
import os
import re
from PIL import Image

SYSTEM_PROMPT = """あなたは日本語文書の OCR 校正者です。ページ画像と、行ごとの2つの OCR エンジン（NDLOCR と YomiToku）の読みを受け取り、行ごとに正しい文字起こしを返します。

入力:
- 行は「L001」のような番号つきで、番号の順番が読み順です
- 2つの読みが同じ行は「一致: 読み」、違う行は「NDLOCR: 読み」と「YomiToku: 読み」で示します

ルール:
- 行を足したり、分けたり、つなげたり、並べ替えたりしない。入力の番号ごとに、その行の文字だけを返す
- 各行の文字は画像で確かめ、正しいほうの読みを採用する。どちらも誤っていて、画像から正しい文字が読み取れるときは画像のとおりに直す
- 2つの読みが一致していても、画像と明らかに違えば画像のとおりに直す
- イラスト・ロゴ・図の中の装飾の文字や、図の一部を文字と読み違えた意味のない断片の行は、空文字にする
- 全角・半角（！と!、（と( など）は画像のとおりにする。判断できなければ NDLOCR の読みに合わせる
- ダッシュ（――）・三点リーダー（……）・中黒（・）などの記号は画像のとおりに書く。ダッシュを「-」や「ー」にしない
- 旧仮名づかい・旧字体・言い回しは画像のとおりにする。今の書き方に直さない
- 画像にない文字を足したり、要約・言い換えをしたりしない

出力:
JSON だけを出力する。説明や前置き、コードブロックの囲みは書かない。入力のすべての番号を、入力の順に1回ずつ返す。
{"lines": [{"id": "L001", "text": "その行の文字"}, {"id": "L002", "text": "その行の文字"}]}"""

GLOSSARY_PROMPT = """

用語辞書:
次の用語は文書によく出る正しい表記です。読みにこれらと似た誤記（文字の欠け・混入・空白の入り方の違いなど）があれば、辞書の表記に直してください。
{terms}"""


FILL_PROMPT = """

YomiToku だけが見つけた行:
- 「Y001」のように Y で始まる番号の行は、NDLOCR が見つけず、YomiToku がページ全体から見つけた行です
- 位置は、近くの行のあとに入れてあるだけで、読み順として正しいとは限りません
- 「YomiToku だけ（残す）: 読み」の行は本文の一部です。空文字にせず、画像で確かめて正しい文字を返す
- 「YomiToku だけ: 読み」の行は、文書の本文・見出し・説明の一部なら、画像で確かめて正しい文字を返す。イラスト・ロゴ・図の中の装飾の文字、意味のない断片、ほかの行と同じ内容（重複）なら空文字にする"""


def _one_line(text: str) -> str:
  """表を崩さないように、読みの中のタブ・改行を空白にする"""
  return re.sub(r"[\t\r\n]+", " ", text or "").strip()


def build_table(rows: list[dict]) -> str:
  """行ごとの読みの表（rows は {"id", "ndlocr", "yomitoku"}。YomiToku だけが見つけた行は source が yomitoku-page）"""
  out = []
  for row in rows:
    if row.get("source") == "yomitoku-page":
      label = "YomiToku だけ（残す）" if row.get("keep") else "YomiToku だけ"
      out.append(f"{row['id']}\t{label}: {_one_line(row['yomitoku'])}")
      continue
    nd, yo = _one_line(row["ndlocr"]), _one_line(row["yomitoku"])
    if nd == yo:
      out.append(f"{row['id']}\t一致: {nd}")
    else:
      out.append(f"{row['id']}\tNDLOCR: {nd}\tYomiToku: {yo}")
  return "\n".join(out)


def parse_answer(content: str) -> dict[str, str]:
  """LLM の答え（JSON）を {番号: 文字} にする。JSON でなければ例外"""
  text = re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()
  start, end = text.find("{"), text.rfind("}")
  if start < 0 or end < start:
    raise ValueError(f"答えが JSON ではありません: {text[:200]}")
  data = json.loads(text[start:end + 1])
  answer = {}
  for item in data.get("lines", []):
    if isinstance(item, dict) and "id" in item:
      answer.setdefault(str(item["id"]), str(item.get("text") or ""))
  return answer


class LineMerger:
  def __init__(self, thinking: bool = False, max_image_side: int = 2048, timeout: float = 600.0):
    from openai import OpenAI

    base_url = os.environ.get("LLM_BASE_URL")
    api_key = os.environ.get("LLM_API_KEY")
    if not base_url or not api_key:
      raise RuntimeError("プロジェクトのルートの .env に LLM_BASE_URL と LLM_API_KEY を書いてください（.env.example を参照）")

    self.client = OpenAI(base_url=base_url, api_key=api_key, timeout=timeout)
    self.model = os.environ.get("LLM_MODEL_NAME") or self._first_model()
    self.thinking = thinking
    self.max_image_side = max_image_side

  def _first_model(self) -> str:
    models = self.client.models.list().data
    if not models:
      raise RuntimeError("LLM サーバーにモデルがありません")
    return models[0].id

  def _image_url(self, image: Image.Image) -> str:
    img = image.copy()
    img.thumbnail((self.max_image_side, self.max_image_side))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()

  def merge(self, image: Image.Image, rows: list[dict], terms: list[str] | None = None) -> tuple[dict[str, str], str]:
    """1ページ分をまとめる。戻り値は ({番号: 文字}, LLM の答えそのもの)。terms は用語辞書の正解の用語"""
    system = SYSTEM_PROMPT
    if any(r.get("source") == "yomitoku-page" for r in rows):
      system += FILL_PROMPT
    if terms:
      system += GLOSSARY_PROMPT.format(terms="\n".join(f"- {t}" for t in terms))
    user_text = "## 行ごとの OCR の読み\n" + build_table(rows)
    response = self.client.chat.completions.create(
      model=self.model,
      temperature=0,
      messages=[
        {"role": "system", "content": system},
        {
          "role": "user",
          "content": [
            {"type": "image_url", "image_url": {"url": self._image_url(image)}},
            {"type": "text", "text": user_text},
          ],
        },
      ],
      # 推論（考える過程）の切り替え。llama.cpp 系のサーバーはチャットテンプレートの引数で切り替える
      extra_body={"chat_template_kwargs": {"enable_thinking": self.thinking}},
    )
    content = response.choices[0].message.content or ""
    return parse_answer(content), content
