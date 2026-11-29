#!/bin/sh
# Two modes: run the pipeline once, or wait until RUN_AT (local time) every night and run it then.
# No cron daemon: one process, logs on stdout, exit code of a run visible in the log.
set -eu

mode="${1:-schedule}"
[ $# -gt 0 ] && shift          # the rest is passed to netex-nl-nightly
run_at="${RUN_AT:-03:00}"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] entrypoint: $*"; }

seconds_until() {
  now=$(date +%s)
  today=$(date -d "today $1" +%s 2>/dev/null || date -j -f '%Y-%m-%d %H:%M' "$(date +%F) $1" +%s)
  [ "$today" -le "$now" ] && today=$((today + 86400))
  echo $((today - now))
}

case "$mode" in
  once)
    exec netex-nl-nightly "$@"
    ;;
  version)
    exec netex-nl-validate --list-rules
    ;;
  schedule)
    log "nightly run at ${run_at} ${TZ:-UTC}; data ${DATA_DIR:-/data}, reports ${OUT_DIR:-/reports}"
    if [ "${RUN_ON_START:-0}" = "1" ]; then
      netex-nl-nightly "$@" || log "run failed, staying scheduled"
    fi
    while true; do
      wait_for=$(seconds_until "$run_at")
      log "sleeping ${wait_for}s until ${run_at}"
      sleep "$wait_for"
      netex-nl-nightly "$@" || log "run failed, staying scheduled"
    done
    ;;
  *)
    exec "$@"
    ;;
esac
