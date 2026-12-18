#!/usr/bin/env bash
# Passive capability check. Only the caller's final status may leave VM36.
set -euo pipefail
export LC_ALL=C
umask 077

check_file() {
    local digest
    digest=$(sha256sum <"$1") || return 1
    [[ ${digest%% *} == "$2" ]]
}

identity() {
    local current ns
    current=$(pidof xray) || return 1
    [[ $current == "$pid" ]] || return 1
    ns=$(readlink "/proc/$pid/ns/net") || return 1
    [[ $ns == net:* && $ns == "$(readlink /proc/self/ns/net)" ]] || return 1
    awk -v pid="$pid" -v ns="$ns" '$1==pid && $2=="(xray)" && $22>0 {
        print ns,pid,$22;ok=1
    } END{exit !ok}' "/proc/$pid/stat"
}

select_socket() {
    # Select just one native IPv4 FD. Do not infer anything about its request.
    timeout 3 awk -v edge="$1" -f - /proc/"$pid"/fdinfo/[0-9]* /proc/net/tcp <<'AWK'
      $1=="ino:" && $2~/^[1-9][0-9]*$/ {
        n=split(FILENAME,parts,"/"); owner[$2]=parts[n];next
      }
      $4=="01" && $3==edge && ($10 in owner) && !found {
        if(length($2)!=13 || $2!~/^[A-F0-9]+:[A-F0-9]+$/) exit 1
        print owner[$10],$10,substr($2,1,8),substr($2,10);found=1
      }
      END{exit !found}
AWK
}

still_owned() {
    [[ $(identity) == "$generation" &&
       $(readlink "/proc/$pid/fd/$fd") == "socket:[$inode]" ]]
}

sample_socket() {
    local rc=0 row
    still_owned || return 1
    check_file "$work/diag" "$artifact" || return 1
    row=$(timeout 3 "$work/diag" "$src" "$port" "$active" 443 "$mark") || rc=$?
    still_owned || return 1
    case $rc in
        0) printf '%s\n' "$row" ;;
        8) return 8 ;;
        9) return 9 ;;
        *) return 1 ;;
    esac
}

