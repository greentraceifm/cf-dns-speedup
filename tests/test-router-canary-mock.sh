#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
TMP_DIR="$(mktemp -d)"
BIN="$TMP_DIR/bin"
FAKE_EXISTING_PID=""
cleanup() {
  [ -z "$FAKE_EXISTING_PID" ] || kill "$FAKE_EXISTING_PID" 2>/dev/null || true
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT
mkdir -p "$BIN" "$TMP_DIR/app/candidate-staging"

cat > "$BIN/flock" <<'EOF'
#!/usr/bin/env sh
exit 0
EOF
cat > "$BIN/pidof" <<'EOF'
#!/usr/bin/env sh
printf '%s\n' "$FAKE_EXISTING_PID"
EOF
cat > "$BIN/nice" <<'EOF'
#!/usr/bin/env sh
[ "$1" = "-n" ] && shift 2
exec "$@"
EOF
cat > "$BIN/netstat" <<'EOF'
#!/usr/bin/env sh
printf 'Active Internet connections (only servers)\n'
printf 'Proto Recv-Q Send-Q Local Address           Foreign Address         State       PID/Program name\n'
printf 'tcp        0      0 127.0.0.1:1070          0.0.0.0:*               LISTEN      %s/xray\n' "$FAKE_EXISTING_PID"
if [ -s "$FAKE_CANARY_MARKER" ]; then
  printf 'tcp        0      0 127.0.0.1:19080         0.0.0.0:*               LISTEN      %s/xray\n' "$(cat "$FAKE_CANARY_MARKER")"
fi
EOF
cat > "$BIN/jq" <<'EOF'
#!/usr/bin/env sh
case "$1" in
  -e) exit 0 ;;
  -r) printf 'proxy\n' ;;
  *) printf '{"log":{"loglevel":"warning"},"inbounds":[],"outbounds":[{"protocol":"vmess","tag":"proxy","settings":{"address":"104.17.1.10"}}],"routing":{}}\n' ;;
esac
EOF
cat > "$BIN/curl" <<'EOF'
#!/usr/bin/env sh
case " $* " in
  *" -X GET https://api.cloudflare.com/"*)
    for arg do
      case "$arg" in
        *'&name=auto'|*'&name=auto'[1-4])
          printf '{"success":true,"result":[{"name":"%s","type":"A","content":"104.17.1.11"}]}\n' "${arg##*=}"
          exit 0 ;;
      esac
    done
    exit 64 ;;
  *' https://www.google.com/generate_204 '*|*' https://www.youtube.com/generate_204 '*)
    printf '204'; exit 0 ;;
  *" --socks5-hostname 127.0.0.1:19080 "*) ;;
  *) exit 64 ;;
esac
printf '%s\t20000000\t4194304\n' "${FIXTURE_CANARY_HTTP:-200}"
EOF
cat > "$BIN/fake-xray" <<'EOF'
#!/usr/bin/env bash
if [ "${2:-}" = "-test" ]; then
  if [[ -n ${FIXTURE_EXPECTED_PEER:-} ]]; then
    jq -e --arg ip "$FIXTURE_EXPECTED_PEER" '
      .inbounds[0].port == 19080 and .routing.rules[0].outboundTag == "proxy" and
      (.outbounds | length) == 2 and .outbounds[0].settings.address == $ip and
      .outbounds[1].protocol == "freedom"
    ' "${@: -1}" >/dev/null || exit 1
  fi
  exit 0
