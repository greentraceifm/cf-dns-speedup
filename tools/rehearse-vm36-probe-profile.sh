#!/usr/bin/env bash
# Rehearse on a private tmpfs copy. Optional isolated measurements never publish eligibility.
set +x
set -Eeuo pipefail
umask 077
export LC_ALL=C

drill_limits() {
  leg_seconds=35
  group_seconds=300
  # Two children, each with two seconds for TERM and two for KILL, plus
  # integer clock rounding, file cleanup and descriptor release.
  cleanup_seconds=12
  group_start=""
  timing=""
  ports=()
  account=0
  extra_dns_retry=0
  completed_legs=0
  attempted_legs=0
  incumbent_failed=0
  object_host=greentrace-speedtest.pages.dev
  object_path=/20mb.bin
  object_bytes=20971520
  object_sha=ae07013a948fc3b2bbe699e25522e6d6e20e0bc298fceb051a755f3a860b32f3
  case "$1" in
    "") ;;
    --measure-current|--measure-current-low-speed)
      ports=(1070)
      account=1
      timing=" timing=current_only_v1"
      if [[ $1 == --measure-current-low-speed ]]; then
        leg_seconds=90
        timing=" timing=current_low_speed_v1"
      fi
      ;;
    --measure-contrast)
      ports=(1070 19171 19171 1070)
      account=1
      timing=" timing=contrast_v1"
      ;;
    --calibration-window|--calibration-environment)
      account=1
      ;;
    --calibrate-active|--calibrate-pair)
      # Charge phase alignment against the same end-to-end deadline.
      if [[ -n ${cfip_phase_wait+x} ]]; then
        [[ $cfip_phase_wait =~ ^(0|[1-9][0-9]?)$ ]] && (( cfip_phase_wait <= 52 )) || return 64
        if (( cfip_phase_wait > 20 )); then group_seconds=$((320-cfip_phase_wait)); fi
      fi
      ports=(1070 19170 19170 1070)
      account=1
      timing=" timing=active_calibration_v1"
      if [[ $1 == --calibrate-pair ]]; then
        ports=(1070 19170)
        timing=" timing=active_pair_v1"
      fi
      ;;
    --measure-renew)
      ports=(19171 19171)
      account=1
      extra_dns_retry=1
      timing=" timing=renew_v1"
      ;;
    --measure-retest)
      ports=(19170 19171 19171 19170)
      account=1
      extra_dns_retry=1
      timing=" timing=retest_v1"
      ;;
    --measure-isolated) ports=(1070 19170 19171 19171 19170 1070) ;;
    --measure-video|--measure-video-ranges)
      # A single public clip for diagnosis. Never allow a caller-supplied URL.
      ports=(1070 19170 19171 19171 19170 1070)
      timing=" timing=video_only_v1"
      if [[ $1 == --measure-video-ranges ]]; then timing=" timing=video_ranges_v1"; fi
      object_host=video.twimg.com
      object_path=/amplify_video/2110094814733651969/vid/avc1/1920x1080/Iw3FOQxVrNtU6UEJ.mp4
      object_bytes=2451219
      object_sha=cb06e0a7090d6973e5e91dec1e46571a930c79132bf9c19e7fb12f2f286bd6f7
      ;;
    --measure-low-speed)
      # 20 MiB at 0.28 MiB/s needs 71.43 s, before connection setup.
      leg_seconds=90
      group_seconds=600
      timing=" timing=low_speed_v1"
      ports=(1070 19170 19171 19171 19170 1070)
      ;;
    *) return 64 ;;
  esac
}

drill_budgeted() {
  [[ ${measure:-} == --measure-retest || ${measure:-} == --calibrate-active || ${measure:-} == --measure-renew ]]
}

drill_reserve() (
  APP_DIR=/root/cf-dns-speedup
  local stamp
  stamp=$(date +%s) || return 1
  [[ $object_bytes == 20971520 ]] || return 1
  if [[ $measure == --calibrate-active && $timing == ' timing=active_pair_v1' ]]; then
    [[ ${ports[*]} == '1070 19170' ]] || return 1
    reserve_pair_budget "$stamp" "$object_bytes" calibrate || return 1
    echo CAL_PAIR_RESERVED=41943040
  elif [[ $measure == --measure-renew ]]; then
    [[ ${ports[*]} == '19171 19171' ]] || return 1
    reserve_pair_budget "$stamp" "$object_bytes" renew || return 1
    echo RENEW_RESERVED=41943040
  else
    [[ ${#ports[@]} == 4 ]] && drill_budgeted || return 1
    reserve_pair_budget "$stamp" "$object_bytes" || return 1
    if [[ $measure == --calibrate-active ]]; then
      echo CALIBRATION_RESERVED=83886080
    else
      echo RETEST_RESERVED=83886080
    fi
  fi
)

drill_time_allowed() {
  # Reserve the entire run before locking. Beijing 04:15-05:05 is off limits.
  local second=$(( ($1 + 28800) % 86400 )) duration=${2:-0}
  (( (second < 255*60 && second + duration < 255*60) ||
     (second >= 305*60 && second + duration < 86400) ))
}

drill_clock() {
  local up unused
  read -r up unused </proc/uptime || return 1
  tick=${up%%.*}
  wall=$(date +%s) || return 1
  [[ $tick =~ ^(0|[1-9][0-9]*)$ && $wall =~ ^[1-9][0-9]{9}$ ]]
}

# Run in the parent shell so a rollback between two steps cannot restore budget.
drill_checkpoint() {
  [[ -n $measure ]] || return 0
  local elapsed wall_elapsed
  drill_clock || return 1
  if [[ -z $group_start ]]; then
    drill_time_allowed "$wall" "$group_seconds" || return 1
    group_start=$tick
    wall_start=$wall
    last_tick=$tick
    last_wall=$wall
  fi
  (( tick >= last_tick && wall >= last_wall &&
     (wall + 28800) / 86400 == (wall_start + 28800) / 86400 )) || return 1
  elapsed=$((tick - group_start))
  wall_elapsed=$((wall - wall_start))
  (( wall_elapsed <= elapsed + 2 && elapsed <= wall_elapsed + 2 )) || return 1
  if (( wall_elapsed > elapsed )); then elapsed=$wall_elapsed; fi
  remaining=$((group_seconds - elapsed - cleanup_seconds))
  (( remaining >= ${1:-1} )) && drill_time_allowed "$wall" "$((remaining + cleanup_seconds))" || return 1
  last_tick=$tick
  last_wall=$wall
}

drill_require_time() {
  if [[ -n ${guard_pid:-} ]]; then
    drill_guard_ready || die "private cleanup guard lost"
  fi
  drill_checkpoint "${1:-1}" || die "drill clock, protected sync window or total budget"
}

drill_leg_budget() {
  drill_require_time
  started=$wall
  budget=$((remaining < leg_seconds ? remaining : leg_seconds))
  leg_end=$((tick + budget))
}

drill_lock() {
  local lock=$1 fd
  [[ ! -L $lock && ( ! -e $lock || -f $lock ) ]] || return 1
  # Private L2 legs never use the production inlet. Allow the monitor's
  # short read snapshots, while excluding writers and all other probes.
  if [[ ( ${measure:-} == --calibration-window || ${measure:-} == --calibration-environment ||
          ${measure:-} == --measure-retest || ${measure:-} == --measure-renew ) &&
        ${lock##*/} == cfip-sidecar-auto-sync.lock ]]; then
    [[ -f $lock ]] || return 1
    exec {fd}<"$lock" || return 1
    lock_fds+=("$fd")
    flock -sn "$fd"
    return
  fi
  exec {fd}>>"$lock" || return 1
  lock_fds+=("$fd")
  flock -n "$fd"
}

drill_begin() {
  local name
  # Nonblocking, same order as the release transaction.
  drill_require_time
  for name in cfip-sidecar-auto-sync cfip-candidate-gate cf-dns-speedup cf-dns-speedup-passwall-node-observe; do
    drill_lock "/tmp/$name.lock" || die "project busy or unexpected lock"
  done
  drill_require_time
}

drill_close_locks() {
  local fd failed=0
  for fd in "${lock_fds[@]}"; do exec {fd}>&- || failed=1; done
  lock_fds=()
  return "$failed"
}

drill_exec_child() {
  drill_close_locks || exit 1
  exec "$@"
}

drill_timeout() ( drill_exec_child timeout -s KILL "$@"; )

slot_ip() {
  local reply rc=0
  reply=$(drill_timeout 4 nslookup -type=A "$1" "$2" 2>&1) || rc=$?
  if (( rc != 0 )); then
    if [[ -z $reply && ( $rc == 124 || $rc == 137 ) ]] ||
       [[ $reply == ';; connection timed out; no servers could be reached' ]]; then
      return 75
    fi
    case "$reply" in
      *NXDOMAIN*) return 3 ;;
      *SERVFAIL*) return 2 ;;
      *) return 1 ;;
    esac
  fi
  awk -v expected="$1" '
    /NXDOMAIN|SERVFAIL|REFUSED|timed out/ {bad=1}
    $1=="Name:" {
      sub(/[.]$/, "", $2)
      if (NF!=2 || tolower($2)!=expected || ++names!=1) bad=1
      next
    }
    names && /^Address([[:space:]][0-9]+)?:/ {
      sub(/^Address([[:space:]][0-9]+)?:[[:space:]]*/, "")
      if (NF!=1 || split($1,octet,/[.]/)!=4 || ++count!=1) bad=1
      for (i=1;i<=4;i++) if (octet[i]!~/^(0|[1-9][0-9]?[0-9]?)$/ || octet[i]+0>255) bad=1
      ip=$1
    }
    END {if (bad || names!=1 || count!=1) exit 1; print ip}
  ' <<<"$reply"
}

drill_lookup_slot() {
  local attempt rc reason
  for attempt in 1 2 3; do
    drill_require_time 4
    if resolved_slot=$(slot_ip "$1" "$2"); then return 0; else rc=$?; fi
    case $rc in
      75) reason=timeout ;;
      3) reason=NXDOMAIN ;;
      2) reason=SERVFAIL ;;
      *) reason=invalid_or_failed ;;
    esac
    printf 'slot=%s resolver=%s attempt=%d reason=%s\n' "${1%%.*}" "$2" "$attempt" "$reason" >&2
    [[ $rc == 75 ]] || return 1
    if (( attempt == 2 && extra_dns_retry )); then
      # One delayed retry across the entire isolated group, including final DNS checks.
      extra_dns_retry=0
      drill_require_time 5
      sleep 1
    elif (( attempt != 1 )); then
      return 1
    fi
  done
}

