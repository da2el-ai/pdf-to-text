"""レイアウト解析（NDLOCR-Lite）。行の座標・縦書きか・読み順・NDLOCR の読みを取る"""

import json
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image


@dataclass
class Line:
  """1行（共通の認識領域）。読み順は行のリストの並び順"""
  id: str  # ページの中の番号（L001 から）
  box: tuple[int, int, int, int]  # 左, 上, 右, 下（ページ画像のピクセル）
  vertical: bool
  ndlocr: str


def _ndlocr_exe() -> str:
  exe = Path(sys.executable).parent / "ndlocr-lite"
  found = str(exe) if exe.exists() else shutil.which("ndlocr-lite")
  if not found:
    raise RuntimeError("ndlocr-lite が見つかりません。`uv sync` で入れてください")
  return found


def analyze(images: dict[int, Image.Image], device: str = "cpu") -> dict[int, list[Line]]:
  """ページ番号 → 行のリスト。NDLOCR-Lite の CLI を1回呼んでまとめて処理する"""
  if not images:
    return {}
  # NDLOCR-Lite の GPU は CUDA だけなので、mps などは CPU 扱いにする
  device = "cuda" if device == "cuda" else "cpu"
  with tempfile.TemporaryDirectory(prefix="ndlocr_") as tmp:
    src, out = Path(tmp) / "in", Path(tmp) / "out"
    src.mkdir()
    out.mkdir()
    for no, image in images.items():
      image.save(src / f"p{no:04d}.png")
    proc = subprocess.run([_ndlocr_exe(), "--sourcedir", str(src), "--output", str(out), "--device", device],
                          capture_output=True, text=True)
    if proc.returncode != 0:
      raise RuntimeError(f"ndlocr-lite が失敗しました:\n{proc.stderr[-2000:]}")
    pages = {}
    for no in images:
      data = json.loads((out / f"p{no:04d}.json").read_text(encoding="utf-8"))
      lines = []
      # contents はページごとの行のリスト（1枚の画像なら1つ。ブロックの情報はない）。JSON の並びが NDLOCR の読み順
      for item in (x for group in data["contents"] for x in group):
        xs = [p[0] for p in item["boundingBox"]]
        ys = [p[1] for p in item["boundingBox"]]
        lines.append(Line(
          id=f"L{len(lines) + 1:03d}",
          box=(min(xs), min(ys), max(xs), max(ys)),
          vertical=str(item.get("isVertical")).lower() == "true",
          ndlocr=item.get("text", ""),
        ))
      pages[no] = lines
    return pages
