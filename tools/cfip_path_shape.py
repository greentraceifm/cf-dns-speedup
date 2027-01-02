"""Read-only comparison of the pinned VM36 profile and a proposed native child."""
import argparse
import base64
import gzip
import json
from pathlib import Path
import re
import shlex
import time

import cfip_path_review as review
import cfip_rotation as rotation

FILTER = Path(__file__).resolve().parents[1] / "lib/cfip-direct-v1.jq"
ACCOUNTING = FILTER.with_name("cfip-path-accounting-v1.awk")
DIAG = FILTER.with_name("cfip-diag-v2.c")
SOCKET_AUDIT = FILTER.with_name("cfip-socket-audit-v1.sh")
TLS_CHECK = FILTER.with_name("cfip_tls_check.py")
SOCKET_AUDIT_SHA = "e3198894864875265c5728198f369f462684c4cd0f9e110e123949f97c8b6c40"
COUNTER = FILTER.with_name("cfip-counter-v2.sh")
COUNTER_SHA = "717b606bed563af2149db52677e763787aab5033f88d972849a3ba555eb07bea"
TLS_CHECK_SHA = "104a35bef5b26e1b7072ef7bae4a79e0047926e781880c0cb612250750e85f9f"
DIAG_SOURCE = "7be2c2b833468b80cb98fef2b352a197d613d860c622889032cae8d20a7992cb"
DIAG_ARTIFACT = "aaf5bdb52c09058f903a9f5a7e35275f4aea3e3ffa819c69fd56652d89c955d3"
EXECUTOR = "331da714f0df9b661e8b050d1efd3e9b0a883acfa57ad4432353cc28593968ef"
FLAGS = {"tls_sniff", "process_config", "native_dial", "mark_present", "socket_options",
         "transport", "fixed_address", "restricted"}
RECEIVER_FLAGS = {"workers_suffix", "pages_suffix", "same_sni", "same_dial_name", "same_download_host"}
# Only suffix and equality checks leave VM36. A hostname cannot attest a deployment.
RECEIVER_FILTER = r"""
def cfip_receiver($download):
  # VM36 ships jq without the optional regular expression library.
  def valid_label:
    length >= 1 and length <= 63 and
    (startswith("-") or endswith("-") | not) and
    all(explode[]; . == 45 or (. >= 48 and . <= 57) or (. >= 97 and . <= 122));
  def hostname:
    ascii_downcase | rtrimstr(".") |
    if length <= 253 and (split(".") | length >= 2 and all(.[]; valid_label))
    then . else error("invalid name") end;
  .outbounds[0] as $out |
  $out.streamSettings as $s |
  if ($s.wsSettings.headers != null and
      ($s.wsSettings.headers | type != "object" or any(keys[]; ascii_downcase == "host")))
  then error("ambiguous host") else . end |
  ($s.wsSettings.host | hostname) as $host |
  {workers_suffix:($host | endswith(".workers.dev")),
   pages_suffix:($host | endswith(".pages.dev")),
   same_sni:($host == ($s.tlsSettings.serverName | hostname)),
   same_dial_name:($host == ($out.settings.address | hostname)),
   same_download_host:($host == ($download | hostname))};
"""
# These are differences in the pinned rehearsal script, not live traffic observations.
LEGACY_GAPS = ["dialer_proxy", "sniffing", "policy", "env", "version"]
# PassWall 26.12.26-1, upstream tag e32f9c4320fb316afb6c32cef9b5882f667a67f1.
PASSWALL = {
    "/usr/share/passwall/test.sh": "dcb6995e1243da96ef021fb5de2d9844cf640d7f603a32a851def6e33af38d18",
    "/usr/share/passwall/app.sh": "a6cc895656e96d582b4d42f7dba2204489d69cae58e5a676a00c63e13025189a",
    "/usr/lib/lua/luci/controller/passwall.lua": "e43477daff97ca02711d187995f25b77d14bb4cb75d1b82998dee3586d9516ec",
    "/usr/lib/lua/luci/passwall/util_xray.lua": "46826701b9ace8381ae15b9aa50e6a99673462fc842645c642cc1f104791896f",
}
# 27.1.1-1, b68d07151acf7ececda2e00194d337a77bdf3562. Match whole releases, never individual files.
PASSWALL_27 = {
    **PASSWALL,
    "/usr/share/passwall/app.sh": "72a526369bbba14e2400a2f88ff04fffcbea0a606ea47e47bbe3e608c1f58928",
    "/usr/lib/lua/luci/controller/passwall.lua": "e5f05dcd3c486eb93f902fa4e240d914d4e8add50ac16a3bf9c5a1e46251fc2f",
    "/usr/lib/lua/luci/passwall/util_xray.lua": "f5d84550953ba738290a9a2b85cf8a42771d24778f8fdf5e6d797496008d56bf",
}