drill_stat() {
  local line
  local -a fields
  read -r line 2>/dev/null <"/proc/$1/stat" || return 1
  # comm can contain spaces and parentheses. The suffix starts at field 3.
  read -ra fields <<<"${line##*) }"
  [[ ${fields[19]:-} =~ ^[0-9]+$ ]] || return 1
  proc_state=${fields[0]}
  proc_parent=${fields[1]}
  proc_birth=${fields[19]}
}

drill_owned_child() {
  [[ $1 =~ ^[1-9][0-9]*$ && $1 != "${pid:-}" ]] && drill_stat "$1" &&
    [[ $proc_parent == "$drill_owner" && $proc_birth == "$2" ]]
}

drill_stop_child() {
  local child=$1 born=$2 signal attempt
  [[ -n $child ]] || return 0
  [[ $child =~ ^[1-9][0-9]*$ && $child != "${pid:-}" ]] || return 1
  for signal in TERM KILL; do
    for attempt in 0 1 2; do
      if ! kill -0 "$child" 2>/dev/null; then
        [[ ! -d /proc/$child ]] || return 1
        wait "$child" 2>/dev/null || true
        return 0
      fi
      if ! drill_owned_child "$child" "$born"; then
        kill -0 "$child" 2>/dev/null || continue
        return 1
      fi
      if [[ $proc_state == Z ]]; then wait "$child" 2>/dev/null || true; return 0; fi
      if (( attempt == 0 )); then kill "-$signal" "$child" 2>/dev/null || true; fi
      if (( attempt < 2 )); then sleep 1; fi
    done
  done
  return 1
}

# Anchor the watchdog in the original directory. Never follow a replacement
# path or terminate a process based on a PID file alone.
drill_remove_files() {
  rm -f -- "$1"/{baseline,profile.json,modified,probe-password,private.json,curl.conf,body,part0,part1,part2,metrics,guard,private.pid,poll}
}

drill_owner_alive() {
  drill_stat "$drill_owner" && [[ $proc_state != Z && $proc_birth == "$owner_birth" ]]
}

drill_guard_ready() {
  [[ -f $tmp/guard ]] && drill_owned_child "$guard_pid" "$guard_birth" &&
    [[ $proc_state != [ZTtX] ]]
}

drill_guard() {
  trap - EXIT
  trap '' HUP INT TERM
  drill_close_locks || exit 1
  cd -- "$tmp" || exit 1
  local child born attempt up unused deadline
  local -a cmd
  # Include the cost of locking, DNS and preflight in the absolute deadline.
  # Parse-only rehearsals have no lock clock, so start theirs here.
  read -r up unused </proc/uptime || exit 1
  deadline=$(( ${group_start:-${up%%.*}} + group_seconds ))
  : >guard
  while [[ . -ef $tmp ]] && drill_owner_alive; do
    read -r up unused </proc/uptime && (( ${up%%.*} < deadline )) || break
    sleep 1
  done
  [[ . -ef $tmp ]] || exit 0
  rm -f -- guard
  # Registration precedes the child's last parent check. Allow for the short
  # transition from the shell through nice to the private executable.
  if [[ -f private.pid ]] && read -r child born <private.pid &&
     [[ $child =~ ^[1-9][0-9]*$ && $child != "$pid" && $born =~ ^[0-9]+$ ]]; then
    for attempt in 1 2 3; do
      drill_stat "$child" && [[ $proc_state != Z && $proc_birth == "$born" ]] || break
      if mapfile -d '' -t cmd <"/proc/$child/cmdline" && [[ ${#cmd[@]} == 4 &&
           ${cmd[0]} == "$parser" && ${cmd[1]} == run && ${cmd[2]} == -c &&
           ${cmd[3]} == "$tmp/private.json" ]] && drill_stat "$child" && [[ $proc_birth == "$born" ]]; then
        kill -KILL "$child" 2>/dev/null || true
        break
      fi
      sleep 1
    done
  fi
  drill_remove_files .
  if [[ . -ef $tmp ]]; then rmdir -- "$tmp"; fi
}

drill_arm_guard() {
  local attempt
  drill_stat "$drill_owner" || return 1
  owner_birth=$proc_birth
  drill_guard </dev/null >/dev/null 2>&1 &
  guard_pid=$!
  for attempt in 1 2 3; do
    drill_stat "$guard_pid" && [[ $proc_parent == "$drill_owner" && $proc_state != Z ]] || return 1
    guard_birth=$proc_birth
    [[ ! -f $tmp/guard ]] || return 0
    sleep 1
  done
  return 1
}

drill_exec_private() {
  drill_close_locks || exit 1
  drill_stat "$BASHPID" || exit 1
  printf '%s %s\n' "$BASHPID" "$proc_birth" >"$tmp/private.pid" || exit 1
  drill_owner_alive && drill_guard_ready || exit 1
  exec nice -n 10 "$parser" run -c "$tmp/private.json"
}

drill_cleanup() {
  local failed=0 attempt
  drill_stop_child "$curl_pid" "$curl_birth" || failed=1
  drill_stop_child "$probe_pid" "$probe_birth" || failed=1
  if [[ -n $tmp ]]; then
    drill_remove_files "$tmp" && rmdir -- "$tmp" && tmp="" || failed=1
  fi
  if [[ -n $guard_pid && -z $tmp ]]; then
    # A stopped guard cannot notice the removed directory. Never wait on it
    # indefinitely while holding all four locks.
    for attempt in 1 2; do
      drill_owned_child "$guard_pid" "$guard_birth" && [[ $proc_state != Z ]] || break
      sleep 1
    done
    if drill_owned_child "$guard_pid" "$guard_birth" && [[ $proc_state != Z ]]; then
      kill -KILL "$guard_pid" 2>/dev/null || true
      failed=1
    fi
    if ! kill -0 "$guard_pid" 2>/dev/null || { drill_stat "$guard_pid" && [[ $proc_state == Z ]]; }; then
      wait "$guard_pid" || failed=1
    else
      failed=1
    fi
    guard_pid=""
  fi
  return "$failed"
}

drill_exit() {
  local rc=$?
  trap - EXIT
  trap '' HUP INT TERM
  set +e
  drill_cleanup || rc=90
  drill_close_locks || rc=90
  if (( rc == 90 )); then printf '%s\n' 'drill cleanup incomplete' >&2; fi
  exit "$rc"
}

# Defer exit only across creation and registration of a resource.
drill_signal() {
  if (( registering )); then pending_exit=$1; else exit "$1"; fi
}

drill_registered() {
  registering=0
  if (( pending_exit )); then exit "$pending_exit"; fi
}

drill_init() {
  lock_fds=()
  drill_owner=$BASHPID
  tmp="" probe_pid="" curl_pid="" probe_birth="" curl_birth="" guard_pid="" guard_birth=""
  registering=0 pending_exit=0
  trap drill_exit EXIT
  trap 'drill_signal 129' HUP
  trap 'drill_signal 130' INT
  trap 'drill_signal 143' TERM
}

drill_runtime_intact() {
  local listeners live
  listeners=$(test_listener_count) && [[ $listeners == 0 ]] &&
    live=$(pidof xray) && [[ $live == "$pid" ]] &&
    drill_stat "$pid" && [[ $proc_birth == "$birth" && $proc_state != Z ]]
}

# Diagnostic only. Keep existing connections in memory, never in receipts or
# command arguments. The two new active opens are curl and the upstream dial.
drill_opens() {
  awk '$1=="Tcp:" && !header {
         for(i=2;i<=NF;i++){if($i=="ActiveOpens")a=i; if($i=="PassiveOpens")p=i}
         header=1; next
       }
       $1=="Tcp:" && a && p && $a~/^[0-9]+$/ && $p~/^[0-9]+$/ {print $a,$p; n++}
       END {exit (n!=1)}' /proc/net/snmp
}

drill_counter_match() {
  local active passive current accepted
  [[ $1 =~ ^[0-9]+\ [0-9]+$ && $2 =~ ^[0-9]+\ [0-9]+$ ]] || return 1
  read -r active passive <<<"$1"
  read -r current accepted <<<"$2"
  (( current - active == 2 && accepted - passive == 1 ))
}

