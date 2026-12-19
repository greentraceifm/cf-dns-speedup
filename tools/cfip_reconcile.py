"""Check commit registration and compare independently collected private receipts."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

import cfip_probe_receipt as probe

ROOT = Path(__file__).resolve().parents[1]
BASE = "1c9842a396b3a8539ee17cdc2c5b6acbf22a5a38"
TARGETS = ("sidecar", "vm36")
MIRRORS = ("github", "local", "openclaw", "notion")
REPO = "greentraceifm/cf-dns-speedup"
WORKFLOWS = ("governance.yml", "lock-tests-linux.yml")


def remote(path: str) -> dict:
    return json.loads(subprocess.check_output(
        ["gh", "api", f"repos/{REPO}/{path}"], timeout=25,
        stderr=subprocess.DEVNULL, encoding="utf8"))


def github_status(entry: dict) -> dict:
    sha = entry["sha"]
    runs = {}
    try:
        commit = remote(f"commits/{sha}")
        if (commit["sha"] != sha or
                commit["commit"]["tree"]["sha"] != git("rev-parse", sha + "^{tree}")):
            return dict(state="DRIFT")
        for workflow in WORKFLOWS:
            path = f"actions/workflows/{workflow}/runs?head_sha={sha}&event=push&per_page=1"
            rows = remote(path)["workflow_runs"]
            if not rows:
                continue
            run = rows[0]
            if (run["head_sha"] != sha or run["event"] != "push"
                    or run["path"] != ".github/workflows/" + workflow
                    or run["repository"]["full_name"] != REPO):
                return dict(state="DRIFT")
            runs[workflow] = dict(id=int(run["id"]), status=run["status"],
                                  conclusion=run["conclusion"])
    except (OSError, subprocess.SubprocessError):
        return dict(state="UNREACHABLE", runs=runs)
    state = "MATCH"
    if len(runs) != len(WORKFLOWS) or any(r["status"] != "completed" for r in runs.values()):
        state = "PENDING"
    if any(r["status"] == "completed" and r["conclusion"] != "success" for r in runs.values()):
        state = "BLOCKED"
    return dict(state=state, runs=runs)


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, timeout=30,
                                   encoding="utf8", stderr=subprocess.DEVNULL).strip()


def registration(sha: str) -> dict:
    message = git("show", "-s", "--format=%B", sha)
    ids = set(re.findall(r"\bCFIP-\d{8}-\d{3}\b", message))
    if len(ids) != 1:
        raise ValueError("missing or ambiguous ID")
    change = ids.pop()
    record = json.loads(git("show", f"{sha}:docs/releases/{change}.json"))
    if (record["id"] != change or record["risk"] not in ("low", "medium", "high")
            or not all(record[k] for k in ("reason", "tests", "scope", "rollback"))
            or not isinstance(record["deploy"], list) or set(record["deploy"]) - set(TARGETS)):
        raise ValueError("record")
    utc = datetime.fromtimestamp(int(git("show", "-s", "--format=%ct", sha)), timezone.utc)
    return dict(id=change, sha=sha, utc=utc.isoformat(),
                beijing=utc.astimezone(timezone(timedelta(hours=8))).isoformat(), record=record)


def corrections(entries: list[dict]) -> dict:
    seen = {}
    amendments = {}
    for entry in entries:
        if "correction" in entry["record"]:
            source = entry["record"]["correction"]["sha"]
            if source not in seen or source in amendments:
                raise ValueError("unknown or duplicate correction")
            git("merge-base", "--is-ancestor", source, entry["sha"])
            amendments[source] = probe.correction(seen[source], entry)
        seen[entry["sha"]] = entry
    return amendments


def compare(entry: dict, receipts: dict, amendment: dict | None = None) -> dict:
    """A missing readback is never evidence of success."""
    digest = hashlib.sha256(json.dumps(entry, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    states = {}
    for name in (*MIRRORS, *TARGETS):
        item = receipts.get(name)
        if name in TARGETS and name not in entry["record"]["deploy"]:
            states[name] = "DRIFT" if item else "NOT_APPLICABLE"
        elif item is None:
            states[name] = "NOT_DEPLOYED" if name in TARGETS else "PENDING"
        elif item.get("unreachable") is True:
            states[name] = "UNREACHABLE"
        elif (item.get("sha") != entry["sha"] or item.get("id") != entry["id"]
              or item.get("digest") != digest):
            states[name] = "DRIFT"
        elif name in TARGETS:
            expected = entry["record"]["artifacts"][name]
            if amendment and name == amendment["target"]:
                expected = amendment["corrected"]
                _, components = probe.package(entry["sha"])
                if (item.get("correction_sha") != amendment["by"]
                        or item.get("components") != components or item.get("state") != "MATCH"
                        or item.get("mismatches") != [] or item.get("checked") != len(components)+1
                        or item.get("permissions_checked") is not True):
                    states[name] = "DRIFT"
                    continue
            if not re.fullmatch("[a-f0-9]{64}", expected) or item.get("installed") != expected:
                states[name] = "DRIFT"
            else:
                states[name] = "MATCH" if item.get("verified") is True else "PENDING"
        elif name == "github" and (item.get("ci") != "success" or not item.get("run_id")):
            states[name] = "BLOCKED"
        else:
            states[name] = "MATCH"
    return dict(digest=digest, states=states)


def main() -> int:
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--registration-only", action="store_true")
    mode.add_argument("--github", action="store_true")
    mode.add_argument("--vm36-probe", metavar="COMMIT", help="read-only installed package check")
    parser.add_argument("--receipts", type=Path)
    args = parser.parse_args()
    git("merge-base", "--is-ancestor", BASE, "HEAD")
    commits = git("rev-list", "--reverse", "--no-merges", BASE + "..HEAD").splitlines()
    if not commits:
        raise ValueError("empty range")
    if args.vm36_probe:
        if args.vm36_probe not in commits:
            raise ValueError("unregistered commit")
        source = registration(args.vm36_probe)
        expected = source["record"]["artifacts"]["vm36"]
        digest, _ = probe.package(source["sha"])
        amendment = None
        if digest != expected:
            entries = [registration(sha) for sha in commits[commits.index(source["sha"]):]]
            amendment = corrections(entries)[source["sha"]]
        result = probe.readback(source["sha"])
        print(json.dumps(dict(result, original=expected, effective=digest, correction=amendment)))
        return int(result["state"] != "MATCH")
    receipts = json.loads(args.receipts.read_text("utf8")) if args.receipts else {}
    failed = False
    entries = [registration(sha) for sha in commits]
    amendments = corrections(entries)
    for entry in entries:
        sha = entry["sha"]
        if not args.registration_only:
            result = compare(entry, receipts.get(sha, {}), amendments.get(sha))
            if args.github:
                result["remote"] = github_status(entry)
                result["states"]["github"] = result["remote"]["state"]
            failed |= bool(set(result["states"].values()) - {"MATCH", "NOT_APPLICABLE"})
            entry.update(result)
        if sha in amendments:
            entry["artifact_correction"] = amendments[sha]
        print(json.dumps(entry, sort_keys=True))
    return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        sys.exit("CFIP_RECONCILE=BLOCKED invalid history, registration or receipt")
