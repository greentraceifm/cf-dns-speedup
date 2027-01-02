#!/usr/bin/env bash
# Passive by default. Only connect and tls request the fixed project destination.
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

lock_ingress() {
    local file handle
    for file in /root/cfip-health/vm36-health.sh /tmp/{cfip-sidecar-auto-sync,cfip-candidate-gate,cf-dns-speedup,cf-dns-speedup-passwall-node-observe}.lock; do
        [[ -f $file && ! -L $file ]] || return 1
        exec {handle}<"$file" || return 1
        flock -n "$handle" || return 1
        [[ ! -L $file && $file -ef /proc/$BASHPID/fd/$handle ]] || return 1
    done
}

healthy_stamp() {
    local latest=/tmp/cfip-health/latest line
    [[ -f $latest && ! -L $latest ]] || return 1
    # Read one bounded file. A NUL or reaching the size limit is not EOF.
    if IFS= read -r -d '' -n 256 line <"$latest"; then return 1; fi
    [[ $line == *$'\n' ]] || return 1
    line=${line%$'\n'}
    [[ $line =~ ^schema=cfip\.health\.v1\ epoch=([1-9][0-9]{9})\ path=direct_head\ apply=false\ action=observe\ auto=ok/1\ auto1=ok/1\ auto2=ok/1\ auto3=ok/1\ auto4=ok/1$ ]] || return 1
    printf '%s\n' "${BASH_REMATCH[1]}"
}

health_window() {
    # The loop starts every 60 s. Leave at least 30 s for a 20 s diagnostic.
    local stamp now
    stamp=$(healthy_stamp) || return 1
    now=$(date +%s) || return 1
    [[ $now =~ ^[1-9][0-9]{9}$ ]] && (( now >= stamp && now - stamp < 30 ))
}

# Passive timing hint only. No staging, lock acquisition or network I/O.
await_health_frame() {
    local previous='' stamp now attempt last_time=0
    for ((attempt=0; attempt<=60; attempt++)); do
        stamp=$(healthy_stamp) || return 1
        now=$(date +%s) || return 1
        [[ $now =~ ^[1-9][0-9]{9}$ ]] || return 1
        (( now >= last_time && now >= stamp && now - stamp < 90 )) || return 1
        [[ -z $previous ]] || (( stamp >= previous )) || return 1
        # Leave four seconds for the return trip and the locked recheck.
        if (( now - stamp <= 25 )); then return 0; fi
        [[ -z $previous || $stamp == "$previous" ]] || return 1
        previous=$stamp
        last_time=$now
        (( attempt < 60 )) || return 1
        sleep 1 || return 1
    done
    return 1
}

ingress_frame() {
    local local_row accepted_row client_cookie server_cookie sent got returned read_count
    local request_bytes=${1:-3} response_bytes=${2:-2}
    still_owned && [[ $(readlink "/proc/$client_pid/fd/$client") == "socket:[$caller]" ]] || return 1
    check_file "$work/diag" "$artifact" || return 1
    local_row=$(timeout 2 "$work/diag" 127.0.0.1 "$sport" 127.0.0.1 1070) || return 1
    accepted_row=$(timeout 2 "$work/diag" 127.0.0.1 1070 127.0.0.1 "$sport") || return 1
    still_owned && [[ $(readlink "/proc/$client_pid/fd/$client") == "socket:[$caller]" ]] || return 1
    compare_samples "$caller" "${initial_local:-$local_row}" "$local_row" || return 1
    compare_samples "$inode" "${initial_server:-$accepted_row}" "$accepted_row" || return 1
    read -r _ client_cookie sent got <<<"$local_row"
    read -r _ server_cookie returned read_count <<<"$accepted_row"
    [[ $client_cookie != "$server_cookie" ]] || return 1
    if [[ -z $initial_local ]]; then
        (( sent <= 1 && returned <= 1 && got == 0 && read_count == 0 )) || return 1
        initial_local=$local_row initial_server=$accepted_row
        local_acks=$sent server_acks=$returned
        return 0
    fi
    initial_local=$local_row initial_server=$accepted_row
    if [[ ${3:-} == tls ]]; then
        # Queued bytes can be tickets or alerts. Never infer peer acceptance.
        (( sent == local_acks + request_bytes && read_count == request_bytes &&
           returned == server_acks + got && got >= response_bytes && got <= 65536 ))
    elif [[ ${3:-} == connect_ack ]]; then
        # Both payloads must be complete. Only a lagging TCP ACK may settle.
        (( got == response_bytes && read_count == request_bytes &&
           sent <= local_acks + request_bytes && returned <= server_acks + response_bytes )) || return 1
        (( sent == local_acks + request_bytes && returned == server_acks + response_bytes )) || return 44
    else
        (( sent == local_acks + request_bytes && got == response_bytes &&
           returned == server_acks + response_bytes && read_count == request_bytes ))
    fi
}