drill_delta_frame() {
  # A disappearing old dial can look like a replacement. Require every old
  # endpoint to remain, and match both sides of the curl -> 1070 connection.
  local pinned=0 isolated_edge="" private_incumbent=0
  if [[ ${measure:-} == --calibration-window || ${measure:-} == --calibrate-active ]] &&
     declare -F cfip_observe_frame >/dev/null && declare -F cfip_edge_snapshot >/dev/null; then
    pinned=1
  fi
  # The private incumbent may share its destination with production. Keep
  # that set in both snapshots. Only an unused candidate needs an empty set.
  if [[ $3 == 1 && -n ${candidate:-} && -n ${incumbent:-} && $candidate != "$incumbent" &&
        ( ${measure:-} == --measure-renew || ${measure:-} == --measure-retest ) ]] &&
     declare -F cfip_private_sockets >/dev/null && declare -F cfip_candidate_clear >/dev/null &&
     declare -F cfip_observe_frame >/dev/null; then
    if [[ ${port:-} == 19171 ]]; then
      isolated_edge="$candidate:443"
    elif [[ ${port:-} == 19170 && $measure == --measure-retest ]]; then
      private_incumbent=1
    fi
  fi
  { printf '%s\n' "$1"; drill_timeout 3 netstat -ntp 2>/dev/null; } |
    awk -v owner="$pid/" -v client="$2/" -v edge="$incumbent:443" -v base="$3" -v isolated="$isolated_edge" \
        -v report="${4:-0}" -v handshake="${5:-0}" -v pinned="$pinned" -v done_client="${6:-}" \
        -v private_incumbent="$private_incumbent" '
    $1=="old" && !header {if(NF!=3 || old[$2 SUBSEP $3]++)bad="baseline"; next}
    $1=="retiring" && !header {
      key=$2 SUBSEP $3
      if(!pinned || NF!=4 || old[key]++)bad="baseline"
      retiring[key]=$4
      next
    }
    $1=="Proto" && /PID\/Program/ {header++; next}
    $1~/^tcp/ {
      l=$4; r=$5; sub(/^::ffff:/,"",l); sub(/^::ffff:/,"",r)
      if(!header || NF!=7)bad="format"
      if(isolated!="" || private_incumbent) {
        if($6=="TIME_WAIT")next
        if(l~/^127[.]0[.]0[.]1:1917[01]$/ || r~/^127[.]0[.]0[.]1:1917[01]$/)bad="competing"
        if(isolated!="") {
          if(r==isolated)bad="competing"
          next
        }
        if(r!=edge)next
      }
      if(done_client && ((l==done_client && r=="127.0.0.1:1070") ||
         (r==done_client && l=="127.0.0.1:1070"))) {
        if($6=="TIME_WAIT" && $7=="-" && !$2 && !$3)retired++
        else if($6!="ESTABLISHED" || $7=="-")bad="owner_missing"
      }
      if(r==edge && $6!="TIME_WAIT") {
        if($6=="SYN_SENT" || $6=="SYN_RECV")edge_open++
        else if($6~/^(FIN_WAIT1|FIN_WAIT2|CLOSE_WAIT|LAST_ACK|CLOSING)$/)edge_close++
        if($7=="-")bad="owner_missing"
        else if(index($7,owner)!=1)bad="other_owner"
      }
      if(index($7,client)==1 && r=="127.0.0.1:1070" && $6=="ESTABLISHED"){c=l; nc++}
      if(index($7,owner)!=1)next
      key=l SUBSEP r
      # A quiescent half-close on another IPv4 tuple can persist for minutes.
      # Pin its exact state across the entire baseline and transfer. No new,
      # missing, reactivated or queued tuple can match this exception.
      if(pinned && $2=="0" && $3=="0" && l~/^[0-9.]+:[0-9]+$/ && r~/^[0-9.]+:[0-9]+$/ &&
         l!~/:1070$/ && r!~/:1070$/ && r!=edge && l!=edge &&
         $6~/^(FIN_WAIT1|FIN_WAIT2|CLOSE_WAIT|LAST_ACK|CLOSING)$/ &&
         (base || ((key in retiring) && retiring[key]==$6))) {
        if(seen[key]++)bad="duplicate"
        if(base)print "retiring",l,r,$6
        next
      }
      if(key in retiring)bad="baseline"
      if($6!="ESTABLISHED") {
        transient++
        if(r==edge)edge_transition++
        else if(l=="127.0.0.1:1070")inlet_transition++
        else other_transition++
        if($6=="SYN_SENT" && r==edge && !(key in old))opening++
        else if($6~/^(FIN_WAIT1|FIN_WAIT2|CLOSE_WAIT|LAST_ACK|CLOSING)$/)closing++
      }
      if(seen[key]++)bad="duplicate"
      if(base){print "old",l,r; next}
      if(key in old)next
      if(l=="127.0.0.1:1070"){ingress[r]++; ni++; next}
      if(r!=edge || l!~/^[0-9.]+:[0-9]+$/)unexpected++
      else target++
      dial=l; n++
    }
    END {
      for(l in old)if(!(l in seen))lost++
      if(handshake && !base && header==1 && !bad && !unexpected && !lost &&
         transient==1 && opening==1 && n==1 && nc==1 && ni==1 && ingress[c]==1) {
        print "pending",c,dial
        exit 0
      }
      if(header!=1 || bad || transient || unexpected || lost || n>1 || nc>1 || ni>1) {
        if(report && edge_open)print "EDGE_REJECT=opening" > "/dev/stderr"
        if(report && edge_close)print "EDGE_REJECT=closing" > "/dev/stderr"
        if(report && (target>1 || ni>1 || nc>1 || bad=="other_owner"))print "EDGE_REJECT=competing" > "/dev/stderr"
        if(report && n)printf "CAL_DIALS=target:%d other:%d\n",target,unexpected > "/dev/stderr"
        if(report && (header!=1 || bad))printf "CAL_INVALID=%s\n",(header!=1 ? "header" : bad) > "/dev/stderr"
        if(report && transient)printf "CAL_TRANSIENT=%s\n", (opening ? "opening" : (closing ? "closing" : "other")) > "/dev/stderr"
        if(report && transient)printf "CAL_SCOPE=edge:%d inlet:%d other:%d\n",edge_transition,inlet_transition,other_transition > "/dev/stderr"
        if(report)printf "ordinary_frame invalid=%d transient=%d unexpected=%d lost=%d outbound=%d caller=%d inbound=%d\n",
          (header!=1 || bad),transient,unexpected,lost,n,nc,ni > "/dev/stderr"
        exit 1
      }
      if(retired && (retired!=1 || n || nc || ni))exit 1
      if(pinned && retired==1 && !base && !handshake)print "closed"
      else if(!base && n==1 && nc==1 && ingress[c]==1)print c,dial
    }'
}

drill_baseline() {
  local attempt before anchor snapshot private=0 a b c d e f
  if [[ ${measure:-} == --measure-retest || ${measure:-} == --measure-renew ]] &&
     [[ ${port:-} == 19170 || ${port:-} == 19171 ]] &&
     declare -F cfip_private_sockets >/dev/null && declare -F cfip_observe_frame >/dev/null; then
    private=1
  fi
  delta=0
  # Wait for two matching snapshots before spending bytes on a diagnostic.
  # Six-leg replays keep their original timing and total budget.
  for ((attempt=1; attempt<=10; attempt++)); do
    drill_require_time 4
    if opens=$(drill_opens) && prior=$(drill_delta_frame "" 0 1) &&
       before=$(drill_opens) && [[ $before == "$opens" || $private == 1 ]]; then
      if (( !account )); then delta=1; return; fi
      if (( private )); then
        read -r c d <<<"$opens"
        read -r e f <<<"$before"
        if (( e < c || f < d )); then die "TCP counter reset"; fi
      fi
      if [[ -n ${anchor+x} && $snapshot == "$prior" ]]; then
        if (( private )); then
          # Recheck the empty candidate edge independently of netstat before
          # accepting the baseline. The private child has not started yet.
          read -r a b <<<"$anchor"
          if (( c < a || d < b )); then die "TCP counter reset"; fi
          if [[ $port == 19171 ]] && declare -F cfip_candidate_clear >/dev/null; then
            cfip_candidate_clear "$candidate" || die "candidate edge busy before transfer"
          fi
          printf 'PRIVATE_OPENS=%d %d %d\n' "$((attempted_legs+1))" "$((e-a))" "$((f-b))"
          return 0
        fi
        if [[ $anchor == "$opens" ]]; then
          delta=1
          return
        fi
      fi
      anchor=$before
      snapshot=$prior
    else
      unset anchor
    fi
    if (( !account )); then return 0; fi
    if (( attempt < 10 )); then sleep 1; fi
  done
  die "ordinary baseline busy; leg=$((completed_legs+1)) skipped completed_legs=$completed_legs verified_bytes=$((completed_legs*object_bytes))"
}

