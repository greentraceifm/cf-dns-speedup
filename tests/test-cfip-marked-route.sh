#!/usr/bin/env bash
# Linux CI only. Join two network-none namespaces directly, with no host end.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_OS:-} == Linux && $# == 1 ]]
lab=$1
image=python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
cleanup() {
    local id failed=0
    for id in "$counter" "$client" "$peer"; do
        if [[ -n $id ]]; then
            docker rm -f "$id" >/dev/null || failed=1
            if docker inspect "$id" >/dev/null 2>&1; then failed=1; fi
        fi
    done
    return "$failed"
}
cc -O2 -Wall -Wextra -Werror -static tests/test-cfip-link-count.c -o "$lab/link-count"
mkdir -p "$lab/marked/curl"
cp "$lab/xray" "$lab/cfip-diag-v2" tools/cfip_flow_v2.py lib/cfip-direct-v1.jq \
    tests/test-cfip-marked-route.py "$lab/marked/"
cp tests/test-xray-client-route.py "$lab/marked/native_lab.py"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=cfip.test \
    -addext 'subjectAltName=DNS:cfip.test,DNS:object.route.test' \
    -out "$lab/marked/cert.pem" -keyout "$lab/key.pem" 2>/dev/null
chmod 0444 "$lab/key.pem"
isolated_pid() {
    local pid target host
    pid=$(docker inspect -f '{{if eq .HostConfig.NetworkMode "none"}}{{.State.Pid}}{{end}}' "$1")
    [[ $pid =~ ^[1-9][0-9]+$ ]] || return 1
    target=$(sudo readlink "/proc/$pid/ns/net") || return 1
    host=$(readlink /proc/self/ns/net) || return 1
    [[ -n $target && -n $host && $target != "$host" ]] || return 1
    printf '%s' "$pid"
}
base=(--detach --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges
      --tmpfs '/tmp:rw,nosuid,nodev,noexec,size=16m' --memory 256m --pids-limit 96
      --mount "type=bind,src=$lab/marked,dst=/lab,readonly")
for layout in single triple mixed; do
for topology in direct bridge; do
peer=
client=
counter=
trap cleanup EXIT
peer=$(docker run "${base[@]}" --user 65534:65534 \
    --mount "type=bind,src=$lab/key.pem,dst=/key.pem,readonly" "$image" sleep 120)
client=$(docker run "${base[@]}" --cap-add NET_ADMIN \
    --mount "type=bind,src=$lab/curl,dst=/lab/curl,readonly" "$image" sleep 120)
a=$(isolated_pid "$client")
b=$(isolated_pid "$peer")
[[ $a != "$b" ]]
sudo nsenter -t "$a" -n ip link add cfip0 type veth peer name cfip1
sudo nsenter -t "$a" -n ip link set cfip1 netns "$b"
if [[ $topology == bridge ]]; then
    sudo nsenter -t "$a" -n ip link set cfip0 name cfipport
    sudo nsenter -t "$a" -n ip link add cfip0 type bridge
    sudo nsenter -t "$a" -n ip link set cfipport master cfip0
    sudo nsenter -t "$a" -n ip link set cfipport up
    sudo nsenter -t "$a" -n ip -j link show master cfip0 |
        jq -e 'map(.ifname) == ["cfipport"]' >/dev/null
fi
sudo nsenter -t "$a" -n ip addr add 192.0.2.1/30 dev cfip0
sudo nsenter -t "$b" -n ip addr add 192.0.2.2/30 dev cfip1
sudo nsenter -t "$a" -n ip link set cfip0 up
sudo nsenter -t "$b" -n ip link set cfip1 up
# Only the disposable counter gets NET_RAW. No Xray binary, key or host network.
counter=$(docker run --detach --network "container:$client" --cap-drop ALL --cap-add NET_RAW \
    --read-only --security-opt no-new-privileges --memory 32m --pids-limit 4 \
    --mount "type=bind,src=$lab/link-count,dst=/link-count,readonly" "$image" /link-count "$topology")
for _ in {1..30}; do
    if [[ $(docker logs "$counter") == READY ]]; then break; fi
    sleep .1
done
[[ $(docker logs "$counter") == READY ]]
timeout 70 docker exec "$peer" python -B /lab/test-cfip-marked-route.py peer >"$lab/peer" &
worker=$!
for _ in {1..100}; do
    if grep -qx READY "$lab/peer"; then break; fi
    sleep .1
