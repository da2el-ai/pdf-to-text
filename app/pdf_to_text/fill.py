"""NDLOCR が見つけなかった行を、YomiToku がページ全体から見つけた行で補う（fill_missing）

1. YomiToku の行ごとに、その面積のうち NDLOCR の行の枠と重なっている割合を出す
   （NDLOCR の枠どうしの重なりを二重に数えないように、枠を塗った画像（マスク）で数える）
2. 重なりがしきい値より少ない行を「YomiToku だけが見つけた行」とする（番号は Y001 から）
3. 枠どうしの距離がいちばん近い NDLOCR の行のすぐあとに入れる
4. 長くて（空白を除いて keep_chars 文字以上）、NDLOCR の行とほとんど重ならない（KEEP_COVERAGE 未満）行は
   「必ず残す行」（keep）にする。LLM に残すか捨てるかを決めさせると、同じ入力でも答えが揺れるため
   （短い行はロゴ・図の中の断片が多いので、LLM に決めさせる）
   （同じ行のあとに複数入るときは、横書きは上 → 左、縦書きは右 → 上の順）
"""

import numpy as np

# マスクの縮尺（ページ画像の 1/4 で数える。300dpi なら十分な細かさ）
SCALE = 4
# 必ず残す行の、NDLOCR の行と重なる面積の上限（これ以上重なる行は、すでにある行の重複のことがある）
KEEP_COVERAGE = 0.2


def _coverage(boxes: list[list[int]], targets: list[list[int]], size: tuple[int, int]) -> list[float]:
  """targets の枠ごとに、boxes の枠（どれか）と重なっている面積の割合"""
  w, h = size[0] // SCALE + 1, size[1] // SCALE + 1
  mask = np.zeros((h, w), dtype=bool)
  for l, t, r, b in boxes:
    mask[t // SCALE:b // SCALE + 1, l // SCALE:r // SCALE + 1] = True
  out = []
  for l, t, r, b in targets:
    area = mask[t // SCALE:b // SCALE + 1, l // SCALE:r // SCALE + 1]
    out.append(float(area.mean()) if area.size else 1.0)
  return out


def _distance(a: list[int], b: list[int]) -> float:
  """枠どうしのすき間の距離（重なっていれば 0）"""
  dx = max(a[0] - b[2], b[0] - a[2], 0)
  dy = max(a[1] - b[3], b[1] - a[3], 0)
  return (dx * dx + dy * dy) ** 0.5


def add_missing(rows: list[dict], words: list[dict], size: tuple[int, int], threshold: float,
                keep_chars: int = 10) -> list[dict]:
  """NDLOCR の行（rows）に、YomiToku だけが見つけた行を差し込んだ新しいリストを返す

  足した行: {"id": "Y001", "source": "yomitoku-page", "box", "vertical", "ndlocr": None, "yomitoku": 読み,
            "coverage": 重なりの割合, "keep": 必ず残す行か}
  """
  if not words:
    return list(rows)
  cover = _coverage([r["box"] for r in rows], [w["box"] for w in words], size)
  extras = [(w, c) for w, c in zip(words, cover) if c < threshold]
  if not extras:
    return list(rows)

  # 差し込む位置: いちばん近い NDLOCR の行の番号（行がなければ最後 = -1）
  after: dict[int, list[dict]] = {}
  for w, c in extras:
    pos = min(range(len(rows)), key=lambda i: _distance(rows[i]["box"], w["box"])) if rows else -1
    after.setdefault(pos, []).append({**w, "coverage": round(c, 3)})

  def order(w: dict):
    l, t, r, _ = w["box"]
    return (-r, t) if w["vertical"] else (t, l)

  out, n = [], 0

  def emit(items: list[dict]) -> None:
    nonlocal n
    for w in sorted(items, key=order):
      n += 1
      keep = len("".join(w["text"].split())) >= keep_chars and w["coverage"] < KEEP_COVERAGE
      out.append({"id": f"Y{n:03d}", "source": "yomitoku-page", "box": w["box"], "vertical": w["vertical"],
                  "ndlocr": None, "yomitoku": w["text"], "coverage": w["coverage"], "keep": keep})

  for i, row in enumerate(rows):
    out.append(row)
    emit(after.get(i, []))
  emit(after.get(-1, []))
  return out