# Require a quiet interval before charging an active group. This cannot
# establish transfer attribution, which is checked separately on each leg.
drill_quiet_window() {
  local first snapshot final i current stable=0 last_change=frame edge_before edge_after changed
  local a b c d prev total_active=0 total_passive=0 scoped=0
  local anchor_opens anchor_scope
  unset quiet_edge quiet_prior quiet_opens quiet_scope
  quiet_issue=counters
  first=$(drill_opens) || return 1
  prev=$first
  quiet_issue=frame
  snapshot=$(drill_delta_frame "" 0 1 1) || return 1
  if declare -F cfip_edge_snapshot >/dev/null; then
    edge_before=$(cfip_edge_snapshot "$incumbent") || return 1
    if [[ ${measure:-} == --calibration-window || ${measure:-} == --calibrate-active ]] &&
       declare -F cfip_observe_frame >/dev/null; then
      scoped=1
    fi
  fi
  for i in 1 2 3 4 5 6; do
    drill_require_time 5
    sleep 1 || return 1
    # For the first production leg, bracket the last two matching frames
    # with the same counters and scope required for a separate baseline.
    if (( scoped && stable == 1 )) && [[ ${1:-} == baseline ]]; then
      quiet_issue=frame
      anchor_scope=$(cfip_scope_snapshot) || return 1
      quiet_issue=counters
      anchor_opens=$(drill_opens) || return 1
      [[ $anchor_opens =~ ^[0-9]+\ [0-9]+$ ]] || return 1
      read -r a b <<<"$prev"
      read -r c d <<<"$anchor_opens"
      (( c >= a && d >= b )) || return 1
    fi
    quiet_issue=frame
    final=$(drill_delta_frame "" 0 1 1) || return 1
    changed=0
    if [[ -n ${edge_before+x} ]]; then
      edge_after=$(cfip_edge_snapshot "$incumbent") || return 1
      if [[ $edge_before != "$edge_after" ]]; then
        changed=1
        last_change=edge_change
        if [[ $(cut -d' ' -f1-3 <<<"$edge_before") == "$(cut -d' ' -f1-3 <<<"$edge_after")" ]]; then
          last_change=edge_activity
        fi
      fi
    fi
    quiet_issue=counters
    current=$(drill_opens) || return 1
    # No request exists yet. Only the independent, stationary edge and
    # unchanged proxy can isolate background opens during this precheck.
    if (( scoped )); then
      [[ $prev =~ ^[0-9]+\ [0-9]+$ && $current =~ ^[0-9]+\ [0-9]+$ ]] || return 1
      read -r a b <<<"$prev"
      read -r c d <<<"$current"
      (( c >= a && d >= b )) || return 1
      if (( stable == 1 )) && [[ ${anchor_opens+x} ]]; then
        local x y
        read -r x y <<<"$anchor_opens"
        (( c >= x && d >= y )) || return 1
      fi
      prev=$current
    fi
    if (( changed )) || [[ $snapshot != "$final" || ( $scoped == 0 && $first != "$current" ) ]]; then
      if (( !changed )); then
        last_change=tcp_change
        if [[ $snapshot != "$final" ]]; then last_change=socket_change; fi
      fi
      stable=0
      total_active=0 total_passive=0
      # Restart all three observations together, even after an edge-only change.
      first=$current
      quiet_issue=frame
      snapshot=$(drill_delta_frame "" 0 1 1) || return 1
      if [[ -n ${edge_before+x} ]]; then
        edge_before=$(cfip_edge_snapshot "$incumbent") || return 1
      fi
    else
      if (( scoped )); then
        total_active=$((total_active+c-a))
        total_passive=$((total_passive+d-b))
      fi
      stable=$((stable+1))
      if (( stable == 3 )); then
        if (( scoped )); then quiet_edge=$edge_after; fi
        if [[ ${anchor_opens:-} == "$current" && ${anchor_scope+x} ]]; then
          quiet_prior=$final quiet_opens=$current quiet_scope=$anchor_scope
        fi
        if (( total_active || total_passive )); then
          printf 'CAL_PRE_OPENS=%d %d\n' "$total_active" "$total_passive"
        fi
        return 0
      fi
    fi
  done
  quiet_issue=$last_change
  return 1
}

# A successful window can go stale while netstat waits for two stable reads.
# Bind the first reservation to the last quiet observation, including an empty set.
drill_confirm_quiet_edge() {
  [[ ${quiet_edge+x} && ${edge_baseline+x} ]] || return 1
  cfip_compare_edge "$edge_baseline" "$quiet_edge"
}

# Retry only before reservation. A closing connection must disappear before a
# fresh uninterrupted quiet window starts. Never join frames across a gap.
drill_wait_quiet() {
  local attempt limit=3 deadline
  if [[ ${measure:-} == --calibrate-active || ${measure:-} == --calibration-window ]]; then
    drill_require_time 6
    deadline=$((tick+15))
    limit=8
  fi
  for ((attempt=1; attempt<=limit; attempt++)); do
    if drill_quiet_window "$@"; then return 0; fi
    # Delimit rejected observations even when the deadline prevents a last pass.
    printf 'CAL_RETRY=%d %s\n' "$attempt" "$quiet_issue" >&2
    if (( attempt == limit )); then return 1; fi
    # A burst can change a complete frame as well as interrupt one. Retry
    # only before reservation, with fresh counters, tuples and edge owners.
    case "$quiet_issue" in
      frame) ;;
      tcp_change|socket_change|edge_change|edge_activity)
        [[ -n ${deadline:-} ]] || return 1 ;;
      *) return 1 ;;
    esac
    drill_require_time 6
    # Limit retry starts. The final pass retains its own complete diagnostics.
    if [[ -n ${deadline:-} ]]; then
      if (( tick+1 >= deadline )); then return 1; fi
      if (( tick+7 >= deadline )); then limit=$((attempt+1)); fi
    fi
    sleep 1 || return 1
  done
}

drill_transfer_baseline() {
  unset scope_before
  if [[ $port == 1070 ]] && (( !attempted_legs )); then
    drill_wait_quiet baseline || die "production baseline busy before reservation reason=$quiet_issue"
    if [[ ${quiet_prior+x} && ${quiet_scope+x} && -n ${quiet_opens:-} ]]; then
      prior=$quiet_prior opens=$quiet_opens scope_before=$quiet_scope delta=1
      return 0
    fi
  fi
  if [[ $port == 1070 ]] && declare -F cfip_scope_snapshot >/dev/null; then
    scope_before=$(cfip_scope_snapshot) || unset scope_before
  fi
  drill_baseline
}

drill_note_frame() {
  if [[ $1 == closed && ${2:-0} == 1 ]]; then
    # A terminal snapshot is never a new observation. No later live frame
    # may reuse the tuple, even if all three port numbers match.
    production_closed=1
  elif [[ ${production_closed:-0} == 1 || ( -n $observed && $1 != "$observed" ) ]]; then
    delta=0
  elif [[ -n $1 ]]; then
    observed=$1
    linked=$((linked+1))
  fi
}

drill_production_complete() {
  [[ $measure == --calibrate-active && $port == 1070 && -n $observer_id &&
     $observed == "$byte_pair" && ( -z $pending_pair || $pending_pair == "$observed" ) ]] &&
    (( delta && linked >= 2 && observer_frames == byte_frames && loop_frames >= 2 &&
       loop_frames <= observer_frames )) && drill_body_complete
}

# Independent byte check for the ordinary leg. Ignore unrelated traffic
# outside the measured edge, but reject a second new dial to the same edge.
# The aggregate TCP counters remain an independent veto at completion.
drill_flow_pair() {
  { printf '%s\n' "$prior"; drill_timeout 3 netstat -ntp 2>/dev/null; } |
    awk -v owner="$pid/" -v client="$curl_pid/" -v edge="$incumbent:443" '
    $1=="old" && !header {old[$2 SUBSEP $3]=1; next}
    $1=="Proto" && /PID\/Program/ {header++; next}
    $1~/^tcp/ {
      if(!header || NF!=7)bad=1
      l=$4; r=$5; sub(/^::ffff:/,"",l); sub(/^::ffff:/,"",r)
      if($6=="ESTABLISHED" && index($7,client)==1 && r=="127.0.0.1:1070"){caller=l; nc++}
      if((l SUBSEP r) in old || $6=="TIME_WAIT")next
      if(r==edge && $7=="-")bad=1
      if(index($7,owner)!=1)next
      if(l=="127.0.0.1:1070" && $6=="ESTABLISHED"){inlet=r; ni++}
      if(r==edge){dial=l; n++; if($6!="ESTABLISHED")bad=1}
    }
    END {
      if(header!=1 || bad || nc!=1 || ni!=1 || n!=1 || caller!=inlet ||
         caller!~/^127[.]0[.]0[.]1:[0-9]+$/ || dial!~/^[0-9.]+:[0-9]+$/)exit 1
      print caller,dial
    }'
}

drill_reply_bytes() {
  local dial=${1#* } result rc=0
  # Only a complete read may return a number. Never forward raw table fields.
  result=$(drill_timeout 3 awk -v host="${dial%:*}" -v port="${dial##*:}" -v edge="$byte_edge" '
    $1=="ipv4" && $3=="tcp" && $7=="src=" host && $8=="dst=" edge &&
    $9=="sport=" port && $10=="dport=443" {
      if(++n!=1)next
      if(/\[(UNREPLIED|(HW_)?OFFLOAD)\]/)issue="untracked"
      else if(NF<18 || $11!~/^packets=[1-9][0-9]*$/ || $12!~/^bytes=[1-9][0-9]*$/ ||
              $13!~/^src=/ || $14!~/^dst=/ || $15!~/^sport=/ || $16!~/^dport=/ ||
              $17!~/^packets=[0-9]+$/ || $18!~/^bytes=[0-9]+$/)issue="format"
      else if($13!="src=" edge || $14!="dst=" host || $15!="sport=443" ||
              $16!="dport=" port)issue="reverse"
      else if($17=="packets=0" || $18=="bytes=0")issue="zero"
      else if($17~/^packets=0/ || $18~/^bytes=0/)issue="format"
      else if(length($18)>14 || substr($18,7)+0>26214400)issue="range"
      for(i=19;!issue && i<=NF;i++)if($i~/^(bytes|packets|src|dst|sport|dport)=/ ||
          ($i~/^zone=/ && $i!="zone=0"))issue="ambiguous"
      value=substr($18,7)
    }
    END {if(!n)print "missing"; else if(n>1)print "duplicate"; else if(issue)print issue; else print value}
  ' /proc/net/nf_conntrack 2>/dev/null) || rc=$?
  case $rc in
    0)
      if [[ $result =~ ^[1-9][0-9]{0,7}$ ]]; then printf '%s\n' "$result"; return 0; fi
      case $result in
        missing|duplicate|reverse|untracked|format|zero|range|ambiguous) ;;
        *) result=read ;;
      esac ;;
    124) result=timeout ;;
    137) result=killed ;;
    *) result=read ;;
  esac
  printf '%s\n' "$result"
  return 1
}

