#!/usr/bin/env bash
# Start or stop a disposable stock Nightscout and MongoDB for one parity run.
#
#   tests_parity/stock.sh start <profile>
#   tests_parity/stock.sh stop
#
# Resources are named from the run id stored in PARITY_STATE_DIR. stop removes
# only containers and the network that carry this run's disposable label.
# A second state directory is a second run and is not stopped or reused.
# GitHub Actions keeps one site per runner. Concurrent runs on one daemon
# require distinct PARITY_STATE_DIR values; the isolation test is the proof.
set -euo pipefail
umask 077

NS_IMAGE="docker.io/nightscout/cgm-remote-monitor:15.0.6@sha256:868f024f0aaf746aa9c6f639b4add7a78b07bcf4382f9955c5af61d413cad989"
MONGO_IMAGE="docker.io/library/mongo:5.0.32@sha256:5e3e87afd24d75e722884d777c5713d254f7e88ba65381b5d6484f75a21b73e3"
STATE_DIR="${PARITY_STATE_DIR:-${RUNNER_TEMP:-/tmp}/ns-parity}"
LABEL_DISPOSABLE=org.nightscout.parity.disposable
LABEL_RUN=org.nightscout.parity.run
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RUNTIME=(python3 "$ROOT/tests_parity/runtime.py")

load_identity() {
  local action="$1"
  mkdir -p "$STATE_DIR"
  if [[ "$action" == allocate ]]; then
    "${RUNTIME[@]}" allocate --state-dir "$STATE_DIR" >/dev/null
  else
    "${RUNTIME[@]}" load --state-dir "$STATE_DIR" >/dev/null
  fi
  # env.sh is written by runtime.py and contains only the identity assignments.
  # shellcheck disable=SC1091
  source "$STATE_DIR/env.sh"
  [[ "$RUN_ID" =~ ^[0-9a-f]{8}$ ]]
  [[ "$PORT" =~ ^[0-9]+$ ]]
  [[ "$NET" == "parity-net-$RUN_ID" ]]
  [[ "$MONGO" == "parity-mongo-$RUN_ID" ]]
  [[ "$NS" == "parity-ns-$RUN_ID" ]]
}

label_of() {
  local kind="$1" name="$2" key="$3"
  if [[ "$kind" == container ]]; then
    docker inspect --type container --format "{{ index .Config.Labels \"$key\" }}" "$name" 2>/dev/null || true
  else
    docker network inspect --format "{{ index .Labels \"$key\" }}" "$name" 2>/dev/null || true
  fi
}

owned() {
  local kind="$1" name="$2"
  [[ "$(label_of "$kind" "$name" "$LABEL_DISPOSABLE")" == true ]] \
    && [[ "$(label_of "$kind" "$name" "$LABEL_RUN")" == "$RUN_ID" ]]
}

remove_container() {
  local container="$1"
  if ! docker container inspect "$container" >/dev/null 2>&1; then
    return 0
  fi
  if ! owned container "$container"; then
    echo "Refusing to remove container $container: it is not run $RUN_ID" >&2
    return 1
  fi
  docker rm -fv "$container" >/dev/null
}

remove_network() {
  if ! docker network inspect "$NET" >/dev/null 2>&1; then
    return 0
  fi
  if ! owned network "$NET"; then
    echo "Refusing to remove network $NET: it is not run $RUN_ID" >&2
    return 1
  fi
  docker network rm "$NET" >/dev/null
}

stop() {
  if [[ ! -f "$STATE_DIR/identity.json" ]]; then
    echo "No parity identity in $STATE_DIR; nothing from this run to stop"
    return 0
  fi
  load_identity load
  remove_container "$NS"
  remove_container "$MONGO"
  remove_network
  rm -f -- "$STATE_DIR/secret" "$STATE_DIR/profile" "$STATE_DIR/identity.json" "$STATE_DIR/env.sh"
}

start() {
  local profile="$1"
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
    *)
      echo "unknown profile: $profile" >&2
      exit 2 ;;
  esac

  # A restart of this state directory replaces only this run. Other runs stay up.
  if [[ -f "$STATE_DIR/identity.json" ]]; then
    stop
  fi
  load_identity allocate
  local secret
  secret="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  printf '%s' "$secret" > "$STATE_DIR/secret"
  printf '%s' "$profile" > "$STATE_DIR/profile"
  chmod 600 "$STATE_DIR/secret" "$STATE_DIR/profile"

  docker network create \
    --label "$LABEL_DISPOSABLE=true" \
    --label "$LABEL_RUN=$RUN_ID" \
    "$NET" >/dev/null
  docker run -d --name "$MONGO" \
    --label "$LABEL_DISPOSABLE=true" \
    --label "$LABEL_RUN=$RUN_ID" \
    --network "$NET" \
    "$MONGO_IMAGE" >/dev/null
  docker run -d --name "$NS" \
    --label "$LABEL_DISPOSABLE=true" \
    --label "$LABEL_RUN=$RUN_ID" \
    --network "$NET" \
    -p "127.0.0.1:$PORT:1337" \
    -e NODE_ENV=production -e TZ=Etc/UTC -e INSECURE_USE_HTTP=true \
    -e MONGO_CONNECTION="mongodb://$MONGO:27017/nightscout" \
    -e API_SECRET="$secret" -e AUTH_DEFAULT_ROLES=readable \
    -e CUSTOM_TITLE=Parity -e PUMP_URGENT_CLOCK=10 -e ENABLE="careportal iob cob ar2 basal iage cage sage bage pump" \
    "${site[@]}" "$NS_IMAGE" >/dev/null

  if [[ "${PARITY_SYNTHETIC:-}" == 1 ]]; then
    echo "stock Nightscout ($profile) run $RUN_ID synthetic on $BASE_URL"
    return 0
  fi

  local _
  for _ in $(seq 1 90); do
    if curl -fsS "$BASE_URL/api/v1/status.json" >/dev/null 2>&1; then
      echo "stock Nightscout ($profile) run $RUN_ID is up at $BASE_URL"
      return 0
    fi
    sleep 2
  done
  echo "stock Nightscout did not start" >&2
  docker inspect --format 'container {{.Name}}: {{.State.Status}} (exit {{.State.ExitCode}})' "$NS" "$MONGO" >&2
  exit 1
}

case "${1:-}" in
  start) start "${2:?profile}" ;;
  stop) stop ;;
  *) echo "usage: $0 start <profile> | stop" >&2; exit 2 ;;
esac