connect_frame() {
    local rc=0
    ingress_frame 40 12 connect_ack || rc=$?
    if (( rc != 44 )); then return "$rc"; fi
    sleep 1 || return 1
    ingress_frame 40 12
}

open_counts() {
    timeout 2 awk -f - /proc/net/snmp <<'AWK'
      $1=="Tcp:" && ++n==1 {
        for(i=2;i<=NF;i++){if($i=="ActiveOpens")a=i;if($i=="PassiveOpens")p=i}
        next
      }
      $1=="Tcp:" && n==2 && a && p && $a~/^[0-9]+$/ && $p~/^[0-9]+$/ &&
      length($a)<=15 && length($p)<=15 {print $a,$p;ok=1}
      END{exit !(ok && n==2)}
AWK
}

# Only the local shell sees the process's TCP identities. Never log the rows.
owned_tcp() {
    still_owned || return 1
    timeout 2 awk -v inbound="$inode" -f - /proc/"$pid"/fdinfo/[0-9]* /proc/net/tcp /proc/net/tcp6 <<'AWK'
      $1=="ino:" && $2~/^[1-9][0-9]*$/ {
        n=split(FILENAME,parts,"/");owner[$2]=parts[n];copies[$2]++;next
      }
      $1=="sl" && $2=="local_address" {tables++; next}
      tables && $1~/^[0-9]+:$/ {
        if(NF<10 || $10!~/^[0-9]+$/){bad=1;next}
        if($10==0 || !($10 in owner))next
        if(copies[$10]!=1)bad=1
        if($4!="01" && $4!="0A")transition=1
        if($10==inbound && $4=="01")found++
        print owner[$10],$10,$2,$3,$4
      }
      END{if(bad || tables!=2 || found!=1)exit 1; if(transition)exit 20}
AWK
}

one_new_edge() {
    printf '%s\nNEXT\n%s\n' "$1" "$2" | awk -v edge="$edge" '
      $0=="NEXT"{phase++;next}
      NF!=5 || $1!~/^[0-9]+$/ || $2!~/^[1-9][0-9]*$/ {bad=1;next}
      !phase {if(old[$0]++ || ids[$2]++ || fd[$1]++)bad=1;left++;next}
      $0 in old {if(--old[$0]!=0)bad=1;left--;next}
      {
        if(new_ids[$2]++ || new_fd[$1]++)bad=1
        if($2 in ids || $1 in fd)reused=1
        if($4!=edge || $5!="01")other=1
        else {
          if(length($3)!=13 || $3!~/^[A-F0-9]+:[A-F0-9]+$/ || substr($3,9,1)!=":")bad=1
          added++;row=$1" "$2" "substr($3,1,8)" "substr($3,10)
        }
      }
      END{
        if(bad || phase!=1)exit 1
        if(added>1)exit 21
        if(reused)exit 22
        if(left)exit 23
        if(other)exit 24
        if(added!=1)exit 25
        print row
      }'
}

# Keep failed snapshots local. Only the TLS diagnostic has detailed receipts.
edge_snapshot() {
    local rows result rc
    rows=$(owned_tcp) || {
        rc=$?
        [[ $mode == tls ]] || return 12
        if (( rc == 20 )); then return 20; fi
        if [[ $2 == post ]]; then return 26; fi
        return 27
    }
    result=$(one_new_edge "$1" "$rows") || {
        rc=$?
        [[ $mode == tls ]] || return 12
        case $rc in
            21|22|23|24|25) return "$rc" ;;
            *) return 12 ;;
        esac
    }
    [[ -n $result ]] || return 12
    printf '%s\n' "$result" || return 12
}

