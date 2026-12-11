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
  grep -Fq '[[ $current == 650d5a5f1a8ab5ff11db5a085a692ab136d0bd0f27bc9a8deadcdb9c9c6f0fc8 ]]' "$bootstrap"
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
for file in cfip-sidecar.sh export-reserve-candidates.py; do
  # Shallow CI checkouts need the pinned blob or an exact matching worktree copy.
  if git -C "$ROOT" cat-file -e "$release:sidecar/$file" 2>/dev/null; then
    git -C "$ROOT" show "$release:sidecar/$file" >"$tmp/remote/$release/sidecar/$file"
  else
    cp "$ROOT/sidecar/$file" "$tmp/remote/$release/sidecar/$file"
  fi
done
(cd "$tmp/remote/$release/sidecar" && tail -n +2 "$manifest" | sha256sum -c -)
cp "$manifest" "$tmp/remote/main/sidecar/approved-release.txt"
printf '#!/bin/bash\nexit 0\n' >"$tmp/app/cfip-sidecar.sh"
printf 'pass\n' >"$tmp/app/export-reserve-candidates.py"; chmod +x "$tmp/app/"*
# Exercise the actual wrapper against a temporary filesystem, with local service and HTTP fixtures.
sed -n '/^#!\/bin\/bash$/,$p' "$bootstrap" | sed -n '/^  cat <<.WRAPPER_BODY.$/,/^WRAPPER_BODY$/{ /^  cat <<.WRAPPER_BODY.$/d; /^WRAPPER_BODY$/d; p; }' |
  sed -e "s|^PATH=.*|PATH=\"\$CFIP_TEST_FIXTURE/bin:\$PATH\"|" -e 's|^APP=.*|APP=$CFIP_TEST_FIXTURE/app|' \
    -e 's|^RUN=.*|RUN=$CFIP_TEST_FIXTURE/run|' -e 's|^BACKUPS=.*|BACKUPS=$CFIP_TEST_FIXTURE/backups|' \
    -e 's|^REPO=.*|REPO=$CFIP_TEST_FIXTURE/remote|' -e 's|/etc/cfip-sidecar/sidecar.env|"$CFIP_TEST_FIXTURE/sidecar.env"|g' \
    -e 's/== 0:0/== "$(id -u):$(id -g)"/' >"$tmp/wrapper"
touch "$tmp/sidecar.env"
cat >"$tmp/bin/curl" <<'MOCK'
#!/bin/bash
set -eu
[[ ${@: -3:1} == --output ]] && cp -- "${@: -1}" "${@: -2:1}"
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
test -z "$(ls -A "$tmp/backups")"; grep -Fqx 'exit 0' "$tmp/app/cfip-sidecar.sh"
deploy | grep -F 'CFIP_ROOT_CHANNEL_DEPLOY=PASS'
deploy | grep -F 'CFIP_ROOT_CHANNEL_DEPLOY=already_current'
test "$(find "$tmp/backups" -mindepth 1 -maxdepth 1 -type d | wc -l)" -eq 1
test -z "$(find "$tmp/app" -name '.maintenance-*')"
echo 'cfip-110-root-maintenance: PASS'
