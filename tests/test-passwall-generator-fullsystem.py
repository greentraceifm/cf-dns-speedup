"""Offline OpenWrt 25.12.5 x86-64 BIOS/ext4 full-system recovery probe.

python tests/test-passwall-generator-fullsystem.py MATERIALS PASSWALL_APK XRAY QEMU_IMAGE
python tests/test-passwall-generator-fullsystem.py --test-guard LOCAL_PYTHON_IMAGE

MATERIALS/guest.img.gz is the official openwrt-25.12.5-x86-64-generic-ext4-combined.img.gz.
MATERIALS/feed is the archived signed apk cache for this guest (151 pinned APKs).
The PassWall APK and Xray binary are the same inputs as test-passwall-generator.py.
QEMU_IMAGE is an already local Linux/amd64 image containing Debian bookworm's
qemu-system-x86, e2fsprogs, coreutils and gzip. The VM, QEMU and guest package
installation run offline. No host devices, writable host mounts or published ports.
The disk edits and console are confined to an auto-removed container.

For a local QEMU_IMAGE, build the following Dockerfile using docker build:
    FROM debian:bookworm-slim
    RUN apt-get update && apt-get install -y --no-install-recommends qemu-system-x86 e2fsprogs diffutils
Only this image build and obtaining public fixture materials require networking.
To populate a fresh feed from the public 25.12.5 x86-64 rootfs, run apk with
--cache-dir pointing to the archive directory. Run update followed by
`cache --add-dependencies download` for the packages in the guest's `apk add`.
Archive the signed indexes too. Feed drift fails the content digest check.
"""

import argparse
from pathlib import Path
import runpy
import subprocess
import sys
import uuid


HERE = Path(__file__).resolve().parent
BASE = runpy.run_path(str(HERE / "test-passwall-generator.py"))
DISK = "23e2538e8ab0eb52dfed1c65d608ecdb71ffd432dd54885da138ae67cd9e4461"
FEED = "a72068e1eb48e70d35beb59cffeac5ac9cdbd2e0e00e644a1b5cf790c8706164"
GUEST = "test-passwall-generator-fullsystem-guest"
SCRIPTS = ("test-xray-client-route.py", "test-passwall-generator-runtime.py", GUEST + ".py", GUEST + ".sh")

BOOT = r"""
set -eu
export LC_ALL=C
umask 077
cd /tmp
mkdir seed
cp -R /feed seed/feed
(cd seed/feed && sha256sum *.apk) > manifest
test "$(wc -l < manifest)" -eq 151
printf '%s  manifest\n' "$1" | sha256sum -c - >/dev/null
cp /input/core seed/xray
cp /input/package seed/passwall.apk
for source in /input/test-*; do tr -d '\r' < "$source" > "seed/${source##*/}"; done
printf '%s\n' PWGen-OpenWrt-Offline-25.12.5 > seed/.fixture
printf '%s  xray\n%s  passwall.apk\n' "$2" "$3" > seed/pinned
(cd seed && sha256sum test-* >> pinned)
(cd seed && sha256sum -c pinned >/dev/null)
chmod 555 seed/xray
truncate -s 160M seed.img
mke2fs -q -F -t ext4 -d seed seed.img
gzip -dc /input/disk > disk.img
# Fixed geometry of the hash-checked BIOS disk. Never mount a host or guest filesystem.
dd if=disk.img of=root.img bs=512K iflag=skip_bytes,count_bytes skip=17301504 count=109051904 status=none
cat > rc.local <<'HOOK'
(
    mkdir -p /tmp/seed &&
    mount -t ext4 -o ro /dev/vdb /tmp/seed &&
    sh /tmp/seed/test-passwall-generator-fullsystem-guest.sh
) </dev/null >/tmp/fixture.log 2>&1 &
exit 0
HOOK
debugfs -w -R 'rm /etc/rc.local' root.img >/dev/null
debugfs -w -R 'write rc.local /etc/rc.local' root.img >/dev/null
debugfs -R 'cat /etc/rc.local' root.img 2>/dev/null | cmp - rc.local
dd if=root.img of=disk.img bs=512K oflag=seek_bytes seek=17301504 conv=notrunc status=none
timeout -k 10 1800 qemu-system-x86_64 -accel tcg -cpu max -smp 2 -m 1024 -nic none \
    -smbios type=1,product=PWGen-OpenWrt-Offline-25.12.5 \
    -display none -monitor none -serial stdio -no-reboot \
    -drive file=disk.img,format=raw,if=virtio \
    -drive file=seed.img,format=raw,if=virtio,readonly=on >console 2>&1 || result=$?
tr -d '\r' <console | sed -n '/^LAB_/p'
if test "${result:-0}" != 0; then printf 'LAB_FAIL qemu_exit=%s\n' "$result"; fi
test "${result:-0}" = 0 && tr -d '\r' <console | grep -qx 'LAB_FINISH stage=complete rc=0'
"""


