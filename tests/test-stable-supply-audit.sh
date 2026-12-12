#!/bin/sh
set -eu
export TZ=CST-8 LC_ALL=C
tool=$(cd "$(dirname "$0")/.." && pwd)/tools/audit-stable-supply.awk
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
header='observed_at	candidate_ip	source_export_epoch	round1_MBps	round2_MBps	min_MBps	avg_MBps	http1	http2	bytes1	bytes2	status	path_mode'
ip=104.17.1.100
epoch() { busybox date -d "$1" +%s; }
stamp() { busybox date -d "@$1" '+%Y-%m-%d %H:%M:%S'; }
base=$(epoch '2024-03-01 04:35:00')
now=$base
slots() {
    printf 'name\tip\n'
    for i in 0 1 2 3 4; do printf 'auto%s.example.test\t104.17.0.%d\n' "${i#0}" "$((i+1))"; done
}
slots > slots.tsv
empty_history() { printf '%s\n' "$header" > history.tsv; }
# raw OBS_EPOCH IP SOURCE_EPOCH [rounds, minimum, mean, HTTP, bytes, status, path]
raw() {
    at=$1; addr=$2; source=$3; shift 3
    if [ "$#" -eq 0 ]; then set -- 6.50 6.51 6.50 6.51 200 200 20971520 20971520 pass router_isolated_xray; fi
    printf '%s\t%s\t%s' "$(stamp "$at")" "$addr" "$source"
    printf '\t%s' "$@"
    printf '\n'
}
daily() { t=$((base+$1*86400)); raw "$t" "${2:-$ip}" "$((t-3600))" >> history.tsv; }
audit() { busybox awk -v asof="$now" -f "$tool" "${1:-slots.tsv}" "${2:-history.tsv}"; }
row() { busybox awk -F '\t' -v ip="$1" '$1==ip {print $5,$6,$7,$8,$9,$10}' report; }
expect() {
    if [ "$1" != "$2" ]; then printf 'expected <%s>, got <%s>\n' "$2" "$1" >&2; exit 1; fi
}
count() {
    expect "$(busybox awk -F '\t' '$1=="fresh_retest_to_verify" {print $2,$5,$6,$8,$10}' report)" \
        "$1 confirmed_retest unknown unverified unverified"
}
reject() {
    if audit "$@" > report 2> error; then echo "unexpected success ($case_name)" >&2; exit 1; fi
    [ ! -s report ] && [ -s error ] || { echo "partial report ($case_name)" >&2; exit 1; }
}
change() {
    busybox awk -v col="$1" -v value="$2" -F '\t' 'BEGIN {OFS=FS} NR==4 {$col=value} {print}' good.tsv > history.tsv
}

empty_history
for d in -8 -6 -5 -4 -3 -2 -1 0; do daily "$d"; done
for d in -2 -1 0; do daily "$d" 104.17.0.5; daily "$d" 104.17.1.9; done
sha256sum slots.tsv history.tsv > before
audit > report
expect "$(row "$ip")" '5 5 5 7 7 verify_run'
expect "$(row 104.17.0.5)" '3 3 3 3 3 occupied'
expect "$(row 104.17.1.9)" '3 3 3 3 3 verify_run'
expect "$(busybox awk -F '\t' '$1=="qualification_window_s" {print $2,$4,$6,$8,$10}' report)" '604800 172800 3 21600 5'
expect "$(busybox awk -F '\t' -v ip="$ip" '$1==ip {print $2,$3,$4}' report)" '2024-03-01 04:35:00 0 6.50'
count 2
expect "$(busybox awk -F '\t' '$1=="fresh_retest_to_verify" {print $3,$4}' report)" 'with_five_complete_days 1'
sha256sum -c before >/dev/null
cp report baseline
{ head -n 1 history.tsv; tail -n +2 history.tsv | sort -r; } > shuffled
audit slots.tsv shuffled > report
cmp baseline report
now=$((base+21600))
audit > report; count 2
now=$((now+1))
audit > report; count 0
expect "$(row "$ip")" '5 5 5 7 7 stale'
now=$base

# An inclusive rolling seven-day window can intersect eight calendar dates.
empty_history
raw "$((base-604800))" "$ip" "$((base-604800))" >> history.tsv
for d in -6 -5 -4 -3 -2 -1 0; do daily "$d"; done
audit > report; expect "$(row "$ip")" '5 5 5 8 8 verify_run'
now=$((base+1))
audit > report; expect "$(row "$ip")" '5 5 5 7 7 verify_run'
now=$base

