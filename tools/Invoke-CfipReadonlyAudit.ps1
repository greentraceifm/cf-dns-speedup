$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
try { chcp 65001 > $null } catch {}
$utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8
if (Get-Variable PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}

$ssh = (Get-Command ssh.exe -ErrorAction Stop).Source
$identity = Join-Path $env:USERPROFILE '.ssh\openclaw_ubuntu_20261003'
$knownHosts = Join-Path $env:USERPROFILE '.ssh\known_hosts'
$openClaw = 'ubuntu@192.168.1.140'
$sidecarTool = '/home/ubuntu/.openclaw/tools/cfip-maintenance-readonly.sh'
$vm36Tool = '/home/ubuntu/.openclaw/tools/cfip-vm36-ssh.sh'

foreach ($path in @($identity, $knownHosts)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required local SSH file is missing: $path"
    }
}

$sshOptions = @(
    '-F', 'NUL',
    '-i', $identity,
    '-o', 'IdentitiesOnly=yes',
    '-o', 'BatchMode=yes',
    '-o', 'StrictHostKeyChecking=yes',
    '-o', "UserKnownHostsFile=$knownHosts",
    '-o', 'ConnectTimeout=10'
)

function Invoke-OpenClawCommand {
    param(
        [Parameter(Mandatory = $true)]
        [string]$RemoteCommand
    )

    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $result = @(& $ssh @sshOptions $openClaw $RemoteCommand 2>$null)
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    if ($exitCode -ne 0) {
        throw "OpenClaw command failed with exit code $exitCode. Stopped without credential fallback."
    }
    $result | ForEach-Object { Write-Output "$_" }
}

Write-Output '=== .110 fixed read-only audit ==='
Invoke-OpenClawCommand $sidecarTool

Write-Output '=== VM36 protected-key preflight ==='
Invoke-OpenClawCommand "$vm36Tool --check"

