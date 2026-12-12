#!/usr/bin/env bash
# Private bridge for the offline replay. Input TSVs are observations, never
# caller-supplied champion/qualification rows. All derived files live in mktemp.
set -Eeuo pipefail
umask 077
[[ $# == 7 ]] || exit 2
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
exec env -i PATH="$PATH" TMPDIR="${TMPDIR:-/tmp}" TZ=UTC0 LC_ALL=C bash -s -- "$root" "$@" <<'REPLAY'
set -Eeuo pipefail
umask 077
root=$1
shift
observations=$1 real=$2 slots=$3 target=$4 epoch=$5
[[ $epoch =~ ^[1-9][0-9]*$ ]] || exit 2
APP_DIR=$(mktemp -d)
trap 'rm -rf -- "$APP_DIR"' EXIT

# Use the same source-only boundary as the repository regression harness.
[[ $(tail -n 1 "$root/cf-dns-speedup.sh") == 'main "$@"' ]] || exit 2
source <(sed '$d' "$root/cf-dns-speedup.sh")
source "$root/lib/champion-pool.sh"
date() {
  case "$*" in
    '+%s') printf '%s\n' "$epoch" ;;
    '+%F %T') command date -u -d "@$epoch" '+%F %T' ;;
    *) command date "$@" ;;
  esac
}
CFST_CHAMPION_POOL=1
CFST_CHAMPION_POOL_SIZE=10
OBSERVATION_HISTORY_FILE=$observations
PASSWALL_NODE_HISTORY_FILE=$real
CFST_PASSWALL_REAL_PATH_ID=$6
CFST_PASSWALL_REAL_PROFILE_SHA256=$7
CF_RECORD_NAMES=$(awk -F '\t' 'NR>1 {print $1}' "$slots" | paste -sd ' ' -)

# The champion builder also admits observation-only candidates. Its stability
# input needs a header even when no independent stability scan was supplied.
printf 'ip\tlatency_ms\tcfst_speed_mbps\tmin_speed_mbps\tavg_speed_mbps\tok_rounds\tsource\n' > "$STABILITY_RESULT_FILE"
update_champion_pool >&2
passwall_stable_repair_evaluate rows "$target" "$slots" "$APP_DIR/summary" > "$APP_DIR/qualified"
cat "$APP_DIR/summary" "$APP_DIR/qualified"
REPLAY
