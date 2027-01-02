#!/bin/sh
# No Python, package installs or writes to the router.
set -eu
status=PASS
for tool in bash flock sha256sum curl awk cmp mktemp xray jq ip; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        printf 'missing=%s\n' "$tool"
        status=BLOCKED
    fi
done
if [ "$status" = PASS ]; then
    bash -c '(( BASH_VERSINFO[0] >= 4 ))' || status=BLOCKED
    (flock -n 9) 9<. || status=BLOCKED
    xray version >/dev/null 2>&1 || status=BLOCKED
    curl --version >/dev/null 2>&1 || status=BLOCKED
    route=$(ip -j -4 route get 127.0.0.1 mark 1 ipproto tcp dport 443 2>/dev/null) || status=BLOCKED
    printf '%s\n' "$route" | jq -ce 'length == 1 and .[0].dst == "127.0.0.1"' >/dev/null 2>&1 || status=BLOCKED
fi
printf 'vm36_dependencies=%s\n' "$status"
[ "$status" = PASS ]
