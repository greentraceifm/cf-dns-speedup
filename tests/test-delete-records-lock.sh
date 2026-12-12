#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
if [[ ${CFIP_REQUIRE_REAL_FLOCK:-0} != 1 ]] && ! command -v flock >/dev/null; then
  echo "skip - delete-records lock test requires flock"
  exit 0
fi
. "$ROOT/tests/assert-real-flock.sh"
assert_real_flock

work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
export APP_DIR="$work/app" CONFIG_FILE="$work/app/config.env"
export LOCK_DIR="$work/main.lock" CFIP_AUTO_SYNC_LOCK_FILE="$work/sync.lock"
export CFIP_CANDIDATE_GATE_LOCK="$work/gate.lock" CFST_PASSWALL_NODE_OBSERVE_LOCK="$work/observe.lock"
export CALLS="$work/requests"
unset DELETE_RECORD_NAME CFST_PASSWALL_NODE_OBSERVE_OWNER
mkdir -p "$APP_DIR" "$work/bin"
runner="$APP_DIR/cf-dns-speedup.sh"
cp "$ROOT/cf-dns-speedup.sh" "$runner"
sed -e 's/^CF_RECORD_NAME=.*/CF_RECORD_NAME="default.invalid"/' \
    -e 's/^CF_ZONE_ID=.*/CF_ZONE_ID="test-zone"/' \
    -e 's/^DRY_RUN=.*/DRY_RUN=0/' "$ROOT/config.example.env" > "$CONFIG_FILE"
cat > "$work/bin/curl" <<'MOCK'
#!/usr/bin/env bash
set -eu
while [[ $# -gt 0 && $1 != -X ]]; do shift; done
method="${2:?missing method}" url="${3:?missing URL}"
printf '%s %s\n' "$method" "$url" >> "$CALLS"
if flock -n "$LOCK_DIR" -c true; then
  echo "request made without the main lock" >> "$CALLS"
fi
case "$method" in
  GET) echo '{"success":true,"result":[{"id":"v4","type":"A"},{"id":"text","type":"TXT"},{"id":"v6","type":"AAAA"}]}' ;;
  DELETE) echo '{"success":true}' ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$runner" "$work/bin/curl"
# The shared CLI preflight requires unzip even for DNS-only commands.
if ! command -v unzip >/dev/null; then
  ln -s /bin/false "$work/bin/unzip"
fi
export PATH="$work/bin:$PATH"
api="https://api.cloudflare.com/client/v4/zones/test-zone/dns_records"

check_busy() (
  local lock="$1"
  : > "$CALLS"
  exec 8>"$lock"
  flock -n 8
  "$runner" delete-records 8>&- </dev/null
  if [[ -s $CALLS ]]; then
    echo "delete-records contacted DNS while ${lock##*/} was held" >&2
    cat "$CALLS" >&2
    exit 1
  fi
)
for lock in "$LOCK_DIR" "$CFIP_AUTO_SYNC_LOCK_FILE" "$CFIP_CANDIDATE_GATE_LOCK" "$CFST_PASSWALL_NODE_OBSERVE_LOCK"; do
  check_busy "$lock"
done
CFST_PASSWALL_NODE_OBSERVE_OWNER=1 check_busy "$CFST_PASSWALL_NODE_OBSERVE_LOCK"

check_requests() {
  local name="$1" mode="$2"
  diff -u <(
    echo "GET $api?name=$name"
    if [[ $mode == delete ]]; then
      printf 'DELETE %s\n' "$api/v4" "$api/v6"
    fi
  ) "$CALLS"
  flock -n "$LOCK_DIR" -c true
}

: > "$CALLS"
DELETE_RECORD_NAME=cli.invalid "$runner" delete-records </dev/null
check_requests cli.invalid delete

# Menu option 4: keep the three Cloudflare settings, enter the name, dismiss
# the existing pause, then exit. An empty name selects the configured record.
for name in menu.invalid ''; do
  : > "$CALLS"
  printf '4\n\n\n\n%s\n\n0\n' "$name" | sh "$ROOT/menu.sh" > "$work/menu.log"
  check_requests "${name:-default.invalid}" delete
done

: > "$CALLS"
sed -i 's/^DRY_RUN=0$/DRY_RUN=1/' "$CONFIG_FILE"
"$runner" delete-records </dev/null
check_requests default.invalid preview
echo "delete-records lock, CLI, menu and preview tests passed (real flock)"
