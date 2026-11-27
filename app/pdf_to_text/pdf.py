"""PDF の読み込み（テキスト層の抽出とページの画像化）"""

import logging
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium
from pdfminer.high_level import extract_pages
from pdfminer.layout import LTFigure, LTImage, LTTextContainer
from PIL import Image

# pdfminer.six がフォントの情報の欠けを大量に警告するので抑える（取り出す文字には関係ない）
logging.getLogger("pdfminer").setLevel(logging.ERROR)


def count_pages(pdf_path: Path) -> int:
  """PDF のページ数を返す"""
  doc = pdfium.PdfDocument(str(pdf_path))
  try:
    return len(doc)
  finally:
    doc.close()


@dataclass
class PageLayer:
  """テキスト層の情報（1ページ分）"""
  text: str
  image_ratio: float  # ページの面積に対する画像の面積の割合（0〜1）


def _image_ratio(page_layout) -> float:
  """ページの面積のうち画像が占める割合。重なりは数えすぎないよう、ページ上の格子で数える"""
  x0, y0, x1, y1 = page_layout.bbox
  width, height = x1 - x0, y1 - y0
  if width <= 0 or height <= 0:
    return 0.0

  boxes = []

  def walk(obj):
    for child in obj:
      if isinstance(child, LTImage):
        boxes.append(child.bbox)
      elif isinstance(child, LTFigure):
        walk(child)

  walk(page_layout)
  if not boxes:
    return 0.0

  # 100x100 の格子で、画像に覆われたマスの割合を数える
  grid = 100
  covered = 0
  for gy in range(grid):
    cy = y0 + (gy + 0.5) * height / grid
    for gx in range(grid):
      cx = x0 + (gx + 0.5) * width / grid
      if any(bx0 <= cx <= bx1 and by0 <= cy <= by1 for bx0, by0, bx1, by1 in boxes):
        covered += 1
  return covered / (grid * grid)


# CJK 部首補助（U+2E80〜U+2EFF）は NFKC で直らないので、よく出るものを表で直す
_RADICALS_SUPPLEMENT = str.maketrans({
  "⺟": "母", "⺠": "民", "⻁": "虎", "⻄": "西", "⻆": "角", "⻑": "長", "⻘": "青", "⻝": "食",
  "⻤": "鬼", "⻨": "麦", "⻩": "黄", "⻭": "歯", "⻯": "竜", "⻲": "亀", "⻫": "斉", "⻬": "斎",
})


def _fix_glyph_forms(text: str) -> str:
  """テキスト層に入っている部首の字形と縦書き用の記号を、普通の字にする

  - 康熙部首（U+2F00〜U+2FDF）: ⼠→士・⾓→角 など
  - 縦書き用の記号（U+FE10〜U+FE19・U+FE30〜U+FE4F）: ︑→、・︒→。・﹁→「 など
  文章全体に NFKC をかけると全角の！や（ も半角になってしまうので、この範囲の字だけを直す
  """
  out = []
  for ch in text:
    code = ord(ch)
    if 0x2F00 <= code <= 0x2FDF or 0xFE10 <= code <= 0xFE19 or 0xFE30 <= code <= 0xFE4F:
      ch = unicodedata.normalize("NFKC", ch)
    out.append(ch)
  return "".join(out).translate(_RADICALS_SUPPLEMENT)


def _looks_vertical(text: str) -> bool:
  """pdfminer.six が縦書きを取り出すと1文字ずつの行になる。空白でない行の半分以上が1文字なら縦書きとみなす"""
  lines = [x.strip() for x in text.splitlines() if x.strip()]
  return len(lines) >= 10 and sum(len(x) == 1 for x in lines) >= len(lines) / 2


def _pdfium_text(pdf_path: Path, page_index: int) -> str:
  """pypdfium2 でページのテキスト層を取り出す（縦書きでも正しい順番になる）"""
  doc = pdfium.PdfDocument(str(pdf_path))
  try:
    page = doc[page_index]
    textpage = page.get_textpage()
    text = textpage.get_text_bounded()
    textpage.close()
    page.close()
    return text.replace("\r\n", "\n").strip()
  finally:
    doc.close()


def extract_page_layers(pdf_path: Path) -> list[PageLayer]:
  """ページごとのテキスト層と画像の割合を取り出す

  基本は pdfminer.six（横書きの段組みで、読み順が OCR に近い）。
  縦書きのページは pdfminer.six だと文字の順番が崩れるので、pypdfium2 で取り出し直す。
  """
  layers = []
  for i, page_layout in enumerate(extract_pages(str(pdf_path))):
    parts = [el.get_text() for el in page_layout if isinstance(el, LTTextContainer)]
    text = "".join(parts).strip()
    if _looks_vertical(text):
      text = _pdfium_text(pdf_path, i)
    layers.append(PageLayer(text=_fix_glyph_forms(text), image_ratio=_image_ratio(page_layout)))
  return layers


def extract_text_layer(pdf_path: Path) -> list[str]:
  """ページごとのテキスト層を取り出す（文字がないページは空文字）"""
  return [layer.text for layer in extract_page_layers(pdf_path)]


def count_visible_chars(text: str) -> int:
  """空白を除いた文字数"""
  return sum(1 for ch in text if not ch.isspace())


def render_page(pdf_path: Path, page_index: int, dpi: int) -> Image.Image:
  """指定ページを RGB 画像にする（page_index は 0 始まり）"""
  doc = pdfium.PdfDocument(str(pdf_path))
  try:
    page = doc[page_index]
    bitmap = page.render(scale=dpi / 72)
    image = bitmap.to_pil().convert("RGB")
    page.close()
    return image
  finally:
    doc.close()

