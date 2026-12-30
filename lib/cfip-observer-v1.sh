#!/usr/bin/env bash
# Sourced by the CFIP drill. Never export socket tables, local ports or PIDs.
# The caller supplies the live process, transfer and progress variables.
# shellcheck disable=SC2154
cfip_endpoint() {
  local ip=${1%:*} port=${1##*:} a b c d
  IFS=. read -r a b c d <<<"$ip"
  [[ $ip =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ && $port =~ ^[1-9][0-9]{0,4}$ ]] || return 1
  (( a <= 255 && b <= 255 && c <= 255 && d <= 255 && port <= 65535 )) || return 1
  printf '%02X%02X%02X%02X:%04X' "$d" "$c" "$b" "$a" "$port"
}

# A retained closing tuple can disprove uniqueness. A matching snapshot
# cannot rule out a short-lived flow that disappeared between samples.
cfip_scope_rows() {
  awk -v host="$1" '
    $1=="ipv4" && $3=="tcp" &&
    (($8=="dst="host && $10=="dport=443") ||
     ($8=="dst=127.0.0.1" && $10=="dport=1070")) {
      if ($7!~/^src=[0-9.]+$/ || $9!~/^sport=[1-9][0-9]*$/ || substr($9,7)+0>65535 ||
          $13!="src="substr($8,5) || $14!="dst="substr($7,5) ||
          $15!="sport="substr($10,7) || $16!="dport="substr($9,7) ||
          $12!~/^bytes=[0-9]+$/ || $18!~/^bytes=[0-9]+$/)bad=1
      key=($10=="dport=443" ? "edge " : "local ") substr($7,5) ":" substr($9,7)
      if(seen[key]++ || ++n>1024)exit 1
      print ($6=="TIME_WAIT" ? "retired " : "") key
    }
    END {if(bad)exit 1}' | LC_ALL=C sort
}

cfip_scope_snapshot() {
  drill_timeout 2 cat /proc/net/nf_conntrack | cfip_scope_rows "$incumbent"
}

# Only a TIME_WAIT row already present before this task may expire.
# A new TIME_WAIT row still counts as a new dial, including port reuse.
cfip_scope_compare() {
  { printf '%s\n' "$1" NEXT "$2"; } | awk -v incoming="${3:-}" -v outgoing="${4:-}" '
    /^$/ {next}
    /^NEXT$/ {second=1;next}
    !second {
      key=$0; sub(/^retired /,"",key)
      if(++identities[key]!=1)bad=1
      seen[$0]=1
      if($1!="retired" || key==incoming || key==outgoing)required[$0]=1
      next
    }
    ($0=="retired "incoming || $0=="retired "outgoing) && !($0 in seen) {sub(/^retired /,"")}
    {if(seen[$0]!=1)bad=1; delete seen[$0]; delete required[$0]}
    END {for(k in required)bad=1; exit bad}'
}

cfip_scope_verify() {
  local expected current pass
  [[ ${scope_before+x} && -n ${observer_id:-} && $byte_pair == "$observed" &&
     $byte_pair == "127.0.0.1:$local_port "* && ${port:-} == 1070 &&
     ${measure:-} == --calibrate-active && $byte_edge == "$incumbent" ]] || return 1
  (( byte_valid && delta && linked >= 2 && observer_frames == byte_frames &&
     loop_frames >= 2 && observer_frames >= loop_frames )) || return 1
  # Only the two measured flows may transition to TIME_WAIT after curl exits.
  expected=$(printf '%s\n' "$scope_before" "local ${byte_pair% *}" "edge ${byte_pair#* }") || return 1
  for ((pass=1; pass<=2; pass++)); do
    current=$(cfip_scope_snapshot) || return 1
    cfip_scope_compare "$expected" "$current" "local ${byte_pair% *}" "edge ${byte_pair#* }" || return 1
    expected=$current
  done
}

cfip_edge_snapshot() {
  # Only idle, already-owned dials may coexist with the measured dial.
  # Keep tuple, inode and both counters in memory, never in the receipt.
  local edge skip=""
  edge=$(cfip_endpoint "$1:443") || return 1
  if [[ -n ${2:-} ]]; then skip=$(cfip_endpoint "$2") || return 1; fi
  # Bracket two complete accounting reads with the same TCP identities.
  # VM36 sometimes needs two warm-up reads. No pass may contradict the
  # final two complete reads or show activity, even during warm-up.
  drill_timeout 3 sh -es -- "$pid" 2>/dev/null <<'CFIP_TABLES' | cfip_edge_rows "$edge" "$1" "$skip"
    cat /proc/net/tcp /proc/net/tcp6
    for pass in 1 2 3 4; do
      echo TRACK
      cat /proc/net/nf_conntrack
    done
    echo AFTER
    cat /proc/net/tcp /proc/net/tcp6 /proc/"$1"/fdinfo/[0-9]*
CFIP_TABLES
}

cfip_edge_rows() {
  awk -v e="$1" -v host="$2" -v skip="$3" '
    $1=="TRACK" {if(headers!=2 || after)gap=1; pass++; next}
    $1=="AFTER" {if(pass!=4 || after)gap=1; after++; next}
    $1=="sl" && $2=="local_address" {
      if((!after && pass) || ++headers>(after ? 4 : 2))gap=1
      next
    }
    $1=="ino:" {owners[$2]++; next}
    $1=="ipv4" && $3=="tcp" && $8=="dst="host && $10=="dport=443" {
      if (split(substr($7,5),ip,".")!=4 || $9!~/^sport=[0-9]+$/) {bad=1;next}
      l=sprintf("%02X%02X%02X%02X:%04X",ip[4],ip[3],ip[2],ip[1],substr($9,7))
      if(!(l in id))next
      if($6!="ESTABLISHED" || $13!="src="host || $14!="dst="substr($7,5) || $15!="sport=443" ||
         $16!="dport="substr($9,7) || $12!~/^bytes=[0-9]+$/ || $18!~/^bytes=[0-9]+$/) invalid=1
      if(++hits[l,pass]!=1)duplicate=1
      if(l in totals && totals[l]!=($12 "/" $18))changed=1
      totals[l]=$12 "/" $18; next
    }
    $1~/^[0-9]+:$/ {
      if((!after && pass) || (after && headers<3) || !headers || NF<10)gap=1
      l=$2; r=$3
      sub(/^0000000000000000FFFF0000/,"",l)
      sub(/^0000000000000000FFFF0000/,"",r)
      if(r!=e || l==skip)next
      if($4=="06") {
        if(after && l in id)closing=1
        next
      }
      if($4!="01") {
        if($4=="02" || $4=="03")opening=1
        else if($4~/^(04|05|07|08|09|0B)$/)closing=1
        else bad=1
        next
      }
      if($10!~/^[1-9][0-9]*$/)bad=1
      if(after) {
        if(!(l in id))added=1
        else if(id[l]!=$10)reused=1
        else if(checked[l]++)duplicate=1
        next
      }
      if(seen[$10]++ || id[l] || ++n>512)bad=1
      id[l]=$10
    }
    END {
      for(l in id)if(!checked[l])lost=1
      if(headers!=4 || pass!=4 || after!=1 || gap) {
        print "EDGE_REJECT=snapshot" >"/dev/stderr"
        exit 1
      }
      if(bad || opening || closing || added || lost || reused) {
        reason=(bad ? "state" : (reused ? "reuse" : (opening ? "opening" : (closing ? "closing" : (added ? "competing" : "lost")))))
        print "EDGE_REJECT=" reason >"/dev/stderr"
        exit 1
      }
      if(duplicate || invalid || changed) {
        print "EDGE_REJECT=" (duplicate ? "duplicate" : (invalid ? "invalid" : "activity")) >"/dev/stderr"
        exit 1
      }
      for(l in id) {
        if(owners[id[l]]!=1) {
          print "EDGE_REJECT=owner" >"/dev/stderr"
          exit 1
        }
        for(p=1;p<=4;p++)if(hits[l,p]!=1)missing[p]++
        if(hits[l,3]!=1 && hits[l,4]!=1)both++
      }
      if(missing[3] || missing[4]) {
        # Distinguish persistent holes from different sockets missed on each read.
        printf "EDGE_GAPS=%d %d %d %d %d %d\n",n,missing[1],missing[2],missing[3],missing[4],both >"/dev/stderr"
        print "EDGE_REJECT=counter" >"/dev/stderr"
        exit 1
      }
      for(l in id)print "idle",l,id[l],totals[l]
    }' | LC_ALL=C sort
}

cfip_compare_edge() {
  local current=$1 baseline=$2 reason=activity
  if [[ $current != "$baseline" ]]; then
    if [[ $(cut -d' ' -f1-2 <<<"$current") != "$(cut -d' ' -f1-2 <<<"$baseline")" ]]; then
      reason=competing
    elif [[ $(cut -d' ' -f1-3 <<<"$current") != "$(cut -d' ' -f1-3 <<<"$baseline")" ]]; then
      reason=reuse
    fi
    echo "EDGE_REJECT=$reason" >&2
    return 1
  fi
}

cfip_check_edge() {
  local current
  current=$(cfip_edge_snapshot "$byte_edge" "$1") || return 1
  [[ ${edge_baseline+x} ]] || { echo EDGE_REJECT=snapshot >&2; return 1; }
  cfip_compare_edge "$current" "$edge_baseline"
}

cfip_candidate_clear() {
  local edge skip="" verdict
  candidate_issue=endpoint
  edge=$(cfip_endpoint "$1:443") || return 1
  if [[ -n ${2:-} ]]; then
    skip=$(cfip_endpoint "$2") && [[ ${3:-} =~ ^[1-9][0-9]*$ ]] || return 1
  fi
  # Classify the same snapshot that decided the gate. A second read could
  # miss a short-lived competitor, and a failed producer must never clear it.
  candidate_issue="read"
  verdict=$(set -o pipefail
    drill_timeout 2 cat /proc/net/tcp /proc/net/tcp6 | awk -v e="$edge" -v d="$skip" -v inode="${3:-}" '
    $1=="sl" && $2=="local_address" {headers++; next}
    $1~/^[0-9]+:$/ && headers && NF>=10 && $10~/^[0-9]+$/ {
      l=$2; r=$3
      sub(/^0000000000000000FFFF0000/,"",l)
      sub(/^0000000000000000FFFF0000/,"",r)
      if(r!=e || $4=="06")next
      if(l!=d)competing=1
      else if(++remaining>1)duplicate=1
      else if($10!="0" && ("i" $10)!=("i" inode))reuse=1
      else if($4=="08" && $10!="0")wait_owner=1
      else if($4~/^(04|05|07|08|09|0B)$/)closing=1
      else if($4!="01" || $10=="0")invalid=1
      next
    }
    {bad=1}
    END {
      if(bad || headers!=2)print "snapshot"
      else if(competing)print "competing"
      else if(duplicate)print "duplicate"
      else if(reuse)print "reuse"
      else if(invalid)print "state"
      else if(closing)print "closing"
      else if(wait_owner)print "wait_owner"
      else print "clear"
    }') || return 1
  case $verdict in
    clear) candidate_issue=""; return 0 ;;
    snapshot|competing|duplicate|reuse|state|closing|wait_owner) candidate_issue=$verdict ;;
  esac
  return 1
}

