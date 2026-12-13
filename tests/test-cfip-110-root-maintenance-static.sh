#!/bin/bash
set -Eeuo pipefail
umask 077
ROOT=$(cd "$(dirname "$0")/.." && pwd)
bootstrap=$ROOT/tools/cfip-110-root-maintenance-bootstrap.sh
if [[ ${1:-} == --reader-only ]]; then
  # Reconstruct the release manifest independently of the bootstrap and repository history.
  manifest_sha=$(printf '%s\n' \
    21864781e990ab2c40d56afcc4e48fd4a08e6a21 \
    '684eda232072d3679dc88f43d23bae775289142bb7b9172e42d8ddfffd8b2a59  read-cfip-reserve-export.sh' \
    previous_sha256=373ccbca200c675f03ab10f29331f4bd05587bd9a25a08dba5853c8185a130e8 | sha256sum | cut -d' ' -f1)
  grep -Fxq "READER_MANIFEST_SHA256=$manifest_sha" "$bootstrap"
  grep -Fq '[[ $current == "$LEGACY_WRAPPER_SHA256" || $current == "$DEPLOYED_WRAPPER_SHA256" ]]' "$bootstrap"
  bash -n "$bootstrap"
  bash "$bootstrap" --self-test
  wrapper=$(sed -n '/^  cat <<.WRAPPER_BODY.$/,/^WRAPPER_BODY$/{ /^  cat <<.WRAPPER_BODY.$/d; /^WRAPPER_BODY$/d; p; }' "$bootstrap")
  rc=0; SSH_ORIGINAL_COMMAND='cfip-root-maintenance-v1 deploy-reader /tmp/file' bash -c "$wrapper" 2>/dev/null || rc=$?
  [[ $rc == 1 ]]
  rc=0; bash -c "$wrapper" wrapper extra 2>/dev/null || rc=$?
  [[ $rc == 126 ]]
  echo 'cfip-110-root-maintenance reader-only: PASS'; exit 0
fi
caller=$ROOT/tools/cfip-110-maintenance-on-openclaw.sh
test -x "$bootstrap" && test -x "$caller"
bash -n "$bootstrap"; bash -n "$caller"
grep -Fq 'from=\"192.168.1.140\",restrict,command=' "$bootstrap"
grep -Fq 'StrictHostKeyChecking=yes' "$caller"
grep -Fq 'PasswordAuthentication=no' "$caller"
tmp=$(mktemp -d); trap 'rm -rf -- "$tmp"' EXIT
mkdir -p "$tmp"/{app,backups,run,remote/main/sidecar,bin}
manifest=$ROOT/sidecar/approved-release.txt
read -r release <"$manifest"; [[ $release =~ ^[a-f0-9]{40}$ ]]
mkdir -p "$tmp/remote/$release/sidecar"; export CFIP_TEST_FIXTURE=$tmp
files=(cfip-sidecar.sh export-reserve-candidates.py)
case $(wc -l <"$manifest") in
  3) ;;
  4) files+=(cfip_inventory.py) ;;
  *) exit 1 ;;
esac
for file in "${files[@]}"; do
  # Shallow CI checkouts need the pinned blob or an exact matching worktree copy.
  if git -C "$ROOT" cat-file -e "$release:sidecar/$file" 2>/dev/null; then
    git -C "$ROOT" show "$release:sidecar/$file" >"$tmp/remote/$release/sidecar/$file"
  else
    cp "$ROOT/sidecar/$file" "$tmp/remote/$release/sidecar/$file"
  fi
done
(cd "$tmp/remote/$release/sidecar" && tail -n +2 "$manifest" | sha256sum -c -)
head -n 3 "$manifest" >"$tmp/remote/main/sidecar/approved-release.txt"
printf '#!/bin/bash\nexit 0\n' >"$tmp/app/cfip-sidecar.sh"
printf 'pass\n' >"$tmp/app/export-reserve-candidates.py"; chmod +x "$tmp/app/"*
# Exercise the actual wrapper against a temporary filesystem, with local service and HTTP fixtures.
sed -n '/^#!\/bin\/bash$/,$p' "$bootstrap" | sed -n '/^  cat <<.WRAPPER_BODY.$/,/^WRAPPER_BODY$/{ /^  cat <<.WRAPPER_BODY.$/d; /^WRAPPER_BODY$/d; p; }' |
  sed -e "s|^PATH=.*|PATH=\"\$CFIP_TEST_FIXTURE/bin:\$PATH\"|" -e 's|^APP=.*|APP=$CFIP_TEST_FIXTURE/app|' \
    -e 's|^RUN=.*|RUN=$CFIP_TEST_FIXTURE/run|' -e 's|^BACKUPS=.*|BACKUPS=$CFIP_TEST_FIXTURE/backups|' \
    -e 's|^REPO=.*|REPO=$CFIP_TEST_FIXTURE/remote|' -e 's|/etc/cfip-sidecar/sidecar.env|"$CFIP_TEST_FIXTURE/sidecar.env"|g' \
    -e 's/== 0:0/== "$(id -u):$(id -g)"/' >"$tmp/wrapper"
