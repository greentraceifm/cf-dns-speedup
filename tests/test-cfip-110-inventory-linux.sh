#!/bin/bash
set -Eeuo pipefail
[[ -f /.dockerenv && $(hostname -s) == ollama-server && -f /fixture/v1.sh ]]
root=$(cd "$(dirname "$0")/.." && pwd)
app=/opt/cfip-sidecar
cfg=/etc/cfip-sidecar/sidecar.env
flag=/etc/cfip-sidecar/inventory-shadow.enabled
dir=/var/lib/cfip-sidecar/observations
call() {
  runuser -u ollama -- env "SSH_ORIGINAL_COMMAND=cfip-root-maintenance-v1 $1" \
    sudo -n /usr/local/sbin/cfip-root-maintenance-v1
}
reject() {
  if call "$1" >/fixture/output 2>/fixture/error; then exit 1; fi
  [[ ! -s /fixture/output ]]
  grep -Fq "$2" /fixture/error || { cat /fixture/error >&2; exit 1; }
}
reject 'read-inventory extra' unsupported_command
reject enable-inventory inventory_missing
install -m 0755 "$root/sidecar/cfip_inventory.py" "$app/"
for setting in SIDECAR_INVENTORY_SHADOW=0 SIDECAR_RESERVE_ENABLED=0 SIDECAR_DATA_DIR=/tmp; do
  printf '%s\n' SIDECAR_RESERVE_ENABLED=1 "$setting" >"$cfg"
  reject enable-inventory inventory_config_override
done
echo SIDECAR_RESERVE_ENABLED=1 >"$cfg"
ln -s "$cfg" "$flag"
reject enable-inventory inventory_flag_conflict
reject disable-inventory inventory_flag_conflict
unlink "$flag"
exec 7>>/run/cfip-sidecar/sidecar.lock
flock -x 7
reject enable-inventory sidecar_busy
reject read-inventory sidecar_busy
flock -u 7
reject read-inventory inventory_disabled
for i in 1 2; do call enable-inventory | grep -Fx CFIP_INVENTORY_FLAG=enabled; done
[[ $(stat -c %u:%g:%a:%s "$flag") == 0:0:600:0 ]]
mkdir -p "$dir"
reject read-inventory 'inventory unavailable'
now=$(date +%s)
cycle=$(date -d "@$now" +%Y%m%d-%H%M%S)
touch "$dir/sidecar-observation-$cycle.tsv"
printf 'observed_at\tcandidate_ip\tdirect_MBps\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\n' >/fixture/rows
printf '%s\t172.67.74.75\t6\t4\t4\t4\t4\t200\t200\t20971520\t20971520\tobservation\n' \
  "$(date -d "@$now" '+%Y-%m-%d %H:%M:%S')" >>/fixture/rows
python3 -I -B "$app/cfip_inventory.py" /fixture/rows "$dir/inventory-$cycle.json" \
  --cycle "$cycle" --formal /fixture/rows --reserve /fixture/rows
flock -s 7
call read-inventory | cmp - "$dir/delivery-$cycle.json"
reject disable-inventory sidecar_busy
exec 7>&-
echo corrupt >>"$dir/delivery-$cycle.json"
reject read-inventory 'inventory unavailable'
rm "$app/cfip_inventory.py"
for i in 1 2; do call disable-inventory | grep -Fx CFIP_INVENTORY_FLAG=absent; done
[[ ! -e $flag ]]
echo 'cfip-110-inventory-linux: PASS'
