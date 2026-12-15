#!/usr/bin/env bash
set -euo pipefail
cd /opt/dnd-monitor
mkdir -p data
state() {
  echo "$1" > data/update-state.tmp
  mv data/update-state.tmp data/update-state
}
trap 'state failed' EXIT
state running
export GIT_TERMINAL_PROMPT=0
test "$(git branch --show-current)" = main
git diff --quiet HEAD --
git fetch https://github.com/dataklo/dnd-monitor.git refs/heads/main
test "$(git rev-parse HEAD)" != "$(git rev-parse FETCH_HEAD)"
git merge-base --is-ancestor HEAD FETCH_HEAD
git merge --ff-only FETCH_HEAD
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip check
systemctl restart dnd-monitor.service
for attempt in {1..20}; do
  if curl -fsS --max-time 2 http://127.0.0.1/api/config >/dev/null &&
     curl -fsS --max-time 2 http://127.0.0.1:5000/api/phones >/dev/null &&
     [[ "$(curl -sS --max-time 2 -o /dev/null -w '%{http_code}' http://127.0.0.1:5001/)" == 401 ]]; then
    state ok
    trap - EXIT
    exit 0
  fi
  sleep 1
done
exit 1
