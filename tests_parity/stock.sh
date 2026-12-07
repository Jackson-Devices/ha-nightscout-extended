#!/usr/bin/env bash
# Start or stop a disposable stock Nightscout and MongoDB for the parity tests.
#
#   tests_parity/stock.sh start <profile> [version]
#   tests_parity/stock.sh stop
#
# Profiles set the site settings the parity tests compare against; site:<units>:<high>:<top>:<bottom>:<low>:
# <theme>:<alarm types> sets them directly (the threshold sweep). Versions (docs/parity/nightscout-versions.md):
#   15.0.9  latest stable, the gate (default)
#   14.2.6  a much earlier release, to trace behaviour that changed between versions
#   others  every official image from 14.1.0, for the compatibility table only (tests_parity/versions.py)
# Images are pinned by digest.
set -euo pipefail
umask 077

ns_image() {
  # The digest-pinned image comes from tests_parity/versions.py, the one list of releases.
  local here
  here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import versions
try:
    print(versions.release(sys.argv[2]).image)
except RuntimeError as error:
    sys.exit(str(error))' "$here" "$1"
}
MONGO_IMAGE="docker.io/library/mongo:5.0.32@sha256:5e3e87afd24d75e722884d777c5713d254f7e88ba65381b5d6484f75a21b73e3"
# PARITY_SLOT (0-9) runs several stock servers side by side: slot n serves on port 1337+n with its own
# containers, network and state directory. Slot 0, the default, keeps the original names.
SLOT="${PARITY_SLOT:-0}"
[[ "$SLOT" =~ ^[0-9]$ ]] || { echo "PARITY_SLOT must be 0-9" >&2; exit 2; }
SUFFIX=""; [[ "$SLOT" == 0 ]] || SUFFIX="-$SLOT"
STATE_DIR="${PARITY_STATE_DIR:-${RUNNER_TEMP:-/tmp}/ns-parity$SUFFIX}"
NET="parity-net$SUFFIX"
MONGO="parity-mongo$SUFFIX"
NS="parity-ns$SUFFIX"
PORT=$((1337 + SLOT))
LABEL=org.nightscout.parity.disposable

stop() {
  local container
  for container in "$NS" "$MONGO"; do
    if docker container inspect "$container" >/dev/null 2>&1; then
      if [[ $(docker inspect --format '{{ index .Config.Labels "org.nightscout.parity.disposable" }}' "$container") != true ]]; then
        echo "Refusing to remove unrelated container $container" >&2
        return 1
      fi
      docker rm -fv "$container" >/dev/null
    fi
  done
  rm -f -- "$STATE_DIR/secret" "$STATE_DIR/profile" "$STATE_DIR/version"
  if docker network inspect "$NET" >/dev/null 2>&1; then
    if [[ $(docker network inspect --format '{{ index .Labels "org.nightscout.parity.disposable" }}' "$NET") != true ]]; then
      echo "Refusing to remove unrelated network $NET" >&2
      return 1
    fi
    docker network rm "$NET" >/dev/null
  fi
}

