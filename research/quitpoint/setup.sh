#!/bin/bash
# 取回 DXTS 指定版本，打上补丁，装依赖（不跑依赖的安装脚本）
set -eu
cd "$(dirname "$0")"
mkdir -p vendor runs
test -d vendor/dxts && { echo "vendor/dxts 已存在，跳过"; exit 0; }
git clone -q https://github.com/portmantoad/dxts.git vendor/dxts
cd vendor/dxts
git checkout -q -b quitpoint-game d2e8b2e2d841bc1d2f8c5c67e30e32bb6aadf8cc
git apply ../../patches/dxts-game.patch
mkdir -p qp && cp ../../scripts/dry.ts qp/dry.ts
npx --yes pnpm@10 install --frozen-lockfile --ignore-scripts
npx playwright install chromium
