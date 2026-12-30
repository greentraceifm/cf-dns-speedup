#!/usr/bin/env bash
set -Eeuo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
source "$repo/tools/vm36-release-transaction.sh"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
commit=1111111111111111111111111111111111111111
driver="$repo/tools/vm36-release-transaction.sh"
if [[ ${1-} == --current-baseline ]]; then
  accepted_base=$current_base
  accepted_old=("${current_old[@]}")
  shift
elif [[ ${1-} == --retention-baseline ]]; then
  accepted_base=$retention_base
  accepted_old=("${current_old[@]}")
  sync_sha=$retention_sha
  shift
elif [[ ${1-} == --health-baseline ]]; then
  accepted_base=$health_base
  accepted_old=("$health_main_sha" "${current_old[@]:1}")
  sync_sha=$retention_sha
  shift
elif [[ ${1-} == --reserve-baseline ]]; then
  accepted_base=$reserve_base
  accepted_old=("$reserve_main_sha" "${current_old[@]:1}")
  sync_sha=$retention_sha
  shift
fi
busybox awk 'BEGIN{exit mktime("2026 12 12 00 00 00")<=0}'
fixture_blob() {
  local name=$1 expected=$2
  if [[ $(file_sha "$repo/$name") == "$expected" ]]; then
    cat "$repo/$name"
  else
    # A later checkout may already contain the new payload. CI can read the immutable old bytes.
    git -C "$repo" --no-replace-objects cat-file blob "$accepted_base:$name"
  fi
}
fixture_blob sidecar-auto-sync.sh "$sync_sha" > "$work/production-sync"
[[ $(file_sha "$work/production-sync") == "$sync_sha" ]]
mkdir -p "$work/accepted/tools"
[[ $# == 0 || ( $# == 1 && $1 == --synthetic-old ) ]]
if [[ $# == 1 ]]; then
  driver="$work/transaction.fixture.sh"
  cp "$repo/tools/vm36-release-transaction.sh" "$driver"
fi
for i in "${!files[@]}"; do
  if [[ $# == 1 ]]; then
    printf '#!/bin/sh\n# synthetic installed %s\n' "${files[i]}" > "$work/accepted/${files[i]}"
    test_sha=$(file_sha "$work/accepted/${files[i]}")
    sed -i "s/${accepted_old[i]}/$test_sha/" "$driver"
    accepted_old[i]=$test_sha
  else
    fixture_blob "${files[i]}" "${accepted_old[i]}" > "$work/accepted/${files[i]}"
  fi
  [[ $(file_sha "$work/accepted/${files[i]}") == "${accepted_old[i]}" ]]
done
export REAL_FLOCK
REAL_FLOCK=$(command -v flock)
export case_name fixture app_fixture selected_base

# Network and router state are fixtures. File operations, lock descriptors, Bash and BusyBox awk are real.
crontab() {
  echo '35 4 * * * timeout 1800 /root/cf-dns-speedup/sidecar-auto-sync.sh run >> /root/cf-dns-speedup/sidecar-auto-sync.log 2>&1'
  if [[ $case_name == cron && -e $app_fixture/tools/vm36-paired-probe.sh ]]; then echo '# drift'; fi
}
pidof() {
  case "$1" in crond) echo 12;; xray) echo 23;; *) return 1;; esac
}
netstat() {
  printf '%s\n' 'tcp 0 0 127.0.0.1:1070 0.0.0.0:* LISTEN 23/xray' 'tcp 0 0 :::1041 :::* LISTEN 23/xray' \
    'tcp 0 0 :::11400 :::* LISTEN 31/dnsmasq_defau' 'tcp 0 0 :::15353 :::* LISTEN 32/chinadns-ng'
}
nslookup() {
  [[ $# == 3 && $1 == -type=A && $3 == 127.0.0.1 ]] || return 1
  printf 'Server: 127.0.0.1\nAddress: 127.0.0.1:53\n\nName: %s\nAddress: 192.0.2.%s\n' "$2" "${#2}"
}
curl() {
  if [[ $case_name == retention_http && -d $stage/after ]]; then printf 503; return; fi
  [[ ${*: -1} == https://www.google.com/generate_204 || ${*: -1} == https://www.youtube.com/generate_204 ]] || return 1
  if [[ $case_name == http && -e $app_fixture/tools/vm36-paired-probe.sh ]]; then printf 503; else printf 204; fi
}
uci() {
  case "${*: -1}" in 'passwall.@global[0].tcp_node') echo fixture;; passwall.fixture.address) echo auto;; *) return 1;; esac
}
jq() { return 1; }
mv() {
  local src=${*: -2:1}
  if [[ $case_name == install && $src == */router-candidate-gate.sh ]]; then return 47; fi
  busybox mv "$@" || return 1
  if [[ $case_name == upgrade_sync_after && $src == */vm36-paired-probe.sh && ! -e $fixture/drifted ]]; then
    touch "$fixture/drifted"
    printf '# concurrent change\n' >> "$app_fixture/sidecar-auto-sync.sh"
  fi
}
ln() {
  busybox ln "$@" || return 1
  if [[ $case_name == term && $2 == "$app_fixture/tools/" ]]; then kill -TERM "$BASHPID"; fi
  if [[ $case_name == sync_drift && $2 == "$app_fixture/tools/" ]]; then
    printf '# concurrent change\n' >> "$app_fixture/sidecar-auto-sync.sh"
  fi
}
flock() {
  if [[ $case_name == fake ]]; then return 0; fi
  "$REAL_FLOCK" "$@"
}
export -f crontab pidof netstat nslookup curl uci jq mv ln flock

prepare() {
  fixture="$work/$case_name"
  app_fixture="$fixture/root/cf-dns-speedup"
  stage="$fixture/stage"
  mkdir -p "$stage/release/tools" "$app_fixture" "$fixture/tmp/etc/passwall/acl/default" "$fixture/etc/config"
  printf 'example\n' > "$fixture/etc/config/passwall"
  printf '{}\n' > "$fixture/tmp/etc/passwall/acl/default/global.json"
  printf 'fixture-only\n' > "$app_fixture/sidecar-auto-sync.latest.tsv"
  printf 'fixture-only\n' > "$app_fixture/sidecar-auto-sync-history.tsv"
  cp "$work/production-sync" "$app_fixture/sidecar-auto-sync.sh"
  chmod 700 "$app_fixture/sidecar-auto-sync.sh"
  printf '# no credentials\n' > "$app_fixture/sidecar-auto-sync.env"
  cp "$repo/config.example.env" "$app_fixture/config.env"
  printf '\nCF_RECORD_NAMES="auto auto1 auto2 auto3 auto4"\nCFST_GUARD_REPAIR_CURRENT_FILE="%s/slots"\n' \
    "$fixture" >> "$app_fixture/config.env"
  chmod 600 "$app_fixture/config.env"
  printf 'name\tip\n' > "$fixture/slots"
  local i name sha stamp
  for i in 0 1 2 3 4; do name=auto$i; [[ $i != 0 ]] || name=auto; printf '%s\t192.0.2.%s\n' "$name" "$((i+1))"; done >> "$fixture/slots"
  stamp=$(date '+%F %T')
  printf 'ip\tbest_min_speed\tbest_avg_speed\trecent_min_speed\tfail_count\tfirst_seen\tlast_seen\tsource\thealth_status\tstable_score\trecent_low_count\tpool_type\tlifecycle_state\tlifecycle_reason\tobservation_count\tconsecutive_passes\tconsecutive_lows\tpromotion_ready\n' > "$app_fixture/champion-pool.tsv"
  if [[ $case_name != empty_pool ]]; then
    printf '192.0.2.100\t10\t10\t10\t0\t%s\t%s\tobs\tstable\t20\t0\tstable\tstable\tok\t3\t3\t0\t1\n' \
      "$stamp" "$stamp" >> "$app_fixture/champion-pool.tsv"
  fi
  printf 'observed_at\tsection\tremarks\taddress\tport\tbytes\ttotal_s\tspeed_bps\tspeed_MBps\thttp\tstatus\tresolved_ip\n' \
    > "$app_fixture/passwall-node-observation-history.tsv"
  if [[ $case_name != empty_history ]]; then
    printf '%s\tbench\tnode\t192.0.2.100\t443\t20971520\t2\t10485760\t10.00\t200\tok\t192.0.2.100\n' \
      "$stamp" >> "$app_fixture/passwall-node-observation-history.tsv"
  fi
  for i in "${!files[@]}"; do
    name=${files[i]}
    if [[ $selected_base == "$accepted_base" ]]; then
      mkdir -p "$app_fixture/tools"
      cp "$work/accepted/$name" "$app_fixture/$name"
      chmod 751 "$app_fixture/$name"
    elif (( i < 2 )); then
      printf '#!/bin/sh\n# fixture baseline %s\n' "$name" > "$app_fixture/$name"
      chmod 751 "$app_fixture/$name"
    fi
    cp "$repo/$name" "$stage/release/$name"
    if [[ $selected_base == "$accepted_base" ]]; then
      printf '\n# fixture upgrade %s\n' "$name" >> "$stage/release/$name"
    fi
    if [[ $name == cf-dns-speedup.sh ]]; then
      case $case_name in
        diag_error) printf '#!/bin/sh\nexit 28\n' > "$stage/release/$name";;
        diag_bad) printf '#!/bin/sh\nprintf "broken diagnostic\\n"\n' > "$stage/release/$name";;
        foreign) printf '#!/bin/sh\nprintf "external\\n" > "$APP_DIR/router-candidate-gate.sh"\nexit 1\n' > "$stage/release/$name";;
      esac
    fi
    sha=$(file_sha "$app_fixture/$name")
    printf '%s\t%s\t%s\n' "$name" "$sha" "$(file_sha "$stage/release/$name")" >> "$stage/manifest.tsv"
  done
}

if [[ $accepted_base == "$current_base" && $# == 0 ]]; then
  selected_base=$current_base
  for case_name in retention_ok retention_http retention_drift retention_wrong retention_default; do
    prepare
    git -C "$repo" --no-replace-objects cat-file blob "$retention_base:sidecar-auto-sync.sh" > "$stage/release/sidecar-auto-sync.sh"
    [[ $(file_sha "$stage/release/sidecar-auto-sync.sh") == "$retention_sha" ]]
    selector="$current_base:retention"
    case $case_name in
      retention_drift) echo changed >>"$app_fixture/${files[0]}";;
      retention_wrong) echo changed >>"$stage/release/sidecar-auto-sync.sh";;
      retention_default) selector=$current_base;;
    esac
    printf 'sidecar-auto-sync.sh\t%s\t%s\n' "$sync_sha" "$(file_sha "$stage/release/sidecar-auto-sync.sh")" >"$stage/manifest.tsv"
    rc=0
    bash -c 'source "$1"; shift; release "$@"' _ "$driver" \
      "$stage" "$commit" "$fixture" "$selector" >"$fixture/result" 2>&1 || rc=$?
    if [[ $case_name == retention_ok ]]; then
      if ((rc)); then cat "$fixture/result"; exit 1; fi
      grep -Fxq "VM36_RELEASE=PASS commit=$commit" "$fixture/result"
      cmp "$app_fixture/sidecar-auto-sync.sh" "$stage/release/sidecar-auto-sync.sh"
      cmp "$work/production-sync" "$fixture"/root/openwrt-backup/vm36-release-*/sidecar-auto-sync.sh
    else
      ((rc != 0))
      cmp "$work/production-sync" "$app_fixture/sidecar-auto-sync.sh"
      if [[ $case_name == retention_http ]]; then grep -Fxq rollback=verified "$fixture/result"; fi
    fi
    for name in "${files[@]}"; do
      [[ $case_name == retention_drift && $name == "${files[0]}" ]] || cmp "$work/accepted/$name" "$app_fixture/$name"
    done
  done
  echo 'retention release: single script, HTTP rollback, drift, wrong target and default rejection passed'
