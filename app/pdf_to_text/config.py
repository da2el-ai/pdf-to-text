"""設定（既定値・設定ファイル・CLI のオプションを合わせる）

優先順位: CLI のオプション → 設定ファイル → 既定値
- 設定ファイル: プロジェクトのルートの config/<設定名>.yaml（既定: config/setting.yaml）。書かなかった項目は既定値
- .env: プロジェクトのルートの .env（LLM の接続先と API キー。環境変数が先にあればそちらを使う）
- 設定ファイルに書いたパス（input・output）はプロジェクトのルートを基準にする。CLI で書いたパスは今のフォルダを基準にする

input の書き方（ファイルかフォルダ。フォルダなら直下の *.pdf 全部）:
  input: sample                 1つ
  input: [foo.pdf, sample2]     複数
  input:                        ページを指定する（path の代わりに file・folder と書いてもよい）
    - path: foo.pdf
      pages: 1-10
    - sample2                   文字列と混ぜてよい
pages の書き方: 1-10（始点〜終点）・-10（最初〜終点）・10-（始点〜最後）・last3（最後の3ページ）・1,3,5-8（組み合わせ）
"""

import copy
from dataclasses import dataclass
from pathlib import Path

import yaml
from dotenv import load_dotenv

# プロジェクトのルート（app/ の1つ上）
ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"
DEFAULT_CONFIG = "setting"

DEFAULTS = {
  "input": "sample",
  "output": "output",
  "dpi": 300,
  "device": "cpu",
  "text_layer": {"min_chars": 10, "image_ratio": 0.9, "force_ocr": False},
  "fill_missing": {"enabled": True, "threshold": 0.5, "keep_chars": 10},
  "llm": {"think": False, "image_side": 2048},
  "dict": {"project": True, "folder": True, "file": True, "mode": "merge"},
}
DICT_MODES = ("merge", "overwrite")
PATH_KEYS = ("path", "file", "folder")


@dataclass
class InputItem:
  path: Path
  pages: str | None  # ページの指定（文字列のまま。PDF のページ数がわかってから parse_pages で読む）


@dataclass
class Settings:
  inputs: list[InputItem]
  output: Path
  dpi: int
  device: str
  min_chars: int
  image_ratio: float
  force_ocr: bool
  fill_missing: bool
  fill_threshold: float
  fill_keep_chars: int
  think: bool
  image_side: int
  dict_project: bool
  dict_folder: bool
  dict_file: bool
  dict_mode: str
  pages: str | None  # CLI の --pages（あれば、全部の PDF でこちらを使う）
  reuse_raw: bool  # CLI だけ
  config_path: Path | None  # 読んだ設定ファイル（なければ None）


def _deep_merge(base: dict, over: dict, where: str = "") -> dict:
  """over の値で base を上書きした新しい dict。知らない項目は間違いとして止める"""
  out = copy.deepcopy(base)
  for key, value in (over or {}).items():
    if key not in base:
      raise ValueError(f"設定ファイルに知らない項目があります: {where}{key}")
    if isinstance(base[key], dict):
      if not isinstance(value, dict):
        raise ValueError(f"設定ファイルの {where}{key} は、下に項目を並べる形で書いてください")
      out[key] = _deep_merge(base[key], value, f"{where}{key}.")
    else:
      out[key] = value
  return out


def parse_pages(spec: str, total: int) -> tuple[list[int], list[int]]:
  """ページの指定を読む。戻り値: (処理するページ, PDF のページ数を超えていたページ)。書き方が正しくなければ ValueError

  1-10（始点〜終点）・-10（最初〜終点）・10-（始点〜最後）・last3（最後の3ページ）・7（1ページだけ）・1,3,5-8（組み合わせ）
  """
  import re

  wanted: set[int] = set()
  for part in str(spec).split(","):
    part = part.strip()
    if not part:
      continue
    if m := re.fullmatch(r"last(\d+)", part, re.IGNORECASE):
      n = int(m.group(1))
      if n < 1:
        raise ValueError(f"ページの指定が正しくありません: {part}（last のあとは1以上）")
      wanted.update(range(max(total - n + 1, 1), total + 1))
      continue
    m = re.fullmatch(r"(\d*)\s*-\s*(\d*)|(\d+)", part)
    if not m or (m.group(3) is None and not m.group(1) and not m.group(2)):
      raise ValueError(f"ページの指定が正しくありません: {part}（例: 1-10・-10・10-・last3・1,3,5-8）")
    if m.group(3) is not None:
      start = end = int(m.group(3))
    else:
      start = int(m.group(1)) if m.group(1) else 1
      end = int(m.group(2)) if m.group(2) else max(total, start)
    if start < 1 or end < start:
      raise ValueError(f"ページの指定が正しくありません: {part}（始点は1以上、終点は始点以上）")
    wanted.update(range(start, end + 1))
  return sorted(p for p in wanted if p <= total), sorted(p for p in wanted if p > total)


