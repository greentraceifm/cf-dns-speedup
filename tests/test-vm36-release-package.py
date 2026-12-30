"""Exercise Git object selection in a disposable repository, without SSH."""

import base64
import hashlib
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import call, patch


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
            fixture_sync_sha = hashlib.sha256((repo / deploy.SYNC).read_bytes()).hexdigest()
            with (patch.object(deploy, "ROOT", repo), patch.object(deploy, "BASE", baseline),
                  patch.object(deploy, "SYNC_SHA256", fixture_sync_sha)):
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


class BaselineSelection(unittest.TestCase):
    """Immutable object fixtures exercise the packager without a Git process or transport."""

    target = "1" * 40
    baseline = deploy.ACCEPTED_BASE
    pin_field = "ACCEPTED_OLD"

    def setUp(self):
        self.old = {name: f"# installed {name}\n".encode() for name in deploy.FILES}
        self.new = {name: f"# selected {name}\n".encode() for name in (*deploy.FILES, deploy.DRIVER)}
        self.new[deploy.DRIVER] = (root / deploy.DRIVER).read_bytes().replace(b"\r\n", b"\n")
        self.old[deploy.SYNC] = self.new[deploy.SYNC] = b"# protected sync\n"
        self.pins = {name: hashlib.sha256(self.old[name]).hexdigest() for name in deploy.FILES}
        objects = {self.baseline: self.old, self.target: self.new,
                   deploy.BASE: {k: v for k, v in self.old.items() if k != deploy.FILES[-1]}}
        self.git = self.enterContext(patch.object(deploy, "git", return_value=b"commit\n"))
        self.blob = self.enterContext(patch.object(deploy, "blob", side_effect=lambda c, n: objects[c].get(n)))
        self.enterContext(patch.object(deploy, self.pin_field, self.pins))
        self.enterContext(patch.object(deploy, "SYNC_SHA256", hashlib.sha256(self.old[deploy.SYNC]).hexdigest()))

    def test_upgrade_manifest_and_wire(self):
        manifest, driver_sha, wire = deploy.build(self.target, self.baseline)
        self.assertEqual(self.git.call_args_list, [call("cat-file", "-t", self.target),
                         call("merge-base", "--is-ancestor", self.baseline, self.target)])
        self.assertEqual(driver_sha, hashlib.sha256(self.new[deploy.DRIVER]).hexdigest())
        expected = []
        for name in deploy.FILES:
            sha = hashlib.sha256(self.new[name]).hexdigest()
            expected.append(f"{name}\t{self.pins[name]}\t{sha}\n")
            self.assertIn(base64.b64encode(self.new[name]), wire)
            self.assertIn(f'sha256sum < "$stage/release/{name}")" = "{sha}  -"'.encode(), wire)
        self.assertEqual(manifest, "".join(expected))
        self.assertNotIn(deploy.SYNC.encode(), wire)
        self.assertEqual(wire.splitlines()[-1],
                         f'bash "$stage/transaction.sh" "$stage" {self.target} {self.baseline}'.encode())

    def test_default_uses_original_manifest_and_invocation(self):
        default = deploy.build(self.target)
        self.assertEqual(default, deploy.build(self.target, deploy.BASE))
        manifest, _, wire = default
        self.assertIn(f"{deploy.FILES[-1]}\tabsent\t", manifest)
        self.assertEqual(wire.splitlines()[-1], f'bash "$stage/transaction.sh" "$stage" {self.target}'.encode())

    def test_unsupported_driver_stops_before_transport(self):
        changed = self.new[deploy.DRIVER] + b"# unreviewed change\n"
        with (patch.dict(self.new, {deploy.DRIVER: changed}),
              patch.object(sys, "argv", ["deploy_vm36", self.target, "--baseline", self.baseline,
                                         "--publish-approved-commit", self.target]),
              patch.object(deploy, "publish") as publish):
            with self.assertRaisesRegex(ValueError, "driver is not verified"):
                deploy.main()
            publish.assert_not_called()

    def test_only_exact_baselines_and_descendants(self):
        for invalid in ("", "HEAD", self.target, self.baseline[:7], self.baseline.upper()):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "unknown production baseline"):
                deploy.build(self.target, invalid)
        self.git.assert_not_called()
        self.blob.assert_not_called()
        self.git.side_effect = [b"commit\n", subprocess.CalledProcessError(1, "merge-base")]
        with self.assertRaises(subprocess.CalledProcessError):
            deploy.build(self.target, self.baseline)
        self.blob.assert_not_called()

    def test_all_old_pins_and_protected_sync(self):
        for name in deploy.FILES:
            with self.subTest(name=name), patch.dict(self.old, {name: b"# drift\n"}):
                with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                    deploy.build(self.target, self.baseline)
            with self.subTest(missing=name), patch.dict(self.old, {name: None}):
                with self.assertRaisesRegex(ValueError, "unexpected baseline"):
                    deploy.build(self.target, self.baseline)
        with patch.dict(self.new, {deploy.SYNC: b"# drift\n"}):
            for base in (deploy.BASE, self.baseline):
                with self.assertRaisesRegex(ValueError, "must retain"):
                    deploy.build(self.target, base)
            with patch.dict(self.old, {deploy.SYNC: self.new[deploy.SYNC]}):
                with self.assertRaisesRegex(ValueError, "must retain"):
                    deploy.build(self.target, self.baseline)

    def test_cli_dry_run_reports_selected_baseline(self):
        for args, expected in (([], deploy.BASE), (["--baseline", self.baseline], self.baseline)):
            with (patch.object(sys, "argv", ["deploy_vm36", self.target, *args]),
                  patch.object(sys, "stdout", new_callable=io.StringIO) as output,
                  patch.object(deploy, "publish") as publish):
                deploy.main()
                self.assertEqual(output.getvalue().splitlines()[0], f"baseline={expected}")
                publish.assert_not_called()