check_edge_tuple() (
    local fd inode ip hex src port first last before after sent received
    read -r fd inode ip hex <<<"$1" || return 1
    [[ $ip =~ ^[A-F0-9]{8}$ && $hex =~ ^[A-F0-9]{4}$ ]] || return 1
    printf -v src '%d.%d.%d.%d' "0x${ip:6:2}" "0x${ip:4:2}" "0x${ip:2:2}" "0x${ip:0:2}"
    port=$((16#$hex))
    first=$(sample_socket) || return 1
    if [[ ${2:-} == early ]]; then
        compare_samples "$inode" "$first" "$first" || return 1
        read -r _ _ sent received <<<"$first"
        (( sent > 1 && received > 0 )) || return 1
        printf '%s\n' "$first"
        return
    fi
    if [[ $mode == tls ]]; then
        compare_samples "$inode" "$early_sample" "$first" || return 1
    fi
    before=$(local_tuple /proc/net/nf_conntrack) || return 1
    after=$(local_tuple /proc/net/nf_conntrack) || return 1
    last=$(sample_socket) || return 1
    compare_tuples "$before" "$after" && compare_samples "$inode" "$first" "$last" || return 1
    read -r _ _ sent received <<<"$last"
    (( sent > 1 && received > 0 ))
)

# Take a checkpoint before forwarding the first complete TLS response record.
# Retain failures through client validation. Never print identities or counters.
early_checkpoint() {
    local rc=0
    early_edge=$(edge_snapshot "$baseline" post) || rc=$?
    case $rc in
        0) ;;
        20) return 32 ;;
        21) return 29 ;;
        22) return 33 ;;
        23) return 34 ;;
        24) return 35 ;;
        25) return 36 ;;
        26) return 37 ;;
        *) return 30 ;;
    esac
    early_sample=$(check_edge_tuple "$early_edge" early) || return 38
    [[ -n $early_sample ]] || return 38
}

# FD 3 is reserved for the fixed Python TLS client, never a shell command.
# Only its ClientHello and final handshake flight enter the SOCKS connection.
tls_flight() {
    local data=$1 destination=$2 size canonical
    # VM36 rejects ERE repetition bounds above 255, even for small inputs.
    (( ${#data} >= 8 && ${#data} <= 2732 && ${#data} % 4 == 0 )) || return 1
    [[ $data =~ ^[A-Za-z0-9+/]+={0,2}$ ]] || return 1
    size=$(printf '%s' "$data" | base64 -d | wc -c) || return 1
    (( size > 5 && size <= 2048 )) || return 1
    canonical=$(printf '%s' "$data" | base64 -d | base64 | tr -d '\n') || return 1
    [[ $data == "$canonical" ]] || return 1
    printf '%s' "$data" | base64 -d >&"$destination" || return 1
    tls_sent=$((tls_sent + size))
}

tls_codec_check() {
    local tls_sent=0 data
    data=$(printf '%02048d' 0 | base64 | tr -d '\n') || return 1
    tls_flight "$data" 1 >/dev/null && (( tls_sent == 2048 ))
}

# Reject even a single pre-existing dial or a short-lived open while waiting
# for the maintenance client. The original pre-CONNECT baseline stays in force.
before_hello() {
    local rows count
    rows=$(owned_tcp) || return 1
    printf '%s\nNEXT\n%s\n' "$baseline" "$rows" | awk '
        $0=="NEXT"{phase++;next}
        NF!=5 {bad=1;next}
        !phase {if(old[$0]++)bad=1;left++;next}
        {if(--old[$0]!=0)bad=1;left--}
        END{exit (bad || phase!=1 || left!=0)}' || return 1
    count=$(open_counts) && [[ $count == "$start" ]]
}

tls_handshake() {
    local tls_sent=40 tls_received=12 header kind major minor hi lo len data line n
    printf 'TLS_READY\n'
    IFS= read -r -t 3 -n 2800 line <&3 || return 1
    [[ $line == 'HELLO '* ]] || return 1
    before_hello || return 39
    tls_flight "${line#HELLO }" "$client" || return 1
    for ((n=0; n<12; n++)); do
        header=$(timeout 4 dd bs=1 count=5 <&"$client" 2>/dev/null | hexdump -v -e '1/1 "%u "') || return 1
        read -r kind major minor hi lo <<<"$header"
        [[ $kind =~ ^(20|22|23)$ && $major == 3 && $minor == 3 && -n $hi && -n $lo ]] || return 1
        len=$((hi*256+lo))
        (( len > 0 && len <= 16640 && tls_received + len + 5 <= 49164 )) || return 1
        data=$(timeout 3 dd bs=1 count="$len" <&"$client" 2>/dev/null | base64 | tr -d '\n') || return 1
        [[ $(printf '%s' "$data" | base64 -d | wc -c) -eq $len ]] || return 1
        tls_received=$((tls_received+5+len))
        if (( n == 0 )); then
            if early_checkpoint; then early_rc=0; else early_rc=$?; fi
        fi
        printf 'RECORD %s %s\n' "$kind" "$data"
        IFS= read -r -t 3 -n 2800 line <&3 || return 1
        if [[ $line == 'FINISH '* ]]; then
            tls_flight "${line#FINISH }" "$client" || return 1
            sleep 1 || return 1
            ingress_frame "$tls_sent" "$tls_received" tls || return 1
            return 0
        fi
        [[ $line == MORE ]] || return 1
    done
    return 1
}

check_connect() {
    local start a p baseline selected final answer finish
    local early_rc=30 early_edge='' early_sample='' tls_rc=0
    start=$(open_counts) || return 10
    read -r a p <<<"$start"
    baseline=$(owned_tcp) || return 10
    [[ $(open_counts) == "$start" ]] || return 10
    # SOCKS5 domain CONNECT. No user-supplied target or GET.
    printf '\x05\x01\x00\x03\x1egreentrace-speedtest.pages.dev\x01\xbb' >&"$client" || return 11
    answer=$(timeout 2 dd bs=1 count=10 <&"$client" 2>/dev/null | base64) || return 11
    # Exactly ten bytes with the IPv4 success prefix 05 00 00 01.
    [[ $answer =~ ^BQAAA[Q-Za-f][A-Za-z0-9+/]{8}==$ ]] || return 11
    if [[ $mode == connect ]]; then
        sleep 1 || return 11
        ingress_frame 40 12 || return 11
    else
        connect_frame || return 11
    fi
    if [[ $mode == tls ]]; then
        tls_handshake || tls_rc=$?
        if (( tls_rc == 39 )); then return 39; fi
        (( tls_rc == 0 )) || return 15
        (( early_rc == 0 )) || return "$early_rc"
    fi
    selected=$(edge_snapshot "$baseline" post) || return $?
    if [[ $mode == tls && $selected != "$early_edge" ]]; then return 31; fi
    check_edge_tuple "$selected" || return 13
    if [[ $mode == connect ]]; then ingress_frame 40 12 || return 11; fi
    final=$(edge_snapshot "$baseline" final) || return $?
    if [[ $final != "$selected" ]]; then
        [[ $mode == tls ]] || return 12
        return 28
    fi
    finish=$(open_counts) || return 14
    [[ $finish == "$((a+1)) $p" ]] || return 14
}

counter_greeting() {
    local result rc=0
    result=$(cfip_counter_diagnose live 127.0.0.1 "$sport" 127.0.0.1 1) || rc=$?
    # Keep the same caller and accepted socket alive across both table reads.
    ingress_frame || return 1
    if (( rc == 0 )); then
        [[ $result =~ ^counter_v2\ live\ observed\ ok\ established\ ok\ established\ [1-9][0-9]*$ ]] || return 1
        return 0
    fi
    case $result in
        'counter_v2 live rejected timeout') return 40 ;;
        'counter_v2 live rejected read_failed') return 41 ;;
        'counter_v2 live rejected missing unknown missing unknown -') return 42 ;;
        'counter_v2 live rejected '*) return 43 ;;
        *) return 1 ;;
    esac
}