cfip_candidate_finish() {
  local inode=${observer_id##* } reply
  if cfip_candidate_clear "$byte_edge" "${byte_pair#* }" "$inode"; then return 0; fi
  # Only a unique CLOSE_WAIT with the original nonzero inode can enter
  # teardown verification. Never retry an ambiguous or failed snapshot.
  [[ $candidate_issue == wait_owner ]] || return 1
  candidate_issue=closing
  [[ ${measure:-} == --measure-retest || ${measure:-} == --measure-renew ]] &&
    [[ ${probe_pid:-} =~ ^[1-9][0-9]*$ && ${probe_birth:-} =~ ^[0-9]+$ &&
       $observer_id == "$probe_pid $probe_birth "*" $byte_pair "* &&
       ${corroboration:-} == " byte_check=consistent byte_frames=$byte_frames edge_reply_bytes="* ]] || return 1
  drill_require_time 7 || return 1
  drill_owned_child "$probe_pid" "$probe_birth" &&
    cfip_owns_sockets "$probe_pid" "$inode" || return 1
  sleep 1 || return 1
  # No skip tuple on the final check: even the original dial must be gone.
  cfip_candidate_clear "$byte_edge" || return 1
  candidate_issue=closing
  reply=$(drill_reply_bytes "$byte_pair") || return 1
  [[ $reply =~ ^[1-9][0-9]{7}$ && $reply == "${corroboration##*=}" ]] &&
    (( reply >= 20971520 && reply <= 26214400 && reply >= last_reply )) &&
    drill_owned_child "$probe_pid" "$probe_birth" || return 1
  observer_trace+=" owned_close_wait=$reply"
  candidate_issue=""
}

cfip_socket_ids() {
  # /proc/net/tcp on VM36 is little endian. Cross-check the netstat owner
  # join with three distinct live socket inodes, including IPv4-mapped TCP6.
  local caller inlet dial edge
  caller=$(cfip_endpoint "$1") && inlet=$(cfip_endpoint "127.0.0.1:$2") &&
    dial=$(cfip_endpoint "$3") && edge=$(cfip_endpoint "$4:443") || return 1
  { if [[ $2 == 1070 && -n ${edge_baseline:-} ]]; then printf '%s\n' "$edge_baseline"; fi
    cat; } | awk -v c="$caller" -v i="$inlet" -v d="$dial" -v e="$edge" -v shared="$2" '
    $1=="idle" && !headers {
      if(NF!=4 || $4!~/^bytes=[0-9]+\/bytes=[0-9]+$/ || $2==d ||
         $3!~/^[1-9][0-9]*$/ || old[$2] || seen[$3]++)bad=1
      old[$2]=$3; next
    }
    $1=="sl" && $2=="local_address" {headers++; next}
    {
      l=$2; r=$3
      sub(/^0000000000000000FFFF0000/,"",l)
      sub(/^0000000000000000FFFF0000/,"",r)
      if ((shared==1070 || shared==19171) && r==e && $4!="06" && (l!=d || $4!="01")) {
        if(!(l in old) || $4!="01" || old[l]!=$10 || stable[l]++)competing=1
        next
      }
      if (l==c && r==i) k=1
      else if(l==i && r==c) k=2
      else if(l==d && r==e) k=3
      else next
      if($4!="01" || $10!~/^[1-9][0-9]*$/ || seen[$10]++ || id[k]) bad=1
      id[k]=$10
    }
    END {
      for(l in old)if(stable[l]!=1)competing=1
      if(headers!=2 || competing || bad || !id[1] || !id[2] || !id[3]) exit 1
      print id[1],id[2],id[3]
    }'
}

cfip_owns_sockets() {
  local process=$1 first=$2 second=${3:-} fd key value n=0 m=0
  # fdinfo and the TCP table are separate snapshots. Fail on ambiguous owners.
  for fd in /proc/"$process"/fdinfo/[0-9]*; do
    while read -r key value; do
      [[ $key == ino: ]] || continue
      if [[ $value == "$first" ]]; then n=$((n+1)); fi
      if [[ $value == "$second" ]]; then m=$((m+1)); fi
      break
    done 2>/dev/null <"$fd" || return 1
  done
  [[ $n == 1 && ( -z $second || $m == 1 ) ]]
}

cfip_private_sockets() {
  # Check both sides of the fd inventory. The two expected data sockets
  # must be the only non-listening TCP sockets owned by this private child.
  local process=$1 inlet=$2 dial=$3
  drill_timeout 3 sh -es -- "$process" 2>/dev/null <<'CFIP_PRIVATE' | awk -v a="$inlet" -v b="$dial" '
    BEGIN {section=0}
    $1=="sl" && $2=="local_address" {headers++; next}
    $1=="OWNERS" {if(headers!=2 || section)bad=1; section=1; next}
    $1=="ino:" && section==1 {owner[$2]++; next}
    $1=="AFTER" {if(section!=1)bad=1; section=2; next}
    $1~/^[0-9]+:$/ && section!=1 {
      if(headers<=section || headers>section+2 || NF<10 || $10!~/^[0-9]+$/)bad=1
      if($10=="0" || $4=="0A")next
      if($10==a || $10==b) {
        if($4!="01" || seen[section,$10]++)bad=1
        if(section==0)pair[$10]=$2 "/" $3
        else if(pair[$10]!=($2 "/" $3))bad=1
      } else extra[$10]=1
      next
    }
    section!=1 {bad=1}
    END {
      for(i in extra)if(i in owner)bad=1
      if(bad || section!=2 || headers!=4 || a==b || owner[a]!=1 || owner[b]!=1 ||
         seen[0,a]!=1 || seen[0,b]!=1 || seen[2,a]!=1 || seen[2,b]!=1)exit 1
    }'
    cat /proc/net/tcp /proc/net/tcp6
    echo OWNERS
    cat /proc/"$1"/fdinfo/[0-9]*
    echo AFTER
    cat /proc/net/tcp /proc/net/tcp6
CFIP_PRIVATE
}

cfip_loopback_rows() {
  # The SOCKS client and server share an address. Require the exact forward
  # and reverse ports and both counters, not just another connection to 1070.
  [[ $1 =~ ^127\.0\.0\.1:([1-9][0-9]{0,4})$ ]] && (( ${1##*:} <= 65535 )) || return 1
  awk -v sport="${1##*:}" '
    $1=="ipv4" && $3=="tcp" && $7=="src=127.0.0.1" && $8=="dst=127.0.0.1" &&
    $9=="sport="sport && $10=="dport=1070" {
      if(++n!=1 || $6!="ESTABLISHED" || $13!="src=127.0.0.1" || $14!="dst=127.0.0.1" ||
         $15!="sport=1070" || $16!="dport="sport || $12!~/^bytes=[1-9][0-9]*$/ ||
         $18!~/^bytes=[1-9][0-9]*$/ || length($12)>14 || length($18)>14)bad=1
      sent=substr($12,7); received=substr($18,7)
    }
    END {if(n!=1 || bad)exit 1; print sent,received}'
}

cfip_loopback_progress() {
  local counters sent received
  counters=$(drill_timeout 2 cat /proc/net/nf_conntrack | cfip_loopback_rows "$1") || return 1
  read -r sent received <<<"$counters"
  (( sent >= loop_sent && received >= loop_received && received >= $2 && received <= 26214400 )) ||
    return 1
  if (( $2 > last_size && $3 > last_reply && received > loop_received )); then
    loop_frames=$((loop_frames+1))
  fi
  loop_sent=$sent loop_received=$received
  observer_trace+=" local=$sent/$received"
}

cfip_observe_frame() {
  local pair=$1 size=$2 reply=$3 owner=$pid generation=$birth ids identity
  local client inbound outbound
  if [[ $port != 1070 ]]; then owner=$probe_pid generation=$probe_birth; fi
  observer_issue=process
  drill_stat "$owner" && [[ $proc_birth == "$generation" && $proc_state != Z ]] || return 1
  drill_stat "$curl_pid" && [[ $proc_birth == "$curl_birth" && $proc_state != Z ]] || return 1
  observer_issue=socket
  ids=$(drill_timeout 2 cat /proc/net/tcp /proc/net/tcp6 |
    cfip_socket_ids "${pair% *}" "$port" "${pair#* }" "$byte_edge") || return 1
  read -r client inbound outbound <<<"$ids"
  observer_issue=owner
  cfip_owns_sockets "$curl_pid" "$client" || return 1
  if [[ $port == 1070 ]]; then
    cfip_owns_sockets "$owner" "$inbound" "$outbound" || return 1
    observer_issue=loopback
    cfip_loopback_progress "${pair% *}" "$size" "$reply" || return 1
    observer_issue=edge_activity
    cfip_check_edge "${pair#* }" || return 1
  else
    cfip_private_sockets "$owner" "$inbound" "$outbound" || return 1
  fi
  observer_issue=process
  drill_stat "$owner" && [[ $proc_birth == "$generation" && $proc_state != Z ]] || return 1
  drill_stat "$curl_pid" && [[ $proc_birth == "$curl_birth" && $proc_state != Z ]] || return 1
  identity="$owner $generation $curl_pid $curl_birth $pair $ids"
  observer_issue=reuse
  [[ -z $observer_id || $observer_id == "$identity" ]] || return 1
  observer_issue=counter
  (( size >= last_size && reply >= last_reply && reply >= size )) || return 1
  observer_issue=""
  observer_id=$identity
  if (( size > last_size && reply > last_reply )); then
    observer_frames=$((observer_frames+1))
    observer_trace+=" $size/$reply"
  fi
}

cfip_observe_finish() {
  local checksum candidate_issue
  observer_issue=binding
  [[ -n $observer_id && $byte_pair == "127.0.0.1:$local_port "* &&
    ( $port != 1070 || $byte_pair == "$observed" ) ]] || return 1
  observer_issue=frames
  (( byte_valid && observer_frames >= 2 && observer_frames == byte_frames )) || return 1
  if [[ $port == 1070 ]]; then
    (( loop_frames >= 2 && loop_frames <= observer_frames )) || return 1
    observer_issue=edge
    cfip_check_edge "${byte_pair#* }" || return 1
    printf 'CFIP_LOOP_V1=%d %d %d\n' "$attempted_legs" "$loop_frames" "$loop_received"
  elif [[ $port == 19171 ]]; then
    if ! cfip_candidate_finish; then
      observer_issue=candidate_${candidate_issue:-read}
      return 1
    fi
  fi
  observer_issue=checksum
  checksum=$(printf '%s\n' "$started $attempted_legs $port $byte_edge $observer_id $observer_trace" |
    sha256sum) || return 1
  [[ ${checksum%% *} =~ ^[a-f0-9]{64}$ ]] || return 1
  observer_issue=""
  printf 'CFIP_FLOW_V1=%d %s %d %s\n' "$attempted_legs" "$byte_edge" "$observer_frames" "${checksum%% *}"
}

cfip_observe_rejection() {
  if [[ -n $observer_issue ]]; then printf 'FLOW_REJECT=%s\n' "$observer_issue"; fi
}
