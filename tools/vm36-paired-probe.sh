#!/usr/bin/env bash
# Manual shadow measurement. Run with bash on VM36.
set -Eeuo pipefail
ROOT="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
. "$ROOT/router-candidate-gate.sh"
export LC_ALL=C

OBJECT_URL=https://greentrace-speedtest.pages.dev/20mb.bin
OBJECT_BYTES=8388608
FULL_SHA256=ae07013a948fc3b2bbe699e25522e6d6e20e0bc298fceb051a755f3a860b32f3
PAIR_HEADER=$'task_id\tsequence\tpath_mode\tstart_epoch\texpires_epoch\trequested_candidate\tproxy_pid\tsocks_port\tcurl_local\toutbound_local\tactual_peer\tattribution\tprofile_sha256\turl\texpected_bytes\thttp\treceived_bytes\telapsed_s\tMiBps\tbody_sha256\tcurl_rc\ttransfer\tcorroborated_peer\tcorroboration'
PAIR_DIR=""
DOWNLOAD_PID=""
STOP_REASON=""
LEGS_STARTED=0

# Reserve the entire four-leg run under the project lock. No refunds on
# partial downloads, termination or retries. Beijing has a fixed UTC+8 offset.
reserve_pair_budget() (
  local now="$1" size="$2" file="$APP_DIR/shadow-download.budget" previous=0 spent=0 day temp
  umask 077
  [[ "$now" =~ ^[1-9][0-9]{9}$ && ( "$size" == 8388608 || "$size" == 20971520 ) ]] || return 1
  day=$(((now+28800)/86400))
  (( (now+28800)%86400 < 86100 )) || return 1
  [[ ! -L "$file" && ! -L "$file.lock" ]] || return 1
  exec 7>>"$file.lock" || return 1
  flock -n 7 || return 1
  if [[ -e "$file" ]]; then
    [[ -f "$file" && "$(wc -c <"$file")" -le 24 ]] || return 1
    IFS=' ' read -r previous spent <"$file" || return 1
    [[ "$previous" =~ ^[1-9][0-9]{9}$ && "$spent" =~ ^(0|[1-9][0-9]{0,9})$ ]] || return 1
    cmp -s "$file" <(printf '%s %s\n' "$previous" "$spent") || return 1
    (( previous <= now && spent <= 1073741824 )) || return 1
    if (( (previous+28800)/86400 < day )); then spent=0; fi
  fi
  case "$#:${3-}:$size" in
    2::*) spent=$((spent+4*size)) ;;
    3:renew:20971520|3:calibrate:20971520) spent=$((spent+2*size)) ;;
    *) return 1 ;;
  esac
  (( spent <= 1073741824 )) || return 1
  temp="$(mktemp "$file.XXXXXX")" || return 1
  trap 'rm -f "$temp"' EXIT
  printf '%s %s\n' "$now" "$spent" >"$temp" && mv -f "$temp" "$file"
)

stop_download() {
  local stat_line
  if [[ -n "$DOWNLOAD_PID" ]] && read -r stat_line 2>/dev/null <"/proc/$DOWNLOAD_PID/stat"; then
    # Check this shell is still the parent before signalling its background curl.
    [[ "${stat_line##*) }" != ?\ "$BASHPID"\ * ]] || kill -TERM "$DOWNLOAD_PID" 2>/dev/null || true
  fi
}

pair_cleanup() {
  # A signal may arrive during sampling. The owned curl has a 40 s deadline.
  if [[ -n "$DOWNLOAD_PID" ]]; then stop_download; wait "$DOWNLOAD_PID" 2>/dev/null || true; fi
  cleanup_canary
  if [[ -n "$PAIR_DIR" ]]; then
    rm -f "$PAIR_DIR"/{body,headers,metrics,rows.partial}
    if [[ ! -e "$PAIR_DIR/samples.tsv" ]]; then rmdir "$PAIR_DIR" || true; fi
  fi
}

listener_pid() {
  snapshot_xray_listeners | awk -F '[|/]' -v port=":$1" '
    $1 ~ port "$" && $2 ~ /^[1-9][0-9]*$/ && $3 == "xray" {n++; pid=$2}
    END {if (n == 1) print pid; else exit 1}'
}