def _input_items(value, where: str) -> list[InputItem]:
  """設定ファイルの input を読む（パスはプロジェクトのルートを基準にする）"""
  values = value if isinstance(value, list) else [value]
  items = []
  for v in values:
    if isinstance(v, dict):
      keys = [k for k in PATH_KEYS if k in v]
      unknown = set(v) - set(PATH_KEYS) - {"pages"}
      if len(keys) != 1 or unknown:
        raise ValueError(f"{where} の input の項目は path（または file・folder）と pages で書いてください: {v}")
      pages = v.get("pages")
      items.append(InputItem(_root_path(str(v[keys[0]])), None if pages is None else str(pages)))
    elif isinstance(v, (str, int)):
      items.append(InputItem(_root_path(str(v)), None))
    else:
      raise ValueError(f"{where} の input の書き方が正しくありません: {v}")
  # ページの指定の書き方は、ここで確かめておく（PDF を読む前に止めるため）
  for item in items:
    if item.pages is not None:
      parse_pages(item.pages, 1)
  return items


def _root_path(value: str) -> Path:
  p = Path(value).expanduser()
  return p if p.is_absolute() else ROOT / p


def config_file(name: str | None) -> Path:
  """--config の値から設定ファイルのパスを決める（名前なら config/<名前>.yaml、.yaml で終わればパス）"""
  if not name:
    return CONFIG_DIR / f"{DEFAULT_CONFIG}.yaml"
  if name.endswith((".yaml", ".yml")):
    return Path(name)
  return CONFIG_DIR / f"{name}.yaml"


def load(args) -> Settings:
  """CLI の引数（argparse の結果。指定しなかったものは None）から設定を作る"""
  load_dotenv(ROOT / ".env")

  path = config_file(args.config)
  data = DEFAULTS
  config_path = None
  if path.is_file():
    data = _deep_merge(DEFAULTS, yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    config_path = path
  elif args.config:
    raise FileNotFoundError(f"設定ファイルがありません: {path}")

  def pick(cli_value, config_value):
    return config_value if cli_value is None else cli_value

  if args.inputs:
    inputs = [InputItem(Path(x), None) for x in args.inputs]
  else:
    inputs = _input_items(data["input"], str(config_path or "既定値"))
  if args.pages is not None:
    parse_pages(args.pages, 1)  # 書き方を確かめる
  output = Path(args.output) if args.output else _root_path(str(data["output"]))
  mode = data["dict"]["mode"]
  if mode not in DICT_MODES:
    raise ValueError(f"dict.mode は {' / '.join(DICT_MODES)} のどれかにしてください: {mode}")

  return Settings(
    inputs=inputs,
    output=output,
    dpi=int(pick(args.dpi, data["dpi"])),
    device=str(pick(args.device, data["device"])),
    min_chars=int(data["text_layer"]["min_chars"]),
    image_ratio=float(data["text_layer"]["image_ratio"]),
    force_ocr=bool(pick(args.force_ocr, data["text_layer"]["force_ocr"])),
    fill_missing=bool(pick(args.fill_missing, data["fill_missing"]["enabled"])),
    fill_threshold=float(data["fill_missing"]["threshold"]),
    fill_keep_chars=int(data["fill_missing"]["keep_chars"]),
    think=bool(pick(args.think, data["llm"]["think"])),
    image_side=int(data["llm"]["image_side"]),
    dict_project=bool(data["dict"]["project"]),
    dict_folder=bool(data["dict"]["folder"]),
    dict_file=bool(data["dict"]["file"]),
    dict_mode=mode,
    pages=args.pages,
    reuse_raw=bool(args.reuse_raw),
    config_path=config_path,
  )
