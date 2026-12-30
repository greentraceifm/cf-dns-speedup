#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

files=(cf-dns-speedup.sh router-candidate-gate.sh tools/vm36-paired-probe.sh)
legacy_base=e074e4bf7ea2e15187a384f79078b4caa0c0e7b1
accepted_base=6234e8782ae3b7cd637bd66e7c71c3f929e90c5e
accepted_old=(
  7c7c077d0410ee0bfbcc59e81ffab285582cba52b46bfea4e123c291447e094b
  fac40e6cfb99bbbc85758fab14a2e115cc9f5e685be063de27f4527cb98b92c4
  aac6a3454d13e53c122d206254ce46d49e81658bcf3f8b9acfebf0b67a10d348
)
current_base=ad9de7372bafd3c23d5ea2a7713a4e73ac26439f
retention_base=a995a090ef4b07cb023c7577d3d8384e5119aca1
reserve_base=b0bd0e6747d47408995971c6b4bcbda0905f3cb0
health_base=8ce08275080a5c357be8470c00f02931a8e91484
health_main_sha=94add91b7a5de8b745e0d18958475eae371f88f90fa5dbd40a94d3ef2f5b8bb3
reserve_main_sha=4aef6d4f625d795d8644dc8793a9f6c2bcd6dab24d1629e3dbee2214cea2364f
current_old=(
  190254b1af021fc0c888042f76154e91fa8381960a42842e454d47e937edacc3
  fac40e6cfb99bbbc85758fab14a2e115cc9f5e685be063de27f4527cb98b92c4
  aac6a3454d13e53c122d206254ce46d49e81658bcf3f8b9acfebf0b67a10d348
)
sync_sha=dbc5ef6f5b4fbb447fef5d6ea5df0f697eaad0ee7eb47c99e152b5e1b109842e
retention_sha=d25b045a2916b005d6ace96248ff66067ed5ebc840ee69a411616c1afe96024b
lock_names=(cfip-sidecar-auto-sync.lock cfip-candidate-gate.lock cf-dns-speedup.lock cf-dns-speedup-passwall-node-observe.lock)

file_sha() {
  local result
  [[ ! -L $1 ]] || return 1
  if [[ ! -e $1 ]]; then printf 'absent\n'; return 0; fi
  [[ -f $1 ]] || return 1
  result=$(sha256sum < "$1") || return 1
  printf '%s\n' "${result%% *}"
}

contend() (
  exec {probe}>>"$1" || exit 2
  flock -n "$probe"
)

verify_held() {
  local i path rc
  for i in "${!fds[@]}"; do
    path="$locks/${lock_names[i]}"
    [[ ! -L $path && -f $path && /proc/self/fd/${fds[i]} -ef $path ]] || return 1
    if contend "$path"; then return 1; else rc=$?; fi
    [[ $rc == 1 ]] || return 1
  done
}

