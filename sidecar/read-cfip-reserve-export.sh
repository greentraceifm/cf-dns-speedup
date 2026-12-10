#!/bin/sh
set -eu

file=/var/lib/cfip-sidecar-export/reserve-candidates.latest.tsv
header="$(printf '%b' 'schema_version\texported_epoch\tobserved_at\tcandidate_ip\tdirect_MBps\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\treserve_tier')"

test -f "$file"
test ! -L "$file"
bytes=$(wc -c <"$file" | tr -d ' ')
test "$bytes" -gt 0
test "$bytes" -le 131072
test "$(head -n 1 "$file")" = "$header"

awk -F '\t' '
  NR == 1 { next }
  {
    if (NR > 13 || NF != 15 || $1 != "cfip-sidecar-reserve-v1" ||
        $2 !~ /^[0-9]+$/ || $4 !~ /^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/ ||
        $5 !~ /^[0-9]+([.][0-9]+)?$/ || $6 !~ /^[0-9]+([.][0-9]+)?$/ ||
        $7 !~ /^[0-9]+([.][0-9]+)?$/ || $8 !~ /^[0-9]+([.][0-9]+)?$/ ||
        $9 !~ /^[0-9]+([.][0-9]+)?$/ || $10 !~ /^(000|[1-5][0-9][0-9])$/ ||
        $11 !~ /^(000|[1-5][0-9][0-9])$/ || $12 !~ /^[0-9]+$/ ||
        $13 !~ /^[0-9]+$/ || ($14 != "observation" && $14 != "failed") ||
        ($15 != "emergency_observation" && $15 != "failed_observation") ||
        ($14 == "observation" && $15 != "emergency_observation") ||
        ($14 == "failed" && $15 != "failed_observation")) exit 1
  }
' "$file"

cat "$file"
