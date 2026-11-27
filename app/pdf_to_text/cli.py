"""PDF の文字起こし CLI（pdf-to-text。プロジェクトのルートの run.sh から呼ぶ）

ページごとにテキスト層の有無を判定し、
- テキスト層があるページ: そのまま取り出す
- 画像のページ:
  1. NDLOCR-Lite でレイアウト（行の座標・読み順）と NDLOCR の読みを取る
  2. 同じ行の座標で YomiToku（TextRecognizer）に読ませる
  3. fill_missing のとき、YomiToku がページ全体から見つけた行のうち、NDLOCR の行と重ならないものを足す
  4. ページ画像と行ごとの読みを LLM に渡し、行ごとに1つにまとめる（行の数と順番は NDLOCR のまま）
  5. 用語辞書の類似を正解に置き換える

出力（<出力>/）:
  <PDF名>.txt              ページごとに「===== p.3 (ocr:merge) =====」の区切りを入れた文字起こし
  <PDF名>.lines.json       OCR したページの行ごとの読み・採用した読み・状態・LLM の答えそのもの
  <PDF名>.stats.json       処理時間・行の内訳
  raw/<PDF名>.json          行ごとの座標と2つの読み（--reuse-raw で使い回す）
  raw/<PDF名>.yomipage.json YomiToku がページ全体から見つけた行と座標（fill_missing のとき）
"""

import argparse
import json
import sys
import time
from pathlib import Path

from . import config
from .config import InputItem, Settings, parse_pages
from .glossary import Glossary, find_dict_files, load_glossary
from .pdf import PageLayer, count_pages, count_visible_chars, extract_page_layers, render_page


def log(message: str) -> None:
  print(message, file=sys.stderr, flush=True)


def collect_pdfs(inputs: list[InputItem]) -> list[tuple[Path, str | None]]:
  """入力のファイル・フォルダから PDF とページの指定を集める（フォルダは直下の *.pdf だけ。指定はフォルダ内の全 PDF に使う）"""
  pdfs = []
  for item in inputs:
    path = item.path
    if path.is_dir():
      pdfs.extend((p, item.pages) for p in sorted(path.iterdir()) if p.suffix.lower() == ".pdf")
    elif path.is_file() and path.suffix.lower() == ".pdf":
      pdfs.append((path, item.pages))
    else:
      log(f"[skip] PDF ではありません: {path}")
  return pdfs


def format_ranges(numbers: list[int]) -> str:
  """[3, 4, 5, 9] → "3-5,9"（ログ用）"""
  out, start, prev = [], None, None
  for n in numbers + [None]:
    if start is not None and (n is None or n != prev + 1):
      out.append(str(start) if start == prev else f"{start}-{prev}")
      start = None
    if n is not None and start is None:
      start = n
    prev = n
  return ",".join(out)


def format_pages(pages: list[dict]) -> str:
  """ページ区切りを入れたテキストにする"""
  return "\n".join(f"===== p.{p['page']} ({p['method']}) =====\n{p['text']}\n" for p in pages)


def lines_to_text(rows: list[dict]) -> str:
  """行を並べたページの文字。空の行は出さない"""
  return "\n".join(t for t in (row.get("text") or "" for row in rows) if t.strip())


def _load_saved(path: Path) -> dict[int, list]:
  if not path.exists():
    return {}
  return {int(k): v for k, v in json.loads(path.read_text(encoding="utf-8")).items()}


def _save(path: Path, saved: dict[int, list]) -> None:
  """保存する（--pages で絞ったときに備え、保存済みのほかのページも残す）"""
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(json.dumps({str(k): saved[k] for k in sorted(saved)}, ensure_ascii=False, indent=1),
                  encoding="utf-8")


class Runner:
  """OCR エンジンと LLM を必要になったときに1回だけ作り、PDF をまたいで使い回す"""

  def __init__(self, settings: Settings):
    self.settings = settings
    self._yomitoku = None
    self._yomitoku_page = None
    self._merger = None

  def yomitoku(self):
    if self._yomitoku is None:
      from .engines import YomitokuLines

      self._yomitoku = YomitokuLines(self.settings.device)
    return self._yomitoku

  def yomitoku_page(self):
    if self._yomitoku_page is None:
      from .engines import YomitokuPage

      self._yomitoku_page = YomitokuPage(self.settings.device)
    return self._yomitoku_page

  def merger(self):
    if self._merger is None:
      from .llm import LineMerger

      self._merger = LineMerger(thinking=self.settings.think, max_image_side=self.settings.image_side)
    return self._merger