def shared_baseline(active: str, *, accounting: bool = False) -> dict:
    """Count ambient TCP activity on the router. Never export socket identities."""
    address = rotation.source.project_ip(active)
    edge = address.packed[::-1].hex().upper() + ":01BB"
    paths = " ".join(PASSWALL)
    sample = """first=$(counts)
sleep 2
last=$(counts)
frames=$(printf '%s\\n' "$first" "$last")"""
    if accounting:
        sample = r"""set -o pipefail
read_frames() {
    for n in 1 2; do
        if [ "$n" = 2 ]; then sleep 2 || return 1; fi
        [ "$(cat /proc/sys/net/netfilter/nf_conntrack_acct)" = 1 ] || return 1
        printf 'CFIP_FRAME\n'
        timeout 3 cat /proc/"$pid"/fdinfo/[0-9]* /proc/net/tcp /proc/net/tcp6 || return 1
        for pass in 1 2 3 4; do
            printf 'CFIP_TRACK\n'
            timeout 2 cat /proc/net/nf_conntrack || return 1
        done
    done
}
frames=$(read_frames | timeout 10 awk -v edge="$edge" -v active=ACTIVE PROGRAM) || exit 1
""".replace("ACTIVE", str(address)).replace("PROGRAM", shlex.quote(ACCOUNTING.read_text("ascii")))
    payload = r"""set -eu
export LC_ALL=C
edge=EDGE_HEX
files() {
    for file in PINNED_FILES; do
        [ -f "$file" ] && [ ! -L "$file" ] || exit 1
        hash=$(sha256sum <"$file") || exit 1
        printf '%s\n' "${hash%% *}"
    done
}
identity() {
    pid=$(pidof xray) || exit 1
    case "$pid" in ''|*[!0-9]*) exit 1 ;; esac
    awk -v pid="$pid" '$1==pid && $2=="(xray)" && $22>0 {print pid,$22;ok=1} END{exit !ok}' "/proc/$pid/stat"
}
opens() {
    awk '$1=="Tcp:" && ++n==1 {for(i=2;i<=NF;i++){if($i=="ActiveOpens")a=i;if($i=="PassiveOpens")b=i};next}
         $1=="Tcp:" && n==2 && a && b && $a~/^[0-9]+$/ && $b~/^[0-9]+$/ {print $a,$b;ok=1}
         END{exit !(n==2 && ok)}' /proc/net/snmp
}
counts() {
    # Only established and transitional sockets owned by the current Xray.
    # A descriptor disappearing mid-read makes this diagnostic unavailable.
    timeout 3 awk -v edge="$edge" '
        $1=="ino:" {if($2!~/^[0-9]+$/)bad=1; owners[$2]=1; next}
        $1=="sl" && $2=="local_address" {tables++; next}
        tables && $1~/^[0-9]+:$/ {
            if(NF<10 || $10!~/^[0-9]+$/){bad=1;next}
            if($10==0 || !($10 in owners) || $4=="0A")next
            dst=$3; sub(/^0000000000000000FFFF0000/,"",dst)
            if($4=="01"){est++;if(dst==edge)matching++}else changing++
        }
        END{if(bad || tables!=2 || !length(owners))exit 1;print est+0,matching+0,changing+0}
    ' /proc/"$pid"/fdinfo/[0-9]* /proc/net/tcp /proc/net/tcp6
}
hashes=$(files)
before=$(identity)
pid=${before%% *}
start=$(opens)
SAMPLE
finish=$(opens)
after=$(identity)
checked=$(files)
[ "$before" = "$after" ] && [ "$hashes" = "$checked" ] || exit 1
printf '%s\n' "$hashes" "$start" "$frames" "$finish"
""".replace("EDGE_HEX", edge).replace("PINNED_FILES", paths).replace("SAMPLE", sample)
    raw = rotation.source._read_bytes(rotation.source.VM36 + " --stdin",
                                      payload=payload.encode("ascii"), timeout=20)
    for release, files in (("26.12.26-1", PASSWALL), ("27.1.1-1", PASSWALL_27)):
        header = ("\n".join(files[path] for path in PASSWALL) + "\n").encode("ascii")
        if raw.startswith(header):
            break
    else:
        raise ValueError("unreviewed passwall files")
    rows = raw[len(header):].split(b"\n")
    widths = (2, 3, 3, 6, 2) if accounting else (2, 3, 3, 2)
    if len(rows) != len(widths)+1 or rows[-1]:
        raise ValueError("counter framing")
    result = []
    for line, width in zip(rows[:-1], widths, strict=True):
        numbers = line.split(b" ")
        if len(numbers) != width or any(not re.fullmatch(rb"0|[1-9][0-9]{0,19}", n) for n in numbers):
            raise ValueError("counter format")
        result.append(list(map(int, numbers)))
    start, first, last, *extra, finish = result
    if (any(a > b or b >= 2**64 for a, b in zip(start, finish))
            or any(match > total or total + changing > 2**24 for total, match, changing in (first, last))):
        raise ValueError("counter drift")

    def summary(row: list[int]) -> dict:
        return dict(established=row[0], same_peer=row[1], transitional=row[2])

    details = {}
    if accounting:
        common, moving, warm1, warm2, missing1, missing2 = extra[0]
        complete = missing1 == missing2 == 0
        if (not 0 <= moving <= common <= min(first[1], last[1]) or max(first[1], last[1]) > 1024
                or max(warm1, missing1) > first[1] or max(warm2, missing2) > last[1]
                or not complete and moving):
            raise ValueError("inconsistent accounting")
        details["accounting"] = dict(complete=complete, warmup_gaps=[warm1, warm2],
                                     missing=[missing1, missing2], common=common,
                                     moving=moving if complete else None, appeared=last[1]-common,
                                     disappeared=first[1]-common, cookie_verified=False)
    return dict(status="DIAGNOSTIC_ONLY", passwall_release=release, verified_files=len(PASSWALL),
                first=summary(first), last=summary(last), namespace_active_opens=finish[0]-start[0],
                namespace_passive_opens=finish[1]-start[1], request_binding_verified=False,
                egress_verified=False, production_samples=0, **details)


