"""Host entry point. Python 3.11+, Docker Linux/amd64, local artifacts.

    python tests/test-passwall-generator.py MATERIALS XRAY --prepare-cache
    python tests/test-passwall-generator.py MATERIALS XRAY

MATERIALS/rootfs.tar.gz is openwrt-25.12.4-x86-64-rootfs.tar.gz from the
OpenWrt 25.12.4 targets/x86/64 release. MATERIALS/passwall.apk is
25.12+_luci-app-passwall-26.12.1-r1.apk from Openwrt-Passwall/openwrt-passwall
release 26.12.1-1. XRAY is the pinned Linux binary. Archive MATERIALS/cache
with those inputs for offline replay. Preparation only fetches OpenWrt APKs
and signed indexes into that directory. The default command is offline.
"""

import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import signal
import subprocess
import uuid


ROOTFS = "0b80f307a5383a0c2c08712c500a4351f7b7cad0a6c2963e02a74db4e6831bf4"
APK = "4ca4f9fd6cda62bf416959e46759113e6b602fdc26e5886085052150daa430e8"
XRAY = "e87bce586acdb9136aa5b1f1d9c8db9f1ea1d145b6d86368c7f6f662f9f6a66d"
PACKAGES = "lua luci-compat luci-lib-jsonc openssl-util python3"
CACHE_CHECK = r"""
set -eu
export LC_ALL=C
drift() { echo "PassWall fixture dependency drift: $1" >&2; exit 1; }
cp -R /cache /tmp/apk-cache
cd /tmp/apk-cache
apk --no-network --cache-dir "$PWD" add --simulate %s > /tmp/plan || drift "offline resolver"
sed -nE 's/^\( *[0-9]+\/[0-9]+\) Installing ([^ ]+) \(([^)]+)\)$/\1-\2/p' /tmp/plan > /tmp/required
test "$(grep -c '^(' /tmp/plan)" = 45 && test "$(wc -l < /tmp/required)" -eq 45 || drift "install plan"
while read -r nv; do
    set -- "$nv".*.apk
    test "$#" -eq 1 && test -f "$1" || drift "missing or ambiguous $nv"
    sha256sum "$1"
done < /tmp/required > /tmp/hashes
sort -k2 /tmp/hashes > /tmp/manifest
echo 'd036fc4e268a34afb420aa2af869187496af9faca730bbb02332c9255bd3e83f  /tmp/manifest' |
    sha256sum -c - >/dev/null || drift "required APK content manifest"
echo "required_apks=45 content_manifest=verified"
""" % PACKAGES
BOOTSTRAP = """\
set -eu
umask 077
test "$(ls -A /sys/class/net)" = lo
test ! -e /etc/config/passwall
""" + CACHE_CHECK + """\
apk --no-network --cache-dir /tmp/apk-cache --no-scripts --no-commit-hooks add %s >/dev/null
apk list --installed | cut -d ' ' -f1 | LC_ALL=C sort > /tmp/installed
echo 'ec5a52364fa117f7aeaa5a861bd7f9ff7091daf44ed008b626ac2b6bbc31c5c2  /tmp/installed' |
    sha256sum -c - >/dev/null || drift "installed package set"
echo "installed_package_set=verified"
mkdir -p /tmp/pkg /tmp/run/ubus /tmp/lock /tmp/log /tmp/etc/passwall
apk extract --allow-untrusted --destination /tmp/pkg /lab/passwall.apk >/dev/null
cd /tmp/pkg
sha256sum -c - >/dev/null <<'HASHES'
ee539079b4cea10a60c130dc6b3ecdce2d6f58a73376d75f079cfaff848ae04f  usr/share/passwall/app.sh
05d67fc37c5552c74ad728f856b09e83243f7dd8f8d31c7e82ba5b7c30b9d575  usr/lib/lua/luci/passwall/util_xray.lua
33e7a3501e16f3b530d5c8eb8ddf78d0518127483296c465bce04ee4a9a8422b  etc/init.d/passwall
HASHES
mkdir -p /usr/share/passwall /usr/lib/lua/luci
cp usr/share/passwall/app.sh usr/share/passwall/utils.sh /usr/share/passwall/
cp -R usr/lib/lua/luci/passwall /usr/lib/lua/luci/
cd /tmp
exec python3 -IBu /lab/test-passwall-generator-runtime.py
""" % PACKAGES


