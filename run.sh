#!/bin/bash
# pdf-to-text を実行する（app/ の uv プロジェクトを使う）
# 例:
#   ./run.sh                          config/setting.yaml の input を処理する
#   ./run.sh sample/xxx.pdf           入力を指定する
#   ./run.sh --config novel --pages 2-5
#   ./run.sh --help                   オプションの一覧
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
# ほかの仮想環境が有効になっていても、app/ の環境を使う
unset VIRTUAL_ENV
exec uv run --project "$ROOT/app" pdf-to-text "$@"
