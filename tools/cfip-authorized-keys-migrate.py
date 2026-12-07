#!/usr/bin/env python3
"""Safely migrate the single legacy CFIP forced command."""

import argparse
import base64
import hashlib
import os
import re
import shlex
import stat
import tempfile
from pathlib import Path


OLD_COMMAND = b'command="cat /var/lib/cfip-sidecar-export/candidates.latest.tsv"'
NEW_COMMAND = b'command="/usr/local/sbin/read-cfip-export"'
ALLOWED_PATHS = {
    Path("/home/ollama/.ssh/authorized_keys"),
    Path("/root/.ssh/authorized_keys"),
}
KEY_TYPES = (
    "ssh-rsa",
    "ssh-ed25519",
    "ssh-dss",
    "ecdsa-sha2-",
    "sk-ssh-ed25519@openssh.com",
    "sk-ecdsa-sha2-",
)


def _key_option(line: bytes, command: bytes) -> bool:
    if line.lstrip().startswith(b"#") or command not in line:
        return False
    try:
        text = line.decode("utf-8")
        fields = shlex.split(text, comments=False, posix=True)
    except (UnicodeDecodeError, ValueError):
        raise ValueError("malformed authorized_keys entry contains the target command")

    if not fields or fields[0].startswith("#"):
        return False
    if fields[0].startswith(KEY_TYPES):
        raise ValueError("target command appears outside authorized_keys options")
    if len(fields) < 3:
        raise ValueError("malformed authorized_keys entry contains the target command")

    key_type = fields[1]
    if not key_type.startswith(KEY_TYPES):
        raise ValueError("unexpected key type on target authorized_keys entry")
    try:
        base64.b64decode(fields[2], validate=True)
    except (ValueError, base64.binascii.Error):
        raise ValueError("invalid public key encoding on target authorized_keys entry")

    normalized = (
        "command=cat /var/lib/cfip-sidecar-export/candidates.latest.tsv"
        if command == OLD_COMMAND
        else "command=/usr/local/sbin/read-cfip-export"
    )
    if normalized not in fields[0]:
        raise ValueError("target command was not found in the key options field")
    if len(re.findall(r"(?:^|,)command=", fields[0])) != 1:
        raise ValueError("target key must contain exactly one command option")
    return True


def _read_targets(paths: list[Path]) -> list[tuple[Path, bytes, os.stat_result, int, int]]:
    entries = []
    for path in paths:
        if path not in ALLOWED_PATHS:
            raise ValueError(f"unauthorized key-file path: {path}")
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise ValueError(f"authorized_keys is not a regular file: {path}")
        if info.st_nlink != 1:
            raise ValueError(f"authorized_keys has unexpected hard links: {path}")
        data = path.read_bytes()
        old_count = 0
        new_count = 0
        for line in data.splitlines(keepends=True):
            old_count += int(_key_option(line, OLD_COMMAND))
            new_count += int(_key_option(line, NEW_COMMAND))
        entries.append((path, data, info, old_count, new_count))
    return entries


def inspect(paths: list[Path]) -> Path:
    entries = _read_targets(paths)
    old = [(path, count) for path, _, _, count, _ in entries if count]
    new = [(path, count) for path, _, _, _, count in entries if count]
    if len(old) == 1 and old[0][1] == 1 and not new:
        return old[0][0]
    if not old and len(new) == 1 and new[0][1] == 1:
        return new[0][0]
    raise ValueError("expected exactly one legacy or migrated CFIP key entry")


def _atomic_replace(path: Path, data: bytes, original: os.stat_result) -> None:
    current = path.lstat()
    original_identity = (
        original.st_dev,
        original.st_ino,
        original.st_size,
        original.st_mtime_ns,
        original.st_ctime_ns,
        original.st_uid,
        original.st_gid,
        stat.S_IMODE(original.st_mode),
    )
    current_identity = (
        current.st_dev,
        current.st_ino,
        current.st_size,
        current.st_mtime_ns,
        current.st_ctime_ns,
        current.st_uid,
        current.st_gid,
        stat.S_IMODE(current.st_mode),
    )
    if current_identity != original_identity:
        raise ValueError("authorized_keys changed during migration")

    attrs = {}
    if hasattr(os, "listxattr"):
        for name in os.listxattr(path, follow_symlinks=False):
            attrs[name] = os.getxattr(path, name, follow_symlinks=False)

    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.cfip-", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        if hasattr(os, "fchown"):
            os.fchown(fd, original.st_uid, original.st_gid)
        if hasattr(os, "fchmod"):
            os.fchmod(fd, stat.S_IMODE(original.st_mode))
        with os.fdopen(fd, "wb", closefd=True) as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        fd = -1
        if hasattr(os, "setxattr"):
            for name, value in attrs.items():
                os.setxattr(temp_path, name, value, follow_symlinks=False)
        os.replace(temp_path, path)
        if os.name != "nt":
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        after = path.lstat()
        if (
            after.st_uid != original.st_uid
            or after.st_gid != original.st_gid
            or stat.S_IMODE(after.st_mode) != stat.S_IMODE(original.st_mode)
        ):
            raise ValueError("authorized_keys metadata changed during migration")
        if hasattr(os, "listxattr"):
            for name, value in attrs.items():
                if os.getxattr(path, name, follow_symlinks=False) != value:
                    raise ValueError("authorized_keys extended attributes changed")
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass


