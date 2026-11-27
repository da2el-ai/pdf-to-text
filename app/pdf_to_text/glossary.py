"""用語辞書（YAML）

書き方: 正解の用語をキーにし、類似（OCR の誤記）をリストで並べる。類似がなければ空リスト。

  サンプル用語:
    - サンプノレ用語
    - サンブル用語
  キット: []

読む順番（設定で無効にしたもの・ないものは飛ばす）:
  1. プロジェクトの辞書（config/dict.yaml）
  2. PDF と同じフォルダの dict.yaml
  3. PDF と同じフォルダの <PDF名>_dict.yaml

後から読んだ辞書の合わせ方（用語ごと。前の辞書にしかない用語は残る）:
  - merge: 同じ用語の類似をつなげる（item = [...item, ...newitem]。重複は1つにする）
  - overwrite: 同じ用語の類似を、後から読んだもので置き換える（item = newitem）
同じ類似が別々の用語に書かれていたら、後から読んだほうを使う。
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .config import CONFIG_DIR, Settings


@dataclass
class Glossary:
  terms: list[str] = field(default_factory=list)  # 正解の用語（LLM に渡す）
  variants: dict[str, str] = field(default_factory=dict)  # 類似 → 正解（機械的に置き換える）
  sources: list[Path] = field(default_factory=list)  # 読んだファイル（読んだ順）

  def __bool__(self) -> bool:
    return bool(self.terms)

  def replace(self, text: str) -> str:
    """類似の表記を正解に置き換える（長い類似から先に置き換え、短いものが一部に当たるのを防ぐ）"""
    if not self.variants:
      return text
    keys = sorted(self.variants, key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(k) for k in keys))
    return pattern.sub(lambda m: self.variants[m.group(0)], text)


def _load_file(path: Path) -> dict[str, list[str]]:
  data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
  if not isinstance(data, dict):
    raise ValueError(f"辞書の形式が正しくありません（用語: [類似, ...] の形にしてください）: {path}")
  result = {}
  for term, variants in data.items():
    if variants is None:
      variants = []
    if not isinstance(variants, list):
      raise ValueError(f"辞書の類似はリストで書いてください: {path} の {term}")
    result[str(term)] = [str(v) for v in variants if v is not None and str(v)]
  return result


def find_dict_files(pdf_path: Path, settings: Settings) -> list[Path]:
  """読む辞書のファイルを、読む順に返す（同じファイルは1回だけ）"""
  candidates = []
  if settings.dict_project:
    candidates.append(CONFIG_DIR / "dict.yaml")
  if settings.dict_folder:
    candidates.append(pdf_path.parent / "dict.yaml")
  if settings.dict_file:
    candidates.append(pdf_path.parent / f"{pdf_path.stem}_dict.yaml")
  found = []
  for path in candidates:
    if path.is_file() and all(path.resolve() != f.resolve() for f in found):
      found.append(path)
  return found


def load_glossary(files: list[Path], mode: str = "merge") -> Glossary:
  """辞書を読む順に読んで合わせる"""
  # 用語 → [(類似, 読んだファイルの番号), ...]（番号は「後から読んだほうを使う」ために持つ）
  entries: dict[str, list[tuple[str, int]]] = {}
  for index, path in enumerate(files):
    for term, variants in _load_file(path).items():
      new = [(v, index) for v in variants]
      if mode == "merge" and term in entries:
        seen = {v for v, _ in entries[term]}
        entries[term] += [(v, i) for v, i in new if v not in seen and not seen.add(v)]
      else:
        entries[term] = list(dict((v, (v, i)) for v, i in new).values())

  glossary = Glossary(terms=list(entries), sources=list(files))
  # 読んだ順に並べて入れ、同じ類似は後から読んだほうで上書きする
  pairs = sorted(((i, v, term) for term, items in entries.items() for v, i in items), key=lambda x: x[0])
  for _, variant, term in pairs:
    if variant != term:
      glossary.variants[variant] = term
  # 正解の用語そのものは置き換えの対象から外す（別の用語の類似に書かれていても壊さない）
  for term in glossary.terms:
    glossary.variants.pop(term, None)
  return glossary