def checked(path, digest):
    path = path.resolve(strict=True)
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != digest:
            raise ValueError(f"unexpected digest for {path.name}")
    return path


def mount(path, target, *, writable=False):
    spec = f"type=bind,source={path},target={target}"
    return ["--mount", spec if writable else spec + ",readonly"]


@contextmanager
def imported_image(rootfs):
    owner = uuid.uuid4().hex
    tag = "passwall-generator-lab:" + owner
    label = "org.passwall-generator-lab.owner"
    container = "passwall-generator-lab-" + owner
    image = None
    try:
        image = subprocess.check_output(["docker", "import", "--platform=linux/amd64",
                                         "--change", f"LABEL {label}={owner}", rootfs, tag], text=True).strip()
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
            raise RuntimeError("Docker did not return an imported image ID")
        yield image, ["--name", container, "--label", f"{label}={owner}"]
    finally:
        # A terminated Docker client can leave its --rm container running.
        cid = subprocess.check_output(["docker", "container", "ls", "-aq", "--no-trunc", "--filter",
                                       f"name=^/{container}$", "--filter", f"label={label}={owner}"],
                                      text=True).strip()
        if cid:
            subprocess.run(["docker", "container", "rm", "-f", cid], check=True, stdout=subprocess.DEVNULL)
        # Query by tag also when an interrupt races the end of docker import.
        # Delete only the tag we created. Any independently tagged image stays.
        found = subprocess.check_output(["docker", "image", "ls", "--no-trunc", "-q", tag], text=True).strip()
        if found:
            details = json.loads(subprocess.check_output(["docker", "image", "inspect", tag]))[0]
            labels = details["Config"].get("Labels") or {}
            if labels.get(label) != owner or (image and details["Id"] != image):
                raise RuntimeError("temporary image tag ownership changed")
            subprocess.run(["docker", "image", "rm", tag], check=True, stdout=subprocess.DEVNULL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("materials", type=Path)
    parser.add_argument("xray", type=Path)
    parser.add_argument("--prepare-cache", action="store_true")
    args = parser.parse_args()
    materials = args.materials.resolve(strict=True)
    rootfs = checked(materials / "rootfs.tar.gz", ROOTFS)
    apk = checked(materials / "passwall.apk", APK)
    xray = checked(args.xray, XRAY)
    docker = ["docker", "run", "--rm", "--pull=never", "--platform=linux/amd64",
              "--security-opt=no-new-privileges"]
    cache = materials / "cache"
    with imported_image(rootfs) as (image, container_args):
        docker.extend(container_args)
        if args.prepare_cache:
            cache.mkdir(exist_ok=True)
            subprocess.run([*docker, *mount(cache, "/cache", writable=True), image, "sh", "-ec",
                            "apk --cache-dir /cache update >/dev/null && "
                            f"apk --cache-dir /cache cache --add-dependencies download {PACKAGES} && "
                            + CACHE_CHECK],
                           check=True)
            return
        tests = Path(__file__).resolve().parent
        runtime = "test-passwall-generator-runtime.py"
        fixture = "test-xray-client-route.py"
        subprocess.run([*docker, "--network=none", *mount(cache, "/cache"),
                        *mount(apk, "/lab/passwall.apk"), *mount(xray, "/lab/xray"),
                        *mount(tests / runtime, "/lab/" + runtime),
                        *mount(tests / fixture, "/lab/" + fixture), image, "sh", "-ec", BOOTSTRAP],
                       check=True)


def terminate(signum, _frame):
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, terminate)
    main()
