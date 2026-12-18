#!/bin/bash
# Double-click to start Recall in its own Terminal window. Paper money only.
# Stop it with Control-C or by closing this window. It never touches other programs.
cd "$(dirname "$0")" || exit 1
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
  echo "Python 3.9 or newer is needed. If macOS offers to install developer tools, accept, then open this file again."
  read -r -p "Press Return to close. "; exit 1
fi
if ! mkdir .running 2>/dev/null; then
  if kill -0 "$(cat .running/pid 2>/dev/null)" 2>/dev/null; then
    echo "Recall is already running in another window."; read -r -p "Press Return to close. "; exit 1
  fi
fi
echo $$ > .running/pid
trap 'rm -rf .running' EXIT
trap 'exit 0' INT TERM HUP
caffeinate -i -w $$ 2>/dev/null &
echo "Recall paper desk. Pretend money only. Control-C to stop."
opened=""
while true; do
  echo; echo "---------------- $(date '+%a %b %d, %I:%M %p') ----------------"
  python3 recall.py run && ok=yes || ok=""
  if [ -z "$opened" ] && [ -f live.html ]; then open -a Safari live.html && opened=yes; fi
  if [ -n "$ok" ] && [ ! -f exam.json ]; then echo; python3 recall.py exam; fi
  echo "Next check in 15 minutes."
  sleep 900
done
