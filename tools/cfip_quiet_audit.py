"""Passive same-address traffic diagnostics. Never authorizes a transfer."""
import json
import re
import time

import cfip_rotation as rotation


# Keep tuples and counters on VM36. A change of membership must break the
# interval even when the number of connections and total bytes stay equal.
SCRIPT = r"""set -eu
bash -se <<'CFIP_PASSIVE'
set -o pipefail
previous=""
for ((i=0; i<=60; i++)); do
  if (( i )); then sleep 1; fi
  rows=$(awk -v dst=dst=ACTIVE_IP '
    $1=="ipv4" && $3=="tcp" {
      tcp++
      if ($8!=dst || $10!="dport=443" || $6!="ESTABLISHED") next
      if ($7!~/^src=[0-9.]+$/ || $9!~/^sport=[0-9]+$/ || $12!~/^bytes=[0-9]+$/ ||
          $13!="src="substr(dst,5) || $14!="dst="substr($7,5) || $15!="sport=443" ||
          $16!="dport="substr($9,7) || $18!~/^bytes=[0-9]+$/ || seen[$7,$9]++ || ++n>1024) exit 1
      print $7,$9,$12,$18
    }
    END {if (!tcp) exit 1}' /proc/net/nf_conntrack | LC_ALL=C sort)
  count=0
  if [[ -n $rows ]]; then count=$(wc -l <<<"$rows"); fi
  same=0
  if (( i )) && [[ $previous == "$rows" ]]; then same=1; fi
  printf '%s %d %d\n' "$(date +%s)" "$count" "$same"
  previous=$rows
done
CFIP_PASSIVE
"""


def summarize(raw: bytes, start: int, end: int) -> dict:
    rows = raw.splitlines()
    if len(rows) != 61 or not 60 <= end-start <= 90:
        raise ValueError("incomplete observation")
    counts = []
    intervals = longest = unchanged = 0
    previous = 0
    for row in rows:
        if not re.fullmatch(rb"[1-9][0-9]{9} [0-9]{1,4} [01]", row):
            raise ValueError("invalid observation")
        stamp, count, same = map(int, row.split())
        if (count > 1024 or not start-5 <= stamp <= end+5 or
                previous and not 1 <= stamp-previous <= 2 or
                same and (not counts or counts[-1] != count)):
            raise ValueError("inconsistent observation")
        intervals = intervals+1 if same else 0
        longest = max(longest, intervals)
        unchanged += same
        counts.append(count)
        previous = stamp
    return dict(schema="cfip.quiet.v1", samples=len(rows), min_connections=min(counts),
                max_connections=max(counts), changed_intervals=60-unchanged,
                longest_unchanged_intervals=longest, apply=False, production_samples=0)


def audit() -> dict:
    _, stamp, slots = rotation.source.read_live_slots()
    ip = str(rotation.source.project_ip(str(slots["auto"])))
    start = int(time.time())
    if abs(start-stamp) > 90 or any(rotation.schedule.protected_time(t) for t in (start, start+90)):
        raise ValueError("protected or stale")
    raw = rotation.source._read_bytes(rotation.source.VM36+" --stdin",
                                     payload=SCRIPT.replace("ACTIVE_IP", ip).encode("ascii"), timeout=90)
    result = summarize(raw, start, int(time.time()))
    _, finish, after = rotation.source.read_live_slots()
    if after != slots or not stamp <= finish <= stamp+240 or abs(finish-time.time()) > 90:
        raise ValueError("slot change")
    return result


if __name__ == "__main__":
    try:
        print(json.dumps(audit(), sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, OverflowError, AttributeError):
        raise SystemExit("CFIP_QUIET=BLOCKED incomplete observation") from None