snapshot() {
  local phase=$1 name path config sha code host route phase_dir i
  local -a opts
  phase_dir="$stage/$phase"
  mkdir "$phase_dir"
  step="${phase}_production_sync_sha"
  sha=$(file_sha "$app/sidecar-auto-sync.sh")
  printf 'production_sync_%s_sha256=%s\n' "$phase" "$sha"
  [[ -x $app/sidecar-auto-sync.sh ]]
  if [[ $baseline == "$current_base:retention" ]]; then
    if [[ $phase == before ]]; then [[ $sha == "$sync_sha" ]]; else [[ $sha == "$retention_sha" ]]; fi
    for i in "${!current_old[@]}"; do
      [[ $(file_sha "$app/${protected_scripts[i]}") == "${current_old[i]}" && -x $app/${protected_scripts[i]} ]]
    done
  else
    [[ $sha == "$sync_sha" ]]
  fi
  step="${phase}_cron"
  pidof crond | tr ' ' '\n' | sort -n > "$phase_dir/crond"
  [[ -s $phase_dir/crond ]]
  crontab -l | awk '
    /^[^#].*sidecar-auto-sync[.]sh/ {
      count++
      if ($0 != "35 4 * * * timeout 1800 /root/cf-dns-speedup/sidecar-auto-sync.sh run >> /root/cf-dns-speedup/sidecar-auto-sync.log 2>&1") bad=1
    }
    { print }
    END {exit (bad || count != 1)}
  ' | sha256sum > "$phase_dir/cron"
  step="${phase}_runtime"
  pidof xray | tr ' ' '\n' | sort -n > "$phase_dir/xray"
  [[ -s $phase_dir/xray ]]
  netstat -lnptu | awk '
    FILENAME==ARGV[1] {pids[$1]=1; next}
    $1=="tcp" || $1=="udp" {
      p=$4; sub(/^.*:/,"",p)
      if (p!=1070 && p!=1041 && p!=11400 && p!=15353) next
      owner=$NF; split(owner,a,"/")
      if (a[1] !~ /^[1-9][0-9]*$/ ||
          ((p==1070 || p==1041) && (a[2]!="xray" || !(a[1] in pids))) ||
          (p==11400 && a[2] !~ /^dnsmasq/) || (p==15353 && a[2]!="chinadns-ng")) bad=1
      if ($1=="tcp" && (p!=1070 || $4=="127.0.0.1:1070")) tcp[p]=1
      print $1,$4,owner
    }
    END {exit (bad || !tcp[1070] || !tcp[1041] || !tcp[11400] || !tcp[15353])}
  ' "$phase_dir/xray" - | LC_ALL=C sort > "$phase_dir/listeners"
  step="${phase}_protected_files"
  for config in "$sysroot/etc/config/passwall" "$sysroot/tmp/etc/passwall/acl/default/global.json" \
    "$app/config.env" "$app/sidecar-auto-sync.env" "$app/sidecar-auto-sync.latest.tsv" "$app/sidecar-auto-sync-history.tsv" \
    "$app/passwall-node-observation-history.tsv" "$app/champion-pool.tsv"; do
    sha=$(file_sha "$config")
    [[ $sha != absent ]]
    printf '%s\n' "$sha" >> "$phase_dir/protected"
  done
  for name in auto auto1 auto2 auto3 auto4; do
    step="${phase}_dns_${name}_query"
    nslookup -type=A "$name.greentraceifm.top" 127.0.0.1 > "$phase_dir/dns-answer"
    step="${phase}_dns_${name}_answer"
    awk -v name="$name.greentraceifm.top" '
      $1=="Name:" {answer=($2==name); next}
      answer && /^Address([[:space:]][0-9]+)?:/ {
        sub(/^Address([[:space:]][0-9]+)?:[[:space:]]*/, "")
        ip=$1; if (split(ip,a,/[.]/)!=4) next
        for(i=1;i<=4;i++) if(a[i] !~ /^[0-9]+$/ || a[i]+0>255) exit 1
        print name,ip; count++
      }
      END {if(count!=1) exit 1}
    ' "$phase_dir/dns-answer" >> "$phase_dir/dns"
  done
  step="${phase}_http"
  for route in default socks; do
    opts=(--noproxy '*')
    [[ $route != socks ]] || opts=(--noproxy '' --socks5-hostname 127.0.0.1:1070)
    for host in www.google.com www.youtube.com; do
      code=$(curl -q -4 -sS "${opts[@]}" --connect-timeout 6 --max-time 12 -o /dev/null \
        -w '%{http_code}' "https://$host/generate_204")
      [[ $code == 204 ]]
    done
  done
  if [[ $phase != before ]]; then
    for path in cron crond xray listeners protected dns; do
      step="${phase}_compare_$path"
      cmp -s "$stage/before/$path" "$phase_dir/$path"
    done
  fi
  printf 'runtime=%s cron=0435 xray=pass listeners=1070,1041,11400,15353 dns_slots=5 http_204=4\n' "$phase"
}