def profile_filter(source: str, *, receiver: bool) -> str:
    """Only the final booleans may leave jq."""
    return source + (RECEIVER_FILTER if receiver else "") + """
      if length != 1 then error("profile count") else .[0] end |
      .outbounds[1].protocol as $direct |
      if (.inbounds | length) != 3 or
         (([.outbounds[].protocol] == ["vmess","freedom","blackhole"] or
           (($direct=="freedom" or $direct=="direct") and
            [.outbounds[].protocol] == ["vmess",$direct,$direct] and
            .outbounds[1].tag=="direct" and .outbounds[1].settings=={firewall:[{action:"allow"}]} and
            .outbounds[2]=={tag:"blackhole",protocol:$direct,
              settings:{firewall:[{action:"block",delay:0,logLevel:"none"}]}})) | not) or
         .outbounds[0].settings.address != "auto.greentraceifm.top" or
         .outbounds[0].settings.port != 443
      then error("layout") else . end |
      {source:1070,port:19170,target_port:443,
       host:"greentrace-speedtest.pages.dev",ip:$ip,account:{}} as $spec |
      cfip_shape($spec)""" + (" + cfip_receiver($spec.host)" if receiver else "") + """ |
      if all(.[];type=="boolean") then . else error("redaction") end
    """


def inspect_profile(source: str, profile: str, active: str, *, receiver: bool = False) -> dict:
    if not review.q.HASH.fullmatch(profile) or str(rotation.source.project_ip(active)) != active:
        raise ValueError("identity")
    program = profile_filter(source, receiver=receiver)
    payload = f"""set -eu
export LC_ALL=C
config=/tmp/etc/passwall/acl/default/global.json
identity() {{
    pid=$(pidof xray) || exit 1
    case "$pid" in ''|*[!0-9]*) exit 1 ;; esac
    [ -f "$config" ] && [ ! -L "$config" ] && [ "$(wc -c <"$config")" -le 131072 ] || exit 1
    args=$(tr '\\000' '\\n' <"/proc/$pid/cmdline" | tail -n +2) || exit 1
    [ "$args" = "$(printf 'run\\n-c\\n%s' "$config")" ] || exit 1
    hash=$(sha256sum <"$config") || exit 1
    [ "${{hash%% *}}" = "{profile}" ] || exit 1
    awk -v pid="$pid" '$1==pid && $2=="(xray)" && $22>0 {{print pid,$22;ok=1}} END{{exit !ok}}' "/proc/$pid/stat"
}}
before=$(identity)
flags=$(timeout 5 jq -ces --arg ip {active} {shlex.quote(program)} "$config" 2>/dev/null)
mark=$(jq -er '.outbounds[0].streamSettings.sockopt.mark | select(type=="number" and .>0 and .<=4294967295 and .==floor)' "$config" 2>/dev/null)
lookup() {{
    route=$(timeout 3 ip -j -4 route get {active} mark "$1" ipproto tcp dport 443 2>/dev/null) || exit 1
    printf '%s\\n' "$route" | jq -ce --arg ip {active} '
        if length==1 and .[0].dst==$ip and (.[0].dev|type)=="string" and
           (.[0].prefsrc|type)=="string" and (.[0].type // "unicast")=="unicast"
        then .[0] | [.dev,.prefsrc,.gateway,.table] else error("route") end' 2>/dev/null
}}
marked=$(lookup "$mark")
plain=$(lookup 0)
[ "$marked" = "$(lookup "$mark")" ] && [ "$plain" = "$(lookup 0)" ] || exit 1
after=$(identity)
[ "$before" = "$after" ]
if [ "$marked" = "$plain" ]; then echo SAME; else echo DIFFERENT; fi
printf '%s\\n' "$flags"
"""
    raw = rotation.source._read_bytes(rotation.source.VM36 + " --stdin",
                                      payload=payload.encode("ascii"), timeout=25)
    route, _, raw = raw.partition(b"\n")
    if (route not in (b"SAME", b"DIFFERENT") or len(raw) > 512 or raw.count(b"\n") != 1
            or not raw.endswith(b"\n")):
        raise ValueError("framing")
    flags = json.loads(raw)
    expected = FLAGS | RECEIVER_FLAGS if receiver else FLAGS
    if (not isinstance(flags, dict) or flags.keys() != expected or any(flags[k] is not True for k in FLAGS)
            or any(type(v) is not bool for v in flags.values())
            or raw != json.dumps(flags, separators=(",", ":")).encode("ascii") + b"\n"):
        raise ValueError("profile mismatch")
    result = dict(projection={k: flags[k] for k in FLAGS}, marked_vs_unmarked_lookup=route.decode("ascii"))
    if receiver:
        hints = {k: flags[k] for k in RECEIVER_FLAGS}
        if (hints["workers_suffix"] and hints["pages_suffix"]
                or hints["same_download_host"] and not hints["pages_suffix"]
                or hints["same_dial_name"] and (hints["workers_suffix"] or hints["pages_suffix"])):
            raise ValueError("receiver")
        result["receiver"] = dict(**hints, deployment_verified=False, request_binding_verified=False)
    return result