# This subshell owns the caller and closes it on every exit.
check_ingress() (
    local client_pid=$BASHPID client caller row hex sport inode fd reply initial_local='' initial_server='' local_acks server_acks
    exec {client}<>/dev/tcp/127.0.0.1/1070 || return 1
    caller=$(readlink "/proc/$client_pid/fd/$client") || return 1
    [[ $caller =~ ^socket:\[([1-9][0-9]*)\]$ ]] || return 1
    caller=${BASH_REMATCH[1]}
    row=$(timeout 2 awk -v caller="$caller" -f - /proc/net/tcp <<'AWK'
        $4=="01" && $10==caller && $2~/^0100007F:[0-9A-F]+$/ && $3=="0100007F:042E" {
            endpoint=$2; n++
        }
        $4=="01" && $2=="0100007F:042E" {count[$3]++; server[$3]=$10}
        END {
            if(n!=1 || count[endpoint]!=1 || server[endpoint]==caller || server[endpoint]!~/^[1-9][0-9]*$/)exit 1
            print substr(endpoint,10),server[endpoint]
        }
AWK
    ) || return 1
    read -r hex inode <<<"$row"
    [[ $hex =~ ^[A-F0-9]{4}$ ]] || return 1
    sport=$((16#$hex))
    fd=$(timeout 2 awk -v target="$inode" -f - /proc/"$pid"/fdinfo/[0-9]* <<'AWK'
        $1=="ino:" && $2==target {i=split(FILENAME,a,"/");fd=a[i];n++}
        END{if(n!=1)exit 1;print fd}
AWK
    ) || return 1
    [[ $fd =~ ^[0-9]+$ ]] && ingress_frame || return 1
    printf '\x05\x01\x00' >&"$client" || return 1
    IFS= read -r -t 2 -n 2 -d '' reply <&"$client" || return 1
    [[ $reply == $'\x05' ]] || return 1
    ingress_frame || return 1
    if [[ ${mode:-ingress} == counter ]]; then
        counter_greeting
    elif [[ ${mode:-ingress} == connect || ${mode:-ingress} == tls ]]; then
        check_connect
    fi
)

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
    if [[ $mode == ingress || $mode == connect || $mode == tls || $mode == counter ]]; then
        local outcome=0
        check_ingress || outcome=$?
        check_file "$config" "$profile" && check_file "/proc/$pid/exe" "$binary" &&
            [[ $(identity) == "$generation" ]] || return 1
        return "$outcome"
    fi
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
    [[ ( $# == 5 && $mode == socket ) || ( $# == 6 && $mode =~ ^(local_tuple|ingress|connect|tls|counter)$ ) ]]
    [[ $(uname -m) == x86_64 && $(uname -r) == 6.12.94 ]]
    local artifact=aaf5bdb52c09058f903a9f5a7e35275f4aea3e3ffa819c69fd56652d89c955d3
    [[ $1 == "$artifact" ]]
    shift
    if [[ $mode == tls ]] && ! tls_codec_check; then
        echo TLS_CODEC_UNAVAILABLE
        return
    fi
    if [[ $mode == ingress || $mode == connect || $mode == tls || $mode == counter ]] && ! lock_ingress; then
        echo INGRESS_LOCK_UNAVAILABLE
        return
    fi
    if [[ $mode == tls || $mode == counter ]] && ! health_window; then
        echo HEALTH_WINDOW_UNAVAILABLE
        return
    fi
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
    socket_receipt "$mode" "$rc"
}

socket_receipt() {
    case $2 in
        0) case $1 in
               ingress) echo LOCAL_GREETING_OBSERVED ;;
               counter) echo LOCAL_COUNTER_OBSERVED ;;
               connect) echo LOCAL_CONNECT_DELTA_OBSERVED ;;
               tls) echo LOCAL_TLS_DELTA_OBSERVED ;;
               local_tuple) echo LOCAL_TUPLE_OBSERVED ;;
               socket) echo SOCKET_OBSERVED ;;
           esac ;;
        8) echo MARK_ABSENT ;;
        9) echo MARK_MISMATCH ;;
        10) echo PRECONNECT_UNSTABLE ;;
        11) echo CONNECT_UNCONFIRMED ;;
        12) echo OUTBOUND_DELTA_AMBIGUOUS ;;
        13) echo OUTBOUND_TUPLE_UNCONFIRMED ;;
        14) echo OPEN_COUNT_AMBIGUOUS ;;
        15) echo TLS_UNCONFIRMED ;;
        20) echo OUTBOUND_TRANSITION ;;
        21) echo OUTBOUND_SAME_PEER_CONFLICT ;;
        22) echo OUTBOUND_IDENTITY_REUSED ;;
        23) echo OUTBOUND_BASELINE_LOST ;;
        24) echo OUTBOUND_OTHER_ADDED ;;
        25) echo OUTBOUND_NO_NEW_EDGE ;;
        26) echo OUTBOUND_POST_UNREADABLE ;;
        27) echo OUTBOUND_FINAL_UNREADABLE ;;
        28) echo OUTBOUND_FINAL_CHANGED ;;
        29) echo OUTBOUND_EARLY_CONFLICT ;;
        30) echo OUTBOUND_EARLY_UNCONFIRMED ;;
        31) echo OUTBOUND_HANDSHAKE_CHANGED ;;
        32) echo OUTBOUND_EARLY_TRANSITION ;;
        33) echo OUTBOUND_EARLY_IDENTITY_REUSED ;;
        34) echo OUTBOUND_EARLY_BASELINE_LOST ;;
        35) echo OUTBOUND_EARLY_OTHER_ADDED ;;
        36) echo OUTBOUND_EARLY_NO_NEW_EDGE ;;
        37) echo OUTBOUND_EARLY_UNREADABLE ;;
        38) echo OUTBOUND_EARLY_SOCKET_UNCONFIRMED ;;
        39) echo PREHELLO_UNSTABLE ;;
        40) echo LOCAL_COUNTER_TIMEOUT ;;
        41) echo LOCAL_COUNTER_READ_FAILED ;;
        42) echo LOCAL_COUNTER_MISSING ;;
        43) echo LOCAL_COUNTER_REJECTED ;;
        *) echo INCONCLUSIVE ;;
    esac
}
