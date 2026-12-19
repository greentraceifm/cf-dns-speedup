"""Run the VM36 copy/parse/restore drill without enabling any transfer mode."""
import json
import sys

import cfip_rotation as rotation


def payload(candidate: str) -> bytes:
    ip = rotation.source.project_ip(candidate)
    script = (rotation.TOOLS / "rehearse-vm36-probe-profile.sh").read_bytes()
    if b"\r" in script or b"CFIP_RESTORE_ONLY" in script:
        raise ValueError("unexpected script")
    return (f"""set -eu
test "$(sha256sum </root/cf-dns-speedup/router-candidate-gate.sh)" = "{rotation.GATE}  -"
bash -s -- {ip} <<'CFIP_RESTORE_ONLY'
""".encode() + script + b"\nCFIP_RESTORE_ONLY\nprintf 'RESTORE_RC=0\\n'\n")


def verify(raw: bytes, incumbent: str, candidate: str) -> bool:
    expected = (f"VM36_PROFILE_DRILL=PASS auto_A_record={incumbent} candidate={candidate} "
                "parsed=3 malformed_rejected=1 staged_copy_restored=byte_exact "
                "test_listeners_after=0 live_pid_unchanged=1 production_candidate_samples=0")
    return incumbent != candidate and raw.splitlines() == [expected.encode(), b"RESTORE_RC=0"]


def main() -> int:
    plan = rotation.run(False)
    if plan["status"] != "plan":
        print("CFIP_REHEARSAL=SKIP")
        return 0
    response = rotation.source._read_bytes(rotation.source.VM36 + " --stdin",
                                           payload=payload(plan["ip"]), timeout=150)
    if not verify(response, plan["incumbent"], plan["ip"]):
        raise ValueError("receipt")
    print(json.dumps(dict(status="PASS", cycle=plan["cycle"], production_samples=0,
                          downloaded_bytes=0, restored=True, live_pid_unchanged=True)))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        sys.exit("CFIP_REHEARSAL=BLOCKED")