def diag_artifact() -> bytes:
    """Build on the fixed maintenance host. Never accept a new compiler output automatically."""
    source = DIAG.read_bytes()
    if rotation.inv.digest(source) != DIAG_SOURCE:
        raise ValueError("diagnostic source")
    build = """set -eu
umask 077
work=$(mktemp -d /tmp/cfip-compat.XXXXXXXX)
trap 'rm -f "$work/diag"; rmdir "$work"' EXIT
LC_ALL=C timeout 15 /usr/bin/cc -x c -std=gnu11 -static -O2 -Wall -Wextra -Werror -s -o "$work/diag" -
cat "$work/diag"
"""
    image = rotation.source._read_bytes(build, payload=source, timeout=25)
    if rotation.inv.digest(image) != DIAG_ARTIFACT:
        raise ValueError("diagnostic artifact")
    return image


def checked_program(path: Path, expected: str) -> str:
    source = path.read_bytes()
    if rotation.inv.digest(source) != expected:
        raise ValueError("unreviewed diagnostic program")
    return source.decode("ascii")


def socket_capability(active: str, current: dict, image: bytes, *, local_tuple: bool = False,
                      ingress: bool = False, connect: bool = False, tls: bool = False,
                      counter: bool = False) -> dict:
    address = rotation.source.project_ip(active)
    if (sum((local_tuple, ingress, connect, tls, counter)) > 1 or str(address) != active or not review.q.calibration.valid_environment(current)
            or rotation.inv.digest(image) != DIAG_ARTIFACT):
        raise ValueError("socket parameters")
    edge = address.packed[::-1].hex().upper() + ":01BB"
    args = shlex.join([DIAG_ARTIFACT, active, edge, current["profile"], current["binary"]])
    if local_tuple:
        args += " local_tuple"
    if ingress:
        args += " ingress"
    if connect:
        args += " connect"
    if tls:
        args += " tls"
    program = checked_program(SOCKET_AUDIT, SOCKET_AUDIT_SHA)
    if counter:
        program += "\n" + checked_program(COUNTER, COUNTER_SHA)
        args += " counter"
    program += "\nrun_socket_audit " + args
    encoded = base64.encodebytes(gzip.compress(image, mtime=0))
    # Replace the input shell before any handshake bytes are exchanged.
    prefix, channel = ("exec ", "3<&0 ") if tls else ("", "")
    command = f"{prefix}timeout 20 /bin/bash -c {shlex.quote(program)} {channel}2>/dev/null <<'CFIP_IMAGE'\n"
    payload = command.encode("ascii") + encoded + b"CFIP_IMAGE\n"
    if tls:
        helper = checked_program(TLS_CHECK, TLS_CHECK_SHA)
        remote = shlex.join(["timeout", "35", "python3", "-I", "-B", "-c", helper, rotation.inv.digest(payload)])
        raw = rotation.source._read_bytes(remote, payload=payload, timeout=45)
        marker = b"TLS_CLIENT_VERIFIED "
        observed = raw.startswith(marker)
        status = raw.removeprefix(marker)
        not_staged = (b"TLS_CODEC_UNAVAILABLE\n", b"INGRESS_LOCK_UNAVAILABLE\n", b"HEALTH_WINDOW_UNAVAILABLE\n")
        allowed = ((b"LOCAL_TLS_DELTA_OBSERVED\n", b"OUTBOUND_DELTA_AMBIGUOUS\n",
                    b"OUTBOUND_TRANSITION\n", b"OUTBOUND_SAME_PEER_CONFLICT\n",
                    b"OUTBOUND_IDENTITY_REUSED\n", b"OUTBOUND_BASELINE_LOST\n",
                    b"OUTBOUND_OTHER_ADDED\n", b"OUTBOUND_NO_NEW_EDGE\n",
                    b"OUTBOUND_POST_UNREADABLE\n", b"OUTBOUND_FINAL_UNREADABLE\n",
                    b"OUTBOUND_FINAL_CHANGED\n",
                    b"OUTBOUND_EARLY_CONFLICT\n", b"OUTBOUND_EARLY_UNCONFIRMED\n",
                    b"OUTBOUND_EARLY_TRANSITION\n", b"OUTBOUND_EARLY_IDENTITY_REUSED\n",
                    b"OUTBOUND_EARLY_BASELINE_LOST\n", b"OUTBOUND_EARLY_OTHER_ADDED\n",
                    b"OUTBOUND_EARLY_NO_NEW_EDGE\n", b"OUTBOUND_EARLY_UNREADABLE\n",
                    b"OUTBOUND_EARLY_SOCKET_UNCONFIRMED\n",
                    b"OUTBOUND_HANDSHAKE_CHANGED\n",
                    b"OUTBOUND_TUPLE_UNCONFIRMED\n", b"OPEN_COUNT_AMBIGUOUS\n") if observed else
                   (*not_staged, b"TLS_UNCONFIRMED\n", b"INCONCLUSIVE\n", b"PRECONNECT_UNSTABLE\n",
                    b"CONNECT_UNCONFIRMED\n", b"PREHELLO_UNSTABLE\n"))
        if status not in allowed:
            raise ValueError("TLS receipt")
        return dict(status=status.decode("ascii").strip(), artifact_sha256=DIAG_ARTIFACT,
                    cleanup_verified=status not in not_staged,
                    client_tls_verified=observed, peer_acceptance_verified=False,
                    local_connect_delta=status == b"LOCAL_TLS_DELTA_OBSERVED\n",
                    http_scope="inner_target", http_requested=False, request_binding_verified=False,
                    egress_verified=False, production_samples=0)
    raw = rotation.source._read_bytes(rotation.source.VM36 + " --stdin", payload=payload, timeout=35)
    if counter:
        skipped = (b"INGRESS_LOCK_UNAVAILABLE\n", b"HEALTH_WINDOW_UNAVAILABLE\n")
        if raw not in (*skipped, b"LOCAL_COUNTER_OBSERVED\n", b"LOCAL_COUNTER_TIMEOUT\n",
                       b"LOCAL_COUNTER_READ_FAILED\n", b"LOCAL_COUNTER_MISSING\n",
                       b"LOCAL_COUNTER_REJECTED\n", b"INCONCLUSIVE\n"):
            raise ValueError("counter receipt")
        return dict(status=raw.decode("ascii").strip(), artifact_sha256=DIAG_ARTIFACT,
                    counter_sha256=COUNTER_SHA, cleanup_verified=raw not in skipped,
                    loopback_live_verified=raw == b"LOCAL_COUNTER_OBSERVED\n",
                    final_verified=False, connect_requested=False, request_binding_verified=False,
                    egress_verified=False, production_samples=0)
    if connect:
        if raw not in (b"LOCAL_CONNECT_DELTA_OBSERVED\n", b"INGRESS_LOCK_UNAVAILABLE\n", b"INCONCLUSIVE\n",
                       b"PRECONNECT_UNSTABLE\n", b"CONNECT_UNCONFIRMED\n", b"OUTBOUND_DELTA_AMBIGUOUS\n",
                       b"OUTBOUND_TUPLE_UNCONFIRMED\n", b"OPEN_COUNT_AMBIGUOUS\n"):
            raise ValueError("connect receipt")
        return dict(status=raw.decode("ascii").strip(), artifact_sha256=DIAG_ARTIFACT,
                    cleanup_verified=raw != b"INGRESS_LOCK_UNAVAILABLE\n",
                    local_connect_delta=raw == b"LOCAL_CONNECT_DELTA_OBSERVED\n",
                    http_scope="inner_target", http_requested=False, request_binding_verified=False,
                    egress_verified=False, production_samples=0)
    if ingress:
        if raw not in (b"LOCAL_GREETING_OBSERVED\n", b"INGRESS_LOCK_UNAVAILABLE\n", b"INCONCLUSIVE\n"):
            raise ValueError("ingress receipt")
        return dict(status=raw.decode("ascii").strip(), artifact_sha256=DIAG_ARTIFACT,
                    cleanup_verified=raw != b"INGRESS_LOCK_UNAVAILABLE\n",
                    caller_and_inbound_verified=raw == b"LOCAL_GREETING_OBSERVED\n",
                    connect_requested=False, request_binding_verified=False,
                    egress_verified=False, production_samples=0)
    expected = b"LOCAL_TUPLE_OBSERVED\n" if local_tuple else b"SOCKET_OBSERVED\n"
    if raw not in (expected, b"MARK_ABSENT\n", b"MARK_MISMATCH\n", b"INCONCLUSIVE\n"):
        raise ValueError("socket receipt")
    return dict(status=raw.decode("ascii").strip(), artifact_sha256=DIAG_ARTIFACT,
                cookie_and_mark_observed=raw == expected, cleanup_verified=True,
                local_reverse_tuple_matched=True if local_tuple and raw == expected else None,
                request_binding_verified=False, egress_verified=False, production_samples=0)