$remoteAudit = @'
set -eu
umask 077
APP=/root/cf-dns-speedup
printf 'VM36_TIME='; date '+%F %T %z'
# BEGIN VM36 SUMMARY
export LC_ALL=C
printf 'DEPLOYED_SCRIPT_HASHES_BEGIN\n'
sha256sum "$APP/cf-dns-speedup.sh" "$APP/router-candidate-gate.sh" "$APP/sidecar-auto-sync.sh"
printf 'DEPLOYED_SCRIPT_HASHES_END\n'
config_summary() {
    if [ ! -f "$1" ] || [ -L "$1" ] || [ ! -r "$1" ]; then echo MISSING_CONFIG; return; fi
    awk -F= -v group="$2" '
        group=="repair" && $1 !~ /^CFST_(OBSERVE_CRON|OBSERVE_GUARD_REPAIR_APPLY|OBSERVE_EMERGENCY_REFRESH_APPLY|GUARD_REPAIR_APPLY|EMERGENCY_REFRESH_APPLY|PASSWALL_STABLE_REPAIR|PASSWALL_STABLE_REPAIR_APPLY|PASSWALL_STABLE_REPAIR_MIN_STABLE|PASSWALL_STABLE_REPAIR_MIN_SPEED|PASSWALL_STABLE_REPAIR_REQUIRE_REAL_PASS|PASSWALL_REAL_PASS_MAX_AGE_SECONDS)$/ {next}
        group=="apply" && $1 !~ /^CFIP_AUTO_SYNC_(APPLY|COMPETITION_APPLY|PRIMARY_PROMOTION_APPLY)$/ {next}
        {
            v=$2
            if (v ~ /^"[^"]*"$/ || v ~ /^\047[^\047]*\047$/) v=substr(v,2,length(v)-2)
            if ($1=="CFST_OBSERVE_CRON") ok=(v ~ /^[0-9*,\/ -]+$/ && split(v,fields," ")==5)
            else if ($1 ~ /_MIN_SPEED$/) ok=(v ~ /^[0-9]+([.][0-9]+)?$/ && length(v)<=10)
            else if ($1 ~ /_(MIN_STABLE|AGE_SECONDS)$/) ok=(v ~ /^[0-9]+$/ && length(v)<=10)
            else ok=(v ~ /^[01]$/)
            print $1 "=" (NF==2 && ok && length(v)<=64 ? v : "invalid")
        }' "$1"
}
printf 'STABLE_REPAIR_CONFIG_BEGIN\n'
config_summary "$APP/config.env" repair
printf 'STABLE_REPAIR_CONFIG_END\n'
printf 'APPLY_FLAGS_BEGIN\n'
config_summary "$APP/sidecar-auto-sync.env" apply
printf 'APPLY_FLAGS_END\n'
# BEGIN RESERVE AUDIT
(
    set --
    for file in sidecar-auto-sync.env sidecar-auto-sync.latest.tsv sidecar-auto-sync-history.tsv sidecar-auto-sync.log emergency-reserve.latest.tsv; do
        path="$APP/$file"
        if [ -f "$path" ] && [ ! -L "$path" ] && [ -r "$path" ]; then
            case "$file" in
                sidecar-auto-sync.env) set -- "$@" have_env=1 ;;
                emergency-reserve.latest.tsv) set -- "$@" have_report=1 ;;
            esac
            set -- "$@" "part=$file" "$path"
        fi
    done
    LC_ALL=C awk -F '\t' -v now="$(date +%s)" '
    BEGIN {
        sync_header="observed_at\tstatus\tcandidate_ip\trecord_name\tprevious_ip\tdetail"
        reserve_header="observed_at\tsource\tsource_rows\tnew_rows\texcluded_occupied\tstale_rows\taccepted_rows\tqualified_review_count\tstatus"
        skips["restricted reserve export unavailable"]="export_unavailable"
        skips["emergency reserve import failed"]="import_failed"
        skips["no confirmed import report"]="unconfirmed"
    }
    function epoch(stamp,    fields,t) {
        if (length(stamp)!=19 || stamp !~ /^[0-9]+-[0-9]+-[0-9]+ [0-9]+:[0-9]+:[0-9]+$/) return -1
        fields=stamp
        gsub(/[-:]/," ",fields)
        t=mktime(fields)
        return (t>0 && strftime("%Y-%m-%d %H:%M:%S",t)==stamp) ? t : -1
    }
    function task_start(detail,    n,parts,id) {
        n=split(detail,parts,"task_id=")
        if (n!=2 || (parts[1]!="" && parts[1]!~/;$/)) return -1
        id=parts[2]
        if (id !~ /^[0-9]+T[0-9]+-[1-9][0-9]*$/ || substr(id,9,1)!="T" || substr(id,16,1)!="-") return -1
        return epoch(substr(id,1,4) "-" substr(id,5,2) "-" substr(id,7,2) " " substr(id,10,2) ":" substr(id,12,2) ":" substr(id,14,2))
    }
    function sync_status(s) {
        return s ~ /^(awaiting_primary_repair_candidate|awaiting_primary_baseline|awaiting_safe_competition_transition|awaiting_multiday_gate|no_candidate|already_present|primary_planned|planned|primary_updated|updated)$/
    }
    function reserve_row(    i) {
        observed=epoch($1)
        if (NF!=9 || observed<0) return ""
        if ($2 !~ /^\/tmp\/cfip-sidecar-auto-sync[.][A-Za-z0-9]+\/reserve-candidates[.]tsv$/ ||
            length($2)!=length("/tmp/cfip-sidecar-auto-sync.XXXXXX/reserve-candidates.tsv")) return ""
        for (i=3;i<=8;i++) if ($i !~ /^([0-9]|1[0-2])$/) return ""
        # Duplicates are uncounted. New rows include failures. Review is historical.
        if ($7+0>$4+0 || $4+$5+$6>$3+0) return ""
        # One export epoch covers all rows. Occupancy is checked before age.
        if ($6>0 && $5+$6!=$3+0) return ""
        if ($9=="no_source") {
            if ($3!=0 || $8!=0) return ""
        } else if ($9!=($3==0 ? "no_candidates" : ($4>0 ? "updated" : "already_processed"))) return ""
        status=$9
        return sprintf("%s status=%s source_rows=%d new_rows=%d occupied=%d stale=%d accepted=%d review=%d",$1,$9,$3,$4,$5,$6,$7,$8)
    }
    part=="sidecar-auto-sync.env" {
        if ($0 ~ /^[ \t]*(export[ \t]+)?CFIP_AUTO_SYNC_RESERVE_ENABLED([ \t=]|$)/) {
            value=$0
            sub(/^[ \t]*(export[ \t]+)?CFIP_AUTO_SYNC_RESERVE_ENABLED=/,"",value)
            sub(/[ \t]+(#.*)?$/,"",value)
            if (++flags==1 && value ~ /^([01]|"[01]"|\047[01]\047)$/) flag=(value~/1/ ? "1" : "0")
            else flag="invalid"
        }
        next
    }
    part=="sidecar-auto-sync.latest.tsv" {
        if (FNR==1) latest_header=($0==sync_header)
        if (FNR==2 && NF==6 && epoch($1)>0 && sync_status($2)) {
            summary=$1 " status=" $2
            if ($4 ~ /^auto[1-4]?[.]greentraceifm[.]top$/) summary=summary " slot=" $4
        }
        latest_rows=FNR
        latest=$0
        next
    }
    part=="sidecar-auto-sync-history.tsv" {
        if (FNR==1) { history_header=($0==sync_header); next }
        previous=finished
        finished=epoch($1)
        started=(NF==6 ? task_start($6) : -1)
        terminal=$2
        history=$0
        next
    }
    part=="sidecar-auto-sync.log" {
        stamp=substr($0,1,19)
        message=substr($0,21)
        # The generic log tail can contain the very same untrusted line.
        tail="redacted"
        if (substr($0,20,1)==" ") {
            if (message ~ /^reserve observation / && epoch(stamp)>0) tail=stamp " reserve_observation"
            else if (message ~ /^ERROR: / && epoch(stamp)>0) {
                tail=stamp " error"
                if (epoch(stamp)>finished) newer_error=1
            } else if (message ~ /^Cloudflare (primary|competition) slot sync complete: / && epoch(stamp)>0) tail=stamp " sync_complete"
        }
        if (message !~ /^reserve([[:space:]]|$)/ && $0 !~ /reserve[[:space:]]+observation/) next
        attempted=epoch(stamp)
        if (attempted>=started) attempts++
        result=skip=""
        if (substr($0,20,1)!=" ") next
        if (message ~ /^reserve observation result: (updated|already_processed|no_candidates)$/) {
            result=substr(message,length("reserve observation result: ")+1)
        } else if (sub(/^reserve observation skipped: /,"",message) && (message in skips)) skip=skips[message]
        next
    }
    part=="emergency-reserve.latest.tsv" {
        if (FNR==1) report_header=($0==reserve_header)
        if (FNR==2) report=reserve_row()
        report_rows=FNR
    }
    # Only the sync has a task ID. Bound the association by the latest due
    # 04:35 run, its history event (failures leave latest intact) and log order.
    function correlate(    due,at) {
        if (flag=="0") return "disabled"
        if (flag!="1") return "unknown_flag"
        if (now !~ /^[1-9][0-9]+$/) return "unverified_sync"
        due=epoch(strftime("%Y-%m-%d 04:35:00",now))
        if (due<0) return "unverified_sync"
        if (now<due) due-=86400
        if (!history_header || started<=0 || finished<started || finished>now || finished-started>1800) return "unverified_sync"
        if (started<due) return "stale"
        if (terminal ~ /^(failed|failed_rolled_back|rollback_failed)$/) return "sync_failed"
        if (!sync_status(terminal) ||
            !latest_header || latest_rows!=2 || latest!=history || previous>=started || newer_error) return "unverified_sync"
        if (!attempted) return "missing_attempt"
        if (attempted<0 || (result=="" && skip=="")) return "invalid_attempt"
        if (attempted<started) return "stale"
        if (attempted>finished || attempts!=1) return "ambiguous_attempt"
        at=strftime("%Y-%m-%d %H:%M:%S",attempted)
        if (skip!="") { attempt=at " skipped=" skip; return "skipped" }
        attempt=at " result=" result
        if (!have_report) return "missing"
        if (!report_header || report_rows!=2 || report=="") return "invalid"
        if (observed<started) return "stale"
        if (observed>attempted || attempted-observed>180 || result!=status) return "mismatch"
        return "same_cycle " report
    }
    END {
        if (!flags) flag=(have_env ? "unset" : "MISSING_ENV")
        verdict=correlate()
        print "SYNC_LATEST=" (latest_header && latest_rows==2 && summary!="" ? summary : "unavailable")
        if (history_header && finished>0 && started>0 && started<=finished &&
            (sync_status(terminal) || terminal ~ /^(failed|failed_rolled_back|rollback_failed)$/))
            print "SYNC_HISTORY_LAST=" strftime("%Y-%m-%d %H:%M:%S",finished) " status=" terminal
        else print "SYNC_HISTORY_LAST=unavailable"
        print "SYNC_LOG_LAST=" (tail!="" ? tail : "unknown")
        print "RESERVE_IMPORT_FLAG=" flag
        print "RESERVE_LAST_ATTEMPT=" (attempt!="" ? attempt : verdict)
        print "RESERVE_LAST_REPORT=" verdict
    }' "$@" </dev/null
)
# END RESERVE AUDIT
printf 'CANDIDATE_FILES_BEGIN\n'
for file in \
    champion-pool.tsv \
    passwall-node-observation-history.tsv \
    passwall-stable-repair.latest.tsv \
    passwall-stable-repair.real-diagnostics.latest.tsv \
    emergency-reserve-pool.tsv \
    router-reserve-canary-history.tsv \
    router-reserve-passwall-qualified.tsv \
    router-candidate-competition-qualified.tsv
do
    path="$APP/$file"
    if [ -f "$path" ] && [ ! -L "$path" ] && [ -r "$path" ]; then
        awk -F '\t' -v file="$file" '
            NR==1 { observation=($1=="observed_at" && $9=="speed_MBps" && $10=="http" && $11=="status"); next }
            file=="passwall-stable-repair.latest.tsv" && NF==5 {
                if ($4 ~ /^(blocked_no_passwall_record|skip_cooldown|skip_not_degraded|blocked_gate_error|blocked_unknown_occupancy|blocked_insufficient_stable_pool|blocked_no_stable_candidate|update)$/)
                    action=$4
                if (match($5,/;final=[0-9]+;/)) final=substr($5,RSTART+7,RLENGTH-8)
            }
            file=="passwall-stable-repair.real-diagnostics.latest.tsv" && NF==8 && $8=="qualified" {qualified++}
            file=="emergency-reserve-pool.tsv" && NF==8 && $6=="awaiting_passwall_gate" {review++}
            END {
                printf "FILE=%s LINES=%d",file,NR
                if (file=="passwall-stable-repair.latest.tsv" && NR==2 && action!="") {
                    printf " action=%s",action
                    if (length(final)>0 && length(final)<=8) printf " final=%d",final
                }
                if (file=="passwall-stable-repair.real-diagnostics.latest.tsv") printf " qualified_rows=%d",qualified
                if (file=="emergency-reserve-pool.tsv") printf " review_rows=%d",review
                if (file=="passwall-node-observation-history.tsv" && observation && NR>1 && NF==12 &&
                    length($1)==19 && $1 ~ /^[0-9]+-[0-9]+-[0-9]+ [0-9]+:[0-9]+:[0-9]+$/ &&
                    $9 ~ /^[0-9]+([.][0-9]+)?$/ && length($9)<=12 && $10 ~ /^[0-9][0-9][0-9]$/ && $11 ~ /^(ok|degraded|unknown)$/)
                    printf " last=%s speed_MBps=%s http=%s status=%s",$1,$9,$10,$11
                print ""
            }' "$path"
    else
        printf 'FILE=%s MISSING\n' "$file"
    fi
done
printf 'CANDIDATE_FILES_END\n'
printf 'CRON_BEGIN\n'
if jobs=$(crontab -l 2>/dev/null); then
    printf '%s\n' "$jobs" | awk '
        /^[[:space:]]*#/ {next}
        /sidecar-auto-sync[.]sh/ {sync++; if ($1=="35" && $2=="4" && $3=="*" && $4=="*" && $5=="*") daily++}
        /passwall-node-observe[.]sh|observe-current/ {observe++}
        END {printf "SYNC_JOBS=%d DAILY_0435=%d OBSERVE_JOBS=%d\n",sync,daily,observe}'
else
    echo CRON=unavailable
fi
printf 'CRON_END\n'
observe_log="$APP/passwall-node-observe.log"
if [ -f "$observe_log" ] && [ ! -L "$observe_log" ] && [ -r "$observe_log" ]; then
    awk '
        / passwall node observe completed: status=(ok|degraded)$/ {last=($NF=="status=ok" ? "ok" : "degraded")}
        / passwall-node-check failed:/ {last="failed"}
        / skip: / {last="skipped"}
        END {print "OBSERVE_LOG_LAST_EVENT=" (last!="" ? last : "unknown")}' "$observe_log"
else
    echo OBSERVE_LOG_LAST_EVENT=missing
fi
if processes=$(ps w 2>/dev/null); then
    printf '%s\n' "$processes" | awk '
        $1 ~ /^[0-9]+$/ && /(^|[[:space:]]|\/)xray([[:space:]]|$)/ {xray++}
        $1 ~ /^[0-9]+$/ && /(cf-dns-speedup|sidecar-auto-sync|router-candidate-gate|passwall-node-observe)[.]sh([[:space:]]|$)/ {cfip++}
        END {printf "XRAY_PROCESS_MATCHES=%d CFIP_PROCESS_MATCHES=%d\n",xray,cfip}'
else
    echo PROCESS_COUNTS=unavailable
fi
unset jobs processes
# END VM36 SUMMARY
printf 'LOCKS_BEGIN\n'
for lock in /tmp/cfip-sidecar-auto-sync.lock /tmp/cfip-candidate-gate.lock /tmp/cf-dns-speedup.lock /tmp/cf-dns-speedup-passwall-node-observe.lock; do
    if [ ! -e "$lock" ]; then
        printf '%s=absent\n' "$lock"
    elif command -v flock >/dev/null 2>&1 && flock -n "$lock" -c true; then
        printf '%s=free\n' "$lock"
    else
        printf '%s=present_or_busy\n' "$lock"
    fi
done
printf 'LOCKS_END\n'
for port in 1070 1041 11400 15353; do
    if netstat -lnptu 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"; then
        printf 'LISTEN_%s=yes\n' "$port"
    else
        printf 'LISTEN_%s=no\n' "$port"
    fi
done
# BEGIN DNS LOOKUP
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
# END DNS LOOKUP
for name in auto.greentraceifm.top auto1.greentraceifm.top auto2.greentraceifm.top auto3.greentraceifm.top auto4.greentraceifm.top; do
    printf 'DNS %s' "$name"
    for server in 127.0.0.1 192.168.1.1 1.1.1.1; do
        printf ' | %s=%s' "$server" "$(dns_answer "$name" "$server")"
    done
    printf '\n'
done
# BEGIN HTTP AUDIT
http_status() {
    route=$1
    target=$2
    shift 2
    rc=0
    metrics=$(curl -q -L -sS -o /dev/null --connect-timeout 8 --max-time 15 \
        -w '%{http_code} %{time_namelookup} %{time_connect} %{time_appconnect} %{time_starttransfer} %{time_total}' \
        "$@" "$target" 2>/dev/null) || rc=$?
    # Keep the existing status line. Only emit numeric fields from the same request.
    printf '%s\n' "$metrics" | awk -v route="$route" -v url="$target" -v rc="$rc" '
        NR==1 && NF==6 && $1 ~ /^(000|[1-5][0-9][0-9])$/ {
            for (i=2;i<=6;i++) if ($i !~ /^[0-9]+[.][0-9]+$/ || length($i)>16) next
            code=$1
            detail=sprintf("dns_s=%s tcp_s=%s tls_s=%s first_s=%s total_s=%s",$2,$3,$4,$5,$6)
        }
        END {
            valid=(NR==1 && detail!="")
            printf "%s_HTTP %s=%s\n",route,url,(valid && rc==0 ? code : "000")
            printf "HTTP_TIMING route=%s url=%s rc=%d %s\n",route,url,rc,(valid ? detail : "timing=unknown")
        }'
}
for url in https://www.google.com/generate_204 https://www.youtube.com/generate_204; do
    http_status DEFAULT "$url" --noproxy '*'
    http_status SOCKS "$url" --noproxy '' --socks5-hostname 127.0.0.1:1070
done
# END HTTP AUDIT
'@

$payload = [Convert]::ToBase64String($utf8.GetBytes($remoteAudit.Replace("`r", "")))
$remoteCommand = "printf '%s' '$payload' | base64 -d | $vm36Tool --stdin"
Write-Output '=== VM36 read-only runtime audit ==='
Invoke-OpenClawCommand $remoteCommand

# A separate request stays within the Windows command-line length limit.
$stableAudit = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'audit-vm36-stable-live.sh'), $utf8)
$payload = [Convert]::ToBase64String($utf8.GetBytes($stableAudit.Replace("`r", "")))
Write-Output '=== VM36 live stable qualification ==='
Invoke-OpenClawCommand "printf '%s' '$payload' | base64 -d | $vm36Tool --stdin"
