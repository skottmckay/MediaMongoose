import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import build_app
import release


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.repo = self.base / "checkout"
        self.remote = self.base / "remote.git"
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_AUTHOR_NAME": "Release Test", "GIT_AUTHOR_EMAIL": "release@example.invalid",
                    "GIT_COMMITTER_NAME": "Release Test", "GIT_COMMITTER_EMAIL": "release@example.invalid"}
        self.git("init", "--bare", "--initial-branch=main", str(self.remote), cwd=self.base)
        self.git("init", "--initial-branch=main", str(self.repo), cwd=self.base)
        self.launcher = self.repo / "launcher.py"
        self.before = b'"""Launcher fixture."""\r\nVERSION = "1.2.3"  # current\r\nOTHER = "1.2.3"\r\n'
        self.launcher.write_bytes(self.before)
        self.git("add", "launcher.py")
        self.git("commit", "-m", "Initial release fixture")
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "-u", "origin", "main")
        self.initial = self.git("rev-parse", "HEAD")

    def git(self, *args, cwd=None):
        command = ["git", "--no-pager"]
        if cwd == self.remote:
            command += ["--git-dir", str(self.remote)]
        result = subprocess.run([*command, *args], cwd=cwd or self.repo,
                                capture_output=True, text=True, encoding="utf-8", env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def run_release(self, bump, git_override=None, root=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(release, "ROOT", root or self.repo))
            stack.enter_context(mock.patch.object(build_app, "ROOT", root or self.repo))
            stack.enter_context(mock.patch.dict(os.environ, self.env))
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            if git_override:
                stack.enter_context(mock.patch.object(release, "git", side_effect=git_override))
            status = release.main([bump])
        return status, stdout.getvalue(), stderr.getvalue()

    def test_release_accepts_an_alias_of_the_checkout_directory(self):
        alias = self.base / "checkout-alias"
        if sys.platform == "win32":
            import _winapi
            _winapi.CreateJunction(str(self.repo), str(alias))
            self.addCleanup(os.rmdir, alias)
        else:
            alias.symlink_to(self.repo, target_is_directory=True)
            self.addCleanup(alias.unlink)
        status, _, stderr = self.run_release("patch", root=alias)
        self.assertEqual(status, 0, stderr)
        self.assertEqual(self.git("rev-parse", "v1.2.3^{}", cwd=self.remote), self.initial)
        self.assertIn(b'VERSION = "1.2.4"', self.launcher.read_bytes())
        self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), self.git("rev-parse", "HEAD"))
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_release_tags_current_commit_then_pushes_patch_bump_preserving_other_bytes(self):
        self.launcher.write_bytes(self.before + b'# shipped change\r\n')
        self.git("add", "launcher.py")
        self.git("commit", "-m", "Ready for release")
        shipped = self.launcher.read_bytes()
        tagged_commit = self.git("rev-parse", "HEAD")
        status, stdout, stderr = self.run_release("patch")
        self.assertEqual(status, 0, stderr)
        self.assertEqual(self.git("rev-parse", "v1.2.3^{}", cwd=self.remote), tagged_commit)
        self.assertEqual(self.git("show", "v1.2.3:launcher.py", cwd=self.remote),
                         shipped.decode().replace("\r\n", "\n").strip())
        self.assertEqual(self.launcher.read_bytes(), shipped.replace(b'VERSION = "1.2.3"', b'VERSION = "1.2.4"'))
        self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), self.git("rev-parse", "HEAD"))
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("log", "-1", "--format=%s"), "Bump version to 1.2.4")
        self.assertIn("Pushed v1.2.3", stdout)

    def check_bump(self, bump, expected):
        status, _, stderr = self.run_release(bump)
        self.assertEqual(status, 0, stderr)
        self.assertIn(f'VERSION = "{expected}"'.encode(), self.launcher.read_bytes())
        self.assertEqual(self.git("rev-parse", "v1.2.3^{}", cwd=self.remote), self.initial)

    def test_major_bump_resets_minor_and_patch(self):
        self.check_bump("major", "2.0.0")

    def test_main_is_an_alias_for_major(self):
        self.check_bump("main", "2.0.0")

    def test_minor_bump_resets_patch(self):
        self.check_bump("minor", "1.3.0")

    def test_dirty_checkout_is_rejected_without_committing_or_tagging(self):
        other = self.repo / "user-change.txt"
        other.write_text("Do not commit this")
        status, _, stderr = self.run_release("patch")
        self.assertEqual(status, 1)
        self.assertIn("working-tree changes", stderr)
        self.assertEqual(self.launcher.read_bytes(), self.before)
        self.assertEqual(self.git("tag", "--list"), "")
        self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), self.initial)

    def test_existing_remote_tag_is_rejected_and_preserved(self):
        self.git("tag", "v1.2.3", self.initial, cwd=self.remote)
        status, _, stderr = self.run_release("patch")
        self.assertEqual(status, 1)
        self.assertIn("already exists", stderr)
        self.assertEqual(self.git("rev-parse", "v1.2.3", cwd=self.remote), self.initial)
        self.assertEqual(self.launcher.read_bytes(), self.before)

    def test_topic_branch_and_missing_upstream_are_rejected(self):
        self.git("switch", "-c", "topic")
        status, _, stderr = self.run_release("patch")
        self.assertEqual(status, 1)
        self.assertIn("main branch", stderr)
        self.git("switch", "main")
        self.git("branch", "--unset-upstream")
        status, _, stderr = self.run_release("patch")
        self.assertEqual(status, 1)
        self.assertIn("branch.main.remote", stderr)
        self.assertEqual(self.git("tag", "--list"), "")

    def test_prerelease_version_is_rejected_before_tagging(self):
        self.launcher.write_bytes(self.before.replace(b'VERSION = "1.2.3"', b'VERSION = "1.2.3-dev"'))
        self.git("add", "launcher.py")
        self.git("commit", "-m", "Prerelease fixture")
        status, _, stderr = self.run_release("patch")
        self.assertEqual(status, 1)
        self.assertIn("plain major.minor.patch", stderr)
        self.assertEqual(self.git("tag", "--list"), "")
        self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), self.initial)

    def test_behind_upstream_is_rejected_without_rebasing(self):
        other = self.base / "other"
        self.git("clone", str(self.remote), str(other), cwd=self.base)
        (other / "new.txt").write_text("upstream change")
        self.git("add", "new.txt", cwd=other)
        self.git("commit", "-m", "Upstream change", cwd=other)
        self.git("push", cwd=other)
        status, _, stderr = self.run_release("patch")
        self.assertEqual(status, 1)
        self.assertIn("behind", stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.initial)
        self.assertEqual(self.git("tag", "--list"), "")

    def test_atomic_push_rejection_retains_local_tag_and_does_not_bump_version(self):
        hook = self.remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="ascii")
        hook.chmod(0o755)
        status, _, stderr = self.run_release("patch")
        self.assertEqual(status, 1)
        self.assertIn("local tag v1.2.3 has been retained", stderr)
        self.assertEqual(self.git("tag", "--list", cwd=self.remote), "")
        self.assertEqual(self.git("rev-parse", "v1.2.3^{}"), self.initial)
        self.assertEqual(self.launcher.read_bytes(), self.before)

    def test_failed_bump_push_reports_already_pushed_release_and_keeps_local_commit(self):
        git = release.git

        def reject_bump(*args):
            if args[0] == "push" and "--atomic" not in args:
                raise release.ReleaseError("bump push rejected")
            return git(*args)

        status, _, stderr = self.run_release("patch", reject_bump)
        self.assertEqual(status, 1)
        self.assertIn("v1.2.3 was already pushed", stderr)
        self.assertEqual(self.git("rev-parse", "v1.2.3^{}", cwd=self.remote), self.initial)
        self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), self.initial)
        self.assertIn(b'VERSION = "1.2.4"', self.launcher.read_bytes())
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_checkout_changes_after_release_push_are_not_overwritten(self):
        git = release.git
        external = self.before + b"# User edit after push\r\n"

        def edit_after_push(*args):
            result = git(*args)
            if args[0] == "push" and "--atomic" in args:
                self.launcher.write_bytes(external)
            return result

        status, _, stderr = self.run_release("patch", edit_after_push)
        self.assertEqual(status, 1)
        self.assertIn("already pushed", stderr)
        self.assertIn("checkout changed", stderr)
        self.assertEqual(self.launcher.read_bytes(), external)
        self.assertEqual(self.git("rev-parse", "v1.2.3^{}", cwd=self.remote), self.initial)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.initial)


if __name__ == "__main__":
    unittest.main()