fi
printf '%s\n' "$$" > "$FAKE_CANARY_MARKER"
trap 'rm -f "$FAKE_CANARY_MARKER"; exit 0' TERM INT EXIT
while :; do sleep 1; done
EOF
chmod +x "$BIN"/*

printf 'config passwall\n' > "$TMP_DIR/passwall"
mkdir -p "$TMP_DIR/etc/passwall/acl/default"
printf '{"outbounds":[{"protocol":"vmess","tag":"proxy","settings":{"address":"104.17.1.10"}}]}\n' > "$TMP_DIR/etc/passwall/acl/default/global.json"
NOW="$(date +%s)"
OBSERVED_AT="$(date '+%F %T')"
HEADER=$'schema_version\texported_epoch\tobserved_at\tcandidate_ip\tdirect_MBps\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tstatus\tpath_mode\tcandidate_tier'
{
  printf '%s\n' "$HEADER"
  printf 'cfip-sidecar-candidates-v2\t%s\t%s\t104.17.1.10\t9.00\t4.20\t4.00\t4.00\t4.10\t200\t200\tlow\tsidecar_proxy\tobservation\n' "$NOW" "$OBSERVED_AT"
} > "$TMP_DIR/export.tsv"

sleep 600 &
FAKE_EXISTING_PID=$!
export FAKE_EXISTING_PID
export FAKE_CANARY_MARKER="$TMP_DIR/canary.pid"
export PATH="$BIN:$PATH"
export APP_DIR="$TMP_DIR/app"
export CONFIG_FILE="$TMP_DIR/missing.env"
export CFIP_CANDIDATE_GATE_LOCK="$TMP_DIR/gate.lock"
export CFST_PASSWALL_NODE_OBSERVE_LOCK="$TMP_DIR/observe.lock"
export CFIP_ROUTER_CANARY_XRAY_BIN="$BIN/fake-xray"
unset CFIP_ROUTER_CANARY_RUNTIME_JSON
export CFIP_ROUTER_CANARY_RUNTIME_JSON_FALLBACK="$TMP_DIR/etc/passwall/acl/default/global.json"
export CFIP_ROUTER_CANARY_PASSWALL_CONFIG="$TMP_DIR/passwall"
export CFIP_ROUTER_CANARY_PORT=19080

if [[ ${1:-} == --production-sync ]]; then
  rm "$BIN/flock" "$BIN/jq"
  command -v flock >/dev/null
  jq -n -e 'true' >/dev/null
  busybox_bin=$(command -v busybox)
  for applet in mv mktemp head; do ln -s "$busybox_bin" "$BIN/$applet"; done
  runtime=$CFIP_ROUTER_CANARY_RUNTIME_JSON_FALLBACK
  jq '.outbounds[0].settings.address="192.0.2.100" | .outbounds += [{"protocol":"freedom","tag":"direct"}]' \
    "$runtime" > "$TMP_DIR/runtime.json"
  mv "$TMP_DIR/runtime.json" "$runtime"
  # Install the same entry points and modes as the three-file transaction.
  cp "$ROOT/router-candidate-gate.sh" "$ROOT/cf-dns-speedup.sh" "$APP_DIR/"
  chmod 700 "$APP_DIR/"*.sh
  git -C "$ROOT" --no-replace-objects cat-file blob \
    e074e4bf7ea2e15187a384f79078b4caa0c0e7b1:sidecar-auto-sync.sh > "$APP_DIR/sidecar-auto-sync.sh"
  read -r sync_digest _ < <(sha256sum "$APP_DIR/sidecar-auto-sync.sh")
  [[ $sync_digest == dbc5ef6f5b4fbb447fef5d6ea5df0f697eaad0ee7eb47c99e152b5e1b109842e ]]
  export CFIP_AUTO_SYNC_LOCK_FILE="$TMP_DIR/sidecar.lock" LOCK_DIR="$TMP_DIR/main.lock"
  export CFIP_ROUTER_CANARY_SIDECAR_LOCK_FILE="$CFIP_AUTO_SYNC_LOCK_FILE"
  export CFIP_AUTO_SYNC_PRIMARY_RECORDS='auto auto1 auto2'
  export CFIP_AUTO_SYNC_RECORDS='auto3 auto4'
  export CFIP_AUTO_SYNC_RESERVE_ENABLED=1
  export CONFIG_FILE="$APP_DIR/config.env"
  cp "$ROOT/config.example.env" "$CONFIG_FILE"
  printf '\nCF_RECORD_NAMES="auto auto1 auto2 auto3 auto4"\n' >> "$CONFIG_FILE"
  (
    # Sourcing the production script defines its own EXIT trap and resets TMP_DIR.
    fixture_dir=$TMP_DIR
    source "$APP_DIR/sidecar-auto-sync.sh"
    trap - EXIT INT TERM
    TMP_DIR=$fixture_dir
    exec 9>"$LOCK_FILE"
    flock -n 9
    load_config
    validate_target_records
    pull_reserve_export() {
      printf 'schema_version\texported_epoch\tobserved_at\tcandidate_ip\tdirect_MBps\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\treserve_tier\n' > "$1"
    }
    ingest_reserve_observation > "$TMP_DIR/import.log"
    grep -Fq 'reserve observation result: no_candidates' "$TMP_DIR/import.log" || {
      cat "$TMP_DIR/import.log" "$TMP_DIR/emergency-reserve.out" >&2; exit 1;
    }
    "$GATE_SCRIPT" import "$TMP_DIR/export.tsv" >/dev/null
    for slot in auto auto1 auto2 auto3 auto4; do printf '%s\t104.17.1.11\n' "$slot"; done > "$TMP_DIR/slots"
    build_canary_plan "$TMP_DIR/slots" "$TMP_DIR/plan"
    grep -Fxq $'104.17.1.10\t'"$NOW"$'\tstaging' "$TMP_DIR/plan"
    # Seed two days of passing synthetic history. The third day comes from the gate itself.
    for mode in candidate primary; do
      history=$CANARY_HISTORY_FILE; ip=104.17.1.10; path_mode=router_isolated_xray
      if [[ $mode == primary ]]; then
        history=$PRIMARY_CANARY_HISTORY_FILE; ip=104.17.1.11; path_mode=router_primary_isolated_xray
      fi
      printf 'observed_at\tcandidate_ip\tsource_export_epoch\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\tpath_mode\n' > "$history"
      for days in 2 1; do
        epoch=$((NOW - days * 86400))
        printf '%s\t%s\t%s\t4.00\t4.00\t4.00\t4.00\t200\t200\t20000000\t20000000\tpass\t%s\n' \
          "$(date -d "@$epoch" '+%F %T')" "$ip" "$epoch" "$path_mode" >> "$history"
      done
    done
    FIXTURE_EXPECTED_PEER=104.17.1.10 run_canaries "$TMP_DIR/plan"
    "$GATE_SCRIPT" qualify >/dev/null
    refresh_watchlist "$TMP_DIR/plan"
    validate_watchlist
    build_canary_plan "$TMP_DIR/slots" "$TMP_DIR/retained"
    grep -Fxq $'104.17.1.10\t'"$NOW"$'\tretained' "$TMP_DIR/retained"
    choose_qualified_candidates "$TMP_DIR/chosen" "$TMP_DIR/retained"
    [[ $(cat "$TMP_DIR/chosen") == $'104.17.1.10\t3\t4.00\t4.00' ]]
    FIXTURE_EXPECTED_PEER=104.17.1.11 run_primary_canaries "$TMP_DIR/slots"
    "$GATE_SCRIPT" primary-qualify >/dev/null
    [[ $(wc -l < "$PRIMARY_CANARY_HISTORY_FILE") -eq 4 ]]
    primary_ip_is_qualified 104.17.1.11 "$PRIMARY_QUALIFIED_FILE" "$QUALIFIED_FILE"
    if flock -n "$LOCK_FILE" -c true; then echo 'parent sync lock was released' >&2; exit 1; fi
  )
  kill -0 "$FAKE_EXISTING_PID"
  [[ ! -e $FAKE_CANARY_MARKER ]]
  printf 'sync_sha256=%s reserve=no_candidates candidate=qualified primary=qualified parent_lock=held\n' "$sync_digest"
  bash "$ROOT/tests/fixtures/vm36-empty-sync.sh" "$TMP_DIR" "$HEADER"
  echo 'production_sync_compat=pass'
  exit 0
fi

bash "$ROOT/router-candidate-gate.sh" import "$TMP_DIR/export.tsv" >/dev/null
bash "$ROOT/router-candidate-gate.sh" canary 104.17.1.10 > "$TMP_DIR/canary.out"
grep -q 'min=4.00MB/s status=pass' "$TMP_DIR/canary.out"
awk -F '\t' 'NR == 2 && $2 == "104.17.1.10" && $6 == "4.00" && $12 == "pass" {found=1} END {exit found ? 0 : 1}' \
  "$APP_DIR/router-candidate-canary.latest.tsv"
kill -0 "$FAKE_EXISTING_PID" 2>/dev/null || { echo "existing Xray process was stopped" >&2; exit 1; }
[ ! -e "$FAKE_CANARY_MARKER" ] || { echo "isolated Xray marker remains" >&2; exit 1; }
if find /tmp -maxdepth 1 -type d -name 'cfip-router-canary.*' | grep -q .; then
  echo "isolated canary left a temporary credential directory" >&2
  exit 1
fi

echo "router canary mock test passed"