start() {
  local profile="$1" version="${2:-15.0.9}"
  local NS_IMAGE
  NS_IMAGE="$(ns_image "$version")"
  local -a site
  case "$profile" in
    mgdl-default)
      site=(-e DISPLAY_UNITS=mg/dl) ;;
    mgdl-custom)
      site=(-e DISPLAY_UNITS=mg/dl -e BG_HIGH=250 -e BG_TARGET_TOP=170 -e BG_TARGET_BOTTOM=75 -e BG_LOW=0
            -e ALARM_TIMEAGO_WARN_MINS=20 -e THEME=colors) ;;
    mmol-custom)
      site=(-e DISPLAY_UNITS=mmol -e BG_HIGH=14 -e BG_TARGET_TOP=10 -e BG_TARGET_BOTTOM=4 -e BG_LOW=3.5
            -e THEME=colorblindfriendly) ;;
    site:*)
      # site:<units>:<BG_HIGH>:<BG_TARGET_TOP>:<BG_TARGET_BOTTOM>:<BG_LOW>:<THEME>:<simple|predict|both>, for the
      # threshold sweep (tests_parity/test_rendered_page.py). Values go to the server as configured; it adjusts
      # them itself. The last field is ALARM_TYPES: simplealarms, AR2 or both (lib/settings.js); ENABLE then
      # names neither, so the alarm types alone decide which alarm plugins run.
      local number='[0-9]+(\.[0-9]+)?'
      if [[ ! "$profile" =~ ^site:(mg/dl|mmol):($number):($number):($number):($number):(default|colors|colorblindfriendly):(simple|predict|both)$ ]]; then
        echo "bad site profile: $profile" >&2; exit 2
      fi
      IFS=: read -r _ units high top bottom low theme alarms <<< "$profile"
      local types="$alarms"; [[ "$alarms" == both ]] && types="simple predict"
      site=(-e "DISPLAY_UNITS=$units" -e "BG_HIGH=$high" -e "BG_TARGET_TOP=$top" -e "BG_TARGET_BOTTOM=$bottom"
            -e "BG_LOW=$low" -e "THEME=$theme" -e "ALARM_TYPES=$types" -e "ENABLE=careportal iob cob basal") ;;
    devices:default|devices:tuned)
      # The device plugins' own site (tests_parity/test_device_plugins.py): ages, uploader battery, pump and
      # closed loop enabled, with each plugin's stock defaults, or with every limit and display option changed.
      # The page draws a plugin's pill only if SHOW_PLUGINS names it (lib/settings.js: its default, dbsize, is not
      # empty, so enabled plugins are not added to it).
      site=(-e DISPLAY_UNITS=mg/dl -e "ENABLE=careportal iob cob basal cage sage iage bage upbat pump openaps loop"
            -e "SHOW_PLUGINS=iob cob basal cage sage iage bage upbat pump openaps loop")
      if [[ "$profile" == devices:tuned ]]; then
        site+=(-e CAGE_DISPLAY=days -e CAGE_INFO=20 -e CAGE_WARN=30 -e CAGE_URGENT=40
               -e SAGE_INFO=50 -e SAGE_WARN=60 -e SAGE_URGENT=70 -e IAGE_INFO=10 -e IAGE_WARN=20 -e IAGE_URGENT=30
               -e BAGE_DISPLAY=hours -e BAGE_INFO=100 -e BAGE_WARN=200 -e BAGE_URGENT=300
               -e "PUMP_FIELDS=reservoir battery status clock" -e PUMP_WARN_RES=50 -e PUMP_URGENT_RES=20
               -e PUMP_WARN_BATT_P=60 -e PUMP_URGENT_BATT_P=40 -e PUMP_WARN_BATT_V=1.5 -e PUMP_URGENT_BATT_V=1.4
               -e PUMP_WARN_CLOCK=10 -e PUMP_URGENT_CLOCK=20 -e PUMP_WARN_ON_SUSPEND=true
               -e UPBAT_WARN=50 -e UPBAT_URGENT=30 -e "OPENAPS_FIELDS=status-symbol status-label iob"
               -e OPENAPS_WARN=10 -e OPENAPS_URGENT=20 -e LOOP_WARN=10 -e LOOP_URGENT=20)
      fi ;;
    *)
      echo "unknown profile: $profile" >&2; exit 2 ;;
  esac

  stop
  mkdir -p "$STATE_DIR"
  local secret
  secret="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  printf '%s' "$secret" > "$STATE_DIR/secret"
  printf '%s' "$profile" > "$STATE_DIR/profile"
  printf '%s' "$version" > "$STATE_DIR/version"

  docker network create --label "$LABEL=true" "$NET" >/dev/null
  docker run -d --name "$MONGO" --label "$LABEL=true" --network "$NET" "$MONGO_IMAGE" >/dev/null
  docker run -d --name "$NS" --label "$LABEL=true" --network "$NET" -p "127.0.0.1:$PORT:1337" \
    -e NODE_ENV=production -e TZ=Etc/UTC -e INSECURE_USE_HTTP=true \
    -e MONGO_CONNECTION="mongodb://$MONGO:27017/nightscout" \
    -e API_SECRET="$secret" -e AUTH_DEFAULT_ROLES=readable \
    -e CUSTOM_TITLE=Parity -e ENABLE="careportal iob cob ar2 basal" \
    "${site[@]}" "$NS_IMAGE" >/dev/null

  for _ in $(seq 1 90); do
    if curl -fsS "http://127.0.0.1:$PORT/api/v1/status.json" >/dev/null 2>&1; then
      local served
      served="$(curl -fsS "http://127.0.0.1:$PORT/api/v1/status.json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])')"
      if [[ "$served" != "$version" ]]; then
        echo "stock server reports version $served, expected $version" >&2
        exit 1
      fi
      echo "stock Nightscout $version ($profile) is up"
      return 0
    fi
    sleep 2
  done
  echo "stock Nightscout did not start" >&2
  docker inspect --format 'container {{.Name}}: {{.State.Status}} (exit {{.State.ExitCode}})' "$NS" "$MONGO" >&2
  exit 1
}

case "${1:-}" in
  start) start "${2:?profile}" "${3:-15.0.9}" ;;
  stop) stop ;;
  *) echo "usage: $0 start <profile> [15.0.9|14.2.6] | stop" >&2; exit 2 ;;
esac