def check_window(stamp: int | None = None) -> None:
    now = int(time.time())
    if stamp is not None and not stamp <= now <= stamp+120:
        raise ValueError("protected window: stale snapshot")
    if any(rotation.schedule.protected_time(t) or rotation.schedule.windows_task(t)
           for t in range(now-rotation.schedule.FINISH, now+121)):
        raise ValueError("protected window")


def blocked_reason(error: Exception) -> str:
    # Never propagate arbitrary exception text from a host or a configuration.
    codes = {
        "protected window": "protected_window",
        "protected window: stale snapshot": "stale_snapshot",
        "unstable snapshot": "unstable_snapshot",
        "executor": "executor_mismatch",
        "environment": "environment_mismatch",
        "diagnostic source": "diagnostic_source_mismatch",
        "diagnostic artifact": "diagnostic_artifact_mismatch",
        "unreviewed diagnostic program": "diagnostic_program_mismatch",
        "health phase receipt": "invalid_health_receipt",
        "TLS receipt": "invalid_tls_receipt",
        "counter receipt": "invalid_counter_receipt",
    }
    if type(error) is ValueError and len(error.args) == 1 and isinstance(error.args[0], str):
        return codes.get(error.args[0], "unconfirmed")
    return "unconfirmed"


def align_health_frame() -> bool:
    program = checked_program(SOCKET_AUDIT, SOCKET_AUDIT_SHA)
    payload = ("exec timeout 66 /bin/bash -s <<'CFIP_PHASE'\n" + program +
               "\nif await_health_frame; then echo READY; else echo SKIP; fi\nCFIP_PHASE\n")
    raw = rotation.source._read_bytes(rotation.source.VM36 + " --stdin",
                                      payload=payload.encode("ascii"), timeout=76)
    if raw not in (b"READY\n", b"SKIP\n"):
        raise ValueError("health phase receipt")
    return raw == b"READY\n"


