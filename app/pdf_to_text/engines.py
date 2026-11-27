"""文字認識（YomiToku）。NDLOCR の行の座標で読む行単位の認識と、ページ全体の解析"""

import numpy as np
from PIL import Image

from .layout import Line


class YomitokuLines:
  """YomiToku の TextRecognizer に、NDLOCR の行の座標を渡して読ませる（レイアウト解析・行の検出はしない）"""

  name = "yomitoku"

  def __init__(self, device: str = "cpu"):
    import torch
    from yomitoku.text_recognizer import TextRecognizer

    if device == "cuda" and not torch.cuda.is_available():
      device = "cpu"
    # ONNX 版は行の幅が変わる入力で落ちるので PyTorch で動かす
    self.recognizer = TextRecognizer(device=device, visualize=False)

  def recognize(self, image: Image.Image, lines: list[Line]) -> list[str]:
    if not lines:
      return []
    bgr = np.array(image)[:, :, ::-1].copy()
    # 四隅を時計回り（左上 → 右上 → 右下 → 左下）で渡す
    points = [[[l, t], [r, t], [r, b], [l, b]] for l, t, r, b in (x.box for x in lines)]
    results, _ = self.recognizer(bgr, points)
    return list(results.contents)


class YomitokuPage:
  """YomiToku の DocumentAnalyzer でページ全体を解析し、YomiToku 自身が見つけた行（words）を座標つきで返す

  NDLOCR が見つけなかった行を補うために使う（fill_missing）
  """

  name = "yomitoku-page"

  def __init__(self, device: str = "cpu"):
    import torch
    from yomitoku import DocumentAnalyzer

    configs = {}
    if device == "cuda" and not torch.cuda.is_available():
      device = "cpu"
    if device == "cpu":
      # CPU のときは YomiToku の CLI と同じく、行の検出を ONNX で推論する
      configs = {"ocr": {"text_detector": {"infer_onnx": True}}}
    self.analyzer = DocumentAnalyzer(configs=configs, device=device, visualize=False)

  def recognize(self, image: Image.Image) -> list[dict]:
    """[{"box": [左, 上, 右, 下], "vertical": bool, "text": str}, ...]"""
    bgr = np.array(image)[:, :, ::-1].copy()
    results, _, _ = self.analyzer(bgr)
    words = []
    for w in results.words:
      if not (w.content or "").strip():
        continue
      xs = [p[0] for p in w.points]
      ys = [p[1] for p in w.points]
      words.append({
        "box": [min(xs), min(ys), max(xs), max(ys)],
        "vertical": w.direction == "vertical",
        "text": w.content,
      })
    return words
