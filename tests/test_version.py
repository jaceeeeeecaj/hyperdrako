"""ko1_version: the full version from VERSION + git (clean at the release tag, after it, dirty), and from BUILD_INFO in a copy without git."""
import json
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(d, *args):
    return subprocess.run([sys.executable, os.path.join(d, "ko1_version.py"), *args], capture_output=True, text=True, check=True).stdout


def copy(tmp, release="0.3.1"):
    d = tmp / "hd"
    d.mkdir()
    shutil.copy(os.path.join(ROOT, "ko1_version.py"), d)
    (d / "VERSION").write_text(release + "\n")
    return d


def git(d, *args):
    subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True, capture_output=True)


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_git_release_commit_and_dirty(tmp_path):
    d = copy(tmp_path)
    git(d, "init", "-q")
    git(d, "add", ".")
    git(d, "commit", "-qm", "r")
    git(d, "tag", "v0.3.1")
    assert json.loads(run(d, "--json"))["version"] == "0.3.1", "at the release tag, clean: the plain number"
    (d / "x.txt").write_text("x")
    git(d, "add", "x.txt")
    git(d, "commit", "-qm", "after")
    sha = subprocess.run(["git", "-C", str(d), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    assert json.loads(run(d, "--json"))["version"] == f"0.3.1+g{sha}"
    (d / "x.txt").write_text("changed")
    assert json.loads(run(d, "--json"))["version"] == f"0.3.1+g{sha}.dirty"
    out = tmp_path / "BUILD_INFO"
    run(d, "--write-build-info", str(out))
    # a copy without git (the exe, the build server image) says the same through BUILD_INFO
    bare = tmp_path / "bare"
    bare.mkdir()
    for f in ("ko1_version.py", "VERSION"):
        shutil.copy(d / f, bare)
    shutil.copy(out, bare / "BUILD_INFO")
    assert json.loads(run(bare, "--json"))["version"] == f"0.3.1+g{sha}.dirty"


def test_no_git_no_build_info(tmp_path):
    d = copy(tmp_path, "1.2.3")
    os.environ["GIT_CEILING_DIRECTORIES"] = str(tmp_path)          # do not find a repository above the copy
    try:
        assert run(d).splitlines()[0] == "hyperdrako 1.2.3"
    finally:
        del os.environ["GIT_CEILING_DIRECTORIES"]


def test_this_tree():
    v = json.loads(run(ROOT, "--json"))
    with open(os.path.join(ROOT, "VERSION")) as f:
        assert v["version"].startswith(f.read().strip())
    with open(os.path.join(ROOT, "CHANGELOG.md")) as f:
        assert f"## {v['release']} " in f.read(), "every release has a changelog entry"