touch "$tmp/sidecar.env"
touch "$tmp/backups/upgrade.lock"
cat >"$tmp/bin/curl" <<'MOCK'
#!/bin/bash
set -eu
if [[ ${@: -3:1} == --output ]]; then
  url=${@: -1}
  destination=${@: -2:1}
  prefix="$CFIP_TEST_FIXTURE/remote/"
  [[ $url == "$prefix"* ]] || exit 22
  source="$CFIP_TEST_FIXTURE/remote/${url#"$prefix"}"
  [[ -f $source ]] || exit 22
  cp -- "$source" "$destination"
fi
MOCK
cat >"$tmp/bin/cp" <<'MOCK'
#!/bin/bash
set -eu
source=''
destination=''
previous=''
for argument in "$@"; do source=$previous; destination=$argument; previous=$argument; done
if [[ ${MOCK_FAIL_DEPLOY_BACKUP_CP:-0} == 1 &&
  $destination == "$CFIP_TEST_FIXTURE"/backups/deploy-*/* ]]; then
  printf 'mock sidecar backup copy failed\n' >&2
  exit 1
fi
if [[ ${MOCK_CORRUPT_DEPLOY_BACKUP_CP:-0} == 1 &&
  $destination == "$CFIP_TEST_FIXTURE"/backups/deploy-*/* ]]; then
  /bin/cp "$@"
  printf 'corrupt backup bytes\n' >"$destination"
  exit 0
fi
if [[ ${MOCK_FAIL_ROLLBACK_SIDECAR_CP:-0} == 1 &&
  $source == "$CFIP_TEST_FIXTURE"/backups/deploy-*/cfip-sidecar.sh &&
  $destination == "$CFIP_TEST_FIXTURE"/app/.maintenance-*/restore ]]; then
  printf 'mock sidecar rollback copy failed\n' >&2
  exit 1
fi
exec /bin/cp "$@"
MOCK
cat >"$tmp/bin/mv" <<'MOCK'
#!/bin/bash
set -eu
source=''
destination=''
previous=''
for argument in "$@"; do source=$previous; destination=$argument; previous=$argument; done
if [[ ${MOCK_FAIL_INVENTORY_MOVE:-0} == 1 &&
  $source == "$CFIP_TEST_FIXTURE"/app/.maintenance-*/cfip_inventory.py ]]; then
  /bin/mv "$@"
  exit 1