def migrate(path: Path, expected_sha256: str | None = None) -> str:
    if path not in ALLOWED_PATHS:
        raise ValueError(f"unauthorized key-file path: {path}")
    entries = _read_targets([path])
    if len(entries) != 1:
        raise ValueError("target authorized_keys file is missing")

    _, data, info, old_count, new_count = entries[0]
    if expected_sha256 and hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValueError("authorized_keys changed after its backup was captured")
    if old_count == 0 and new_count == 1:
        return "already_migrated"
    if old_count != 1 or new_count != 0:
        raise ValueError("expected exactly one legacy CFIP key entry")

    migrated_lines = []
    replaced = False
    for line in data.splitlines(keepends=True):
        if _key_option(line, OLD_COMMAND):
            if replaced or line.count(OLD_COMMAND) != 1:
                raise ValueError("legacy command is ambiguous within authorized_keys")
            line = line.replace(OLD_COMMAND, NEW_COMMAND, 1)
            replaced = True
        migrated_lines.append(line)
    migrated = b"".join(migrated_lines)
    if not replaced or migrated == data:
        raise ValueError("authorized_keys migration did not produce one dispatcher entry")
    _atomic_replace(path, migrated, info)

    after = _read_targets([path])[0]
    if after[3] != 0 or after[4] != 1:
        raise ValueError("authorized_keys post-migration verification failed")
    return "migrated"


def self_test() -> None:
    import tempfile

    fixture = (
        b'no-port-forwarding,command="cat /var/lib/cfip-sidecar-export/candidates.latest.tsv" '
        b'ssh-ed25519 QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUE= cfip-test\n'
        b'ssh-ed25519 QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUE= unrelated\n'
    )
    with tempfile.TemporaryDirectory() as temp_dir:
        path = Path(temp_dir) / "authorized_keys"
        ambiguous = Path(temp_dir) / "authorized_keys.ambiguous"
        ALLOWED_PATHS.update((path, ambiguous))
        path.write_bytes(fixture)
        path.chmod(0o600)
        paths = [path]
        original_uid = path.stat().st_uid
        original_gid = path.stat().st_gid

        if inspect(paths) != path:
            raise AssertionError("legacy key was not identified")
        if migrate(path) != "migrated":
            raise AssertionError("legacy key was not migrated")
        expected = fixture.replace(OLD_COMMAND, NEW_COMMAND, 1)
        if path.read_bytes() != expected:
            raise AssertionError("migration changed unrelated authorized_keys bytes")
        if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) != 0o600:
            raise AssertionError("authorized_keys mode was not preserved")
        if path.stat().st_uid != original_uid or path.stat().st_gid != original_gid:
            raise AssertionError("authorized_keys ownership was not preserved")
        if migrate(path) != "already_migrated":
            raise AssertionError("migration is not idempotent")
        try:
            migrate(path, expected_sha256="0" * 64)
        except ValueError as exc:
            if "changed after its backup" not in str(exc):
                raise AssertionError("unexpected expected-hash rejection")
        else:
            raise AssertionError("migration accepted a mismatched expected hash")

        comment_precedes_entry = (
            b'# old form: command="cat /var/lib/cfip-sidecar-export/candidates.latest.tsv"\n'
            + fixture.splitlines(keepends=True)[0]
        )
        path.write_bytes(comment_precedes_entry)
        path.chmod(0o600)
        if migrate(path) != "migrated":
            raise AssertionError("legacy command after a comment was not migrated")
        expected = (
            comment_precedes_entry.splitlines(keepends=True)[0]
            + comment_precedes_entry.splitlines(keepends=True)[1].replace(
                OLD_COMMAND, NEW_COMMAND, 1
            )
        )
        if path.read_bytes() != expected:
            raise AssertionError("migration changed comment instead of target authorized key")

        ambiguous.write_bytes(fixture + fixture.splitlines(keepends=True)[0] + b"\n")
        try:
            inspect([path, ambiguous])
        except ValueError:
            pass
        else:
            raise AssertionError("ambiguous key entries were accepted")
        ALLOWED_PATHS.difference_update((path, ambiguous))

    print("CFIP_AUTHORIZED_KEYS_SELFTEST=PASS")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("inspect", "migrate"), nargs="?")
    parser.add_argument("paths", nargs="*")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--expected-sha256")
    args = parser.parse_args()

    try:
        if args.self_test:
            if args.action or args.paths:
                parser.error("--self-test cannot be combined with other arguments")
            self_test()
            return 0
        if args.action == "inspect":
            target = inspect([Path(value) for value in args.paths])
            print(target)
            return 0
        if args.action == "migrate" and len(args.paths) == 1:
            print(
                "CFIP_AUTHORIZED_KEYS="
                f"{migrate(Path(args.paths[0]), args.expected_sha256)}"
            )
            return 0
        parser.error("use inspect PATH... or migrate PATH, or --self-test")
    except (OSError, ValueError) as exc:
        print(f"CFIP_AUTHORIZED_KEYS_ERROR={exc}", file=__import__("sys").stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