def recognize(pages: list[int], images, runner: Runner, raw_path: Path) -> tuple[dict, dict]:
  """行ごとの2つの読みを集める。戻り値: (ページ番号 → 行のリスト, 処理時間)。
  --reuse-raw のときは、保存済みのページはそれを使い、足りないページだけ OCR する"""
  from . import layout

  settings = runner.settings
  saved = _load_saved(raw_path)
  result = {no: saved[no] for no in pages if settings.reuse_raw and no in saved}
  missing = [no for no in pages if no not in result]
  if result:
    log(f"  [ocr] 保存済みの結果を使う: {len(result)}ページ {raw_path}")
  times = {}
  if not missing:
    return result, times

  t = time.perf_counter()
  lines_by_page = layout.analyze({no: images(no) for no in missing}, settings.device)
  times["ndlocr"] = time.perf_counter() - t
  log(f"  [ndlocr] {len(missing)}ページ {sum(len(v) for v in lines_by_page.values())}行 {times['ndlocr']:.1f}秒")

  t = time.perf_counter()
  yomi = runner.yomitoku()
  for no in missing:
    lines = lines_by_page[no]
    texts = yomi.recognize(images(no), lines)
    result[no] = [
      {"id": x.id, "box": list(x.box), "vertical": x.vertical, "ndlocr": x.ndlocr, "yomitoku": y}
      for x, y in zip(lines, texts)
    ]
  times["yomitoku"] = time.perf_counter() - t
  log(f"  [yomitoku] {times['yomitoku']:.1f}秒")

  saved.update({no: result[no] for no in missing})
  _save(raw_path, saved)
  return result, times


def recognize_page(pages: list[int], images, runner: Runner, raw_path: Path) -> tuple[dict, float]:
  """YomiToku がページ全体から見つけた行を集める。戻り値: (ページ番号 → 行のリスト, 処理時間)"""
  settings = runner.settings
  saved = _load_saved(raw_path)
  result = {no: saved[no] for no in pages if settings.reuse_raw and no in saved}
  missing = [no for no in pages if no not in result]
  if result:
    log(f"  [yomitoku-page] 保存済みの結果を使う: {len(result)}ページ {raw_path}")
  if not missing:
    return result, 0.0

  t = time.perf_counter()
  analyzer = runner.yomitoku_page()
  for no in missing:
    result[no] = analyzer.recognize(images(no))
  seconds = time.perf_counter() - t
  log(f"  [yomitoku-page] {len(missing)}ページ {seconds:.1f}秒")

  saved.update({no: result[no] for no in missing})
  _save(raw_path, saved)
  return result, seconds


def merge_page(merger, image, rows: list[dict], glossary: Glossary) -> tuple[list[dict], str, str | None]:
  """1ページの行を LLM でまとめる。戻り値: (採用した読みつきの行, ページの方式, LLM の答えそのもの)

  - 答えにない番号の行は YomiToku の読みを使う（status: missing）
  - LLM が失敗したページは、全部の行を NDLOCR の読みで埋める（status: fallback）
  - YomiToku だけが見つけた行は、答えがないとき・LLM が失敗したときは出さない（空にする）。
    ただし必ず残す行（keep）は、答えがないとき・LLM が失敗したとき・空で返したときに YomiToku の読みを使う
  """
  if not rows:
    return [], "ocr:merge", None
  try:
    answer, content = merger.merge(image, rows, glossary.terms)
  except Exception as e:
    log(f"  [llm] 失敗: {e}")
    out = [{**r, "text": r["ndlocr"] or (r["yomitoku"] if r.get("keep") else ""), "status": "fallback"} for r in rows]
    return out, "ocr:ndlocr, merge失敗", None
  out = []
  for r in rows:
    if r.get("keep") and not answer.get(r["id"], "").strip():
      # 必ず残す行を LLM が空にした・答えなかったときは、YomiToku の読みを使う
      out.append({**r, "text": r["yomitoku"], "status": "kept"})
    elif r["id"] in answer:
      out.append({**r, "text": answer[r["id"]], "status": "llm"})
    else:
      text = "" if r.get("source") == "yomitoku-page" else r["yomitoku"]
      out.append({**r, "text": text, "status": "missing"})
  extra = sorted(set(answer) - {r["id"] for r in rows})
  if extra:
    log(f"  [llm] 入力にない番号を無視した: {', '.join(extra)}")
  return out, "ocr:merge", content