drill_reset_body() {
  # curl opens its output on the first body bytes, after the handshake.
  : >"$tmp/body"
}

drill_body_complete() {
  local size
  drill_budgeted || return 1
  (( byte_valid && byte_frames >= 2 )) && [[ -n $byte_pair ]] || return 1
  size=$(wc -c <"$tmp/body") || return 1
  (( size == object_bytes ))
}

drill_note_bytes() {
  local pair=${1:-} size reply
  [[ -s $tmp/body ]] || return 0
  drill_require_time 7
  size=$(wc -c <"$tmp/body") || { byte_issue=size; return 1; }
  # A completed body may outlive its socket. Never count it as another live frame.
  if [[ $measure == --calibrate-active ]] && (( size == object_bytes && byte_frames >= 2 )); then
    return 0
  fi
  # A private download can finish during netstat. Only an unchanged, already
  # observed pair may use the terminal counter check instead of a new frame.
  if [[ ( $measure == --measure-retest || $measure == --measure-renew ) &&
        -n $pair && $pair == "$byte_pair" && -n ${observer_id:-} ]] &&
      (( size == object_bytes && byte_valid && byte_frames >= 2 && observer_frames == byte_frames )); then
    return 0
  fi
  if [[ -z $pair ]]; then pair=$(drill_flow_pair) || { byte_issue=pair; return 1; }; fi
  reply=$(drill_reply_bytes "$pair") || { byte_issue=counter_live_$reply; return 1; }
  [[ -z $byte_pair || $pair == "$byte_pair" ]] || { byte_issue=pair; return 1; }
  (( size >= last_size && reply >= last_reply && reply >= size && reply <= 26214400 )) ||
    { byte_issue=progress; return 1; }
  if drill_budgeted && declare -F cfip_observe_frame >/dev/null; then
    cfip_observe_frame "$pair" "$size" "$reply" || { byte_issue=identity; return 1; }
  fi
  if (( size > last_size && reply > last_reply )); then byte_frames=$((byte_frames+1)); fi
  byte_pair=$pair last_size=$size last_reply=$reply
}

drill_abort_unattributed() {
  local size
  # Never signal a proxy here. EXIT reaps only the registered child after
  # checking its parent and birth time. The file may grow before cleanup.
  [[ $measure == --calibrate-active && $port == 1070 && $byte_valid == 0 ]] &&
    declare -F cfip_observe_rejection >/dev/null || return 0
  cfip_observe_rejection >&2
  printf 'CAL_BYTE_REJECT=%s frames=%d\n' "${byte_issue:-frame_lost}" "$byte_frames" >&2
  if size=$(wc -c <"$tmp/body") && (( size >= 0 && size <= object_bytes )); then
    printf 'CAL_ABORT=%d body_min=%d\n' "$attempted_legs" "$size" >&2
  fi
  die "calibration byte attribution rejected"
}

drill_byte_result() {
  local reply issue
  if (( !byte_valid )); then issue=${byte_issue:-frame_lost}
  elif (( byte_frames < 2 )); then issue=few_frames
  elif [[ $byte_pair != "127.0.0.1:$local_port "* ]]; then issue=port
  elif ! reply=$(drill_reply_bytes "$byte_pair"); then issue=counter_final_$reply
  elif (( reply < last_reply || reply < 20971520 || reply > 26214400 )); then issue=counter_range
  else
    printf ' byte_check=consistent byte_frames=%d edge_reply_bytes=%d' "$byte_frames" "$reply"
    return 0
  fi
  printf ' byte_check=unknown byte_frames=%d' "$byte_frames"
  if drill_budgeted; then
    printf ' byte_issue=%s' "$issue"
  fi
}

# VM36 sleep accepts whole seconds only. A private empty pipe gives Bash
# a bounded timer without consuming script stdin or running a helper process.
drill_poll_init() {
  mkfifo "$tmp/poll" || return 1
  exec {poll_fd}<>"$tmp/poll" || return 1
  rm -f -- "$tmp/poll"
}

drill_poll_wait() {
  local unused
  if drill_budgeted && (( byte_valid && byte_frames < 2 && fast_polls < 8 )); then
    fast_polls=$((fast_polls+1))
    if read -r -t 0.25 -u "$poll_fd" unused; then return 1; else [[ $? == 142 ]]; fi
  else
    sleep 1
  fi
}

drill_current_result() {
  local after active passive current accepted
  if [[ -z $opens ]] || ! after=$(drill_opens); then
    if (( account )); then printf ' opens=unavailable'; fi
    return 0
  fi
  read -r active passive <<<"$opens"
  read -r current accepted <<<"$after"
  if (( delta && linked >= 2 )) && [[ $observed == "127.0.0.1:$local_port "* ]]; then
    if (( account )) && [[ ${port:-} == 1070 && ${measure:-} == --calibrate-active ]] &&
       declare -F cfip_scope_verify >/dev/null && ! cfip_scope_verify; then
      printf ' scope=unverified'
    elif drill_counter_match "$opens" "$after"; then
      printf ' corroborated_peer=%s:443 socket_delta=1' "$incumbent"
    fi
  fi
  if (( account )); then
    printf ' active_delta=%d passive_delta=%d matching_frames=%d continuous=%d' \
      "$((current-active))" "$((accepted-passive))" "$linked" "$delta"
  fi
}

# Keep timings separate from the six-leg receipt. time_appconnect includes
# SOCKS setup. The response interval starts at the first header byte.
drill_transfer_phases() {
  awk -v tls="$1" -v first="$2" -v total="$3" -v received="$4" '
    function duration(s) {return s ~ /^[0-9]+[.][0-9]+$/ && length(s)<=12}
    BEGIN {
      if (!duration(tls) || !duration(first) || !duration(total) ||
          received !~ /^[1-9][0-9]*$/ || received+0>20971520 ||
          tls+0<=0 || tls+0>first+0 || first+0>=total+0) {
        print "phases=unknown"
        exit
      }
      printf "tls_ready_s=%s ttfb_s=%s after_tls_s=%.6f response_s=%.6f response_MiBps=%.3f\n",
             tls,first,first-tls,total-first,received/1048576/(total-first)
    }'
}

drill_allow_fallback() {
  [[ $measure == --measure-retest && $port == 19170 && $mode == isolated_fixed_incumbent &&
     ( $attempted_legs == 1 || $attempted_legs == 4 ) &&
     $rc =~ ^(6|7|28|35|52|55|56)$ && $http =~ ^(000|200)$ &&
     $bytes =~ ^[0-9]{1,8}$ && $bytes == "$1" && $bytes -lt 20971520 ]]
}

drill_transfer_diagnostic() {
  local status=rejected
  if [[ $rc == 0 && $http == 200 && $bytes == "$object_bytes" && $1 == "$object_bytes" &&
        $sha == "$object_sha" ]]; then
    status=complete
  fi
  printf 'leg=%d mode=%s transfer=%s rc=%s http=%s bytes=%s file_bytes=%s elapsed=%s %s\n' \
    "${attempted_legs:-1}" "$mode" "$status" "$rc" "$http" "$bytes" "$1" "$elapsed" \
    "$(drill_transfer_phases "$tls_ready" "$first_byte" "$elapsed" "$bytes")" >&2
  [[ $status == complete ]]
}

# Bound the first read to Chrome's observed 32 KiB prefix instead of cancelling
# a full response. Each leg is one curl process reusing one HTTP/2 connection.
drill_video_args() {
  local i
  video_ranges=(0-32767 2424832-2451218 32768-2451218)
  video_sizes=(32768 26387 2418451)
  video_sha=(
    50a691e4cadf170a0b74c6b26b8af742e5f5d68033975b39985734444de84c0e
    e1529e6874111e15c3b7d22c807b9690928c9fa52379b190eb08267dc9548e48
    47d083d79ca1c3e58f560c68d1633f42c0d99b4e3266620137f2b71548dff6e7
  )
  local limits=(10 10 15)
  [[ $budget == 35 ]] || return 1
  video_args=(-q --fail-early)
  for i in 0 1 2; do
    if (( i )); then video_args+=(--next); fi
    : >"$tmp/part$i" || return 1
    video_args+=("${auth[@]}" --globoff -s --proto '=https' --noproxy '' --http2
      --socks5-hostname "127.0.0.1:$port" --connect-timeout 8 --max-time "${limits[i]}"
      --limit-rate 12M --max-filesize "${video_sizes[i]}" -H 'Accept-Encoding: identity'
      --range "${video_ranges[i]}" -o "$tmp/part$i"
      -w '%{http_code} %{size_download} %{time_total} %{local_port} %{time_starttransfer} %{http_version} %{num_connects} %{conn_id} %header{content-range}\n'
      "https://$object_host$object_path")
  done
}

