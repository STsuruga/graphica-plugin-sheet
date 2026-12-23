#!/usr/bin/env bash
# テストをファイルごとに別のプロセスで、並列に走らせる(1つのプロセスにウィンドウを溜めない)。
# 使い方: bash scripts/run_tests.sh [pytest の引数...]
cd "$(dirname "$0")/.." || exit 1
PY=.venv/Scripts/python
[ -x "$PY" ] || PY=.venv/bin/python
[ -x "$PY" ] || PY=python
LOGS=$(mktemp -d)
pids=()
# 「ファイル|-k の条件」。時間のかかるファイルは、条件とその逆の2つに分ける
split="clicking or shift_click or pressing or keys_never"
jobs=()
for f in tests/test_*.py; do
  if [ "$f" = tests/test_frozen.py ]; then
    jobs+=("$f|$split" "$f|not ($split)")
  else
    jobs+=("$f|")
  fi
done
for i in "${!jobs[@]}"; do
  f="${jobs[$i]%%|*}"
  "$PY" -m pytest -q -p no:cacheprovider --basetemp="$LOGS/tmp_$i" -k "${jobs[$i]#*|}" "$f" "$@" > "$LOGS/$i.log" 2>&1 &
  pids+=($!)
done
status=0
for i in "${!pids[@]}"; do
  log="$LOGS/$i.log"
  f="${jobs[$i]%%|*}"
  if wait "${pids[$i]}"; then
    echo "ok   $f: $(tail -1 "$log")"
  else
    status=1
    echo "FAIL $f"
    tail -60 "$log"
  fi
done
rm -rf "$LOGS"
exit $status