def negative_test(image):
    # Canary commands report attempted operations even on this unprivileged,
    # read-only host substitute. Check that neither entry point creates files.
    guard_test = r"""
set -eu
mkdir /tmp/bin
for name in poweroff reboot halt sync uci apk nft mount; do
    printf '#!/bin/sh\ntouch /tmp/attempted\nexit 97\n' > "/tmp/bin/$name"
    chmod 755 "/tmp/bin/$name"
done
export PATH="/tmp/bin:$PATH"
for entry in /tmp/seed/test-*; do
    rc=0
    case "$entry" in *.py) python3 -IB "$entry" || rc=$?;; *.sh) /bin/sh "$entry" || rc=$?;; esac
    test "$rc" = 64 && test ! -e /tmp/attempted || exit 1
done
test "$(ls -A /tmp)" = "$(printf 'bin\nseed')"
test ! -e /dev/console
printf 'LAB_OK nonfixture shell=64 python=64 canary_calls=0 tmp_unchanged=1 console_absent=1\n'
"""
    args = ["docker", "run", "--rm", "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=4m"]
    for ext in (".py", ".sh"):
        filename = GUEST + ext
        args.extend(BASE["mount"](HERE / filename, "/tmp/seed/" + filename))
    subprocess.run([*args, "--entrypoint", "/bin/sh", image, "-ec", guard_test], check=True, timeout=30)


def main():
    if sys.argv[1:2] == ["--test-guard"] and len(sys.argv) == 3:
        negative_test(sys.argv[2])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("materials", type=Path)
    parser.add_argument("apk", type=Path)
    parser.add_argument("xray", type=Path)
    parser.add_argument("qemu_image")
    args = parser.parse_args()
    name = "pwgen-fullsystem-" + uuid.uuid4().hex
    checked, mount = BASE["checked"], BASE["mount"]
    inputs = [(checked(args.materials / "guest.img.gz", DISK), "/input/disk"),
              (checked(args.apk, BASE["APK"]), "/input/package"), (checked(args.xray, BASE["XRAY"]), "/input/core"),
              ((args.materials / "feed").resolve(strict=True), "/feed")]
    inputs.extend((HERE / script, "/input/" + script) for script in SCRIPTS)
    mounts = [arg for path, dest in inputs for arg in mount(path, dest)]
    image = subprocess.check_output(["docker", "image", "inspect", "--format={{.Id}}", "--", args.qemu_image],
                                    text=True).strip()
    try:
        result = subprocess.run(["docker", "run", "--rm", "--name", name, "--pull=never", "--platform=linux/amd64",
                        "--network=none", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                        *mounts, "--entrypoint", "/bin/sh", image, "-ec", BOOT, "fixture",
                        FEED, BASE["XRAY"], BASE["APK"]], timeout=1890)
        if result.returncode:
            raise SystemExit("offline full-system fixture failed")
    finally:
        cid = subprocess.check_output(["docker", "ps", "-aq", "--filter", f"name=^/{name}$"], text=True).strip()
        if cid:
            subprocess.run(["docker", "rm", "-f", cid], check=True, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
