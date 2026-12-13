#!/bin/bash
# Invoked only inside the disposable, offline real-sudo fixture.
set -Eeuo pipefail
[[ -f /.dockerenv && $(hostname -s) == ollama-server && ! -e /etc/cfip-sidecar ]]
root=$(cd "$(dirname "$0")/.." && pwd)
live=/usr/local/sbin/cfip-root-maintenance-v1
backup=/var/backups/cfip-root-maintenance
trust=/etc/cfip-sidecar/channel.allowed_signers
bootstrap=$root/tools/cfip-110-root-maintenance-bootstrap.sh
commit=1234567890abcdef1234567890abcdef12345678
remote=/fixture/releases
manifest=$remote/main/sidecar/approved-channel.txt
source_file=$remote/$commit/tools/cfip-110-root-maintenance-bootstrap.sh
mkdir -p "${manifest%/*}" "${source_file%/*}" /etc/cfip-sidecar /run/cfip-sidecar
touch /etc/cfip-sidecar/sidecar.env
# Exercise the exact v1 that will process the first production signature.
git -c safe.directory="$root" -C "$root" --no-replace-objects show \
  10b3f1443348b242bc1eed918857bc3b41883f2f:tools/cfip-110-root-maintenance-bootstrap.sh >/fixture/v1.sh