compare_samples() {
    local previous='' value cookie tx rx old_tx=0 old_rx=0
    for value in "$2" "$3"; do
        [[ $value =~ ^([1-9][0-9]*)\ ([1-9][0-9]{0,19})\ (0|[1-9][0-9]{0,17})\ (0|[1-9][0-9]{0,17})$ ]] || return 1
        [[ ${BASH_REMATCH[1]} == "$1" ]] || return 1
        cookie=${BASH_REMATCH[2]}
        if (( ${#cookie} == 20 )); then
            # Compare equal-width decimal digits without signed Bash overflow.
            [[ x$cookie < x18446744073709551615 ]] || return 1
        fi
        tx=${BASH_REMATCH[3]}
        rx=${BASH_REMATCH[4]}
        if [[ -n $previous ]]; then
            [[ $previous == "$cookie" ]] || return 1
            (( tx >= old_tx && rx >= old_rx )) || return 1
        fi
        previous=$cookie
        old_tx=$tx
        old_rx=$rx
    done
}

local_tuple() {
    # Match both directions on VM36 only. No claim about NAT at a later hop.
    timeout 2 awk -v local_ip="$src" -v local_port="$port" -v remote_ip="$active" -f - "$1" <<'AWK'
      function count_of(v,key,    n) {
        if (index(v,key "=")!=1) return -1
        n=substr(v,length(key)+2)
        if (n !~ /^[1-9][0-9]*$/ || length(n)>15) return -1
        return n+0
      }
      $1=="ipv4" && $3=="tcp" && $7=="src=" local_ip && $8=="dst=" remote_ip &&
      $9=="sport=" local_port && $10=="dport=443" {
        seen++
        if ($2!="2" || $4!="6" || $6!="ESTABLISHED" ||
            $13!="src=" remote_ip || $14!="dst=" local_ip ||
            $15!="sport=443" || $16!="dport=" local_port || $19!="[ASSURED]") bad=1
        for (i=20;i<=NF;i++) {
          if ($i ~ /^zone=/ && $i!="zone=0") bad=1
          if ($i ~ /^(src|dst|sport|dport|packets|bytes)=/ || $i ~ /OFFLOAD/) bad=1
        }
        for (i=11;i<=17;i+=6) {
          packets[i]=count_of($i,"packets")
          bytes[i]=count_of($(i+1),"bytes")
          if (packets[i]<1 || bytes[i]<packets[i]) bad=1
        }
      }
      END {
        if (seen!=1 || bad) exit 1
        printf "%.0f %.0f %.0f %.0f\n",packets[11],bytes[11],packets[17],bytes[17]
      }
AWK
}

compare_tuples() {
    local a b c d e f g h
    local field='[1-9][0-9]{0,14}'
    local row="^$field $field $field $field$"
    [[ $1 =~ $row && $2 =~ $row ]] || return 1
    read -r a b c d <<<"$1" || return 1
    read -r e f g h <<<"$2" || return 1
    (( e >= a && f >= b && g >= c && h >= d ))
}

audit_socket() {
    local config=/tmp/etc/passwall/acl/default/global.json
    local active=$1 edge=$2 profile=$3 binary=$4
    local mark pid generation selected fd inode ip hex src port first last before after
    check_file "$config" "$profile" || return 1
    mark=$(jq -er '.outbounds[0].streamSettings.sockopt.mark |
        select(type=="number" and .>0 and .<=4294967295 and .==floor)' "$config") || return 1
    [[ $mark =~ ^[1-9][0-9]{0,9}$ ]] || return 1
    pid=$(pidof xray) || return 1
    [[ $pid =~ ^[1-9][0-9]*$ ]] || return 1
    generation=$(identity) || return 1
    check_file "/proc/$pid/exe" "$binary" || return 1
    selected=$(select_socket "$edge") || return 1
    read -r fd inode ip hex <<<"$selected" || return 1
    [[ $fd =~ ^[0-9]+$ && $inode =~ ^[1-9][0-9]*$ &&
       $ip =~ ^[0-9A-F]{8}$ && $hex =~ ^[0-9A-F]{4}$ ]] || return 1
    printf -v src '%d.%d.%d.%d' "0x${ip:6:2}" "0x${ip:4:2}" "0x${ip:2:2}" "0x${ip:0:2}"
    port=$((16#$hex))
    first=$(sample_socket) || return $?
    if [[ $mode == local_tuple ]]; then
        before=$(local_tuple /proc/net/nf_conntrack) || return 1
    fi
    sleep 1 || return 1
    if [[ $mode == local_tuple ]]; then
        after=$(local_tuple /proc/net/nf_conntrack) || return 1
        compare_tuples "$before" "$after" || return 1
    fi
    last=$(sample_socket) || return $?
    check_file "$config" "$profile" || return 1
    check_file "/proc/$pid/exe" "$binary" || return 1
    still_owned || return 1
    compare_samples "$inode" "$first" "$last"
}

cleanup_socket_audit() {
    rm -f -- "$work/diag" && rmdir -- "$work" && [[ ! -e $work ]]
}

run_socket_audit() {
    local rc=0 mode=${6:-socket}
    [[ ( $# == 5 && $mode == socket ) || ( $# == 6 && $mode == local_tuple ) ]]
    [[ $(uname -m) == x86_64 && $(uname -r) == 6.12.94 ]]
    local artifact=aaf5bdb52c09058f903a9f5a7e35275f4aea3e3ffa819c69fd56652d89c955d3
    [[ $1 == "$artifact" ]]
    shift
    [[ -d /tmp && ! -L /tmp ]]
    awk '$2=="/tmp" && $3=="tmpfs" && $4!~/(^|,)noexec(,|$)/ {ok++} END{exit ok!=1}' /proc/mounts
    work=$(mktemp -d /tmp/cfip-kdiag.XXXXXXXX)
    trap 'cleanup_socket_audit' EXIT
    trap 'exit 1' HUP INT TERM
    base64 -d | gunzip >"$work/diag"
    check_file "$work/diag" "$artifact"
    chmod 0500 "$work/diag"
    audit_socket "$1" "$2" "$3" "$4" || rc=$?
    cleanup_socket_audit || exit 1
    trap - EXIT HUP INT TERM
    case $rc in
        0) if [[ $mode == local_tuple ]]; then echo LOCAL_TUPLE_OBSERVED; else echo SOCKET_OBSERVED; fi ;;
        8) echo MARK_ABSENT ;;
        9) echo MARK_MISMATCH ;;
        *) echo INCONCLUSIVE ;;
    esac
}