tcp_opens() {
  awk '$1=="Tcp:" && !header {
         for (i=2;i<=NF;i++) {if ($i=="ActiveOpens") a=i; if ($i=="PassiveOpens") p=i}
         header=1; next
       }
       $1=="Tcp:" && a && p && $a ~ /^[0-9]+$/ && $p ~ /^[0-9]+$/ {print $a, $p; ok=1}
       END {if (!ok) exit 1}' /proc/net/snmp
}

# Parse one complete BusyBox/net-tools TCP table. Never persist other clients' tuples.
# Output "wait", "busy", "invalid", or the three endpoints seen simultaneously.
socket_frame() {
  local owner="$1" client="$2" port="$3" upstream_port="$4" pinned="${5:-}"
  netstat -ntp 2>/dev/null | awk -v owner="$owner/xray" -v client="$client/curl" \
    -v socks="127.0.0.1:$port" -v upstream=":$upstream_port" -v pinned="$pinned" '
    $1=="Proto" && /PID\/Program/ {header=1; next}
    $1=="tcp" || $1=="tcp6" {
      l=$4; r=$5
      # BusyBox and net-tools may display v4-mapped sockets differently.
      sub(/^\[?::ffff:/,"",l); sub(/\]:/,":",l)
      sub(/^\[?::ffff:/,"",r); sub(/\]:/,":",r)
      if (NF != 7) {malformed++; next}
      if (socks=="127.0.0.1:1070" && $7=="-" && $6!="TIME_WAIT" && $6!="FIN_WAIT1" && $6!="FIN_WAIT2") unattributed++
      if ($7==client && r==socks && $6=="ESTABLISHED") {nc++; cl=l}
      if ($7!=owner) next
      if (pinned!="" && r==pinned && $6=="ESTABLISHED") matched=1
      if (client=="0/curl") {
        if (!(socks=="127.0.0.1:19080" && r==pinned && $6=="ESTABLISHED")) busy=1
        next
      }
      if (l==socks && r ~ /^127\.0\.0\.1:[0-9]+$/) {
        if ($6=="ESTABLISHED") {ni++; inbound=r}
      } else if (r ~ /^[0-9.]+:[0-9]+$/ && r ~ upstream "$" && l!=socks) {
        if ($6=="ESTABLISHED") {no++; ol=l; peer=r}
      } else busy=1
    }
    END {
      if (!header || malformed || unattributed) {
        status="invalid"
        printf "socket_frame_invalid header=%d malformed=%d unattributed=%d\n",header,malformed,unattributed > "/dev/stderr"
      }
      else if (busy || nc>1 || ni>1 || no>1 || (nc && ni && cl!=inbound)) status="busy"
      else if (nc==1 && ni==1 && no==1 && cl==inbound) status=cl " " ol " " peer
      else status="wait"
      print status ((header && matched && client!="0/curl") ? "|" pinned : "")
    }'
}

download_range() {
  # Bash counts KiB for this limit. It also bounds writes with an unknown Content-Length.
  local -a range=(--range "0-$((OBJECT_BYTES-1))")
  if [[ "$OBJECT_BYTES" == 20971520 ]]; then range=(); fi
  ulimit -f "$(((OBJECT_BYTES+1023)/1024))" || return 1
  exec nice -n 10 curl -q -sS --globoff --http1.1 --proto '=https' \
    --noproxy '' --socks5-hostname "127.0.0.1:$1" --connect-timeout 8 --max-time 40 \
    --limit-rate 12M --max-filesize "$OBJECT_BYTES" "${range[@]}" \
    -H 'Accept-Encoding: identity' -D "$PAIR_DIR/headers" -o "$PAIR_DIR/body" \
    -w '%{http_code}\t%{size_download}\t%{time_total}\t%{local_port}\n' "$OBJECT_URL"
}

range_matches() {
  awk -v last="$((OBJECT_BYTES-1))" '
    /^HTTP\// {count=0; ok=0}
    tolower($1)=="content-range:" {
      sub(/\r$/, ""); count++
      split($3, span, "/")
      ok=(NF==3 && tolower($2)=="bytes" && span[1]=="0-" last &&
          span[2] ~ /^[0-9]+$/ && span[2]+0>last)
    }
    END {exit !(ok && count==1)}' "$PAIR_DIR/headers"
}

