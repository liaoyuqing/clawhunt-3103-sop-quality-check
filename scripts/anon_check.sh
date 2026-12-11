#!/usr/bin/env bash
# 匿名可读性自检：不需要任何凭据，验证公开仓库可匿名拉取。
# 用法：bash scripts/anon_check.sh
# 退出码 0 表示 codeload zip 与 raw README 都返回 200。

set -u

REPO="${1:-liaoyuqing/clawhunt-3103-sop-quality-check}"
BRANCH="${2:-main}"
RAW="https://raw.githubusercontent.com/${REPO}/${BRANCH}/README.md"
ZIP="https://codeload.github.com/${REPO}/zip/refs/heads/${BRANCH}"

fail=0

zip_code=$(curl -sS -L -o /dev/null -w '%{http_code}' "$ZIP")
zip_size=$(curl -sS -L -o /dev/null -w '%{size_download}' "$ZIP")
raw_code=$(curl -sS -L -o /dev/null -w '%{http_code}' "$RAW")
raw_size=$(curl -sS -L -o /dev/null -w '%{size_download}' "$RAW")

echo "codeload_zip=$zip_code bytes=$zip_size"
echo "raw_readme=$raw_code bytes=$raw_size"

if [ "$zip_code" != "200" ]; then
  echo "FAIL: codeload zip 返回 $zip_code，期望 200"
  fail=1
fi
if [ "$raw_code" != "200" ]; then
  echo "FAIL: raw README 返回 $raw_code，期望 200"
  fail=1
fi

if [ "$fail" -eq 0 ]; then
  echo "PASS: 仓库可匿名读取（无需任何凭据）"
fi
exit "$fail"
