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

cfip_socket_ids() {
  # /proc/net/tcp on VM36 is little endian. Cross-check the netstat owner
  # join with three distinct live socket inodes, including IPv4-mapped TCP6.
  local caller inlet dial edge
  caller=$(cfip_endpoint "$1") && inlet=$(cfip_endpoint "127.0.0.1:$2") &&
    dial=$(cfip_endpoint "$3") && edge=$(cfip_endpoint "$4:443") || return 1
  awk -v c="$caller" -v i="$inlet" -v d="$dial" -v e="$edge" -v shared="$2" '
    $1=="sl" && $2=="local_address" {headers++; next}
    {
      l=$2; r=$3
      sub(/^0000000000000000FFFF0000/,"",l)
      sub(/^0000000000000000FFFF0000/,"",r)
      if (shared==1070 && r==e && $4!="06" && (l!=d || $4!="01")) competing=1
      if (l==c && r==i) k=1
      else if(l==i && r==c) k=2
      else if(l==d && r==e) k=3
      else next
      if($4!="01" || $10!~/^[1-9][0-9]*$/ || seen[$10]++ || id[k]) bad=1
      id[k]=$10
    }
    END {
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

cfip_observe_frame() {
  local pair=$1 size=$2 reply=$3 owner=$pid generation=$birth ids identity
  local client inbound outbound
  if [[ $port != 1070 ]]; then owner=$probe_pid generation=$probe_birth; fi
  drill_stat "$owner" && [[ $proc_birth == "$generation" && $proc_state != Z ]] || return 1
  drill_stat "$curl_pid" && [[ $proc_birth == "$curl_birth" && $proc_state != Z ]] || return 1
  ids=$(drill_timeout 2 cat /proc/net/tcp /proc/net/tcp6 |
    cfip_socket_ids "${pair% *}" "$port" "${pair#* }" "$byte_edge") || return 1
  read -r client inbound outbound <<<"$ids"
  cfip_owns_sockets "$curl_pid" "$client" && cfip_owns_sockets "$owner" "$inbound" "$outbound" || return 1
  drill_stat "$owner" && [[ $proc_birth == "$generation" && $proc_state != Z ]] || return 1
  drill_stat "$curl_pid" && [[ $proc_birth == "$curl_birth" && $proc_state != Z ]] || return 1
  identity="$owner $generation $curl_pid $curl_birth $pair $ids"
  [[ -z $observer_id || $observer_id == "$identity" ]] || return 1
  (( size >= last_size && reply >= last_reply && reply >= size )) || return 1
  observer_id=$identity
  if (( size > last_size && reply > last_reply )); then
    observer_frames=$((observer_frames+1))
    observer_trace+=" $size/$reply"
  fi
}

cfip_observe_finish() {
  local checksum
  [[ -n $observer_id && $byte_pair == "127.0.0.1:$local_port "* &&
    ( $port != 1070 || $byte_pair == "$observed" ) ]] &&
    (( byte_valid && observer_frames >= 2 && observer_frames == byte_frames )) || return 1
  checksum=$(printf '%s\n' "$started $attempted_legs $port $byte_edge $observer_id $observer_trace" |
    sha256sum) || return 1
  printf 'CFIP_FLOW_V1=%d %s %d %s\n' "$attempted_legs" "$byte_edge" "$observer_frames" "${checksum%% *}"
}