fi
if [[ ${MOCK_FAIL_SECOND_DEPLOY_MOVE:-0} == 1 &&
  $source == "$CFIP_TEST_FIXTURE"/app/.maintenance-*/* &&
  $destination == "$CFIP_TEST_FIXTURE"/app/export-reserve-candidates.py &&
  ! -e $CFIP_TEST_FIXTURE/second-move-failed ]]; then
  /bin/mv "$@"
  : >"$CFIP_TEST_FIXTURE/second-move-failed"
  printf 'mock second deployment move failed after replacement\n' >&2
  exit 1
fi
exec /bin/mv "$@"
MOCK
cat >"$tmp/bin/rm" <<'MOCK'
#!/bin/bash
set -eu
for argument in "$@"; do
  if [[ ${MOCK_FAIL_DEPLOY_STAGE_CLEANUP:-0} == 1 &&
    $argument == "$CFIP_TEST_FIXTURE"/app/.maintenance-* ]]; then
    printf 'mock sidecar stage cleanup failed\n' >&2
    exit 1
  fi
done
exec /bin/rm "$@"
MOCK
cat >"$tmp/bin/systemctl" <<'MOCK'
#!/bin/bash
case "$1 $2 $3" in
  'is-enabled '*) echo enabled ;;
  'is-active '*) echo active ;;
  'show -p LoadState') echo loaded ;;
  'show -p ActiveState') echo inactive ;;
  *) exit 1 ;;
esac
MOCK
cat >"$tmp/bin/python3" <<'MOCK'
#!/bin/bash
exit 0
MOCK
chmod +x "$tmp/bin/"*; bash -n "$tmp/wrapper"
if ! command -v flock >/dev/null; then
  [[ ${CFIP_REQUIRE_REAL_FLOCK:-0} != 1 ]] || exit 1
  echo 'maintenance fixture: requires Linux flock'; exit 0
fi
deploy() { SSH_ORIGINAL_COMMAND='cfip-root-maintenance-v1 deploy-sidecar' bash "$tmp/wrapper"; }
if SSH_ORIGINAL_COMMAND=other bash "$tmp/wrapper"; then exit 1; fi
exec 8>>"$tmp/run/sidecar.lock"; flock -n 8
if deploy >"$tmp/error" 2>&1; then exit 1; fi
grep -Fx 'CFIP_ROOT_CHANNEL_ERROR=sidecar_busy' "$tmp/error"
flock -u 8
mv "$tmp/remote/$release/sidecar/cfip-sidecar.sh" "$tmp/original"
if deploy; then exit 1; fi
echo corrupt >"$tmp/remote/$release/sidecar/cfip-sidecar.sh"
if deploy >"$tmp/error" 2>&1; then exit 1; fi
grep -Fx 'CFIP_ROOT_CHANNEL_ERROR=release_digest_mismatch' "$tmp/error"
mv "$tmp/original" "$tmp/remote/$release/sidecar/cfip-sidecar.sh"
test "$(ls -A "$tmp/backups")" = upgrade.lock; grep -Fqx 'exit 0' "$tmp/app/cfip-sidecar.sh"
old_sidecar_sha=$(sha256sum "$tmp/app/cfip-sidecar.sh")
old_exporter_sha=$(sha256sum "$tmp/app/export-reserve-candidates.py")
if MOCK_FAIL_DEPLOY_BACKUP_CP=1 deploy >"$tmp/error" 2>&1; then exit 1; fi
grep -Fx 'mock sidecar backup copy failed' "$tmp/error"
test "$(sha256sum "$tmp/app/cfip-sidecar.sh")" = "$old_sidecar_sha"
test "$(sha256sum "$tmp/app/export-reserve-candidates.py")" = "$old_exporter_sha"
test -z "$(find "$tmp/backups" -mindepth 1 -maxdepth 1 -type d -name 'deploy-*')"
test -z "$(find "$tmp/app" -name '.maintenance-*')"
if MOCK_CORRUPT_DEPLOY_BACKUP_CP=1 deploy >"$tmp/error" 2>&1; then exit 1; fi
grep -Fx 'CFIP_ROOT_CHANNEL_ERROR=backup_verification_failed' "$tmp/error"
test "$(sha256sum "$tmp/app/cfip-sidecar.sh")" = "$old_sidecar_sha"
test "$(sha256sum "$tmp/app/export-reserve-candidates.py")" = "$old_exporter_sha"
test -z "$(find "$tmp/backups" -mindepth 1 -maxdepth 1 -type d -name 'deploy-*')"
test -z "$(find "$tmp/app" -name '.maintenance-*')"
rm -f "$tmp/second-move-failed"
if MOCK_FAIL_SECOND_DEPLOY_MOVE=1 deploy >"$tmp/error" 2>&1; then exit 1; fi
grep -Fx 'mock second deployment move failed after replacement' "$tmp/error"
grep -F 'CFIP_ROOT_CHANNEL_ROLLBACK=' "$tmp/error"
test "$(sha256sum "$tmp/app/cfip-sidecar.sh")" = "$old_sidecar_sha"
test "$(sha256sum "$tmp/app/export-reserve-candidates.py")" = "$old_exporter_sha"
test -z "$(find "$tmp/app" -name '.maintenance-*')"
rm -f "$tmp/second-move-failed"
if MOCK_FAIL_SECOND_DEPLOY_MOVE=1 MOCK_FAIL_ROLLBACK_SIDECAR_CP=1 deploy >"$tmp/error" 2>&1; then exit 1; fi
grep -Fx 'mock sidecar rollback copy failed' "$tmp/error"
grep -Fx 'CFIP_ROOT_CHANNEL_ROLLBACK_FILE_FAILED=cfip-sidecar.sh' "$tmp/error"
grep -F 'CFIP_ROOT_CHANNEL_ROLLBACK_FAILED=' "$tmp/error"
unset MOCK_FAIL_SECOND_DEPLOY_MOVE MOCK_FAIL_ROLLBACK_SIDECAR_CP
test "$(sha256sum "$tmp/app/cfip-sidecar.sh" | cut -d' ' -f1)" = \
  "$(sha256sum "$tmp/remote/$release/sidecar/cfip-sidecar.sh" | cut -d' ' -f1)"
test "$(sha256sum "$tmp/app/export-reserve-candidates.py")" = "$old_exporter_sha"
test -z "$(find "$tmp/app" -name '.maintenance-*')"
backup_count=$(find "$tmp/backups" -mindepth 1 -maxdepth 1 -type d | wc -l)
deploy | grep -F 'CFIP_ROOT_CHANNEL_DEPLOY=PASS'
deploy | grep -F 'CFIP_ROOT_CHANNEL_DEPLOY=already_current'
test "$(find "$tmp/backups" -mindepth 1 -maxdepth 1 -type d | wc -l)" -eq "$((backup_count + 1))"
test -z "$(find "$tmp/app" -name '.maintenance-*')"
if MOCK_FAIL_DEPLOY_STAGE_CLEANUP=1 deploy >"$tmp/error" 2>&1; then exit 1; fi
grep -Fx 'mock sidecar stage cleanup failed' "$tmp/error"
if grep -Eq '^CFIP_ROOT_CHANNEL_DEPLOY=(PASS|already_current)$' "$tmp/error"; then
  printf 'deployment reported success despite stage cleanup failure\n' >&2
  exit 1
fi
test "$(find "$tmp/app" -name '.maintenance-*' | wc -l)" -eq 1
/bin/rm -rf -- "$tmp"/app/.maintenance-*
remote="$tmp/remote/$release/sidecar"
approved="$tmp/remote/main/sidecar/approved-release.txt"
if [[ ${#files[@]} == 2 ]]; then cp "$ROOT/sidecar/cfip_inventory.py" "$remote/"; fi
hash=$(sha256sum "$remote/cfip_inventory.py" | cut -d' ' -f1)
printf '%s  other.py\n' "$hash" >>"$approved"
if deploy >"$tmp/error" 2>&1; then exit 1; fi
grep -Fxq CFIP_ROOT_CHANNEL_ERROR=invalid_release_manifest "$tmp/error"
head -n 3 "$manifest" >"$approved"
printf '%s  cfip_inventory.py\n' "$hash" >>"$approved"
if [[ ${#files[@]} == 3 ]]; then cmp "$approved" "$manifest"; fi
if MOCK_FAIL_INVENTORY_MOVE=1 deploy >"$tmp/error" 2>&1; then exit 1; fi
grep -q '^CFIP_ROOT_CHANNEL_ROLLBACK=' "$tmp/error"
test ! -e "$tmp/app/cfip_inventory.py"
status_output=$(SSH_ORIGINAL_COMMAND='cfip-root-maintenance-v1 status' bash "$tmp/wrapper")
grep -Fxq 'CFIP_ROOT_CHANNEL_DEPLOY_INVENTORY=supported' <<<"$status_output"
grep -Fxq 'CFIP_INVENTORY_MODULE=absent' <<<"$status_output"
deploy | grep -Fx 'CFIP_ROOT_CHANNEL_DEPLOY=PASS'
cmp "$remote/cfip_inventory.py" "$tmp/app/cfip_inventory.py"
status_output=$(SSH_ORIGINAL_COMMAND='cfip-root-maintenance-v1 status' bash "$tmp/wrapper")
grep -Fxq "$hash  $tmp/app/cfip_inventory.py" <<<"$status_output"
deploy | grep -Fx 'CFIP_ROOT_CHANNEL_DEPLOY=already_current'
printf 'pass\n' >"$tmp/app/cfip_inventory.py"
if MOCK_FAIL_INVENTORY_MOVE=1 deploy >"$tmp/error" 2>&1; then exit 1; fi
grep -Fxq pass "$tmp/app/cfip_inventory.py"
deploy | grep -Fx 'CFIP_ROOT_CHANNEL_DEPLOY=PASS'
cmp "$remote/cfip_inventory.py" "$tmp/app/cfip_inventory.py"
echo 'cfip-110-root-maintenance: PASS'