response_matches() {
  if [[ "$OBJECT_BYTES" == 20971520 ]]; then
    [[ "$1" == 200 && "$2" == "$FULL_SHA256" ]] &&
      awk '/^HTTP\// {ok=($1=="HTTP/1.1" && $2=="200")}
           tolower($1)=="content-range:" {ok=0}
           END {exit !ok}' "$PAIR_DIR/headers"
  else
    [[ "$1" == 206 ]] && range_matches
  fi
}

measure_leg() {
  local seq="$1" path="$2" owner="$3" port="$4" candidate="$5" upstream="$6" slots="$7"
  local profile="$8" pinned="$9" prod="${10}" started ended before="" after="" baseline frame seen="" reason="" rc=0
  local http=000 bytes=0 elapsed=0 local_port=0 transfer=failed digest=unknown rate=unknown
  local client_ep=unknown out_local=unknown peer=unknown endpoint addr opens accepts opens2 accepts2
  local corroborated=unknown corroboration=none
  started="$(date +%s)"
  if [[ "$path" == production_socks_1070 ]]; then
    before="$(tcp_opens)" || { STOP_REASON=production_counters_unreadable; return; }
    read -r opens accepts <<<"$before"
  fi
  if [[ "$path" == candidate_isolated_xray && "$(socket_frame "$prod" 0 1070 "$upstream")" != wait ]]; then
    STOP_REASON=production_busy_or_unreadable_before_leg
    return
  fi
  baseline="$(socket_frame "$owner" 0 "$port" "$upstream" "$pinned")" || baseline=invalid
  if [[ "$baseline" != wait ]]; then STOP_REASON=baseline_busy_or_unreadable; return; fi
  if [[ "$path" == production_socks_1070 && "$(tcp_opens)" != "$before" ]]; then
    STOP_REASON=production_opens_during_preflight
    return
  fi
  : >"$PAIR_DIR/body"; : >"$PAIR_DIR/headers"
  download_range "$port" >"$PAIR_DIR/metrics" 2>/dev/null &
  DOWNLOAD_PID=$!
  LEGS_STARTED=$((LEGS_STARTED+1))
  while kill -0 "$DOWNLOAD_PID" 2>/dev/null; do
    frame="$(socket_frame "$owner" "$DOWNLOAD_PID" "$port" "$upstream" "$pinned")" || frame=invalid
    if [[ "$frame" == *"|"* && "$path" == production_socks_1070 ]]; then
      corroborated="${frame#*|}"
      corroboration=literal_config_and_pid_socket
    fi
    frame="${frame%%|*}"
    case "$frame" in
      wait) ;;
      invalid|busy) STOP_REASON=ambiguous_socket_table ;;
      *) if [[ -n "$seen" && "$seen" != "$frame" ]]; then STOP_REASON=socket_changed; fi
         seen="$frame" ;;
    esac
    if [[ "$path" == production_socks_1070 ]]; then
      after="$(tcp_opens)" || after=""
      read -r opens2 accepts2 <<<"$after"
      if [[ -z "$after" ]] || (( opens2<opens || accepts2<accepts || opens2-opens>2 || accepts2-accepts>1 )); then
        STOP_REASON=concurrent_or_unobserved_tcp
      fi
    elif [[ "$(socket_frame "$prod" 0 1070 "$upstream")" != wait ]]; then
      STOP_REASON=production_busy_or_unreadable_during_candidate
    fi
    if [[ -n "$STOP_REASON" ]]; then stop_download; break; fi
    sleep 1
  done
  wait "$DOWNLOAD_PID" || rc=$?
  DOWNLOAD_PID=""
  if [[ "$path" == production_socks_1070 ]]; then after="$(tcp_opens)" || after=""; fi
  ended="$(date +%s)"
  IFS=$'\t' read -r http bytes elapsed local_port <"$PAIR_DIR/metrics" || true
  [[ "$http" =~ ^[0-9]{3}$ ]] || http=000
  [[ "$bytes" =~ ^[0-9]+$ ]] || bytes=0
  decimal_value "$elapsed" || elapsed=0
  if [[ -z "$STOP_REASON" && "$rc" == 0 && "$bytes" == "$OBJECT_BYTES" ]] &&
     [[ "$(wc -c <"$PAIR_DIR/body")" -eq "$OBJECT_BYTES" ]] &&
     awk -v t="$elapsed" 'BEGIN{exit !(t>0)}'; then
    digest="$(sha256sum "$PAIR_DIR/body" | awk '{print $1}')"
    if response_matches "$http" "$digest"; then
      rate="$(awk -v n="$bytes" -v t="$elapsed" 'BEGIN{printf "%.3f", n/1048576/t}')"
      transfer=complete
    else
      digest=unknown
    fi
  fi
  if [[ "$path" == production_socks_1070 ]]; then
    # Netns-wide counts also catch short-lived flows *between* snapshots.
    # One local connect/accept and one upstream active open are the entire budget.
    read -r opens2 accepts2 <<<"$after"
    if [[ -z "$before" || -z "$after" ]] || (( opens2-opens!=2 || accepts2-accepts!=1 )); then
      reason=concurrent_or_unobserved_tcp
      if [[ -z "$after" ]] || (( opens2-opens>2 || accepts2-accepts>1 )); then STOP_REASON="$reason"; fi
    fi
  fi
  if [[ -n "$STOP_REASON" ]]; then reason="$STOP_REASON"; transfer=failed; digest=unknown; rate=unknown; fi
  if [[ -z "$reason" ]]; then
    if [[ -z "$seen" ]]; then reason=no_linked_socket_sample
    else
      read -r client_ep out_local endpoint <<<"$seen"
      addr="${endpoint%:*}"
      if [[ "$client_ep" != "127.0.0.1:$local_port" ]]; then reason=curl_tuple_mismatch
      elif ! is_cloudflare_ipv4 "$addr"; then reason=unexpected_upstream
      elif [[ "$path" == candidate_isolated_xray && "$addr" != "$candidate" ]]; then reason=candidate_peer_mismatch
      elif [[ "$path" == production_socks_1070 ]] && ! grep -Fxq -- "$addr" <<<"$slots"; then reason=outside_active_slots
      else peer="$endpoint"
      fi
    fi
  fi
  if [[ -n "$reason" ]]; then client_ep=unknown; out_local=unknown; fi
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    "${PAIR_DIR##*/}" "$seq" "$path" "$started" "$((ended+21600))" "$candidate" "$owner" \
    "$port" "$client_ep" "$out_local" "$peer" "${reason:-socket_verified}" "$profile" "$OBJECT_URL" \
    "$OBJECT_BYTES" "$http" "$bytes" "$elapsed" "$rate" "$digest" "$rc" "$transfer" \
    "$corroborated" "$corroboration" >>"$PAIR_DIR/rows.partial"
}