empty_history; daily -2; daily -1; daily 0
cp history.tsv good.tsv
# Neither additional distinct exports on one day nor a reused export on the
# next day can replace a day. A newer failing result supersedes older passes.
empty_history; daily -3; daily -1; daily 0
raw "$((base-60))" "$ip" "$((base-61))" >> history.tsv
audit > report; expect "$(row "$ip")" '3 3 3 3 2 short_streak'; count 0
cp good.tsv history.tsv
change 3 "$((base-86400-3600))"
audit > report; expect "$(row "$ip")" '3 3 2 2 0 reused_export'
cp good.tsv history.tsv
tail -n 1 good.tsv >> history.tsv
audit > report; expect "$(row "$ip")" '3 2 2 2 0 duplicate_or_conflict'; count 0
cp good.tsv history.tsv
raw "$((base-1))" "$ip" "$((base-3600))" >> history.tsv
audit > report; expect "$(row "$ip")" '3 2 2 2 0 duplicate_or_conflict'
cp good.tsv history.tsv
raw "$base" "$ip" "$((base-20))" 0 0 0 0 000 000 0 0 low router_isolated_xray >> history.tsv
audit > report; expect "$(row "$ip")" '3 2 2 2 0 duplicate_or_conflict'
now=$((base+90))
cp good.tsv history.tsv
raw "$now" "$ip" "$((now-1))" 9 6.49 6.49 7.75 200 200 20971520 20971520 pass router_isolated_xray >> history.tsv
audit > report; expect "$(row "$ip")" '3 3 2 2 0 latest_day_failed'
now=$((base+86400))
cp good.tsv history.tsv
raw "$now" "$ip" "$now" 0 0 0 0 000 000 0 0 low router_isolated_xray >> history.tsv
audit > report; expect "$(row "$ip")" '4 3 3 3 0 latest_day_failed'; count 0
now=$base

for pair in '8 000' '9 201' '10 20000000' '11 20971519' '10 20971521'; do
    set -- $pair; change "$1" "$2"
    audit > report; expect "$(row "$ip")" '3 2 2 2 0 latest_day_failed'; count 0
done
change 12 low
audit > report; expect "$(row "$ip")" '3 3 2 2 0 latest_day_failed'
change 3 "$((base-172801))"
audit > report; expect "$(row "$ip")" '3 3 2 2 0 latest_day_failed'
change 3 "$((base-172800))"
audit > report; count 1

for pair in '1|2023-02-29 04:35:00' '1|2024-02-31 04:35:00' '1|2024-03-01 24:00:00' \
    '1|2024-03-01 04:35:01' '2|127.0.0.1' '2|104.017.0.1' "3|$((base+1))" '3|1e9' \
    '4|NaN' '5|6.51junk' '6|6.51' '7|6.53' '8|0200' '9|20' '10|20971520.0' '11|-1' \
    '12|unknown' '13|router_primary_isolated_xray'; do
    case_name=$pair; change "${pair%%|*}" "${pair#*|}"; reject
done
case_name=partial
head -c -1 good.tsv > history.tsv; reject
cp good.tsv history.tsv; printf '2024-03-01\t104.17.0.1\n' >> history.tsv; reject
cp good.tsv history.tsv; printf '\0hidden\n' >> history.tsv; reject
cp good.tsv history.tsv; head -n 1 good.tsv >> history.tsv; reject
printf 'wrong\n' > history.tsv; reject
: > history.tsv; reject
case_name=missing; reject slots.tsv absent
cp good.tsv history.tsv
case_name=slot
slots | head -n 5 > broken; reject broken
slots | sed 's/auto4/auto3/' > broken; reject broken
slots | sed 's/104.17.0.5/104.17.0.1/' > broken; reject broken
slots | sed 's/auto4.example/auto4.other/' > broken; reject broken
slots | sed 's/auto3/auto6/' > broken; reject broken
slots | sed 's/104.17.0.1/unavailable/' > broken; reject broken
slots | head -c -1 > broken; reject broken
reject absent
case_name=clock; now=bad; reject
now=$(($(busybox date +%s)+600)); reject
now=$base; TZ=UTC reject
slots | tail -n +2 | sed 's/[.]example.test//' > shortnames
audit shortnames > report; count 1

# Whole-line loss and a failed refresh after append are indistinguishable from
# success in this schema. Even a perfect three-day prefix stays unconfirmed.
cp good.tsv history.tsv
now=$((base+1))
raw "$now" "$ip" "$now" 0 0 0 0 000 000 0 0 low router_isolated_xray >> history.tsv
audit > report; count 0
head -n 4 history.tsv > prefix
audit slots.tsv prefix > report; count 1
empty_history
audit > report; count 0
expect "$(busybox awk -F '\t' '$1=="asof_bjt" {print $4}' report)" none

base=$(epoch '2025-01-01 00:00:30'); now=$base
empty_history; daily -2
raw "$((base-60))" "$ip" "$((base-90))" >> history.tsv
daily 0
audit > report; expect "$(row "$ip")" '3 3 3 3 3 verify_run'
echo 'BusyBox stable supply audit checks passed'
