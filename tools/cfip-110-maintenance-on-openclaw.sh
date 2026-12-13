#!/bin/bash
set -Eeuo pipefail
umask 077

KEY=/home/ubuntu/.ssh/cfip-110-root-maint-ed25519
KNOWN_HOSTS=/home/ubuntu/.ssh/known_hosts
TARGET=ollama@192.168.1.110

[ -r "$KEY" ] || { printf 'CFIP_ROOT_CHANNEL_BLOCKED=key_missing\n' >&2; exit 66; }
[ -r "$KNOWN_HOSTS" ] || { printf 'CFIP_ROOT_CHANNEL_BLOCKED=known_hosts_missing\n' >&2; exit 66; }
key_mode=$(stat -c '%a' "$KEY" 2>/dev/null || true)
key_owner=$(stat -c '%u:%g' "$KEY" 2>/dev/null || true)
case "$key_mode:$key_owner" in
  600:1000:1000|400:1000:1000) ;;
  *) printf 'CFIP_ROOT_CHANNEL_BLOCKED=key_permissions\n' >&2; exit 66 ;;
esac

case "${1:-}" in
  --status)
    [ "$#" -eq 1 ] || exit 64
    command='cfip-root-maintenance-v1 status'
    ;;
  --self-test)
    [ "$#" -eq 1 ] || exit 64
    command='cfip-root-maintenance-v1 self-test'
    ;;
  --deploy-sidecar)
    [ "$#" -eq 1 ] || exit 64
    command='cfip-root-maintenance-v1 deploy-sidecar'
    ;;
  --deploy-reader)
    [ "$#" -eq 1 ] || exit 64
    command='cfip-root-maintenance-v1 deploy-reader'
    ;;
  --upgrade-signed)
    [ "$#" -eq 1 ] || exit 64
    command='cfip-root-maintenance-v1 upgrade-signed'
    ;;
  --read-inventory|--enable-inventory|--disable-inventory)
    [ "$#" -eq 1 ] || exit 64
    command="cfip-root-maintenance-v1 ${1#--}"
    ;;
  *)
    printf 'Usage: %s --status | --self-test | --deploy-sidecar | --deploy-reader | --upgrade-signed | --read-inventory | --enable-inventory | --disable-inventory\n' "$0" >&2
    exit 64
    ;;
esac

exec /usr/bin/ssh -F /dev/null -T -n \
  -i "$KEY" \
  -o IdentitiesOnly=yes \
  -o IdentityAgent=none \
  -o BatchMode=yes \
  -o PreferredAuthentications=publickey \
  -o PasswordAuthentication=no \
  -o KbdInteractiveAuthentication=no \
  -o StrictHostKeyChecking=yes \
  -o UserKnownHostsFile="$KNOWN_HOSTS" \
  -o GlobalKnownHostsFile=/dev/null \
  -o UpdateHostKeys=no \
  -o ForwardAgent=no \
  -o ClearAllForwardings=yes \
  -o ConnectTimeout=10 \
  -o ConnectionAttempts=1 \
  -o ServerAliveInterval=15 \
  -o ServerAliveCountMax=2 \
  "$TARGET" "$command"