production_literal_peer() {
  # Require one effective outbound for 1070 and no runtime reconfiguration API.
  # A hostname can change resolution. Only a literal occupied IPv4 qualifies.
  local tag="$1" port="$2" slots="$3" literal
  literal="$(jq -er --arg tag "$tag" '
    select(.api==null)
    | [.inbounds[] | select((.port|tostring)=="1070" and .protocol=="socks")] as $in
    | select(($in|length)==1)
    | (.routing.rules[0] // {}) as $rule
    | select((.outbounds|length)==1 or
        (($in[0].tag|type)=="string" and ($rule|keys)==["inboundTag","outboundTag","type"]
         and $rule.type=="field" and $rule.outboundTag==$tag and
         ($rule.inboundTag|index($in[0].tag))!=null))
    | .outbounds[] | select(.tag==$tag) | .settings.address' "$RUNTIME_JSON")" || return 1
  grep -Fxq -- "$literal" <<<"$slots" || return 1
  printf '%s:%s\n' "$literal" "$port"
}

runtime_stamp() {
  if command -v stat >/dev/null; then stat -c '%d:%i:%s:%Y:%Z' "$RUNTIME_JSON"
  else ls -id "$RUNTIME_JSON"; fi
}

loaded_single_file() {
  local pid="$1" ticks="$2" hz boot changed
  local -a args=()
  mapfile -d '' -t args <"/proc/$pid/cmdline"
  [[ "${#args[@]}" == 4 && "${args[1]}" == run && "${args[3]}" == "$RUNTIME_JSON" ]] &&
    [[ "${args[2]}" == -c || "${args[2]}" == -config ]] || return 1
  hz="$(getconf CLK_TCK 2>/dev/null)" && [[ "$hz" =~ ^[1-9][0-9]*$ ]] || return 1
  boot="$(awk '$1=="btime"{print $2}' /proc/stat)"
  command -v stat >/dev/null || return 1
  changed="$(stat -c %Z "$RUNTIME_JSON")" || return 1
  [[ "$boot" =~ ^[0-9]+$ && "$ticks" =~ ^[0-9]+$ ]] && (( changed < boot + ticks/hz ))
}

pair_transport_profile() {
  # Xray accepts method (modern) and network (legacy). Never silently label
  # an unsupported or contradictory transport as TCP. Hash this output locally.
  jq -ceS --arg tag "$1" '
    def normalize: if .=="tcp" then "raw" else . end;
    [.outbounds[] | select(.tag==$tag)] | select(length==1) | .[0]
    | select(.protocol=="vmess" and .proxySettings==null and .settings.vnext==null and
        (.mux.enabled//false)==false and (.streamSettings.sockopt.dialerProxy//"")=="")
    | .streamSettings as $s
    | ([$s.method,$s.network] | map(select(.!=null) | normalize) | unique) as $m
    | select(($m|length)<=1) | ($m[0]//"raw") as $method
    | select($method=="raw" or $method=="ws")
    | (.settings.port|tonumber) as $port | select($port==($port|floor) and $port>0 and $port<=65535)
    | {protocol,port:$port,method:$method,stream:($s|del(.method,.network)),mux:(.mux//{})}
  ' "$RUNTIME_JSON"
}

run_pair() {
  local candidate="$1" prod pids listeners cfg_hash runtime_hash slots tag upstream profile cmd path owner port seq=0
  local prod_pinned="" pinned prod_start stamp final_slots
  [[ "$candidate" =~ ^(0|[1-9][0-9]{0,2})(\.(0|[1-9][0-9]{0,2})){3}$ ]] &&
    is_cloudflare_ipv4 "$candidate" || die "expected one canonical Cloudflare IPv4 address"
  load_config
  CANARY_PORT=19080
  CANARY_NICE=10
  export GOMAXPROCS=1 GOMEMLIMIT=64MiB
  ulimit -n 256
  ulimit -t 60
  for cmd in flock curl jq netstat pidof nice sha256sum; do need_cmd "$cmd"; done
  [[ ! -L "$LOCK_FILE" && ! -L "$SIDECAR_SYNC_LOCK" ]] || die "symlinked lock"
  acquire_lock
  CFIP_ROUTER_CANARY_PARENT_LOCK_HELD=0
  assert_no_project_lock
  exec 8>>"$SIDECAR_SYNC_LOCK"
  flock -sn 8 || die "sidecar sync started"
  assert_no_canary_residue
  assert_runtime_json
  pids="$(snapshot_xray_pids)"
  listeners="$(snapshot_xray_listeners)"
  prod="$(listener_pid 1070)" || die "1070 must have exactly one Xray listener"
  grep -Fxq "$prod" <<<"$pids" || die "1070 owner is not the expected Xray"
  prod_start="$(awk '{print $22}' "/proc/$prod/stat")"
  tr '\0' '\n' <"/proc/$prod/cmdline" | grep -Fx -- "$RUNTIME_JSON" >/dev/null ||
    die "1070 owner cannot be tied to the selected runtime file"
  cfg_hash="$(sha256sum "$PASSWALL_CONFIG_FILE")"
  stamp="$(runtime_stamp)"
  runtime_hash="$(sha256sum "$RUNTIME_JSON")"
  slots="$(read_active_slot_ips)" || die "five-slot occupancy unavailable"
  ! grep -Fxq -- "$candidate" <<<"$slots" || die "candidate occupies an active slot"
  tag="$(proxy_tag_from_runtime)"
  [[ -n "$tag" && "$tag" != null ]] || die "missing VMess outbound tag"
  # Only a single TCP-based VMess transport with no chained dialer is supported.
  local descriptor
  descriptor="$(pair_transport_profile "$tag")" || die "unsupported VMess transport or upstream port"
  upstream="$(jq -er '.port' <<<"$descriptor")"
  profile="$(sha256sum <<<"$descriptor" | awk '{print $1}')"
  unset descriptor
  if loaded_single_file "$prod" "$prod_start"; then
    prod_pinned="$(production_literal_peer "$tag" "$upstream" "$slots")" || prod_pinned=""
  fi
  PAIR_DIR="$(mktemp -d "/tmp/cfip-peer-pair.$(date -u '+%Y%m%dT%H%M%SZ').XXXXXXXX")"
  printf '%s\n' "$PAIR_HEADER" >"$PAIR_DIR/rows.partial"
  local initial_frame
  initial_frame="$(socket_frame "$prod" 0 1070 "$upstream")" || initial_frame=invalid
  if [[ "$initial_frame" == wait ]]; then
    assert_canary_port_free
    reserve_pair_budget "$(date +%s)" "$OBJECT_BYTES" || die "shadow budget unavailable or exhausted"
    render_canary_config "$candidate" "$tag" single
    start_canary
    [[ "$(listener_pid 19080)" == "$CANARY_PID" ]] || die "private listener ownership changed"
  else
    STOP_REASON="production_baseline_$initial_frame"
  fi
  for path in production_socks_1070 candidate_isolated_xray candidate_isolated_xray production_socks_1070; do
    [[ -z "$STOP_REASON" ]] || break
    seq=$((seq+1))
    [[ "$(listener_pid 1070)" == "$prod" && "$(listener_pid 19080)" == "$CANARY_PID" ]] ||
      die "listener ownership changed"
    if [[ "$path" == production_socks_1070 ]]; then owner="$prod"; port=1070; pinned="$prod_pinned"
    else owner="$CANARY_PID"; port=19080; pinned="$candidate:$upstream"; fi
    measure_leg "$seq" "$path" "$owner" "$port" "$candidate" "$upstream" "$slots" "$profile" "$pinned" "$prod"
    [[ -z "$STOP_REASON" ]] || break
  done
  cleanup_canary
  [[ "$CANARY_CLEANUP_FAILURE" == 0 && "$(snapshot_xray_pids)" == "$pids" &&
     "$(snapshot_xray_listeners)" == "$listeners" && "$(awk '{print $22}' "/proc/$prod/stat")" == "$prod_start" &&
     "$(sha256sum "$PASSWALL_CONFIG_FILE")" == "$cfg_hash" && "$(runtime_stamp)" == "$stamp" &&
     "$(sha256sum "$RUNTIME_JSON")" == "$runtime_hash" ]] || die "production baseline changed or cleanup failed"
  final_slots="$(read_active_slot_ips)" || die "final five-slot occupancy unavailable"
  [[ "$final_slots" == "$slots" ]] || die "five-slot occupancy changed"
  awk -F '\t' 'NR>1 && $22=="complete" {if (hash && hash!=$20) exit 1; hash=$20}' "$PAIR_DIR/rows.partial" ||
    die "static object changed between downloads"
  mv "$PAIR_DIR/rows.partial" "$PAIR_DIR/samples.tsv"
  local status=finished
  if [[ -n "$STOP_REASON" ]]; then
    if ((LEGS_STARTED==0)); then status=skipped; else status=stopped; fi
  fi
  printf 'task_id\tstatus\tstarted_legs\treason\n%s\t%s\t%s\t%s\n' \
    "${PAIR_DIR##*/}" "$status" "$LEGS_STARTED" "${STOP_REASON:-none}" >"$PAIR_DIR/run-status.tsv"
  printf 'shadow_report=%s/samples.tsv\n' "$PAIR_DIR"
  [[ "$status" == finished ]] || return 3
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  [[ $# == 2 && ( "$1" == run || "$1" == full-shadow ) ]] ||
    { echo "Usage: bash $0 run|full-shadow IDLE_CLOUDFLARE_IPV4" >&2; exit 2; }
  if [[ "$1" == full-shadow ]]; then OBJECT_BYTES=20971520; fi
  trap pair_cleanup EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  run_pair "$2"
fi
