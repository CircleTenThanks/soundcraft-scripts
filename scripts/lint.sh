#!/usr/bin/env bash
set -euo pipefail

# Python / QML の一括自動整形・静的解析スクリプト
# 使い方:
#   ./scripts/lint.sh          # 自動整形 + リントを実行
#   ./scripts/lint.sh --check  # 変更を加えずチェックのみ実行（CI用）

CHECK_ONLY=false
if [[ "${1:-}" == "--check" ]]; then
  CHECK_ONLY=true
fi

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

PY_FILES=()
if [[ -d "scripts" ]]; then
  while IFS= read -r -d '' file; do
    PY_FILES+=("$file")
  done < <(find scripts -type f -name "*.py" -print0)
fi

QML_FILES=()
if [[ -d "scripts" ]]; then
  while IFS= read -r -d '' file; do
    QML_FILES+=("$file")
  done < <(find scripts -type f -name "*.qml" -print0)
fi

if [[ ${#PY_FILES[@]} -gt 0 ]]; then
  if [[ "$CHECK_ONLY" == true ]]; then
    echo ">>> ruff format --check"
    uv run ruff format --check "${PY_FILES[@]}"
    echo ">>> ruff check"
    uv run ruff check "${PY_FILES[@]}"
  else
    echo ">>> ruff format"
    uv run ruff format "${PY_FILES[@]}"
    echo ">>> ruff check --fix"
    uv run ruff check --fix "${PY_FILES[@]}"
  fi
else
  echo ">>> Python ファイルがないため ruff をスキップしました"
fi

if [[ ${#QML_FILES[@]} -gt 0 ]]; then
  if [[ "$CHECK_ONLY" == true ]]; then
    echo ">>> pyside6-qmlformat (check)"
    for qml in "${QML_FILES[@]}"; do
      if ! diff -u "$qml" <(uv run pyside6-qmlformat "$qml"); then
        echo "フォーマット差分を検出しました: $qml" >&2
        exit 1
      fi
    done
  else
    echo ">>> pyside6-qmlformat -i"
    uv run pyside6-qmlformat -i "${QML_FILES[@]}"
  fi

  echo ">>> pyside6-qmllint"
  uv run pyside6-qmllint "${QML_FILES[@]}"
else
  echo ">>> QML ファイルがないため qmlformat / qmllint をスキップしました"
fi

echo ">>> すべてのチェックが完了しました"