def counter_resources() -> None:
    """Separate SSH reads after the diagnostic shell and inherited lock FDs exit."""
    check = r"""
set -eu
[[ -d /tmp && -r /tmp && -x /tmp && ! -L /tmp ]]
shopt -s nullglob
files=(/tmp/cfip-compat.* /tmp/cfip-kdiag.*)
(( ${#files[@]} == 0 )) || exit 1
for file in /proc/[0-9]*/exe; do
    exe=$(readlink "$file" 2>/dev/null) || continue
    case "$exe" in /tmp/cfip-compat.*|/tmp/cfip-kdiag.*) exit 1 ;; esac
done
"""
    locks = r"""
for file in /tmp/{cfip-sidecar-auto-sync,cfip-candidate-gate,cf-dns-speedup,cf-dns-speedup-passwall-node-observe}.lock; do
    [[ -f $file && ! -L $file ]]
    exec {fd}<"$file"
    flock -n "$fd"
    [[ ! -L $file && $file -ef /proc/$BASHPID/fd/$fd ]]
    exec {fd}<&-
done
"""
    for remote, extra in (("timeout 8 /bin/bash -s", ""), (rotation.source.VM36+" --stdin", locks)):
        program = check + extra + "\necho CLEAN\n"
        if extra:
            program = "exec timeout 8 /bin/bash -s <<'CFIP_RESOURCES'\n" + program + "CFIP_RESOURCES\n"
        if rotation.source._read_bytes(remote, payload=program.encode("ascii"), timeout=20) != b"CLEAN\n":
            raise ValueError("counter resource check")


