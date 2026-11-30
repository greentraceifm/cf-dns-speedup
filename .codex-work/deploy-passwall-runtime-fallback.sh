set -eu
umask 077

app=/root/cf-dns-speedup
old_sha=__OLD_SHA__
new_sha=__NEW_SHA__
stage=/tmp/cfip-passwall-runtime-fallback-stage
backup=""
installed=0
verified=0

cleanup() {
  rm -rf "$stage"
}

rollback() {
  rc=$?
  if [ "$rc" -ne 0 ] && [ "$installed" -eq 1 ] && [ -n "$backup" ]; then
    cp -p "$backup/cf-dns-speedup.sh" "$app/cf-dns-speedup.sh"
    chmod 700 "$app/cf-dns-speedup.sh"
    echo "VM36_RUNTIME_FALLBACK_ROLLBACK=$backup" >&2
  fi
  cleanup
  exit "$rc"
}
trap rollback EXIT INT TERM

test -d "$app"
test "$(sha256sum "$app/cf-dns-speedup.sh" | awk '{print $1}')" = "$old_sha"

for lock in /tmp/cfip-sidecar-auto-sync.lock /tmp/cfip-candidate-gate.lock /tmp/cf-dns-speedup.lock /tmp/cf-dns-speedup-passwall-node-observe.lock; do
  if [ -e "$lock" ]; then
    flock -n "$lock" -c true
  fi
done

before_tcp=$(uci -q get passwall.@global[0].tcp_node 2>/dev/null || true)
before_xray=$(ps w | awk '/[x]ray run -c \/tmp\/etc\/passwall\/acl\/default\/global.json/ {print $1; exit}')
before_cron=$(crontab -l 2>/dev/null || true)
for port in 1070 1041 11400 15353; do
  netstat -lnptu 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"
done

stamp=$(date +%Y%m%d-%H%M%S)
backup="/root/openwrt-backup/cfip-passwall-runtime-fallback-$stamp"
mkdir -p "$backup"
chmod 700 "$backup"
cp -p "$app/cf-dns-speedup.sh" "$backup/cf-dns-speedup.sh"
chmod 600 "$backup/cf-dns-speedup.sh"
printf '%s  %s\n' "$old_sha" cf-dns-speedup.sh >"$backup/SHA256SUMS"
sha256sum -c "$backup/SHA256SUMS" >/dev/null
echo "VM36_RUNTIME_FALLBACK_STEP=backup_ok"

rm -rf "$stage"
mkdir -p "$stage"
chmod 700 "$stage"
printf '%s' '__SCRIPT_B64__' | base64 -d | gzip -dc >"$stage/cf-dns-speedup.sh"
chmod 700 "$stage/cf-dns-speedup.sh"
test "$(sha256sum "$stage/cf-dns-speedup.sh" | awk '{print $1}')" = "$new_sha"
bash -n "$stage/cf-dns-speedup.sh"
echo "VM36_RUNTIME_FALLBACK_STEP=stage_ok"

cp -p "$stage/cf-dns-speedup.sh" "$app/cf-dns-speedup.sh.new"
chmod 700 "$app/cf-dns-speedup.sh.new"
mv -f "$app/cf-dns-speedup.sh.new" "$app/cf-dns-speedup.sh"
installed=1
test "$(sha256sum "$app/cf-dns-speedup.sh" | awk '{print $1}')" = "$new_sha"
bash -n "$app/cf-dns-speedup.sh"
echo "VM36_RUNTIME_FALLBACK_STEP=installed"

check="$stage/passwall-node-check.out"
if ! (cd "$app" && ./cf-dns-speedup.sh passwall-node-check) >"$check" 2>&1; then
  cat "$check"
  exit 1
fi
cat "$check"
grep -Eq '^runtime_fallback[[:space:]]+runtime[[:space:]]+auto\.greentraceifm\.top[[:space:]]+unknown' "$app/passwall-node-benchmark.latest.tsv"

after_tcp=$(uci -q get passwall.@global[0].tcp_node 2>/dev/null || true)
after_xray=$(ps w | awk '/[x]ray run -c \/tmp\/etc\/passwall\/acl\/default\/global.json/ {print $1; exit}')
after_cron=$(crontab -l 2>/dev/null || true)
test "$before_tcp" = "$after_tcp"
test "$before_xray" = "$after_xray"
test "$before_cron" = "$after_cron"
for port in 1070 1041 11400 15353; do
  netstat -lnptu 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"
done

verified=1
trap - EXIT INT TERM
printf 'VM36_RUNTIME_FALLBACK=PASS\n'
printf 'VM36_RUNTIME_FALLBACK_BACKUP=%s\n' "$backup"
printf 'VM36_RUNTIME_FALLBACK_SHA=%s\n' "$new_sha"
printf 'VM36_PASSWALL_RESTART=0\nVM36_DNS_CHANGED=0\nVM36_CRON_CHANGED=0\nVM36_CLOUDFLARE_WRITE=0\n'
printf 'PASSWALL_NODE_REPORT_BEGIN\n'
cat "$app/passwall-node-benchmark.latest.tsv"
printf 'PASSWALL_NODE_REPORT_END\n'