drill_video_receipt() {
  local i digest summary
  [[ $rc == 0 ]] || return 1
  for i in 0 1 2; do
    digest=$(sha256sum <"$tmp/part$i") || return 1
    [[ ${digest%% *} == "${video_sha[i]}" ]] || return 1
  done
  summary=$(awk -v sizes_csv="${video_sizes[*]}" -v ranges_csv="${video_ranges[*]}" '
    BEGIN {
      split(sizes_csv,sizes)
      split(ranges_csv,ranges)
    }
    NR==1 {port=$4; id=$8}
    {
      if(NF!=10 || $1!~/^206$/ || $2!~/^[1-9][0-9]*$/ || $2!=sizes[NR] ||
         $6!~/^2$/ || $7!~/^[01]$/ || $7!=(NR==1?1:0) ||
         $3!~/^[0-9]+[.][0-9]+$/ || $5!~/^[0-9]+[.][0-9]+$/ ||
         $5+0<=0 || $5+0>$3+0 || $3+0>(NR==3?15:10) ||
         $4!~/^[1-9][0-9]*$/ || $4+0>65535 || $4!=port ||
         $8!~/^(0|[1-9][0-9]*)$/ || ("c" $8)!=("c" id) ||
         $9!="bytes" || $10!=(ranges[NR] "/2451219")) bad=1
      first[NR]=$5; total+=$3
      if(NR==2) metadata=total
    }
    END {
      if(bad || NR!=3) exit 1
      printf "range_first_s=%s,%s,%s metadata_complete_s=%.6f total_s=%.6f",first[1],first[2],first[3],metadata,total
    }' "$tmp/metrics") || return 1
  printf 'video_ranges=%s mode=%s peer=%s http2_reused=1 bytes=2477606 %s\n' "$started" "$mode" "$peer" "$summary"
}

drill_finish() {
  local slot resolver resolved_slot digest
  drill_cleanup || die "private file cleanup failed"
  drill_require_time 3
  drill_runtime_intact || die "live process or private listener drift after cleanup"
  for slot in auto auto1 auto2 auto3 auto4; do
    for resolver in 127.0.0.1 192.168.1.1 1.1.1.1; do
      drill_lookup_slot "$slot.greentraceifm.top" "$resolver" || die "slot resolver failed"
      [[ ${before_slot[$slot]} == "$resolved_slot" ]] || die "slot changed during rehearsal slot=$slot resolver=$resolver"
    done
  done
  drill_require_time 3
  digest=$(sha256sum <"$RUNTIME_JSON") && [[ $digest == "$baseline_sha" ]] &&
    drill_runtime_intact || die "live configuration, process or ports changed before receipt"
  drill_require_time
  drill_close_locks || die "project lock release failed"
  printf 'VM36_PROFILE_DRILL=PASS auto_A_record=%s candidate=%s parsed=3 malformed_rejected=1 staged_copy_restored=byte_exact test_listeners_after=0 live_pid_unchanged=1 production_candidate_samples=0%s\n' \
    "$incumbent" "$candidate" "$timing"
}

drill_review_profile() {
  local package=$1 core=$2 profile=$3 layout
  case "$package" in
    'luci-app-passwall-26.12.13-r1 '*)
      [[ $core == 26.11.9 || $core == 26.12.22 ]] || return 1
      layout=legacy ;;
    'luci-app-passwall-26.12.26-r1 '*)
      [[ $core == 26.12.22 ]] || return 1
      layout=freedom ;;
    'luci-app-passwall-27.1.1-r1 '*)
      [[ $core == 26.12.31 ]] || return 1
      layout=direct ;;
    *) return 1 ;;
  esac
  [[ $package != *$'\n'* ]] || return 1
  jq -es --arg layout "$layout" '
    length==1 and (.[0] |
    .api == null and (.log|keys)==["loglevel"] and
    (.outbounds[0] as $o |
      $o.settings.address=="auto.greentraceifm.top" and $o.settings.port==443 and
      (($o|has("mux")|not) or $o.mux.enabled==false) and
      $o.streamSettings.security=="tls" and
      ($o.streamSettings.tlsSettings.serverName | type=="string" and length>0) and
      $o.streamSettings.tlsSettings.allowInsecure!=true and
      $o.streamSettings.sockopt.dialerProxy==null) and
    (if $layout=="legacy" then
      [.outbounds[].protocol]==["vmess","freedom","blackhole"]
    else
      [.outbounds[].protocol]==["vmess",$layout,$layout] and
      .outbounds[0].streamSettings.method=="ws" and
      .outbounds[1].tag=="direct" and .outbounds[1].settings=={firewall:[{action:"allow"}]} and
      .outbounds[2]=={tag:"blackhole",protocol:$layout,
        settings:{firewall:[{action:"block",delay:0,logLevel:"none"}]}}
    end) and
    ([.inbounds[].port]|all(.!=19170 and .!=19171)) and
    ([.inbounds[].tag,.outbounds[].tag]|all((.//"")|startswith("cfip-drill-")|not)))
  ' "$profile" >/dev/null
}

drill_check_generator() {
  local digest
  case "$1" in
    'luci-app-passwall-26.12.13-r1 '*) return 0 ;;
    'luci-app-passwall-26.12.26-r1 '*)
      # Upstream e32f9c4320fb316afb6c32cef9b5882f667a67f1, not the moving feed.
      digest=$(sha256sum </usr/share/passwall/app.sh) || return 1
      [[ $digest == 'a6cc895656e96d582b4d42f7dba2204489d69cae58e5a676a00c63e13025189a  -' ]] || return 1
      digest=$(sha256sum </usr/lib/lua/luci/passwall/util_xray.lua) || return 1
      [[ $digest == '46826701b9ace8381ae15b9aa50e6a99673462fc842645c642cc1f104791896f  -' ]] ;;
    'luci-app-passwall-27.1.1-r1 '*)
      # Upstream b68d07151acf7ececda2e00194d337a77bdf3562.
      digest=$(sha256sum </usr/share/passwall/app.sh) || return 1
      [[ $digest == '72a526369bbba14e2400a2f88ff04fffcbea0a606ea47e47bbe3e608c1f58928  -' ]] || return 1
      digest=$(sha256sum </usr/lib/lua/luci/passwall/util_xray.lua) || return 1
      [[ $digest == 'f5d84550953ba738290a9a2b85cf8a42771d24778f8fdf5e6d797496008d56bf  -' ]] ;;
    *) return 1 ;;
  esac
}