def audit(pin: str, *, observe_shared: bool = False, observe_accounting: bool = False,
          observe_socket: bool = False, observe_local_tuple: bool = False, receiver: bool = False,
          observe_ingress: bool = False, observe_connect: bool = False, observe_tls: bool = False,
          align_health: bool = False, observe_counter: bool = False) -> dict:
    if align_health and not (observe_tls or observe_counter):
        raise ValueError("health alignment requires TLS observation or counter check")
    if sum((observe_socket, observe_local_tuple, observe_ingress, observe_connect, observe_tls, observe_counter)) > 1:
        raise ValueError("separate socket observation required")
    if not review.q.HASH.fullmatch(pin) or rotation.executor_digest() != EXECUTOR:
        raise ValueError("executor")
    if observe_counter:
        check_window()
        counter_resources()
    _, stamp, slots = rotation.preflight()
    current = rotation.current_environment(slots["auto"])
    if (not review.q.calibration.valid_environment(current) or current["executor"] != EXECUTOR
            or review.fingerprint(current) != pin):
        raise ValueError("environment")
    source = FILTER.read_text("ascii")
    comparison = inspect_profile(source, current["profile"], slots["auto"], receiver=receiver)
    if observe_shared or observe_accounting:
        comparison["shared_baseline"] = shared_baseline(slots["auto"], accounting=observe_accounting)
    if observe_socket or observe_local_tuple or observe_ingress or observe_connect or observe_tls or observe_counter:
        try:
            image = diag_artifact()
            check_window(stamp)
            ready = not align_health or align_health_frame()
            if align_health:
                comparison["health_phase"] = "ready" if ready else "skipped"
                check_window(stamp)
            if ready:
                comparison["socket_capability"] = socket_capability(slots["auto"], current, image,
                                                                     local_tuple=observe_local_tuple,
                                                                     ingress=observe_ingress, connect=observe_connect,
                                                                     tls=observe_tls, counter=observe_counter)
        finally:
            if observe_counter:
                counter_resources()
                comparison["resource_recheck"] = "clean"
    checked = rotation.current_environment(slots["auto"])
    _, end, occupied = rotation.source.read_live_slots()
    if (current != checked or slots != {k: str(v) for k, v in occupied.items()}
            or not stamp <= end <= stamp + 180 or abs(time.time() - end) > 90
            or rotation.executor_digest() != EXECUTOR or source != FILTER.read_text("ascii")):
        raise ValueError("unstable snapshot")
    return dict(schema="cfip.path.shape.v1", epoch=end, environment_sha256=pin,
                projection_sha256=rotation.inv.digest(source.encode("ascii")),
                status="DIAGNOSTIC_ONLY" if observe_connect or observe_tls or observe_counter else "STATIC_ONLY",
                reviewed_executor_gaps=LEGACY_GAPS, **comparison,
                remaining=["address_selection", "marked_egress", "production_request_binding",
                           "same_address_calibration", "independent_review"],
                production_samples=0, production_authorized=False, apply=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment-pin", required=True)
    parser.add_argument("--receiver", action="store_true",
                        help="Classify the configured WebSocket host without returning any names")
    parser.add_argument("--observe-shared", action="store_true",
                        help="Check pinned PassWall files and count ambient TCP opens without any test traffic")
    parser.add_argument("--observe-accounting", action="store_true",
                        help="Compare Xray sockets with VM36 conntrack counters locally, returning counts only")
    parser.add_argument("--observe-socket", action="store_true",
                        help="Temporarily stage the pinned diagnostic for one existing VM36 socket")
    parser.add_argument("--observe-local-tuple", action="store_true",
                        help="Bracket two VM36 reverse-tuple checks with the same pinned socket observation")
    parser.add_argument("--observe-ingress", action="store_true",
                        help="Exchange a loopback SOCKS greeting only, without a destination or CONNECT")
    parser.add_argument("--observe-counter", action="store_true",
                        help="Double-read counters for the same owned loopback greeting, without CONNECT")
    parser.add_argument("--observe-connect", action="store_true",
                        help="Request a single SOCKS connection without sending HTTP to the inner target")
    parser.add_argument("--observe-tls", action="store_true",
                        help="Verify one TLS handshake without sending HTTP to the inner target")
    parser.add_argument("--align-health", action="store_true",
                        help="Wait for at most one healthy frame before a single TLS or counter lock attempt")
    args = parser.parse_args()
    try:
        if any((args.observe_socket, args.observe_local_tuple, args.observe_ingress,
                args.observe_connect, args.observe_tls, args.observe_counter)):
            check_window()
        result = audit(args.environment_pin, receiver=args.receiver, observe_shared=args.observe_shared,
                       observe_accounting=args.observe_accounting, observe_socket=args.observe_socket,
                       observe_local_tuple=args.observe_local_tuple, observe_ingress=args.observe_ingress,
                       observe_connect=args.observe_connect, observe_tls=args.observe_tls, align_health=args.align_health,
                       observe_counter=args.observe_counter)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, IndexError) as exc:
        raise SystemExit(f"CFIP_PATH_SHAPE=BLOCKED reason={blocked_reason(exc)}") from None
    print(json.dumps(result, sort_keys=True))
