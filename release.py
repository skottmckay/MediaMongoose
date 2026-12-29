"""Tag and push the current app version, then commit and push the next development version."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

from build_app import launcher_version

ROOT = Path(__file__).resolve().parent


class ReleaseError(RuntimeError):
    pass


def git(*args):
    result = subprocess.run(
        ["git", "--no-pager", *args], cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace", env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if result.returncode:
        raise ReleaseError(f"git {' '.join(args)} failed:\n{result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.strip()


def release(bump):
    if Path(git("rev-parse", "--show-toplevel")).resolve() != ROOT.resolve():
        raise ReleaseError("Run the script from a full MediaMongoose checkout.")
    if git("branch", "--show-current") != "main":
        raise ReleaseError("Release from the main branch, not a detached HEAD or topic branch.")
    if git("status", "--porcelain"):
        raise ReleaseError("Commit or otherwise resolve all working-tree changes before releasing.")
    remote = git("config", "--get", "branch.main.remote")
    if remote == "." or git("config", "--get", "branch.main.merge") != "refs/heads/main":
        raise ReleaseError("main must track a remote main branch.")
    git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    version = launcher_version()
    match = re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", version)
    if match is None:
        raise ReleaseError("Automatic version bumps require a plain major.minor.patch VERSION.")
    major, minor, patch = map(int, match.groups())
    if bump in ("major", "main"):
        next_version = f"{major + 1}.0.0"
    elif bump == "minor":
        next_version = f"{major}.{minor + 1}.0"
    elif bump == "patch":
        next_version = f"{major}.{minor}.{patch + 1}"
    else:
        raise ReleaseError("Choose major, minor or patch.")
    path = ROOT / "launcher.py"
    before = path.read_bytes()
    source = before.decode("utf-8")
    pattern = rf"""(?m)^(VERSION[ \t]*=[ \t]*)(['"]){re.escape(version)}\2(?=[ \t]*(?:#|\r?$))"""
    updated, count = re.subn(pattern, lambda m: m[1] + m[2] + next_version + m[2], source)
    if count != 1:
        raise ReleaseError("Expected one standalone literal VERSION assignment in launcher.py.")
    print(f"Preparing v{version}; next development version: {next_version}", flush=True)
    git("fetch", "--tags", remote)
    if git("rev-list", "--count", "HEAD..@{u}") != "0":
        raise ReleaseError("main is behind its upstream. Update it before releasing; no rebase is performed.")
    tag = "v" + version
    if git("tag", "--list", tag):
        raise ReleaseError(f"{tag} already exists. Release tags are never moved or overwritten.")
    if (git("branch", "--show-current") != "main" or git("status", "--porcelain")
            or path.read_bytes() != before):
        raise ReleaseError("The checkout changed during release preparation.")
    commit = git("rev-parse", "HEAD")
    tagged, pushed = False, False
    try:
        git("tag", "-a", tag, commit, "-m", f"MediaMongoose {version}")
        tagged = True
        git("push", "--atomic", remote, f"{commit}:refs/heads/main", f"refs/tags/{tag}")
        pushed = True
        print(f"Pushed {tag} at {commit}. CI will prepare the draft prerelease.", flush=True)
        if (git("branch", "--show-current") != "main" or git("rev-parse", "HEAD") != commit
                or git("status", "--porcelain") or path.read_bytes() != before):
            raise ReleaseError("The checkout changed after the release push; the version was not rewritten.")
        path.write_bytes(updated.encode("utf-8"))
        git("commit", "-m", f"Bump version to {next_version}", "-m",
            "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>", "--only", "--", "launcher.py")
        next_commit = git("rev-parse", "HEAD")
        git("push", remote, f"{next_commit}:refs/heads/main")
        print(f"Committed and pushed development version {next_version}. "
              f"Review and publish the {tag} draft after both native CI jobs pass.", flush=True)
    except (ReleaseError, OSError) as error:
        if pushed:
            raise ReleaseError(
                f"{tag} was already pushed. Do not rerun or move that release tag. "
                "Inspect git status/log and finish the version bump or retry its push manually.\n"
                f"{error}") from error
        if tagged:
            raise ReleaseError(
                f"The local tag {tag} has been retained. Inspect the remote before retrying the atomic push; "
                "no tag or commit is automatically removed.\n"
                f"{error}") from error
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bump", choices=("major", "main", "minor", "patch"),
                        help="Next development version increment; 'main' is an alias for 'major'.")
    args = parser.parse_args(argv)
    try:
        release(args.bump)
    except (ReleaseError, OSError, ValueError) as error:
        print(f"Release failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