stable_audit() {
  local pool_rows history_rows
  step=stable_pool_input
  pool_rows=$(input_rows pool "$app/champion-pool.tsv")
  step=stable_history_input
  history_rows=$(input_rows history "$app/passwall-node-observation-history.tsv")
  step=stable_consumer_busybox
  # Any attempt to change permissions during the audit is a release failure.
  mkdir "$stage/audit-bin"
  printf '%s\n' '#!/bin/sh' 'exec busybox awk "$@"' > "$stage/audit-bin/awk"
  printf '%s\n' '#!/bin/sh' 'exit 97' > "$stage/audit-bin/chmod"
  chmod 700 "$stage/audit-bin/"*
  # Do not relay raw diagnostics or stderr. Unexpected output, including an awk error, fails the audit.
  APP_DIR="$app" CONFIG_FILE="$app/config.env" LOG_FILE="$stage/audit.log" \
    PATH="$stage/audit-bin:$PATH" timeout 180 bash "$app/cf-dns-speedup.sh" passwall-stable-pool-audit 2>&1 |
    busybox awk -F '\t' -v pool="$pool_rows" -v history="$history_rows" '
      NR==1 {
        n=split($0,fields,";")
        for(i=1;i<=n;i++) {
          if(split(fields[i],kv,"=")!=2 || kv[2] !~ /^[0-9]+$/ || kv[1] in v) bad=1
          v[kv[1]]=kv[2]+0
        }
        next
      }
      NR==2 {if($0!="resolved_ip\tlatest_observed_at\tlatest_observed_epoch\tage_seconds\tspeed_MBps\thttp\tstatus\treason") bad=1; next}
      {if(NF!=8 || $8 !~ /^[a-z][a-z_0-9]*$/ || seen[$1]++) bad=1; rows++; qualified+=($8=="qualified")}
      END {
        if(bad || NR<2 || !("final" in v) || !("real_qualified" in v) || !("pool_rows" in v) ||
           !("real_history_ips" in v) || pool!=v["pool_rows"] ||
           ((!history)!=(rows==0)) || (!history && v["real_no_history"]!=1) ||
           v["occupancy_known"]!=1 || rows!=v["real_history_ips"] || qualified!=v["real_qualified"] ||
           v["final"]>qualified) exit 1
        printf "stable_audit=pass occupancy_known=1 pool_rows=%d history_ips=%d qualified=%d final=%d\n",v["pool_rows"],rows,qualified,v["final"]
      }'
}

input_rows() {
  [[ -f $2 && -r $2 && ! -L $2 ]] || return 1
  busybox awk -F '\t' -v kind="$1" '
    BEGIN {
      pool="ip best_min_speed best_avg_speed recent_min_speed fail_count first_seen last_seen source health_status stable_score recent_low_count pool_type lifecycle_state lifecycle_reason observation_count consecutive_passes consecutive_lows promotion_ready"
      legacy="observed_at section remarks address port bytes total_s speed_bps speed_MBps http status resolved_ip"
      full=legacy " path_mode peer_source peer_ip connection_id peer_connection_id path_id config_fingerprint expected_bytes curl_exit expires_epoch task_id"
      gsub(/ /,"\t",pool); gsub(/ /,"\t",legacy); gsub(/ /,"\t",full)
    }
    NR==1 {valid=(kind=="pool" ? $0==pool : ($0==legacy || $0==full)); next}
    $1!="" {rows++}
    END {if(!valid) exit 1; print rows+0}
  ' "$2"
}