def convert_pdf(pdf_path: Path, page_spec: str | None, runner: Runner, name: str | None = None) -> dict:
  """1つの PDF を文字起こしし、テキストを保存して統計を返す。page_spec はページの指定（None なら全ページ）。
  name は出力の名前（None なら PDF の名前。名前がぶつかったときに main が番号をつける）"""
  name = name or pdf_path.stem
  settings = runner.settings
  started = time.perf_counter()
  n_pages = count_pages(pdf_path)
  selected = None
  if page_spec is not None:
    pages_list, over = parse_pages(page_spec, n_pages)
    if over:
      log(f"  [warn] {pdf_path.name} は {n_pages}ページまで。指定のうち p.{format_ranges(over)} はない")
    if not pages_list:
      log(f"  [warn] {pdf_path.name}: 処理するページがない（ページの指定: {page_spec}）")
    selected = set(pages_list)
  layers = extract_page_layers(pdf_path)
  # pdfminer とページ数がずれたときに備えて長さをそろえる
  layers = (layers + [PageLayer("", 0.0)] * n_pages)[:n_pages]

  glossary = load_glossary(find_dict_files(pdf_path, settings), settings.dict_mode)
  if glossary:
    names = ", ".join(str(p) for p in glossary.sources)
    log(f"  [dict] {len(glossary.terms)}語・類似 {len(glossary.variants)}件（{settings.dict_mode}）: {names}")

  # 判定: 次のどれかなら画像のページとみなして OCR にかける
  # - 空白を除いた文字数がしきい値未満
  # - ページの大部分を画像が占めている（ページ番号などだけがテキスト層にある画像のページ）
  pages = []
  for i, layer in enumerate(layers):
    if selected is not None and i + 1 not in selected:
      continue
    use_ocr = (
      settings.force_ocr
      or count_visible_chars(layer.text) < settings.min_chars
      or layer.image_ratio >= settings.image_ratio
    )
    pages.append({"page": i + 1, "method": "ocr" if use_ocr else "text", "text": layer.text})

  out_dir = settings.output
  raw_dir = out_dir / "raw"
  targets = [p for p in pages if p["method"] == "ocr"]
  seconds = {}
  lines_out = {}

  if targets:
    # ページの画像は一度だけ作り、OCR と LLM で使い回す
    cache = {}

    def images(no: int):
      if no not in cache:
        cache[no] = render_page(pdf_path, no - 1, settings.dpi)
      return cache[no]

    numbers = [p["page"] for p in targets]
    rows_by_page, seconds = recognize(numbers, images, runner, raw_dir / f"{name}.json")
    if settings.fill_missing:
      from .fill import add_missing

      words_by_page, seconds["yomitoku_page"] = recognize_page(
        numbers, images, runner, raw_dir / f"{name}.yomipage.json")
      for no in numbers:
        rows_by_page[no] = add_missing(rows_by_page[no], words_by_page[no], images(no).size, settings.fill_threshold,
                                       settings.fill_keep_chars)

    merger = runner.merger()
    t0 = time.perf_counter()
    for i, p in enumerate(targets):
      t1 = time.perf_counter()
      rows, method, content = merge_page(merger, images(p["page"]), rows_by_page[p["page"]], glossary)
      # 用語辞書の類似を正解に置き換える（OCR したページだけ）
      for r in rows:
        r["text"] = glossary.replace(r["text"])
      p["text"] = lines_to_text(rows)
      p["method"] = method
      lines_out[p["page"]] = {"method": method, "lines": rows, "llm_answer": content}
      n_missing = sum(r["status"] == "missing" for r in rows)
      added = [r for r in rows if r.get("source") == "yomitoku-page"]
      n_added = f"（YomiToku だけ {len(added)}行・残した {sum(bool(r['text'].strip()) for r in added)}行）" if added else ""
      log(f"  [llm] p.{p['page']} {len(rows)}行{n_added}{f'（答えなし {n_missing}行）' if n_missing else ''}"
          f" {time.perf_counter() - t1:.1f}秒 ({i + 1}/{len(targets)})")
    seconds["llm"] = time.perf_counter() - t0

  out_dir.mkdir(parents=True, exist_ok=True)
  out_path = out_dir / f"{name}.txt"
  out_path.write_text(format_pages(pages), encoding="utf-8")
  if lines_out:
    (out_dir / f"{name}.lines.json").write_text(
      json.dumps({str(k): lines_out[k] for k in sorted(lines_out)}, ensure_ascii=False, indent=1), encoding="utf-8")

  all_rows = [r for page in lines_out.values() for r in page["lines"]]
  stats = {
    "pdf": str(pdf_path),
    "output": str(out_path),
    "config": str(settings.config_path) if settings.config_path else None,
    "thinking": settings.think,
    "fill_missing": settings.fill_threshold if settings.fill_missing else None,
    "dict": [str(p) for p in glossary.sources],
    "dict_mode": settings.dict_mode,
    "pages": n_pages,
    "page_spec": page_spec,
    "selected_pages": sorted(selected) if selected is not None else None,
    "text_pages": len(pages) - len(targets),
    "ocr_pages": len(targets),
    "lines": len(all_rows),
    "status": {s: sum(r["status"] == s for r in all_rows) for s in ("llm", "kept", "missing", "fallback")},
    # YomiToku だけが見つけて足した行と、そのうち LLM が残した行
    "added": sum(r.get("source") == "yomitoku-page" for r in all_rows),
    "added_kept": sum(r.get("source") == "yomitoku-page" and bool(r["text"].strip()) for r in all_rows),
    "seconds": {k: round(v, 2) for k, v in seconds.items()},
    "total_seconds": round(time.perf_counter() - started, 2),
  }
  (out_dir / f"{name}.stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
  return stats


def build_parser() -> argparse.ArgumentParser:
  # 設定ファイルの値を使うため、オプションの既定値は None（指定しなかった）にする
  parser = argparse.ArgumentParser(
    description="PDF を文字起こしする（テキスト層 / OCR して LLM でまとめる）。"
                "設定は config/setting.yaml（--config で選べる）。CLI のオプションが優先")
  parser.add_argument("inputs", nargs="*", help="PDF ファイルまたはフォルダ（フォルダなら直下の *.pdf）。"
                                                "指定しなければ設定ファイルの input")
  parser.add_argument("--config", help="設定ファイル（名前なら config/<名前>.yaml。既定: config/setting.yaml）")
  parser.add_argument("-o", "--output", help="出力フォルダ（既定: 設定ファイルの output）")
  parser.add_argument("--pages", help="処理するページ（全部の PDF に使う。設定ファイルの pages より優先）。"
                                      "1-10・-10（最初〜10）・10-（10〜最後）・last3（最後の3ページ）・1,3,5-8")
  parser.add_argument("--dpi", type=int, help="OCR 用に画像にするときの解像度")
  parser.add_argument("--device", help="OCR の実行デバイス（cpu / cuda / mps）")
  parser.add_argument("--force-ocr", action=argparse.BooleanOptionalAction, default=None,
                      help="テキスト層があっても全ページ OCR にかける")
  parser.add_argument("--fill-missing", action=argparse.BooleanOptionalAction, default=None,
                      help="NDLOCR が見つけなかった行を、YomiToku のページ全体の解析で補う")
  parser.add_argument("--think", action=argparse.BooleanOptionalAction, default=None,
                      help="LLM の推論（考える過程）を使う（とても遅い）")
  parser.add_argument("--reuse-raw", action="store_true",
                      help="<出力>/raw/ に保存済みの OCR の結果があれば、OCR をやり直さずに使う")
  return parser


def main(argv: list[str] | None = None) -> int:
  args = build_parser().parse_args(argv)
  try:
    settings = config.load(args)
  except (ValueError, FileNotFoundError) as e:
    log(f"[error] {e}")
    return 2
  pdfs = collect_pdfs(settings.inputs)
  if not pdfs:
    log("処理する PDF がありません")
    return 1
  log(f"[config] {settings.config_path or '既定値だけ'} / 出力: {settings.output}")

  runner = Runner(settings)
  used: set[str] = set()
  for pdf_path, page_spec in pdfs:
    # 出力の名前がぶつかったら、2つ目以降に _2・_3 … をつける（上書きしないため）
    name, n = pdf_path.stem, 1
    while name in used:
      n += 1
      name = f"{pdf_path.stem}_{n}"
    used.add(name)
    # CLI の --pages があれば、全部の PDF でそちらを使う
    spec = settings.pages if settings.pages is not None else page_spec
    log(f"[start] {pdf_path.name}{f'（ページ: {spec}）' if spec else ''}")
    if name != pdf_path.stem:
      log(f"  [warn] 出力の名前がほかの PDF とぶつかるので {name} にする")
    stats = convert_pdf(pdf_path, spec, runner, name)
    detail = " / ".join(f"{k} {v}秒" for k, v in stats["seconds"].items())
    log(
      f"[done] {pdf_path.name}: {stats['pages']}ページ中"
      f" {stats['pages'] if stats['selected_pages'] is None else len(stats['selected_pages'])}ページ"
      f"（テキスト層 {stats['text_pages']} / OCR {stats['ocr_pages']}、{stats['lines']}行 {stats['status']}）"
      f" {detail + ' / ' if detail else ''}合計 {stats['total_seconds']}秒 -> {stats['output']}"
    )
  return 0


if __name__ == "__main__":
  sys.exit(main())
