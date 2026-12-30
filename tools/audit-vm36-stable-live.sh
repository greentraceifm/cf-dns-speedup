#!/bin/sh
# Run through the existing VM36 read-only transport. Older audit loaders
# changed file modes. Only invoke the reviewed, deployed read-only version.
set -eu
export LC_ALL=C
app=/root/cf-dns-speedup
expected=94add91b7a5de8b745e0d18958475eae371f88f90fa5dbd40a94d3ef2f5b8bb3
health_release=048c3586ec0c96181b5006bfe16931216a4de67478035e3d04cfe768b2cc786d

stable_verdict() {
    awk -F '\t' '
      function ipv4(ip,    a,i) {
        if(split(ip,a,/[.]/)!=4) return 0
        for(i=1;i<=4;i++) if(a[i]!~/^(0|[1-9][0-9]?[0-9]?)$/ || a[i]+0>255) return 0
        return 1
      }
      /^curl: \(6\) Could not resolve host: api[.]cloudflare[.]com$/ && !summary {dns++; next}
      !summary {
        summary=1
        n=split($0,fields,";")
        for(i=1;i<=n;i++) {
          if(split(fields[i],kv,"=")!=2 || kv[1]!~/^[a-z][a-z0-9_]*$/ ||
             kv[2]!~/^[0-9]+$/ || length(kv[2])>8 || kv[1] in v) bad=1
          v[kv[1]]=kv[2]+0
        }
        next
      }
      !header {
        if($0!="resolved_ip\tlatest_observed_at\tlatest_observed_epoch\tage_seconds\tspeed_MBps\thttp\tstatus\treason") bad=1
        header=1
        next
      }
      {
        if(NF!=8 || !ipv4($1) || $8!~/^[a-z][a-z_0-9]*$/ || seen[$1]++) bad=1
        if($8=="qualified" && ($6!="200" || $7!="ok" || $5!~/^[0-9]+([.][0-9]+)?$/ || $5+0<=0)) bad=1
        rows++
        qualified+=($8=="qualified")
        stale+=($8=="stale_timestamp")
      }
      END {
        n=split("pool_rows champion_time_rejected real_history_ips real_qualified final real_header_legacy real_header_verified_format real_path_id_valid real_profile_format_valid",keys," ")
        for(i=1;i<=n;i++) if(!(keys[i] in v)) bad=1
        for(i=6;i<=n;i++) if(v[keys[i]]>1) bad=1
        if(v["real_header_legacy"]+v["real_header_verified_format"]>1 ||
           (qualified && (!v["real_header_verified_format"] || !v["real_path_id_valid"] ||
                          !v["real_profile_format_valid"]))) bad=1
        gates=split("unoccupied after_real_gate stable promotion_ready speed_ok",gate," ")
        for(i=1;i<=gates;i++) if(!(gate[i] in v)) bad=1
        if(v["pool_rows"]<v["unoccupied"] || v["unoccupied"]<v["champion_time_rejected"]+v["after_real_gate"] ||
           v["after_real_gate"]>qualified || v["after_real_gate"]<v["stable"] ||
           v["stable"]<v["promotion_ready"] || v["promotion_ready"]<v["speed_ok"] ||
           v["speed_ok"]!=v["final"]) bad=1
        if(bad || !header || !("occupancy_known" in v) || rows!=v["real_history_ips"] ||
           qualified!=v["real_qualified"] || stale!=v["real_stale_timestamp"]+0 ||
           v["final"]>qualified || v["final"]+v["champion_time_rejected"]>v["pool_rows"]) {
          print "unknown reason=invalid_evidence"
        } else if(dns) {
          print "unknown reason=api_dns"
        } else if(v["occupancy_known"]!=1) {
          print "unknown reason=occupancy_unknown"
        } else {
          printf "verified occupancy_known=1"
          for(i=1;i<=n;i++) printf " %s=%d",keys[i],v[keys[i]]
          printf " real_stale_timestamp=%d\n",stale
        }
      }'
}

stable_live() {
    attempt=1
    while :; do
        if [ ! -f "$app/cf-dns-speedup.sh" ] || [ -L "$app/cf-dns-speedup.sh" ] ||
           ! digest=$(sha256sum <"$app/cf-dns-speedup.sh") ||
           { [ "${digest%% *}" != "$expected" ] && [ "${digest%% *}" != "$health_release" ]; }; then
            verdict='unknown reason=unreviewed_loader'
        elif report=$(timeout 45 bash "$app/cf-dns-speedup.sh" passwall-stable-pool-audit 2>&1); then
            verdict=$(printf '%s\n' "$report" | stable_verdict)
            unset report
        else
            verdict='unknown reason=consumer_failed'
        fi
        printf 'STABLE_LIVE_ATTEMPT=%s %s\n' "$attempt" "$verdict"
        [ "$attempt" = 1 ] && [ "$verdict" = 'unknown reason=api_dns' ] || break
        sleep 2
        attempt=2
    done
    case "$verdict" in verified\ *) echo STABLE_LIVE=verified ;; *) echo STABLE_LIVE=unknown ;; esac
}

probe_shape() {
    # Only describe the reviewed layout. A configured port never proves attribution.
    jq -ers '
      if length != 1 then error("expected one profile") else .[0] end |
      if (.inbounds|type) != "array" or (.outbounds|type) != "array" or
         (.inbounds|length) == 0 or (.outbounds|length) == 0 or
         any(.inbounds[]; (.port|type) != "number" or (.protocol|type) != "string") or
         any(.outbounds[]; (.protocol|type) != "string")
      then error("unrecognized layout") else . end |
      [.outbounds[] | select(.protocol=="vmess")] as $vm |
      [.inbounds[] | select(.port==19170 or .port==19171)] as $lanes |
      (if ($lanes|length)==0 and ($vm|length)==1 and .api==null and
          $vm[0].settings.address=="auto.greentraceifm.top" and
          $vm[0].settings.port==443 and $vm[0].streamSettings.sockopt.dialerProxy==null
       then "absent" else "unverified" end) as $state |
      "PAIR_LAYOUT=\($state) inbounds=\(.inbounds|length) vmess=\($vm|length) " +
      "api=\(.api!=null) probe_ports=\($lanes|length)"
    ' 2>/dev/null
}

live_probe_layout() (
    set -eu
    config=/tmp/etc/passwall/acl/default/global.json
    pid=$(pidof xray) || exit 1
    case "$pid" in ''|*[!0-9]*) exit 1 ;; esac
    [ -f "$config" ] && [ ! -L "$config" ] && [ "$(wc -c <"$config")" -le 131072 ] || exit 1
    args=$(tr '\000' '\n' <"/proc/$pid/cmdline" | tail -n +2) || exit 1
    [ "$args" = "$(printf 'run\n-c\n%s' "$config")" ] || exit 1
    before=$(sha256sum <"$config") || exit 1
    shape=$(probe_shape <"$config") || exit 1
    [ "$(pidof xray)" = "$pid" ] && [ "$(sha256sum <"$config")" = "$before" ] || exit 1
    printf '%s\n' "$shape"
)

stable_live
live_probe_layout 2>/dev/null || echo PAIR_LAYOUT=unknown
