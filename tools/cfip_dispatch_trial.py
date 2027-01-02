"""Compare the remaining Beijing day with the same anonymous queues on both hosts."""
import json
from pathlib import Path

import cfip_dispatch_replay as replay
import cfip_dynamic as dynamic
from cfip_rotation_watch import LAST_TICK
from cfip_rotation import inv, source
import cfip_schedule as schedule


def remaining(now: int, manifests: list, slots: dict, attempts: list) -> list:
    day = (now+28800)//schedule.DAY*schedule.DAY-28800
    labels: dict[str, int] = {}
    frames = []
    for tick in range(day+600, min(day+schedule.DAY, LAST_TICK+1), 1800):
        if tick <= now:
            continue
        due = dynamic.snapshot(manifests, slots, tick, attempts)["queue"]
        # Preserve ordering and identity across ticks without exporting addresses.
        frames.append([tick, [[labels.setdefault(row["ip"], len(labels)+2), row["expires"]] for row in due]])
    return frames


def compare(now: int, frames: list, reserved: int, last_start: int) -> dict:
    if not frames or not 0 <= last_start <= now < frames[0][0] <= now+1800 or frames[-1][0] > LAST_TICK:
        raise ValueError("invalid dispatch horizon")
    inputs = dict(frames=frames, reserved=reserved, last_start=last_start)
    result = replay.simulate(**inputs)
    encoded = inv.encode(inputs)
    modules = {m.__name__: Path(m.__file__).read_bytes() for m in (schedule, replay)}
    if len(encoded) > 32768 or sum(map(len, modules.values())) > 32768:
        raise ValueError("oversized trial")
    # Only the two pure planner modules travel to the fixed in-memory runtime.
    payload = (b"modules=" + repr(modules).encode("ascii") + b"\ndata=" + repr(encoded).encode("ascii") + b"""
import hashlib, json, sys, time, types
for name, code in modules.items():
    mod = types.ModuleType(name)
    sys.modules[name] = mod
    exec(compile(code, name, 'exec'), vars(mod))
result = sys.modules['cfip_dispatch_replay'].simulate(**json.loads(data))
print(json.dumps(dict(epoch=int(time.time()), inputs=hashlib.sha256(data).hexdigest(),
                      modules={k: hashlib.sha256(v).hexdigest() for k,v in modules.items()},
                      result=result), sort_keys=True, separators=(',', ':')))
""")
    raw = source._read_bytes(source.SIDECAR+"python3 -I -B -", payload=payload, timeout=30)
    remote = json.loads(raw)
    stamp = remote["epoch"]
    expected = dict(epoch=stamp, inputs=inv.digest(encoded), result=result,
                    modules={k: inv.digest(v) for k, v in modules.items()})
    if (type(stamp) is not int or abs(stamp-now) > 90 or stamp >= frames[0][0]
            or inv.encode(expected)+b"\n" != raw):
        raise ValueError("trial drift")
    return dict(schema="cfip.dispatch.trial.v1", sampled=now, first=frames[0][0], last=frames[-1][0],
                ticks=len(frames), reserved_bytes=reserved, input_sha256=expected["inputs"],
                modules=expected["modules"], runtime="MATCH", simulated=True, apply=False,
                production_samples=0, migration_authorized=False, **result)