[[ ${BASH_SOURCE[0]:-} == "$0" || -z ${BASH_SOURCE[0]:-} ]] || return 0
[[ ( $# == 1 || ( $# == 2 && -n $2 ) ) && $(id -u) == 0 ]] || exit 64
drill_limits "${2:-}"
. /root/cf-dns-speedup/router-candidate-gate.sh
candidate=$1
measure=${2:-}
# Both calibration layouts use the identical locks, observer and cleanup path.
if [[ $measure == --calibrate-pair ]]; then measure=--calibrate-active; fi
drill_init
if [[ -n $measure ]]; then
  drill_begin
  awk '$1=="MemAvailable:" {ok=($2>=160*1024)} END{exit !ok}' /proc/meminfo ||
    die "insufficient memory for shadow measurement"
fi
is_cloudflare_ipv4 "$candidate" || die "candidate outside project ranges"
assert_runtime_json >&2
awk '$2=="/tmp" {n++; fs=$3} END {exit !(n==1 && fs=="tmpfs")}' /proc/mounts ||
  die "private temporary files need tmpfs"
pid=$(pidof xray)
[[ $pid =~ ^[1-9][0-9]*$ ]] || die "ambiguous runtime"
mapfile -d '' -t args <"/proc/$pid/cmdline"
[[ ${#args[@]} == 4 && ${args[1]} == run && ${args[2]} == -c && ${args[3]} == "$RUNTIME_JSON" ]] ||
  die "unexpected live configuration arguments"
drill_stat "$pid" || die "missing live process"
birth=$proc_birth
parser="/proc/$pid/exe"
case "$(sha256sum <"$parser")" in
  'e87bce586acdb9136aa5b1f1d9c8db9f1ea1d145b6d86368c7f6f662f9f6a66d  -') reviewed_xray=26.11.9 ;;
  '1c5640ac2686869b34620ced0677c46482279bd371fb290dc4bade4a5fec7fcd  -') reviewed_xray=26.12.22 ;;
  'ef3092f3fd22a027102a4bada7119a5e4741f8eccc3f182be44d30490cb8d956  -') reviewed_xray=26.12.31 ;;
  *) die "Xray differs from reviewed binary" ;;
esac
test_listener_count() {
  drill_timeout 3 netstat -lnt | awk '$1=="Proto" {header=1}
    $1 ~ /^tcp/ && $4 ~ /:(19170|19171)$/ {n++} END {if (!header) exit 1; print n+0}'
}
drill_require_time 3
listeners=$(test_listener_count) && [[ $listeners == 0 ]] || die "cannot confirm free test ports"

declare -A occupied before_slot
for slot in auto auto1 auto2 auto3 auto4; do
  name=$slot.greentraceifm.top
  drill_lookup_slot "$name" 127.0.0.1 || die "local slot resolver failed"
  ip=$resolved_slot
  is_cloudflare_ipv4 "$ip" && [[ ! ${occupied[$ip]+x} ]] &&
    [[ $ip != "$candidate" || ( $slot == auto && ( $measure == --calibrate-active ||
      $measure == --calibration-window || $measure == --calibration-environment ) ) ]] ||
    die "unexpected slot or candidate already occupied"
  for resolver in 192.168.1.1 1.1.1.1; do
    drill_lookup_slot "$name" "$resolver" || die "slot resolver failed"
    [[ $resolved_slot == "$ip" ]] || die "slot resolver disagreement slot=$slot resolver=$resolver"
  done
  occupied[$ip]=1
  before_slot[$slot]=$ip
  if [[ $slot == auto ]]; then incumbent=$ip; fi
done

compgen -G '/tmp/cfip-profile-drill.*' >/dev/null && die "previous drill still present"
if drill_budgeted || [[ $measure == --calibration-window || $measure == --calibration-environment ]]; then
  declare -F cfip_observe_frame >/dev/null && [[ $(uname -m) == x86_64 &&
    -r /proc/net/tcp6 && -r /proc/net/tcp && -r /proc/$pid/fdinfo ]] ||
    die "flow observer unavailable"
fi
calibration_environment() {
  local pw xr deps binary
  pw=$(drill_timeout 4 apk list --installed luci-app-passwall 2>/dev/null) || return 1
  xr=$(drill_timeout 4 "$parser" version) || return 1
  [[ $pw == "$reviewed_package" && $xr == "Xray $reviewed_xray "* ]] || return 1
  drill_check_generator "$pw" || return 1
  binary=$(sha256sum <"$parser") || return 1
  deps=$(sha256sum "$(command -v curl)" "$(command -v bash)" "$(command -v jq)" \
    "$(command -v flock)" "$(command -v awk)") || return 1
  local value hash
  for value in "$pw" "$xr" "$deps"; do
    hash=$(printf '%s' "$value" | sha256sum) || return 1
    printf '%s ' "${hash%% *}"
  done
  printf '%s %s' "${binary%% *}" "${baseline_sha%% *}"
}
reviewed_package=$(drill_timeout 4 apk list --installed luci-app-passwall 2>/dev/null) ||
  die "calibration environment rejected"
reviewed_profile=$(sha256sum <"$RUNTIME_JSON")
drill_check_generator "$reviewed_package" &&
  drill_review_profile "$reviewed_package" "$reviewed_xray" "$RUNTIME_JSON" ||
  die "calibration environment rejected"
if [[ $measure == --calibration-environment ]]; then
  [[ $candidate == "$incumbent" ]] || die "calibration active slot changed"
  baseline_sha=$reviewed_profile
  fingerprint=$(calibration_environment) || die "calibration environment rejected"
  drill_require_time 5
  drill_runtime_intact && [[ $(sha256sum <"$RUNTIME_JSON") == "$baseline_sha" ]] ||
    die "production changed"
  drill_close_locks || die "project lock release failed"
  printf 'CAL_ENV=%s\n' "$fingerprint"
  exit 0
fi
if [[ $measure == --calibration-window || $measure == --calibrate-active ]]; then
  [[ $candidate == "$incumbent" ]] || die "calibration active slot changed"
  if [[ $measure == --calibration-window ]]; then
    drill_wait_quiet || die "production baseline busy before reservation reason=$quiet_issue"
    drill_runtime_intact || die "production changed"
    echo 'CAL_WINDOW=quiet reserved=0 observed=0 qualified=0'
    exit 0
  fi
fi
registering=1
tmp=$(mktemp -d /tmp/cfip-profile-drill.XXXXXXXX)
drill_arm_guard || die "private cleanup guard unavailable"
drill_registered
cp -- "$RUNTIME_JSON" "$tmp/baseline"
baseline_sha=$(sha256sum <"$tmp/baseline")
[[ $baseline_sha == "$reviewed_profile" ]] || die "production changed"
if drill_budgeted && declare -F cfip_observe_frame >/dev/null; then
  initial_environment=$(calibration_environment) || die "calibration environment rejected"
  if [[ ${cfip_scheduled_env+x} ]]; then
    [[ $cfip_scheduled_env == "$initial_environment" ]] || die "calibration environment rejected"
  fi
  if [[ $measure == --measure-renew ]]; then
    [[ ${cfip_renew_env:-} == "$initial_environment" ]] || die "calibration environment rejected"
  fi
fi
cp -- "$tmp/baseline" "$tmp/profile.json"
check_config() {
  local output
  drill_require_time 20
  output=$(drill_timeout 20 "$parser" run -test -c "$tmp/profile.json" 2>&1) &&
    [[ $output == *"Configuration OK"* ]]
}
drill_review_profile "$reviewed_package" "$reviewed_xray" "$tmp/baseline" ||
  die "runtime outside reviewed profile"
check_config || die "baseline parse failed"
head -c 32 /dev/urandom | base64 >"$tmp/probe-password"
jq --arg incumbent "$incumbent" --arg challenger "$candidate" --arg host "$object_host" --rawfile secret "$tmp/probe-password" '
  .outbounds[0] as $base | .outbounds[2].tag as $deny |
  def inlet($tag;$port): {tag:$tag, listen:"127.0.0.1", port:$port, protocol:"socks",
    settings:{auth:"password",accounts:[{user:"probe",pass:($secret|rtrimstr("\n"))}],udp:false}};
  def path($id;$ip):
    ($base | .tag=$id | .settings.address=$ip | .streamSettings.sockopt.dialerProxy=($id+"-dial")),
    {tag:($id+"-dial"),protocol:"freedom",streamSettings:{sockopt:$base.streamSettings.sockopt},
     settings:{finalRules:[{action:"allow",network:"tcp",ip:[($ip+"/32")],port:443},{action:"block"}]}};
  def rule($id): {type:"field",inboundTag:[$id],network:"tcp",port:443,
    domain:[("full:"+$host)],outboundTag:($id+"-path")};
  "cfip-drill-a" as $a | "cfip-drill-b" as $b |
  .inbounds += [inlet($a;19170),inlet($b;19171)] |
  .outbounds += [path(($a+"-path");$incumbent),path(($b+"-path");$challenger)] |
  .routing.rules=([rule($a),rule($b),{type:"field",inboundTag:[$a,$b],outboundTag:$deny}]+.routing.rules)
' "$tmp/baseline" >"$tmp/modified"
mv -- "$tmp/modified" "$tmp/profile.json"
check_config || die "augmented parse failed"
# Parse even on a no-download rehearsal. Never inherit a freedom default,
# ordinary listeners, DNS or production routes in the private process.
jq '{log:{loglevel:"warning"},inbounds:.inbounds[-2:],
  outbounds:([{protocol:"blackhole",tag:.outbounds[2].tag}]+.outbounds[-4:]),
  routing:{domainStrategy:"AsIs",rules:.routing.rules[:3]}}' \
  "$tmp/profile.json" >"$tmp/private.json"
drill_require_time 20
drill_timeout 20 "$parser" run -test -c "$tmp/private.json" >/dev/null 2>&1 || die "private profile invalid"
# Removing only the appended entries and the three guarded rules must yield the original.
jq -e --slurpfile old "$tmp/baseline" '
  (.inbounds=.inbounds[:-2] | .outbounds=.outbounds[:-4] | .routing.rules=.routing.rules[3:])==$old[0]
' "$tmp/profile.json" >/dev/null || die "ordinary routing drift"
printf '{' >"$tmp/profile.json"
if check_config; then die "malformed profile unexpectedly passed"; fi
cp -- "$tmp/baseline" "$tmp/profile.json"
cmp -s "$tmp/profile.json" "$tmp/baseline" && check_config || die "staged restore failed"
drill_require_time 3
drill_runtime_intact && cmp -s "$RUNTIME_JSON" "$tmp/baseline" ||
  die "live runtime changed during rehearsal"
if [[ -n $measure ]]; then
  printf 'proxy-user = "probe:%s"\n' "$(<"$tmp/probe-password")" >"$tmp/curl.conf"
  start_private() {
    local listeners
    drill_require_time 3
    drill_runtime_intact && cmp -s "$RUNTIME_JSON" "$tmp/baseline" || die "live runtime or ports changed"
    drill_require_time 10
    registering=1
    GOMAXPROCS=1 GOMEMLIMIT=64MiB drill_exec_private >/dev/null 2>&1 &
    probe_pid=$!
    drill_stat "$probe_pid" || die "private process exited"
    probe_birth=$proc_birth
    drill_registered
    for ((try=0;try<10;try++)); do
      drill_require_time 4
      drill_owned_child "$probe_pid" "$probe_birth" || die "private process exited"
      listeners=$(test_listener_count) || die "private listener check failed"
      [[ $listeners != 2 ]] || break
      sleep 1
    done
    drill_require_time 3
    drill_timeout 3 netstat -lntp | awk -v owner="$probe_pid/" '
      $4~/:(19170|19171)$/ {if(index($7,owner)!=1 || $4!~/^127[.]0[.]0[.]1:/) bad=1; n++}
      END{exit (bad || n!=2)}' || die "unexpected private listeners"
  }
  if drill_budgeted; then
    drill_poll_init || die "poll timer unavailable"
  fi
  for port in "${ports[@]}"; do
    if (( incumbent_failed )) && [[ $port == 19170 ]]; then break; fi
    if drill_budgeted; then
      awk 'NR==1 {exit !($1<1.0)}' /proc/loadavg || die "system busy"
      drill_transfer_baseline
      if [[ $port == 1070 ]]; then
        edge_baseline=$(cfip_edge_snapshot "$incumbent") ||
          die "production edge busy before transfer reason=frame"
        if declare -F cfip_scope_snapshot >/dev/null; then
          [[ ${scope_before+x} ]] && scope_check=$(cfip_scope_snapshot) && cfip_scope_compare "$scope_before" "$scope_check" ||
            die "production edge busy before transfer reason=frame"
          scope_before=$scope_check
        fi
        if (( !attempted_legs )); then
          drill_confirm_quiet_edge || die "production edge busy before reservation reason=window_changed"
        fi
        saved_prior=$prior
      fi
      if (( !attempted_legs )); then
        drill_reserve || die "shadow budget unavailable"
      fi
    fi
    attempted_legs=$((attempted_legs+1))
    auth=(); peer=unknown; tuple=unknown; mode=production_socks_1070
    delta=0; linked=0; prior=""; observed=""; corroboration=""; pending_pair=""
    byte_pair="" byte_frames=0 byte_valid=1 last_size=0 last_reply=0 byte_edge=$incumbent
    byte_issue="" fast_polls=0 production_closed=0
    observer_id="" observer_trace="" observer_frames=0 observer_issue=""
    loop_sent=0 loop_received=0 loop_frames=0
    if [[ $port != 1070 ]]; then
      auth=(--config "$tmp/curl.conf")
      mode=isolated_fixed_incumbent; expected=$incumbent
      if [[ $port == 19171 ]]; then mode=isolated_fixed_candidate; expected=$candidate; fi
      byte_edge=$expected
      start_private
    elif [[ $measure == --calibrate-active ]]; then
      prior=$saved_prior delta=1
    else
      drill_baseline
    fi
    drill_stat "$pid" && [[ $proc_birth == "$birth" && $proc_state != Z ]] &&
      cmp -s "$RUNTIME_JSON" "$tmp/baseline" || die "production changed"
    drill_reset_body
    drill_leg_budget
    if [[ $measure == --measure-video-ranges ]]; then
      drill_video_args || die "insufficient budget for complete range group"
      request=("${video_args[@]}")
    else
      request=(-q "${auth[@]}" --globoff -s --proto '=https' --noproxy '' --http1.1
        --socks5-hostname "127.0.0.1:$port" --connect-timeout 8 --max-time "$budget"
        --limit-rate 12M --max-filesize "$object_bytes" -H 'Accept-Encoding: identity' -o "$tmp/body"
        -w '%{http_code} %{size_download} %{time_total} %{local_port} %{time_appconnect} %{time_starttransfer}\n'
        "https://$object_host$object_path")
    fi
    registering=1
    drill_exec_child curl "${request[@]}" >"$tmp/metrics" &
    curl_pid=$!
    drill_stat "$curl_pid" || die "download exited before registration"
    curl_birth=$proc_birth
    drill_registered
    cl=""
    # A dial in SYN_SENT is not a usable frame. Let the initial handshake
    # finish first. TCP counters still span the full interval from baseline.
    if (( account )); then drill_poll_wait || die "poll timer failed"; fi
    while kill -0 "$curl_pid" 2>/dev/null; do
      drill_require_time
      (( tick <= leg_end )) || die "download deadline exceeded"
      if (( account && byte_valid && port == 1070 )); then
        if ! drill_note_bytes; then
          byte_valid=0
          drill_abort_unattributed
        fi
      fi
      if [[ $port != 1070 ]]; then
        drill_require_time 4
        drill_owned_child "$probe_pid" "$probe_birth" || die "private process changed"
        # Only a body already complete before netstat can explain a closed socket.
        private_done=0
        if (( account )) && drill_body_complete; then private_done=1; fi
        # Isolated process, one caller, mux off. Reject additional sockets,
        # including another private lane or an unexpected outbound.
        frame=$(drill_timeout 3 netstat -ntp 2>/dev/null | awk -v xp="$probe_pid/" -v cp="$curl_pid/" \
          -v socks="127.0.0.1:$port" -v edge="$expected:443" '
          $1=="Proto" && /PID\/Program/ {header=1}
          $6=="ESTABLISHED" {
            l=$4; r=$5; sub(/^::ffff:/,"",l); sub(/^::ffff:/,"",r);
            if(index($7,cp)==1 && r==socks) {nc++; c=l}
            if(index($7,xp)!=1) next
            if(l==socks) {ni++; i=r} else if(r==edge) {ne++; e=l} else bad=1
          } END {if(!header||bad||ni>1||ne>1||nc>1||(ni&&nc&&i!=c)) {
              printf "private_frame header=%d other=%d inbound=%d outbound=%d caller=%d\n",header,bad,ni,ne,nc >"/dev/stderr"; exit 1}
            if(ni&&nc&&ne) print c,e}') || die "ambiguous private socket sample"
        if [[ -n $frame ]]; then
          [[ -z $cl || $frame == "$cl $tuple" ]] || die "private connection changed"
          read -r cl tuple <<<"$frame"
          if (( account && byte_valid && !private_done )); then drill_note_bytes "$frame" || byte_valid=0; fi
        elif (( account && !private_done )) && [[ -n $cl || -s $tmp/body ]]; then
          if (( byte_valid )); then byte_issue=frame_lost; fi
          byte_valid=0
        fi
      elif (( delta )); then
        drill_require_time 4
        handshake=0
        if [[ $measure == --calibrate-active && -z $observed && ! -s $tmp/body ]]; then handshake=1; fi
        terminal=0 done_client=""
        if drill_production_complete; then terminal=1 done_client=${observed% *}; fi
        if ! frame=$(drill_delta_frame "$prior" "$curl_pid" 0 1 "$handshake" "$done_client"); then
          delta=0
        elif [[ $frame != closed && -n $pending_pair && ${frame#pending } != "$pending_pair" ]]; then
          delta=0
        elif [[ $frame == "pending "* ]]; then
          pending_pair=${frame#pending }
        else
          drill_note_frame "$frame" "$terminal"
        fi
      fi
      drill_poll_wait || die "poll timer failed"
    done
    rc=0; wait "$curl_pid" || rc=$?; curl_pid=""
    drill_require_time
    read -r http bytes elapsed local_port tls_ready first_byte <"$tmp/metrics" || die "missing curl metrics"
    if [[ $port == 1070 ]]; then
      corroboration=$(drill_current_result)
    elif [[ -n $cl && $cl == "127.0.0.1:$local_port" ]]; then peer="$expected:443"; fi
    if (( account )); then
      drill_require_time 4
      corroboration+=$(drill_byte_result)
    fi
    if [[ $measure == --measure-video-ranges ]]; then
      [[ $port == 1070 || $peer != unknown ]] || die "unattributed private leg"
      drill_video_receipt || die "incomplete or inconsistent video ranges mode=$mode rc=$rc"
    else
      sha=unknown
      if [[ -f $tmp/body ]]; then sha=$(sha256sum <"$tmp/body"); sha=${sha%% *}; fi
      file_bytes=$(wc -c <"$tmp/body")
      if ! drill_transfer_diagnostic "${file_bytes//[[:space:]]/}"; then
        drill_allow_fallback "${file_bytes//[[:space:]]/}" ||
          die "incomplete or changed object mode=$mode rc=$rc http=$http bytes=$bytes"
        drill_owned_child "$probe_pid" "$probe_birth" || die "private child changed"
        drill_stop_child "$probe_pid" "$probe_birth" || die "private child failed to stop"
        probe_pid=""
        incumbent_failed=$attempted_legs
        timing=" timing=candidate_only_v1"
        printf 'INCUMBENT_FAILED=%d\n' "$incumbent_failed"
        continue
      fi
      if drill_budgeted && declare -F cfip_observe_frame >/dev/null; then
        if [[ $corroboration != *" byte_check=consistent "* ]]; then
          cfip_observe_rejection >&2
          printf 'CAL_BYTE_REJECT=%s frames=%d\n' "${corroboration##* byte_issue=}" "$byte_frames" >&2
          die "calibration byte attribution rejected"
        fi
        if ! cfip_observe_finish; then
          printf 'FLOW_FINAL_REJECT=%d %s\n' "$attempted_legs" "${observer_issue:-unknown}" >&2
          die "calibration flow identity rejected"
        fi
      fi
      if [[ $measure == --calibrate-active ]]; then
        if [[ $port == 1070 ]]; then
          if [[ $corroboration != *" corroborated_peer=$incumbent:443 socket_delta=1 "* ]]; then
            if [[ $corroboration == *" opens=unavailable"* ]]; then issue=counters_unavailable
            elif [[ $corroboration == *" scope=unverified"* ]]; then issue=scope_unverified
            elif (( !delta )); then issue=frame_ambiguous
            elif (( linked < 2 )); then issue=few_frames
            elif [[ $observed != "127.0.0.1:$local_port "* ]]; then issue=caller_mismatch
            else issue=tcp_counts
            fi
            printf 'CAL_PEER_REJECT=%s\n' "$issue" >&2
            die "calibration production peer rejected"
          fi
        else
          [[ $port == 19170 && $peer == "$incumbent:443" ]] || die "calibration isolated peer rejected"
        fi
      fi
      rate=$(awk -v t="$elapsed" -v limit="$budget" -v size="$object_bytes" \
        'BEGIN{if(t<=0 || t>limit)exit 1; printf "%.3f",size/1048576/t}')
      [[ $port == 1070 || $peer != unknown ]] || die "unattributed private leg"
      if [[ $port != 1070 ]]; then tuple=redacted; fi
      printf 'sample=%s mode=%s peer=%s local=%s http=%s bytes=%s elapsed=%s MiBps=%s body_sha256=%s%s\n' \
        "$started" "$mode" "$peer" "$tuple" "$http" "$bytes" "$elapsed" "$rate" "$sha" "$corroboration"
    fi
    completed_legs=$((completed_legs+1))
    if [[ -n $probe_pid ]]; then
      drill_owned_child "$probe_pid" "$probe_birth" || die "private child changed"
      drill_stop_child "$probe_pid" "$probe_birth" || die "private child failed to stop"
      probe_pid=""
    fi
  done
fi
if drill_budgeted && declare -F cfip_observe_frame >/dev/null; then
  final_environment=$(calibration_environment) || die "calibration environment rejected"
  [[ $initial_environment == "$final_environment" ]] || die "calibration environment rejected"
  printf 'CAL_ENV=%s\n' "$final_environment"
fi
drill_finish