sed -n '/^  cat <<.WRAPPER_BODY.$/,/^WRAPPER_BODY$/{ /^  cat <<.WRAPPER_BODY.$/d; /^WRAPPER_BODY$/d; p; }' /fixture/v1.sh >/fixture/base
echo 'd58633c53d14948043051f3faffda0a3e27c18b85574c2608890d534f1a45af3  /fixture/base' | sha256sum -c -
install -m 0755 /fixture/base "$live"
baseline=$(sha256sum "$live" | cut -d' ' -f1)
unchanged=$(sha256sum /etc/sudoers.d/cfip-root-maintenance-v1 /home/ollama/.ssh/authorized_keys /opt/cfip-sidecar/*)
cat >/usr/bin/curl <<'MOCK'
#!/bin/bash
set -eu
prefix=https://raw.githubusercontent.com/greentraceifm/cf-dns-speedup/
url=${!#}
[[ $url == "$prefix"* ]] || exit 22
echo "$url" >>/fixture/downloads
cat "/fixture/releases/${url#"$prefix"}"
MOCK
chmod 755 /usr/bin/curl

call() {
  runuser -u ollama -- env "SSH_ORIGINAL_COMMAND=cfip-root-maintenance-v1 $1" sudo -n "$live"
}
reject() {
  local output rc=0
  output=$(call "${2:-upgrade-signed}" 2>&1) || rc=$?
  if [[ $rc == 0 || $output != *"$1"* || $output == *CFIP_CHANNEL_UPDATE=PASS* ]]; then
    printf 'expected rejection %s, got rc=%s %s\n' "$1" "$rc" "$output" >&2
    exit 1
  fi
  printf 'rejected: %s\n' "$1"
}
sign() {
  ssh-keygen -q -Y sign -f "/fixture/${1:-release}" -n "${2:-cfip-110-channel-v1}" <"$manifest" >"$manifest.sig"
}
prepare() {
  sed "s/^CHANNEL_VERSION=2$/CHANNEL_VERSION=$1/" "$bootstrap" >"$source_file"
  if [[ -n ${2:-} ]]; then
    sed -i "/^  'cfip-root-maintenance-v1 self-test')/a\\    $2" "$source_file"
  fi
  sed -n '/^  cat <<.WRAPPER_BODY.$/,/^WRAPPER_BODY$/{ /^  cat <<.WRAPPER_BODY.$/d; /^WRAPPER_BODY$/d; p; }' "$source_file" >/fixture/new
  digest=$(sha256sum /fixture/new | cut -d' ' -f1)
  printf '%s\n' cfip-110-channel-v1 "$1" "$commit" "$baseline" "$digest" >"$manifest"
  sign
}
reject unsupported_command 'upgrade-signed extra'
reject signer_missing
[[ ! -e /fixture/downloads ]]
for key in release other; do ssh-keygen -q -t ed25519 -N '' -f "/fixture/$key"; done
fingerprint=$(ssh-keygen -lf /fixture/release.pub | awk '{print $2}')
other=$(ssh-keygen -lf /fixture/other.pub | awk '{print $2}')
cp /fixture/release.pub /root/cfip-release.pub
if bash "$bootstrap" enroll-signer "$other"; then exit 1; fi
[[ ! -e $trust ]]
bash "$bootstrap" enroll-signer "$fingerprint" | grep -Fx CFIP_SIGNER_ENROLL=PASS
bash "$bootstrap" enroll-signer "$fingerprint" | grep -Fx CFIP_SIGNER_ENROLL=PASS
cp /fixture/other.pub /root/cfip-release.pub
if bash "$bootstrap" enroll-signer "$other"; then exit 1; fi
awk '{print "cfip-release", $1, $2}' /fixture/release.pub | cmp - "$trust"
chmod 666 "$trust"
reject unsafe_file
chmod 600 "$trust"
prepare 2
(
  cd /fixture
  git init -q
  git config user.name test
  git config user.email test@example.invalid
  mkdir tools
  file=tools/cfip-110-root-maintenance-bootstrap.sh
  cp /fixture/v1.sh "$file"
  git add "$file"
  git commit -qm v1
  v1=$(git rev-parse HEAD)
  cp "$source_file" "$file"
  git commit -qam v2
  v2=$(git rev-parse HEAD)
  python3 "$root/tools/cfip_channel_manifest.py" "$v1" "$v2" review.txt
  sed "3s/$commit/$v2/" "$manifest" | cmp - review.txt
  if python3 "$root/tools/cfip_channel_manifest.py" "$v2" "$v1" invalid.txt; then exit 1; fi
  [[ ! -e invalid.txt ]]
)
mv "$manifest" /fixture/withheld
exec 7<"$backup/upgrade.lock"
flock -s 7
reject upgrade_busy
exec 7>&-
exec 7>>/run/cfip-sidecar/sidecar.lock
flock -x 7
reject sidecar_busy
exec 7>&-
[[ ! -e /fixture/downloads ]]
reject download_failed
mv /fixture/withheld "$manifest"
prepare 2
sign other
reject signature_invalid
sign release another-namespace
reject signature_invalid
sign
echo extra >>"$manifest"
reject signature_invalid
sign
reject manifest_format
prepare 1 'exit 1'
reject version_or_baseline
prepare 2
sed -i '4s/./0/g' "$manifest"
sign
reject version_or_baseline
prepare 2
sed -i 's/^CHANNEL_VERSION=2/CHANNEL_VERSION=3/' "$source_file"
reject wrapper_digest
prepare 2
sed -i '2s/2/3/' "$manifest"
sign
reject version_mismatch
prepare 2
sed -i '/^def upgrade(stage):/a\    invalid syntax **' "$source_file"
broken=$(sed -n '/^  cat <<.WRAPPER_BODY.$/,/^WRAPPER_BODY$/{ /^  cat <<.WRAPPER_BODY.$/d; /^WRAPPER_BODY$/d; p; }' "$source_file" | sha256sum | cut -d' ' -f1)
sed -i "5s/$digest/$broken/" "$manifest"
sign
reject SyntaxError
[[ ! -e $backup/channel.pending ]]
cmp "$live" /fixture/base

# Fault injection lives only in a fixture copy of the installer.
sed '/^    write(backup \/ "wrapper", old)/i\    raise OSError("backup failed")' /fixture/base >"$live"
old=$baseline
baseline=$(sha256sum "$live" | cut -d' ' -f1)
prepare 2
reject OSError
[[ $(sha256sum "$live" | cut -d' ' -f1) == "$baseline" && ! -e $backup/channel.pending ]]
baseline=$old
cp /fixture/base "$live"
prepare 2 'exit 89'
reject CFIP_CHANNEL_RECOVERY=rolled_back
cmp "$live" /fixture/base
[[ ! -e $backup/channel.pending ]]

# Terminate the transaction after the atomic rename, before postchecks complete.
sed '/^        probe(digest, int(target))/i\        os.kill(os.getpid(), signal.SIGKILL)' /fixture/base >/fixture/interrupted
cp /fixture/interrupted "$live"
baseline=$(sha256sum "$live" | cut -d' ' -f1)
prepare 2
rc=0
call upgrade-signed 2>/fixture/kill.log || rc=$?
[[ $rc != 0 && -f $backup/channel.pending ]]
cmp "$live" /fixture/new
reject channel_pending deploy-sidecar
if bash "$bootstrap" upgrade-channel; then exit 1; fi
requests=$(wc -l </fixture/downloads)
read -r name _ <"$backup/channel.pending"
echo damaged >"$backup/$name/wrapper"
reject CFIP_CHANNEL_RECOVERY=manual_review
cmp "$live" /fixture/new
cp /fixture/interrupted "$backup/$name/wrapper"
echo '# external change' >>"$live"
reject restore_conflict
grep -Fxq '# external change' "$live"
cp /fixture/new "$live"
reject CFIP_CHANNEL_RECOVERY=rolled_back
cmp "$live" /fixture/interrupted
[[ ! -e $backup/channel.pending && $(wc -l </fixture/downloads) == "$requests" ]]
cp /fixture/base "$live"
baseline=$old
prepare 2
call upgrade-signed | grep -Fx 'CFIP_CHANNEL_UPDATE=PASS'
cmp "$live" /fixture/new
call status | grep -Fx 'CFIP_CHANNEL_VERSION=2'
call upgrade-signed | grep -Fx 'CFIP_CHANNEL_UPDATE=already_current'
bash "$root/tests/test-cfip-110-inventory-linux.sh"
prepare 1
reject version_or_baseline
baseline=$(sha256sum "$live" | cut -d' ' -f1)
prepare 3
call upgrade-signed | grep -Fx 'CFIP_CHANNEL_UPDATE=PASS'
cmp "$live" /fixture/new
[[ ! -e $backup/channel.pending && $(grep -c ' updated:' "$backup/channel.audit") == 2 ]]
[[ $(sha256sum /etc/sudoers.d/cfip-root-maintenance-v1 /home/ollama/.ssh/authorized_keys /opt/cfip-sidecar/*) == "$unchanged" ]]
echo 'cfip-110-signed-linux: PASS'
