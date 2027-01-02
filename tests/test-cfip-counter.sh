#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source lib/cfip-counter-v2.sh
if [[ ${1:-} == busybox ]]; then awk() { busybox awk "$@"; }; fi
row='ipv4 2 tcp 6 99 ESTABLISHED src=192.0.2.1 dst=192.0.2.2 sport=49200 dport=443 packets=20 bytes=3000 src=192.0.2.2 dst=192.0.2.1 sport=443 dport=49200 packets=80 bytes=21000000 [ASSURED] mark=0 use=1'
closing=${row/ESTABLISHED/TIME_WAIT}
cfip_counter_source() {
  printf '%s\n' "$first" CFIP_NEXT "$second" "$end"
  return "$reader"
}
check() {
  local phase=$1 first=$2 second=$3 expected=$4 reader=${5:-0} end=${6:-CFIP_END} out code=0
  out=$(cfip_counter_diagnose "$phase" 192.0.2.1 49200 192.0.2.2 1000) || code=$?
  [[ $out == "counter_v2 $phase $expected" ]] || { printf 'unexpected: %s\n' "$out"; exit 1; }
  if [[ $expected == observed* ]]; then (( code == 0 )); else (( code == 1 )); fi
}
ok='ok established'
check live "$row" "$row" "observed $ok $ok 21000000"
check final "$row" "$closing" "observed $ok ok closing 21000000"
check live "$row" "$closing" "rejected $ok closing_live closing -"
check final "$closing" "$row" "rejected ok closing reopened established -"
check live "" "$row" "rejected missing unknown $ok -"
check final "$row" "" "rejected $ok missing unknown -"
check final "" "" 'rejected missing unknown missing unknown -'
check live "$row"$'\n'"$row" "$row" "rejected duplicate unknown $ok -"
check final "$row" "${row/dport=49200/dport=49201}" "rejected $ok reverse established -"
check live "$row" "${row/21000000/x}" "rejected $ok format established -"
check live "$row" "${row/21000000/999999999}" "rejected $ok range established -"
check live "$row" "${row/21000000/20000000}" "rejected $ok regression established -"
check live "$row" "${row/bytes=3000/bytes=2000}" "rejected $ok regression established -"
check live "$row" "${row/packets=20/packets=19}" "rejected $ok regression established -"
check live "$row" "${row/packets=80/packets=79}" "rejected $ok regression established -"
check live "$row" "${row/ASSURED/PENDING}" "rejected $ok unconfirmed established -"
check live "$row" "$row [OFFLOAD]" "rejected $ok untracked established -"
check live "$row" "$row [HW_OFFLOAD]" "rejected $ok untracked established -"
check live "$row" "$row zone=1" "rejected $ok ambiguous established -"
check live "$row" "${row% bytes=210*}" "rejected $ok incomplete established -"
check final "${row/21000000/10000}" "${row/21000000/10000}" "rejected $ok short established -"
check final "$row" "$row" 'rejected timeout' 124
check final "$row" "$row" 'rejected read_failed' 2
check live "$row" "$row" 'rejected read_failed' 0 truncated
loop=${row//192.0.2.1/127.0.0.1}
loop=${loop//192.0.2.2/127.0.0.1}
large=${loop//port=443/port=1070}
first=$large second=$large reader=0 end=CFIP_END
if cfip_counter_diagnose live 127.0.0.1 49200 127.0.0.1 1 >/dev/null; then exit 1; fi
first=${large/packets=20 bytes=3000/packets=4 bytes=219}
first=${first/packets=80 bytes=21000000/packets=3 bytes=166}
second=$first reader=0 end=CFIP_END
[[ $(cfip_counter_diagnose live 127.0.0.1 49200 127.0.0.1 1) == "counter_v2 live observed $ok $ok 166" ]]
second=${first/bytes=166/bytes=167}
if cfip_counter_diagnose live 127.0.0.1 49200 127.0.0.1 1 >/dev/null; then exit 1; fi
first=$loop second=$loop
if cfip_counter_diagnose live 127.0.0.1 49200 127.0.0.1 1 >/dev/null; then exit 1; fi
check live "${row//port=443/port=1070}" "" 'rejected missing unknown missing unknown -'
echo 'CFIP_COUNTER_V2=PASS'
