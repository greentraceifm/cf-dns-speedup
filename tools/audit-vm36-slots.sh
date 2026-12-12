#!/bin/sh
# Shared by the PowerShell audit and the read-only shadow queue.
lookup_a() {
    # BusyBox ash would otherwise return the status of awk, masking lookup errors.
    if ! reply=$(nslookup -type=A "$1" "$2" 2>/dev/null); then
        echo QUERY_ERROR
        return
    fi
    printf '%s\n' "$reply" | awk -v wanted="$1" '
        function ipv4(ip,    a,i) {
            if (split(ip,a,/[.]/)!=4) return 0
            for (i=1;i<=4;i++) if (a[i] !~ /^(0|[1-9][0-9]?[0-9]?)$/ || a[i]+0>255) return 0
            return 1
        }
        NF==0 {next}
        !names && $1=="Server:" && NF==2 && !server {server=1; next}
        !names && /^(Non-authoritative|Authoritative) answer:$/ {next}
        $1=="Name:" {
            names++
            sub(/[.]$/,"",$2)
            if (NF!=2 || tolower($2)!=tolower(wanted)) wrong=1
            next
        }
        /^Address([[:space:]]+[0-9]+)?:[[:space:]]+/ {
            if (!names && server && !resolver++) next
            sub(/^Address([[:space:]]+[0-9]+)?:[[:space:]]+/,"")
            if (!names || NF!=1 || !ipv4($1)) bad=1
            ip=$1
            addresses++
            next
        }
        {bad=1}
        END {
            if (names>1 || addresses>1) print "AMBIGUOUS"
            else if (wrong) print "NAME_MISMATCH"
            else if (bad) print "INVALID_ANSWER"
            else if (names!=1 || addresses!=1) print "NO_ANSWER"
            else print ip
        }'
}
dns_answer() {
    attempt=1
    while :; do
        answer=$(lookup_a "$1" "$2") || { echo QUERY_ERROR; return; }
        case "$answer" in
            NO_ANSWER|QUERY_ERROR) [ "$attempt" -lt 3 ] || break ;;
            *) break ;;
        esac
        sleep 1
        attempt=$((attempt+1))
    done
    printf '%s\n' "$answer"
}
audit_dns_slots() {
    for name in auto.greentraceifm.top auto1.greentraceifm.top auto2.greentraceifm.top auto3.greentraceifm.top auto4.greentraceifm.top; do
        printf 'DNS %s' "$name"
        for server in 127.0.0.1 192.168.1.1 1.1.1.1; do
            printf ' | %s=%s' "$server" "$(dns_answer "$name" "$server")"
        done
        printf '\n'
    done
}

# Take short snapshots under a read-only lock. Never hold up the natural
# sync across resolver calls, and discard a snapshot straddling a sync.
sync_snapshot() (
    lock=/tmp/cfip-sidecar-auto-sync.lock
    history=/root/cf-dns-speedup/sidecar-auto-sync-history.tsv
    [ -f "$lock" ] && [ ! -L "$lock" ] && [ -s "$history" ] && [ ! -L "$history" ] || exit 1
    exec 9<"$lock"
    flock -sn 9 || exit 1
    sha256sum <"$history"
)
audit_queue_slots() {
    before=$(sync_snapshot) || return 1
    started=$(date +%s) || return 1
    answers=$(audit_dns_slots) || return 1
    after=$(sync_snapshot) || return 1
    [ -n "$before" ] && [ "$before" = "$after" ] || return 1
    finished=$(date +%s) || return 1
    printf 'VM36_SNAPSHOT=%s %s\n%s\n' "$started" "$finished" "$answers"
}
