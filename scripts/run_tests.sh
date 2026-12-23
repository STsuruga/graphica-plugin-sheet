#!/usr/bin/env bash
# テストをファイルごとに別のプロセスで、並列に走らせる(1つのプロセスにウィンドウを溜めない)。
# 使い方: bash scripts/run_tests.sh [pytest の引数...]
cd "$(dirname "$0")/.." || exit 1
PY=.venv/Scripts/python
[ -x "$PY" ] || PY=.venv/bin/python
[ -x "$PY" ] || PY=python
LOGS=$(mktemp -d)
pids=()
files=(tests/test_*.py)
for f in "${files[@]}"; do
  "$PY" -m pytest -q -p no:cacheprovider --basetemp="$LOGS/tmp_$(basename "$f" .py)" "$f" "$@" > "$LOGS/$(basename "$f").log" 2>&1 &
  pids+=($!)
done
status=0
for i in "${!pids[@]}"; do
  log="$LOGS/$(basename "${files[$i]}").log"
  if wait "${pids[$i]}"; then
    echo "ok   ${files[$i]}: $(tail -1 "$log")"
  else
    status=1
    echo "FAIL ${files[$i]}"
    tail -60 "$log"
  fi
done
rm -rf "$LOGS"
exit $status
