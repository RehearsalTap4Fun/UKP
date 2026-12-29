#!/bin/bash
# 用法：scripts/run-trial.sh <目标 id> <局数> <结果目录名> [网页端口，默认 5191]
# 花费上限写在 runs/budget.json，由 claude-metered.mjs 执行
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export DXTS_CLAUDE_BIN="$ROOT/scripts/claude-metered.mjs"
export DXTS_RUNS="$ROOT/runs/$3"
cd "$ROOT/vendor/dxts"
npx tsx packages/homunculus/src/cli.ts goals ../../trial --base-url "http://127.0.0.1:${4:-5191}" --abilities typical-phone --goal "$1" --seeds "$2"
