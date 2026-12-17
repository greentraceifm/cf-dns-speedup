#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source lib/cfip-observer-v1.sh
fail() { echo "observer failed: $1" >&2; exit 1; }
pair='127.0.0.1:50000 192.0.2.1:50001'
port=1070 byte_edge=104.21.34.75
table() {
  printf 'sl local_address rem_address st\n'
  printf '1: 0100007F:C350 0100007F:042E 01 - - - - - 71\n'
  printf '2: 0100007F:042E 0100007F:C350 01 - - - - - 72\n'
  printf '3: 010200C0:C351 4B221568:01BB 01 - - - - - %s\n' "$inode"
  printf 'sl local_address remote_address st\n'
  printf '4: 010200C0:C352 010200C0:01BB 08 - - - - - 98\n'
}
drill_timeout() { table; }
drill_stat() { proc_birth=$generation_seen proc_state=S; }
cfip_owns_sockets() { [[ $* == '200 71' || $* == "100 72 $inode" ]]; }
inode=73 pid=100 curl_pid=200 generation_seen=42 birth=42 curl_birth=42
observer_id="" observer_trace="" observer_frames=0 last_size=0 last_reply=0
cfip_observe_frame "$pair" 5 6 || fail first
last_size=5 last_reply=6
cfip_observe_frame "$pair" 10 12 || fail second
[[ $observer_frames == 2 ]] || fail progress
byte_pair=$pair observed=$pair byte_frames=2 byte_valid=1 started=1800000000 attempted_legs=1 local_port=50000
[[ $(cfip_observe_finish) =~ ^CFIP_FLOW_V1=1\ 104.21.34.75\ 2\ [a-f0-9]{64}$ ]] || fail summary
observed='127.0.0.1:50000 192.0.2.1:50002'
if cfip_observe_finish; then fail wrong_outbound; fi
observed=$pair
local_port=50001
if cfip_observe_finish; then fail caller; fi
inode=97
if cfip_observe_frame "$pair" 15 16; then fail reuse; fi
inode=73 generation_seen=43
if cfip_observe_frame "$pair" 15 16; then fail restart; fi
generation_seen=42
if cfip_observe_frame "$pair" 3 4; then fail regression; fi
check() { cfip_socket_ids "${pair% *}" "$port" "${pair#* }" "$byte_edge" >/dev/null; }
if table | sed 's/4B221568/4B221569/' | check; then fail peer; fi
if table | sed '/^3:/d' | check; then fail closed; fi
if table | sed '/^2:/d' | check; then fail inbound; fi
if table | sed 's/010200C0:01BB/4B221568:01BB/' | check; then fail competing; fi
if table | sed 's/ 73$/ 72/' | check; then fail duplicate; fi
table | sed 's/0100007F:/0000000000000000FFFF00000100007F:/g' | check || fail tcp6
echo 'CFIP_OBSERVER_FIXTURES=PASS'
