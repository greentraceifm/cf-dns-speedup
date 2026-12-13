#!/usr/bin/env bash
set -Eeuo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
if [[ ${1:-} != fixture ]]; then
  image=$(docker build -q - <<'DOCKERFILE'
FROM debian:bookworm-slim
RUN apt-get update -qq && apt-get install -y --no-install-recommends sudo openssh-client python3 curl jq git >/dev/null && rm -rf /var/lib/apt/lists/*
DOCKERFILE
  )
  if command -v cygpath >/dev/null; then root=$(cygpath -am "$root"); export MSYS_NO_PATHCONV=1; fi
  exec docker run --rm --network none --hostname ollama-server --add-host ollama-server:127.0.0.1 \
    --mount "type=bind,src=$root,dst=/workspace,readonly" "$image" \
    bash /workspace/tests/test-cfip-110-sudo-linux.sh fixture
fi

[[ -f /.dockerenv && $(hostname -s) == ollama-server && ! -e /etc/sudoers.d/cfip-root-maintenance-v1 ]]
useradd -m ollama
install -d -m 0700 -o ollama -g ollama /home/ollama/.ssh
install -m 0600 -o ollama -g ollama /dev/null /home/ollama/.ssh/authorized_keys
install -d -m 0755 /opt/cfip-sidecar
install -m 0755 "$root/sidecar/cfip-sidecar.sh" /opt/cfip-sidecar/
install -m 0755 "$root/sidecar/export-reserve-candidates.py" /opt/cfip-sidecar/
cat >/usr/bin/systemctl <<'MOCK'
#!/bin/sh
case "$*" in
  'is-enabled cfip-sidecar.timer') echo enabled ;;
  'is-active cfip-sidecar.timer') echo active ;;
  'show -p LoadState --value cfip-sidecar.service') echo loaded ;;
  'show -p ActiveState --value cfip-sidecar.service') echo inactive ;;
  'show -p Result --value cfip-sidecar.service') echo success ;;
  'show -p ActiveState -p Result -p ExecMainStatus cfip-sidecar.service') echo ActiveState=inactive ;;
  'show -p ActiveState -p UnitFileState cfip-sidecar.timer') echo UnitFileState=enabled ;;
  *) exit 64 ;;
esac
MOCK
chmod 0755 /usr/bin/systemctl
wrapper=/usr/local/sbin/cfip-root-maintenance-v1
bootstrap=$root/tools/cfip-110-root-maintenance-bootstrap.sh
bash "$bootstrap" install | grep -Fx 'CFIP_ROOT_CHANNEL_INSTALL=PASS'
visudo -c >/dev/null
caller=(runuser -u ollama -- env 'SSH_ORIGINAL_COMMAND=cfip-root-maintenance-v1 status' sudo -n)
"${caller[@]}" "$wrapper" | grep -Fx 'CFIP_ROOT_CHANNEL_UID=0'
if "${caller[@]}" "$wrapper" extra || "${caller[@]}" /usr/bin/id; then exit 1; fi
bash "$bootstrap" install | grep -Fx 'CFIP_ROOT_CHANNEL_KEY=already_present'
bash "$bootstrap" upgrade-channel | grep -Fx 'CFIP_ROOT_CHANNEL_UPGRADE=PASS'
echo 'cfip-110-real-sudo: PASS'
bash "$root/tests/test-cfip-110-signed-linux.sh"
