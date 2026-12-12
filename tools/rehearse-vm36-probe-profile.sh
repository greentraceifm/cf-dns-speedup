#!/usr/bin/env bash
# Rehearse on a private tmpfs copy. Optional isolated measurements never publish eligibility.
set -Eeuo pipefail
umask 077
export LC_ALL=C

[[ ( $# == 1 || ( $# == 2 && $2 == --measure-isolated ) ) && $(id -u) == 0 ]] || exit 64
. /root/cf-dns-speedup/router-candidate-gate.sh
candidate=$1
measure=${2:-}
if [[ -n $measure ]]; then
  # Nonblocking, same order as the release transaction. Children are bounded.
  for name in cfip-sidecar-auto-sync cfip-candidate-gate cf-dns-speedup cf-dns-speedup-passwall-node-observe; do
    lock="/tmp/$name.lock"
    [[ ! -L $lock && ( ! -e $lock || -f $lock ) ]] || die "unexpected project lock"
    exec {fd}>>"$lock"
    flock -n "$fd" || die "project busy"
  done
  awk '$1=="MemAvailable:" {ok=($2>=160*1024)} END{exit !ok}' /proc/meminfo ||
    die "insufficient memory for shadow measurement"
fi
is_cloudflare_ipv4 "$candidate" || die "candidate outside project ranges"
assert_runtime_json
awk '$2=="/tmp" {n++; fs=$3} END {exit !(n==1 && fs=="tmpfs")}' /proc/mounts ||
  die "private temporary files need tmpfs"
pid=$(pidof xray)
[[ $pid =~ ^[1-9][0-9]*$ ]] || die "ambiguous runtime"
mapfile -d '' -t args <"/proc/$pid/cmdline"
[[ ${#args[@]} == 4 && ${args[1]} == run && ${args[2]} == -c && ${args[3]} == "$RUNTIME_JSON" ]] ||
  die "unexpected live configuration arguments"
birth=$(awk '{print $22}' "/proc/$pid/stat")
parser="/proc/$pid/exe"
[[ $(sha256sum <"$parser") == 'e87bce586acdb9136aa5b1f1d9c8db9f1ea1d145b6d86368c7f6f662f9f6a66d  -' ]] ||
  die "Xray differs from reviewed binary"
test_listener_count() {
  netstat -lnt | awk '$1=="Proto" {header=1}
    $1 ~ /^tcp/ && $4 ~ /:(19170|19171)$/ {n++} END {if (!header) exit 1; print n+0}'
}
[[ $(test_listener_count) == 0 ]] || die "test port already occupied"

slot_ip() {
  timeout 4 nslookup -type=A "$1" "$2" 2>/dev/null | awk '
    /^Name:/ {in_answer=1; next}
    in_answer && /^Address([[:space:]][0-9]+)?:/ && $NF ~ /^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/ {ips[$NF]=1}
    END {for (ip in ips) {answer=ip; n++} if (n==1) print answer; else exit 1}'
}
declare -A occupied before_slot
for slot in auto auto1 auto2 auto3 auto4; do
  name=$slot.greentraceifm.top
  ip=$(slot_ip "$name" 127.0.0.1)
  is_cloudflare_ipv4 "$ip" && [[ $ip != "$candidate" && ! ${occupied[$ip]+x} ]] ||
    die "unexpected slot or candidate already occupied"
  for resolver in 192.168.1.1 1.1.1.1; do
    [[ $(slot_ip "$name" "$resolver") == "$ip" ]] || die "slot resolver disagreement"
  done
  occupied[$ip]=1
  before_slot[$slot]=$ip
  if [[ $slot == auto ]]; then incumbent=$ip; fi
done

compgen -G '/tmp/cfip-profile-drill.*' >/dev/null && die "previous drill still present"
tmp=$(mktemp -d /tmp/cfip-profile-drill.XXXXXXXX)
probe_pid=""
curl_pid=""
cleanup() {
  local child
  for child in "$curl_pid" "$probe_pid"; do
    [[ -n $child ]] || continue
    if [[ $(awk '{print $4}' "/proc/$child/stat" 2>/dev/null) == "$$" ]]; then
      kill -TERM "$child" 2>/dev/null || true
    fi
    wait "$child" 2>/dev/null || true
  done
  rm -f -- "$tmp"/{baseline,profile.json,modified,probe-password,private.json,curl.conf,body,metrics} && rmdir -- "$tmp"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
cp -- "$RUNTIME_JSON" "$tmp/baseline"
baseline_sha=$(sha256sum <"$tmp/baseline")
cp -- "$tmp/baseline" "$tmp/profile.json"
check_config() {
  local output
  output=$(timeout 20 "$parser" run -test -c "$tmp/profile.json" 2>&1) &&
    [[ $output == *"Configuration OK"* ]]
}
# Only the reviewed production shape is supported. No logging paths or live API.
jq -e '
  .api == null and (.log|keys)==["loglevel"] and
  ([.outbounds[].protocol] == ["vmess","freedom","blackhole"]) and
  .outbounds[0].settings.address=="auto.greentraceifm.top" and
  .outbounds[0].settings.port==443 and .outbounds[0].mux.enabled!=true and
  .outbounds[0].streamSettings.security=="tls" and
  (.outbounds[0].streamSettings.tlsSettings.serverName | type=="string" and length>0) and
  .outbounds[0].streamSettings.sockopt.dialerProxy==null and
  ([.inbounds[].port]|all(.!=19170 and .!=19171)) and
  ([.inbounds[].tag,.outbounds[].tag]|all((.//"")|startswith("cfip-drill-")|not))
' "$tmp/baseline" >/dev/null || die "runtime outside reviewed profile"
check_config || die "baseline parse failed"
head -c 32 /dev/urandom | base64 >"$tmp/probe-password"
jq --arg incumbent "$incumbent" --arg challenger "$candidate" --rawfile secret "$tmp/probe-password" '
  .outbounds[0] as $base | .outbounds[2].tag as $deny |
  def inlet($tag;$port): {tag:$tag, listen:"127.0.0.1", port:$port, protocol:"socks",
    settings:{auth:"password",accounts:[{user:"probe",pass:($secret|rtrimstr("\n"))}],udp:false}};
  def path($id;$ip):
    ($base | .tag=$id | .settings.address=$ip | .streamSettings.sockopt.dialerProxy=($id+"-dial")),
    {tag:($id+"-dial"),protocol:"freedom",streamSettings:{sockopt:$base.streamSettings.sockopt},
     settings:{finalRules:[{action:"allow",network:"tcp",ip:[($ip+"/32")],port:443},{action:"block"}]}};
  def rule($id): {type:"field",inboundTag:[$id],network:"tcp",port:443,
    domain:["full:greentrace-speedtest.pages.dev"],outboundTag:($id+"-path")};
  "cfip-drill-a" as $a | "cfip-drill-b" as $b |
  .inbounds += [inlet($a;19170),inlet($b;19171)] |
  .outbounds += [path(($a+"-path");$incumbent),path(($b+"-path");$challenger)] |
  .routing.rules=([rule($a),rule($b),{type:"field",inboundTag:[$a,$b],outboundTag:$deny}]+.routing.rules)
' "$tmp/baseline" >"$tmp/modified"
mv -- "$tmp/modified" "$tmp/profile.json"
check_config || die "augmented parse failed"
if [[ -n $measure ]]; then
  # Private process serves only the two password-protected test lanes. Never
  # start a copy with the ordinary listeners, DNS, or production routing rules.
  jq '{log:{loglevel:"warning"},inbounds:.inbounds[-2:],
    outbounds:(.outbounds[2:3]+.outbounds[-4:]),routing:{domainStrategy:"AsIs",rules:.routing.rules[:3]}}' \
    "$tmp/profile.json" >"$tmp/private.json"
  timeout 20 "$parser" run -test -c "$tmp/private.json" >/dev/null 2>&1 || die "private profile invalid"
fi
# Removing only the appended entries and the three guarded rules must yield the original.
jq -e --slurpfile old "$tmp/baseline" '
  (.inbounds=.inbounds[:-2] | .outbounds=.outbounds[:-4] | .routing.rules=.routing.rules[3:])==$old[0]
' "$tmp/profile.json" >/dev/null || die "ordinary routing drift"
printf '{' >"$tmp/profile.json"
if check_config; then die "malformed profile unexpectedly passed"; fi
cp -- "$tmp/baseline" "$tmp/profile.json"
cmp -s "$tmp/profile.json" "$tmp/baseline" && check_config || die "staged restore failed"
[[ $(pidof xray) == "$pid" && $(awk '{print $22}' "/proc/$pid/stat") == "$birth" ]] &&
  cmp -s "$RUNTIME_JSON" "$tmp/baseline" && [[ $(test_listener_count) == 0 ]] ||
  die "live runtime changed during rehearsal"
if [[ -n $measure ]]; then
  printf 'proxy-user = "probe:%s"\n' "$(<"$tmp/probe-password")" >"$tmp/curl.conf"
  start_private() {
    [[ $(test_listener_count) == 0 ]] || die "private ports busy"
    GOMAXPROCS=1 GOMEMLIMIT=64MiB nice -n 10 "$parser" run -c "$tmp/private.json" >/dev/null 2>&1 &
    probe_pid=$!
    for ((try=0;try<10;try++)); do
      kill -0 "$probe_pid" || die "private process exited"
      [[ $(test_listener_count) != 2 ]] || break
      sleep 1
    done
    netstat -lntp | awk -v owner="$probe_pid/" '
      $4~/:(19170|19171)$/ {if(index($7,owner)!=1 || $4!~/^127[.]0[.]0[.]1:/) bad=1; n++}
      END{exit (bad || n!=2)}' || die "unexpected private listeners"
  }
  for port in 1070 19170 19171 19171 19170 1070; do
    auth=(); peer=unknown; tuple=unknown; mode=production_socks_1070
    if [[ $port != 1070 ]]; then
      auth=(--config "$tmp/curl.conf")
      mode=isolated_fixed_incumbent; expected=$incumbent
      if [[ $port == 19171 ]]; then mode=isolated_fixed_candidate; expected=$candidate; fi
      start_private
    fi
    [[ $(awk '{print $22}' "/proc/$pid/stat") == "$birth" ]] &&
      cmp -s "$RUNTIME_JSON" "$tmp/baseline" || die "production changed"
    started=$(date +%s)
    curl -q "${auth[@]}" --globoff -s --proto '=https' --noproxy '' --http1.1 \
      --socks5-hostname "127.0.0.1:$port" --connect-timeout 8 --max-time 35 \
      --limit-rate 12M --max-filesize 20971520 -H 'Accept-Encoding: identity' -o "$tmp/body" \
      -w '%{http_code} %{size_download} %{time_total} %{local_port}\n' \
      'https://greentrace-speedtest.pages.dev/20mb.bin' >"$tmp/metrics" &
    curl_pid=$!
    cl=""
    while kill -0 "$curl_pid" 2>/dev/null; do
      if [[ $port != 1070 ]]; then
        # Isolated process, one caller, mux off. Reject additional sockets,
        # including another private lane or an unexpected outbound.
        frame=$(netstat -ntp 2>/dev/null | awk -v xp="$probe_pid/" -v cp="$curl_pid/" \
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
        fi
      fi
      sleep 1
    done
    rc=0; wait "$curl_pid" || rc=$?; curl_pid=""
    read -r http bytes elapsed local_port <"$tmp/metrics" || die "missing curl metrics"
    if [[ -n $cl && $cl == "127.0.0.1:$local_port" ]]; then peer="$expected:443"; fi
    sha=unknown
    if [[ -f $tmp/body ]]; then sha=$(sha256sum <"$tmp/body"); sha=${sha%% *}; fi
    [[ $rc == 0 && $http == 200 && $bytes == 20971520 && $(wc -c <"$tmp/body") -eq 20971520 &&
      $sha == ae07013a948fc3b2bbe699e25522e6d6e20e0bc298fceb051a755f3a860b32f3 ]] ||
      die "incomplete or changed object mode=$mode rc=$rc http=$http bytes=$bytes"
    rate=$(awk -v t="$elapsed" 'BEGIN{if(t<=0)exit 1; printf "%.3f",20/t}')
    printf 'sample=%s mode=%s peer=%s local=%s http=%s bytes=%s elapsed=%s MiBps=%s body_sha256=%s\n' \
      "$started" "$mode" "$peer" "$tuple" "$http" "$bytes" "$elapsed" "$rate" "$sha"
    [[ $port == 1070 || $peer != unknown ]] || die "unattributed private leg"
    if [[ -n $probe_pid ]]; then
      [[ $(awk '{print $4}' "/proc/$probe_pid/stat") == "$$" ]] || die "private child changed"
      kill -TERM "$probe_pid"
      wait "$probe_pid" || true
      probe_pid=""
    fi
  done
fi
cleanup || die "private file cleanup failed"
trap - EXIT
[[ $(test_listener_count) == 0 && $(pidof xray) == "$pid" &&
   $(awk '{print $22}' "/proc/$pid/stat") == "$birth" ]] || die "live process or private listener drift after cleanup"
for slot in auto auto1 auto2 auto3 auto4; do
  for resolver in 127.0.0.1 192.168.1.1 1.1.1.1; do
    answer=$(slot_ip "$slot.greentraceifm.top" "$resolver")
    [[ ${before_slot[$slot]} == "$answer" ]] || die "slot changed during rehearsal"
  done
done
[[ $(sha256sum <"$RUNTIME_JSON") == "$baseline_sha" &&
   $(awk '{print $22}' "/proc/$pid/stat") == "$birth" ]] || die "production configuration changed before receipt"
printf 'VM36_PROFILE_DRILL=PASS auto_A_record=%s candidate=%s parsed=3 malformed_rejected=1 staged_copy_restored=byte_exact test_listeners_after=0 live_pid_unchanged=1 production_candidate_samples=0\n' \
  "$incumbent" "$candidate"