rollback_file() {
  local i=$1 path="$app/${files[$1]}" tmp="${temps[$1]}" sha leaf
  leaf=${path##*/}
  sha=$(file_sha "$path") || return 1
  # The journal is armed before rename. A signal can arrive on either side of mv.
  if [[ ! $path -ef $tmp/owner ]]; then
    [[ -f $tmp/$leaf && $sha == "${prior[i]}" ]] || return 1
    return 0
  fi
  [[ $sha == "${new[i]}" ]] || return 1
  if [[ ${prior[i]} == absent ]]; then
    rm -- "$path" || return 1
  else
    cp -p -- "$backup/${files[i]}" "$tmp/$leaf" &&
      [[ $(file_sha "$tmp/$leaf") == "${prior[i]}" ]] &&
      mv -f "$tmp/$leaf" "${path%/*}/" || return 1
  fi
  [[ $(file_sha "$path") == "${prior[i]}" ]]
}

finish_release() {
  local rc=$? i fd path failed=0
  trap - EXIT
  trap '' HUP INT TERM
  set +e
  if (( rc != 0 )); then
    printf 'failure_step=%s rc=%d\n' "$step" "$rc" >&2
    if ((${#armed[@]})); then
      if verify_held; then
        for ((i=${#armed[@]}-1; i>=0; --i)); do
          rollback_file "${armed[i]}" || { printf 'rollback_conflict=%s\n' "${files[armed[i]]}" >&2; failed=1; }
        done
      else
        failed=1
      fi
    fi
  fi
  for path in "${temps[@]}"; do rm -rf -- "$path" || failed=1; done
  if (( rc != 0 && made_tools )); then rmdir "$app/tools" || failed=1; fi
  if (( rc != 0 && ${#armed[@]} )); then
    if (( failed )); then echo 'rollback=INCOMPLETE' >&2; else echo 'rollback=verified' >&2; fi
  fi
  for fd in "${fds[@]}"; do exec {fd}>&-; done
  # Once descriptors close, a scheduled job can legitimately acquire its lock.
  for i in "${!fds[@]}"; do
    contend "$locks/${lock_names[i]}" || { echo "post_release_unavailable=${lock_names[i]}" >&2; failed=1; }
  done
  (( failed == 0 )) || exit 90
  if (( rc == 0 )); then
    echo 'locks=released_and_probed count=4'
    echo "VM36_RELEASE=PASS commit=$commit"
  fi
  exit "$rc"
}

release() (
  local stage=$1 commit=$2 sysroot=$3 baseline=${4-$legacy_base}
  local app="$sysroot/root/cf-dns-speedup" locks="$sysroot/tmp" archives="$sysroot/root/openwrt-backup"
  local step=manifest backup='' made_tools=0 i fd name old_sha new_sha extra path dir actual tmp leaf
  local -a old=() new=() prior=() temps=() armed=() fds=()
  [[ $commit =~ ^[0-9a-f]{40}$ && -d $app && ! -L $app && ! -L $app/tools ]]
  local -a pins=() protected_scripts=("${files[@]}")
  case $baseline in
    "$legacy_base") ;;
    "$accepted_base") pins=("${accepted_old[@]}");;
    "$current_base") pins=("${current_old[@]}");;
    "$retention_base") pins=("${current_old[@]}"); sync_sha=$retention_sha;;
    "$reserve_base") pins=("$reserve_main_sha" "${current_old[@]:1}"); sync_sha=$retention_sha;;
    "$health_base") pins=("$health_main_sha" "${current_old[@]:1}"); sync_sha=$retention_sha;;
    "$current_base:retention")
      files=(sidecar-auto-sync.sh)
      pins=("$sync_sha")
      ;;
    *) return 1;;
  esac
  [[ ! -e $app/tools || -d $app/tools ]]
  trap finish_release EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  while IFS=$'\t' read -r name old_sha new_sha extra; do
    i=${#old[@]}
    [[ $name == "${files[i]:-INVALID}" && $new_sha =~ ^[0-9a-f]{64}$ && -z $extra ]]
    [[ $baseline != "$current_base:retention" || $new_sha == "$retention_sha" ]]
    if [[ $baseline != "$legacy_base" ]]; then
      [[ $old_sha == "${pins[i]}" ]]
    elif [[ $name == tools/vm36-paired-probe.sh ]]; then
      [[ $old_sha == absent ]]
    else
      [[ $old_sha =~ ^[0-9a-f]{64}$ ]]
    fi
    old+=("$old_sha")
    new+=("$new_sha")
    [[ $(file_sha "$stage/release/$name") == "$new_sha" ]]
    bash -n "$stage/release/$name"
  done < "$stage/manifest.tsv"
  [[ ${#old[@]} == "${#files[@]}" ]]
  for name in "${lock_names[@]}"; do
    step="lock_$name"
    path="$locks/$name"
    [[ ! -L $path && ( ! -e $path || -f $path ) ]]
    exec {fd}>>"$path"
    flock -n "$fd"
    fds+=("$fd")
  done
  verify_held
  echo 'locks=held_and_contended count=4'
  for i in "${!files[@]}"; do
    name=${files[i]}
    step="baseline_$name"
    actual=$(file_sha "$app/$name")
    [[ $actual == "${old[i]}" || ( $baseline == "$legacy_base" && ${old[i]} == absent && $actual == "${new[i]}" ) ]]
    [[ $actual == absent || -x $app/$name ]]
    prior+=("$actual")
  done
  snapshot before
  step=backup
  [[ ! -L $archives ]]
  mkdir -p "$archives"
  backup=$(mktemp -d "$archives/vm36-release-${commit:0:12}.XXXXXXXX")
  mkdir "$backup/tools"
  for i in "${!files[@]}"; do
    name=${files[i]}
    if [[ ${prior[i]} != absent ]]; then
      cp -p -- "$app/$name" "$backup/$name"
      [[ $(file_sha "$backup/$name") == "${prior[i]}" ]]
    fi
    printf '%s\t%s\t%s\n' "$name" "${prior[i]}" "${new[i]}" >> "$backup/manifest.tsv"
  done
  printf 'backup=%s\n' "$backup"
  if [[ ! -d $app/tools ]]; then
    mkdir "$app/tools"
    made_tools=1
  fi
  for i in "${!files[@]}"; do
    name=${files[i]}
    step="install_$name"
    path="$app/$name"
    [[ ! -L $app/tools && $(file_sha "$path") == "${prior[i]}" ]]
    [[ ${prior[i]} != "${new[i]}" ]] || continue
    dir=${path%/*}
    tmp=$(mktemp -d "$dir/.cfip-release.XXXXXXXX")
    temps[i]=$tmp
    leaf=${name##*/}
    cp -- "$stage/release/$name" "$tmp/$leaf"
    chmod 700 "$tmp/$leaf"
    [[ $(file_sha "$tmp/$leaf") == "${new[i]}" ]]
    ln "$tmp/$leaf" "$tmp/owner"
    verify_held
    [[ $(file_sha "$path") == "${prior[i]}" ]]
    armed+=("$i")
    # Address the fixed parent directory with the final basename. The absent case
    # uses link(2) so a concurrent creation can never be overwritten by rename.
    if [[ ${prior[i]} == absent ]]; then
      ln "$tmp/$leaf" "$dir/"
    else
      mv -f "$tmp/$leaf" "$dir/"
    fi
    [[ $path -ef $tmp/owner && $(file_sha "$path") == "${new[i]}" ]]
  done
  step=stable_consumer_busybox
  stable_audit
  snapshot after
  step=final_files_and_locks
  verify_held
  for i in "${!files[@]}"; do
    [[ $(file_sha "$app/${files[i]}") == "${new[i]}" && -x $app/${files[i]} ]]
    printf 'installed=%s sha256=%s\n' "${files[i]}" "${new[i]}"
  done
  return 0
)

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  [[ ( $# == 2 || $# == 3 ) && $EUID == 0 && $1 == /tmp/cfip-release.* ]]
  release "$1" "$2" '' "${3-$legacy_base}"
fi