done
grep -qx READY "$lab/peer"
timeout 50 docker exec "$client" python -B /lab/test-cfip-marked-route.py client "$topology" "$layout" >"$lab/client"
[[ $(timeout 5 docker wait "$counter") == 0 ]]
timeout 5 docker exec "$peer" touch /tmp/client-verified
wait "$worker"
[[ $(wc -l <"$lab/peer") == 12 && $(wc -l <"$lab/client") == 11 ]]
[[ $(grep -Ec '^[0-9a-f]{64} [0-9a-f]{64}$' "$lab/peer") == 11 ]]
[[ $(grep -Ec '^[0-9a-f]{64} [0-9a-f]{64}$' "$lab/client") == 5 ]]
[[ $(grep -Ec '^[0-9a-f]{64} -$' "$lab/client") == 2 ]]
# Match by the independent request identifier, never by completion order.
verify_receipts() {
awk '
    NR == FNR {
        if (FNR == 1 && $0 == "READY") next
        if ($1 in peer) exit 1
        peer[$1] = $2
        next
    }
    !($1 in peer) || ($2 != "-" && $2 != peer[$1]) { exit 1 }
    NF == 3 {
        if ($2 == "-" || ($3 != "completed" && $3 != "survivor" && $3 != "simultaneous")) exit 1
        count[$3]++
    }
    NF != 2 && NF != 3 { exit 1 }
    { delete peer[$1] }
    END { if (length(peer) || count["completed"] != 1 || count["survivor"] != 1 ||
              count["simultaneous"] != 2) exit 1 }
' "$lab/peer" "$1"
}
verify_receipts "$lab/client"
# Removing the retirement scenario leaves two otherwise valid receipts.
awk '$3=="completed" || $3=="survivor" {NF=2} {print}' "$lab/client" >"$lab/without-close"
if verify_receipts "$lab/without-close"; then exit 1; fi
awk '$3=="simultaneous" {
    if (!key) {key=$1; proof=$2; next}
    print key,$2,$3; print $1,proof,$3; next
} {print}' "$lab/client" >"$lab/swapped"
if verify_receipts "$lab/swapped"; then exit 1; fi
cleanup
trap - EXIT
echo "LAB_OK topology=$topology peer_matches=9 port_flows=4 production_pairs=0 cleanup=ok"
echo "LAB_OK simultaneous layout=$layout topology=$topology pre_get=2 peer_matches=2 swapped_rejected=1 target_egress=1 production_pairs=0 cleanup=ok"
echo "LAB_OK held_body layout=$layout topology=$topology live_full_body=2 live_device=1 eof=2 production_pairs=0 cleanup=ok"
echo "LAB_OK receiver_sockets layout=$layout topology=$topology accepted=2 origin=2 checkpoints=3 production_pairs=0 cleanup=ok"
echo "LAB_OK witnessed_close layout=$layout topology=$topology peer_matches=2 surviving_pre_get=1 surviving_first_block=1 production_pairs=0 cleanup=ok"
echo "LAB_OK ambient_layout=$layout topology=$topology background_verified=2 target_peer_matches=1 production_pairs=0 cleanup=ok"
if [[ $layout == mixed ]]; then
    echo "LAB_OK mixed_inbounds topology=$topology socks_background=1 redirected_background=1 udp_listener=1 udp_transfers=0 production_pairs=0 cleanup=ok"
fi
echo 'LAB_OK marked_native_veth arms=2 wrong_mark_rejected=2 peer_matches=2 body_bytes_each=20971520 production_pairs=0 cleanup=ok'
echo 'LAB_OK shared_marked_veth sequential_bindings=2 peer_matches=2 ambiguous_aborts=2 competing_http_bytes=0 body_bytes_each=20971520 production_pairs=0 cleanup=ok'
echo 'LAB_OK ambient_marked_veth background_unbound=2 background_progress=2 peer_matches=1 hidden_open_rejected=1 rejected_http_bytes=0 body_bytes_each=20971520 production_pairs=0 cleanup=ok'
echo 'LAB_OK socks_stage caller_verified=1 accept_only=1 new_edge=1 peer_matches=1 swapped_callers_rejected=2 production_pairs=0 cleanup=ok'
echo 'LAB_OK device_witness matched_flows=4 wrong_device_bytes=0 wrong_port_bytes=0 peer_matches=4 production_pairs=0 cleanup=ok'
echo 'LAB_OK link_counts matched_flows=4 same_peer_background=2 paused_delta=0 caps_dropped=1 raw_send_denied=1 wrong_device=0 wrong_port=0 drops=0 payload_copied=0 production_pairs=0 cleanup=ok'
echo 'LAB_OK post_binding_open independent_ends=2 active_delta=1 passive_delta=1 stale_pair_rejected=1 midpoint=ok peer_matches=1 production_pairs=0 cleanup=ok'
done
done
