#!/usr/bin/env bash
# Offline replay of measured decisions. Called from Git Bash or Linux.
set -Eeuo pipefail
export TZ=CST-8 LC_ALL=C
root=$(cd "$(dirname "$0")/.." && pwd)
data="$root/tests/fixtures/task4-vm36-20261212.tsv"
base=e074e4bf7ea2e15187a384f79078b4caa0c0e7b1
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
section() {
  awk -v section="[$1]" '/^\[/ {active=($0==section); next} active' "$data"
}
fail() { echo "$*" >&2; exit 1; }
mkdir "$work/old" "$work/new" "$work/actual"
section hashes >"$work/old/hashes"
for file in sidecar-auto-sync.sh router-candidate-gate.sh; do
  git -C "$root" show "$base:$file" >"$work/old/$file"
  cp "$root/$file" "$work/new/$file"
done
(cd "$work/old" && sha256sum -c hashes)
(cd "$work/new" && sha256sum sidecar-auto-sync.sh router-candidate-gate.sh)
for file in router-candidate-canary-history.tsv router-primary-canary-history.tsv sidecar-auto-sync-history.tsv; do
  section "$file" >"$work/$file"
done
echo 'coverage_date competition_probes primary_probes sync_status'
awk -F '\t' -v competition="$work/router-candidate-canary-history.tsv" \
    -v primary="$work/router-primary-canary-history.tsv" '
  FNR==1 || $1<"2026-12-03" {next}
  {day=substr($1,1,10)}
  FILENAME==competition {comp[day]++; next}
  FILENAME==primary {prim[day]++; next}
  {print day, comp[day]+0, prim[day]+0, $2}
' "$work/router-candidate-canary-history.tsv" "$work/router-primary-canary-history.tsv" "$work/sidecar-auto-sync-history.tsv"
section anchors | awk -F '\t' 'NR>1 && $1<"2026-12-08" {print $4 "\t" $3}' | sort >"$work/seed"
[[ $(wc -l <"$work/seed") == 5 ]] || fail "incomplete starting state"
for lane in old new actual; do cp "$work/seed" "$work/$lane/state"; done
primary_names='auto.greentraceifm.top auto1.greentraceifm.top auto2.greentraceifm.top'
competition_names='auto3.greentraceifm.top auto4.greentraceifm.top'
changes="$work/changes"
touch "$changes"
cat >"$work/offline-gate" <<'GATE'
#!/usr/bin/env bash
case "$1" in
  import) exit 0 ;; # Staging is reconstructed from that day's measured IPs.
  qualify|primary-qualify|validate-candidate) exec bash "$APP_DIR/router-candidate-gate.sh" "$@" ;;
  *) exit 2 ;;
esac
GATE
chmod +x "$work/offline-gate"

run_day() (
  cd "$work/$lane"
  # Ignore host-specific thresholds and production state-file overrides.
  for key in "${!CFIP_@}" "${!CFST_@}"; do unset "$key"; done
  export APP_DIR="$PWD"
  export CFIP_AUTO_SYNC_RECORDS="$competition_names" CFIP_AUTO_SYNC_PRIMARY_RECORDS="$primary_names"
  export CF_RECORD_NAMES="$primary_names $competition_names"
  export CFIP_AUTO_SYNC_APPLY=0 CFIP_AUTO_SYNC_PRIMARY_PROMOTION_APPLY=0
  export CFIP_ROUTER_CANARY_MIN_MBPS=3.5 CFIP_ROUTER_PRIMARY_CANARY_MIN_MBPS=4.0
  # Refresh both production qualification tables from records visible at the cutoff.
  for file in router-candidate-canary-history.tsv router-primary-canary-history.tsv; do
    awk -F '\t' -v cutoff="$cutoff" 'NR==1 || $1<=cutoff' "$work/$file" >"$file"
  done
  replay_epoch=$(date -d "$cutoff" +%s)
  date() {
    case "${1:-}" in
      +%s) echo "$replay_epoch" ;;
      +*) command date -d "@$replay_epoch" "$1" ;;
      *) command date "$@" ;;
    esac
  }
  export -f date
  export replay_epoch
  source ./sidecar-auto-sync.sh
  LOCK_FILE="$PWD/lock"
  GATE_SCRIPT="$work/offline-gate"
  mkdir -p "$(dirname "$STAGING_FILE")"
  # Historical export payloads are unavailable. Supply only measured IPs and
  # source epochs. Require the actual planner to reproduce the measured probes.
  awk -F '\t' -v day="$day" 'BEGIN {OFS="\t"; print "schema","epoch","at","candidate"}
    substr($1,1,10)==day {print "fixture",$3,$1,$2}' "$CANARY_HISTORY_FILE" >"$STAGING_FILE"
  load_config() { :; }; need_cmd() { :; }; main_project_lock_busy() { return 1; }
  flock() { :; }; snapshot_xray_pids() { echo 1; }; snapshot_xray_listeners() { echo 1070; }
  sha256sum() { echo fixture; }; http_gate() { :; }; pull_export() { :; }; ingest_reserve_observation() { :; }
  collect_current_records() { cp state "$1"; }
  cf_request() { fail "unexpected live API call during replay"; }
  run_canaries() {
    diff -u <(awk -F '\t' -v day="$day" 'substr($1,1,10)==day {print $2 "\t" $3}' "$CANARY_HISTORY_FILE") \
            <(tail -n +2 "$1" | cut -f1,2) || fail "competition probes unsupported: $lane $day"
    replay_epoch=$(awk -F '\t' -v day="$day" 'substr($1,1,10)==day {print $3; exit}' "$PRIMARY_CANARY_HISTORY_FILE")
    [[ -n $replay_epoch ]] || fail "missing primary probes"
  }
  run_primary_canaries() {
    diff -u <(for name in $primary_names; do record_content "$1" "$name"; done) \
            <(awk -F '\t' -v day="$day" 'substr($1,1,10)==day {print $2}' "$PRIMARY_CANARY_HISTORY_FILE") \
      || fail "primary probes unsupported: $lane $day"
    replay_epoch=$(command date -d "$cutoff" +%s)
  }
  local start
  start=$(sed -nE 's/.*task_id=[0-9]{8}T([0-9]{2})([0-9]{2})([0-9]{2})-.*/\1:\2:\3/p' "$work/actual/event")
  [[ -n $start ]] || fail "missing sync start"
  replay_epoch=$(command date -d "$day $start" +%s)
  run_sync >&2
  # A simulated release would affect the next day's retained probe budget.
  # Historical measurements cannot stand in for unobserved alternate probes.
  if [[ -s "$TMP_DIR/pending-target.tsv" ]] && grep -q $'\trepair_release$' "$TMP_DIR/pending-target.tsv"; then
    fail "repair-release follow-up requires additional measured probes"
  fi
  tail -n 1 "$REPORT_FILE" >event
)