fi

for case_name in success same_probe empty_history empty_pool missing_history malformed_history preexisting wrong_old wrong_sync symlink lock fake install term diag_error diag_bad cron http sync_drift foreign \
    upgrade upgrade_old_{0,1,2} upgrade_manifest_{0,1,2} upgrade_payload_{0,1,2} \
    upgrade_missing_probe upgrade_already_new upgrade_sync_before upgrade_sync_after unknown_base; do
  if [[ $sync_sha == "$retention_sha" && $case_name != upgrade* ]]; then continue; fi
  selected_base=$legacy_base
  case $case_name in upgrade*) selected_base=$accepted_base;; unknown_base) selected_base=$commit;; esac
  prepare
  case $case_name in
    upgrade_old_*) echo changed >> "$app_fixture/${files[${case_name##*_}]}";;
    upgrade_payload_*) echo changed >> "$stage/release/${files[${case_name##*_}]}";;
    upgrade_manifest_*)
      # A matching manifest and installed drift must still fail the independent release pin.
      i=${case_name##*_}
      echo changed >> "$app_fixture/${files[i]}"
      sed -i "s/${accepted_old[i]}/$(file_sha "$app_fixture/${files[i]}")/" "$stage/manifest.tsv";;
    upgrade_missing_probe) rm "$app_fixture/${files[2]}";;
    upgrade_already_new) cp "$stage/release/${files[2]}" "$app_fixture/${files[2]}";;
    same_probe|preexisting|symlink)
      mkdir "$app_fixture/tools"
      case $case_name in
        same_probe) cp "$stage/release/${files[2]}" "$app_fixture/${files[2]}"; chmod 751 "$app_fixture/${files[2]}";;
        preexisting) echo unrelated > "$app_fixture/${files[2]}";;
        symlink) ln -s /nonexistent "$app_fixture/${files[2]}";;
      esac;;
    wrong_old) echo changed >> "$app_fixture/${files[1]}";;
    wrong_sync|upgrade_sync_before) echo changed >> "$app_fixture/sidecar-auto-sync.sh";;
    missing_history) rm "$app_fixture/passwall-node-observation-history.tsv";;
    malformed_history) : > "$app_fixture/passwall-node-observation-history.tsv";;
    lock) exec {holder}>>"$fixture/tmp/${lock_names[2]}"; "$REAL_FLOCK" -n "$holder";;
  esac
  # Save only synthetic script content and mode for independent comparison.
  for i in "${!files[@]}"; do
    path="$app_fixture/${files[i]}"
    if [[ -f $path && ! -L $path ]]; then cp -p "$path" "$fixture/prior-$i"; fi
  done
  rc=0
  selector=()
  [[ $selected_base == "$legacy_base" ]] || selector+=("$selected_base")
  bash -c 'source "$1"; shift; release "$@"' _ "$driver" \
    "$stage" "$commit" "$fixture" "${selector[@]}" > "$fixture/result" 2>&1 || rc=$?
  if [[ $case_name == lock ]]; then exec {holder}>&-; fi
  case $case_name in
    success|same_probe|empty_history|empty_pool|upgrade)
      if (( rc != 0 )); then cat "$fixture/result"; exit 1; fi
      grep -Fxq "VM36_RELEASE=PASS commit=$commit" "$fixture/result"
      pool=1; history=1
      [[ $case_name != empty_pool ]] || pool=0
      [[ $case_name != empty_history ]] || history=0
      grep -Fxq "stable_audit=pass occupancy_known=1 pool_rows=$pool history_ips=$history qualified=0 final=0" "$fixture/result"
      for phase in before after; do grep -Fxq "production_sync_${phase}_sha256=$sync_sha" "$fixture/result"; done
      for name in "${files[@]}"; do cmp "$app_fixture/$name" "$stage/release/$name"; done
      backup=( "$fixture"/root/openwrt-backup/vm36-release-* )
      for i in "${!files[@]}"; do
        if [[ -f $fixture/prior-$i ]]; then cmp "$fixture/prior-$i" "${backup[0]}/${files[i]}"; fi
      done
      if [[ $case_name == upgrade ]]; then cmp "$stage/manifest.tsv" "${backup[0]}/manifest.tsv"; fi
      n=3; [[ $case_name != same_probe && $case_name != upgrade ]] || n=4
      [[ $(find "${backup[0]}" -type f | wc -l) -eq $n ]]
      ;;
    *)
      [[ $rc != 0 ]] || { echo "unexpected success: $case_name"; exit 1; }
      case $case_name in
        upgrade_sync_after) grep -Fxq 'rollback=verified' "$fixture/result";;
        upgrade*|unknown_base) [[ ! -e $fixture/root/openwrt-backup ]];;
        preexisting|symlink|wrong_old|wrong_sync|missing_history|lock|fake) [[ ! -e $fixture/root/openwrt-backup ]];;
        foreign) [[ $rc == 90 ]]; grep -Fxq 'rollback_conflict=router-candidate-gate.sh' "$fixture/result";;
        *) grep -Fxq 'rollback=verified' "$fixture/result" || { cat "$fixture/result"; exit 1; };;
      esac
      for i in "${!files[@]}"; do
        path="$app_fixture/${files[i]}"
        if [[ $case_name == foreign && $i == 1 ]]; then [[ $(cat "$path") == external ]]; continue; fi
        if [[ $case_name == symlink && $i == 2 ]]; then [[ $(readlink "$path") == /nonexistent ]]; continue; fi
        if [[ -f $fixture/prior-$i ]]; then
          cmp "$fixture/prior-$i" "$path"
          [[ $(stat -c %a "$path") == "$(stat -c %a "$fixture/prior-$i")" ]]
        else
          [[ ! -e $path && ! -L $path ]]
        fi
      done
      ;;
  esac
  case $case_name in
    wrong_sync|upgrade_sync_before) ;;
    sync_drift|upgrade_sync_after)
      grep -Fq 'failure_step=after_production_sync_sha' "$fixture/result"
      [[ $(tail -n 1 "$app_fixture/sidecar-auto-sync.sh") == '# concurrent change' ]];;
    *) cmp "$work/production-sync" "$app_fixture/sidecar-auto-sync.sh";;
  esac
  for name in "${lock_names[@]}"; do "$REAL_FLOCK" -n "$fixture/tmp/$name" -c true; done
  [[ -z $(find "$app_fixture" -name '.cfip-release.*') ]]
  printf 'PASS %s (rc=%d)\n' "$case_name" "$rc"
done