class CurrentBaselineSelection(BaselineSelection):
    baseline = deploy.CURRENT_BASE
    pin_field = "CURRENT_OLD"

    def test_retention_only(self):
        self.new.update(self.old)
        self.new[deploy.SYNC] = b"reviewed retention\n"
        self.enterContext(patch.object(deploy, "RETENTION_BASE", self.target))
        self.enterContext(patch.object(deploy, "RETENTION_SHA256", hashlib.sha256(self.new[deploy.SYNC]).hexdigest()))
        self.enterContext(patch.object(deploy, "RETENTION_DRIVER", hashlib.sha256(self.new[deploy.DRIVER]).hexdigest()))
        build = lambda: deploy.build(self.target, self.baseline, retention_only=True)
        manifest, driver, wire = build()
        self.assertEqual(manifest, f"{deploy.SYNC}\t{deploy.SYNC_SHA256}\t{deploy.RETENTION_SHA256}\n")
        self.assertEqual(driver, deploy.RETENTION_DRIVER)
        self.assertTrue(wire.endswith(f"{self.baseline}:retention\n".encode()))
        with self.assertRaisesRegex(ValueError, "must retain"):
            deploy.build(self.target, self.baseline)
        for name in (*deploy.FILES, deploy.DRIVER, deploy.SYNC):
            with self.subTest(name=name), patch.dict(self.new, {name: b"other\n"}), self.assertRaises(ValueError):
                build()


class RetentionBaselineSelection(BaselineSelection):
    baseline = deploy.RETENTION_BASE
    pin_field = "CURRENT_OLD"

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(deploy, "RETENTION_SHA256", deploy.SYNC_SHA256))


class ReserveBaselineSelection(RetentionBaselineSelection):
    baseline = deploy.RESERVE_BASE
    pin_field = "RESERVE_OLD"


class HealthBaselineSelection(RetentionBaselineSelection):
    baseline = deploy.HEALTH_BASE
    pin_field = "HEALTH_OLD"


if __name__ == "__main__":
    unittest.main()