printf 'date\tlane\tstatus\tslot\tprevious\tcandidate\tunmeasured_competition_incumbents\n'
for day in 2026-12-{08,09,10,11,12}; do
  awk -F '\t' -v day="$day" 'substr($1,1,10)==day' "$work/sidecar-auto-sync-history.tsv" >"$work/actual/event"
  [[ $(wc -l <"$work/actual/event") == 1 ]] || fail "ambiguous sync cutoff"
  cutoff=$(cut -f1 "$work/actual/event")
  for lane in actual old new; do
    dir="$work/$lane"
    if [[ $lane != actual ]]; then run_day; fi
    awk -F '\t' 'BEGIN {OFS="\t"} {status=$2; if (status=="planned") status="updated";
      if (status=="primary_planned") status="primary_updated"; print status,$4,$5,$3}' "$dir/event" >"$dir/decision"
    if [[ $lane == old ]]; then diff -u "$work/actual/decision" "$dir/decision"; fi
    awk -F '\t' -v day="$day" -v lane="$lane" -v changes="$changes" \
        -v probes="$work/router-candidate-canary-history.tsv" -v state="$dir/state" '
      FILENAME==probes {if (substr($1,1,10)==day) measured[$2]=1; next}
      FILENAME==state {
        slot[++n]=$1; ip[$1]=$2
        if ($1~/^auto[34]\./ && !($2 in measured)) missing=missing (missing?",":"") $1
        next
      }
      {
        if ($1=="updated" || $1=="primary_updated") {
          if (!($2 in ip) || ip[$2]!=$3 || !$4 || $3==$4) exit 1
          print lane "\t" $2 "\t" $3 "\t" $4 >> changes
          ip[$2]=$4
        }
        for (i=1;i<=n;i++) {if (seen[ip[slot[i]]]++) exit 1; print slot[i] "\t" ip[slot[i]] > (state ".next")}
        status=$1
        if (lane!="actual" && status ~ /updated$/) sub(/updated$/, "planned", status)
        printf "%s\t%s\t%s\t%s\t%s\t%s\t%s\n",day,lane,status,$2,$3,$4,missing
      }' "$work/router-candidate-canary-history.tsv" "$dir/state" "$dir/decision"
    mv "$dir/state.next" "$dir/state"
  done
done
awk -F '\t' '{key=$1 FS $2; writes[$1]++; if ($4==prior[key]) trips[$1]++; prior[key]=$3;
    if ($2~/^auto4\./) fourth[$1]++}
  END {split("actual old new",lanes," "); for (i=1;i<=3;i++) {k=lanes[i];
    printf "%s writes=%d round_trips=%d auto4_writes=%d\n",k,writes[k],trips[k],fourth[k]
    if (writes[k] != (k=="new"?0:3) || trips[k] != (k=="new"?0:1) || fourth[k] != 0) bad=1
  } exit bad}' "$changes"
