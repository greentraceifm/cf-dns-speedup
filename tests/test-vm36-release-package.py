"""Exercise Git object selection in a disposable repository, without SSH."""

import base64
import hashlib
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("deploy_vm36", root / "tools/deploy_vm36.py")
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


class ReleasePackage(unittest.TestCase):
    def test_only_target_blobs_reach_wire(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)

            def git(*args):
                return subprocess.check_output(["git", "-c", "user.name=test", "-c", "user.email=test@example.test",
                                                "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false",
                                                "-c", "core.hooksPath=/dev/null", *args], cwd=repo)

            git("init", "-q")
            (repo / "tools").mkdir()
            for name in (*deploy.FILES[:2], deploy.SYNC):
                (repo / name).write_bytes(f"# old {name}\n".encode())
            git("add", ".")
            git("commit", "-qm", "fixture baseline")
            baseline = git("rev-parse", "HEAD").decode().strip()
            contents = {}
            for name in (*deploy.FILES, deploy.DRIVER):
                contents[name] = f"#!/bin/sh\n# {name}\n# \u8fd0\u884c\n".encode()
                (repo / name).write_bytes(contents[name])
            git("add", ".")
            git("commit", "-qm", "fixture release")
            target = git("rev-parse", "HEAD").decode().strip()
            for name in contents:
                (repo / name).write_bytes(b"uncommitted content\r\n")
            with patch.object(deploy, "ROOT", repo), patch.object(deploy, "BASE", baseline):
                with self.assertRaises(ValueError):
                    deploy.build("HEAD")
                with self.assertRaises(ValueError):
                    deploy.build(baseline)
                manifest, driver_sha, wire = deploy.build(target)
                self.assertEqual(driver_sha, hashlib.sha256(contents[deploy.DRIVER]).hexdigest())
                self.assertEqual([s.split("\t")[0] for s in manifest.splitlines()], list(deploy.FILES))
                for name, data in contents.items():
                    wire_name = "transaction.sh" if name == deploy.DRIVER else "release/" + name
                    prefix = f'base64 -d > "$stage/{wire_name}" <<\'CFIP_B64\'\n'.encode()
                    encoded = wire.split(prefix, 1)[1].split(b"\nCFIP_B64\n", 1)[0]
                    self.assertEqual(base64.b64decode(encoded), data)
                self.assertNotIn(deploy.SYNC.encode(), wire)
                self.assertIn(f'transaction.sh" "$stage" {target}\n'.encode(), wire.splitlines(keepends=True)[-1])
                (repo / deploy.SYNC).write_bytes(b"review-only sync planner\n")
                git("add", deploy.SYNC)
                git("commit", "-qm", "fixture excluded writer")
                with self.assertRaisesRegex(ValueError, "must retain"):
                    deploy.build(git("rev-parse", "HEAD").decode().strip())
                git("restore", "--source", baseline, "--staged", "--worktree", deploy.SYNC)
                git("rm", "-fq", "--", deploy.DRIVER)
                git("commit", "-qm", "fixture missing driver")
                with self.assertRaisesRegex(ValueError, "transaction driver"):
                    deploy.build(git("rev-parse", "HEAD").decode().strip())


if __name__ == "__main__":
    unittest.main()
