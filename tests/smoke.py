#!/usr/bin/env python3
"""Smoke tests for shared-skills-sync. No network, no real home dir touched.

Run: python3 tests/smoke.py            # everything, including the online upgrade case
     python3 tests/smoke.py --offline  # hermetic cases only
     python3 tests/smoke.py --online-only  # trusted release check

Each case builds a throwaway HOME with its own shared library, config and
fake tool dirs, then drives the real scripts as subprocesses. The online case
needs `git`, an authenticated `gh`, and network; it skips itself otherwise.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from sandbox import isolated_env

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
from common import local_tree  # noqa: E402


class Skip(Exception):
    """Test cannot run in this environment."""


_GH_TOKEN: str | None = None


def gh_token() -> str | None:
    """Token of the developer's gh login, so a sandboxed HOME stays authenticated."""
    global _GH_TOKEN
    if _GH_TOKEN is None:
        if shutil.which("gh") is None:
            return None
        r = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True)
        _GH_TOKEN = r.stdout.strip() if r.returncode == 0 else ""
    return _GH_TOKEN or None

VALID_SKILL = "---\nname: {name}\ndescription: \"Demo skill {name}\"\n---\n\n# {name}\n"
BROKEN_SKILL = "---\nname: {name}\n---\n\n# {name}\n"


def run(script: str, *args: str, home: Path, extra_env: dict | None = None,
        path_prefix: Path | None = None, live: bool = False) -> subprocess.CompletedProcess:
    env = isolated_env(home)
    # Sandbox HOME would hide the real gh login; forward its token instead.
    if live:
        token = gh_token()
        if not token:
            raise Skip("GitHub credentials unavailable")
        env["GH_TOKEN"] = token
    if extra_env:
        env.update(extra_env)
    if path_prefix:
        env["PATH"] = str(path_prefix) + os.pathsep + env.get("PATH", "")
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        capture_output=True, text=True, env=env,
    )


def make_sandbox(tmp: Path) -> dict:
    home = tmp / "home"
    shared = home / ".agents" / "skills"
    tools = {}
    for tool in ("t1", "t2"):
        tool_dir = home / ".tools" / tool / "skills"
        tool_dir.mkdir(parents=True)
        tools[tool] = tool_dir
    for name in ("demo-a", "demo-b"):
        (shared / name).mkdir(parents=True)
    (shared / "demo-a" / "SKILL.md").write_text(VALID_SKILL.format(name="demo-a"))
    (shared / "demo-b" / "SKILL.md").write_text(BROKEN_SKILL.format(name="demo-b"))
    config = home / ".agents" / "skills-sync.json"
    config.write_text(json.dumps({
        "shared": str(shared),
        "lock": str(home / ".agents" / ".skill-lock.json"),
        "tools": {tool: str(path) for tool, path in tools.items()},
    }))
    return {"home": home, "shared": shared, "tools": tools, "config": config}


def test_fresh_audit_then_link_then_audit_ok():
    with tempfile.TemporaryDirectory() as td:
        sb = make_sandbox(Path(td))
        r = run("audit.py", home=sb["home"])
        assert r.returncode == 1, r.stdout + r.stderr
        assert "demo-b: SKILL.md frontmatter invalid" in r.stdout, r.stdout
        assert "t1: demo-a not linked" in r.stdout and "t2: demo-b not linked" in r.stdout

        r = run("sync.py", "link", home=sb["home"])
        assert r.returncode == 0, r.stdout + r.stderr
        assert "created 4" in r.stdout, r.stdout
        for tool_dir in sb["tools"].values():
            assert (tool_dir / "demo-a").samefile(sb["shared"] / "demo-a")

        r = run("sync.py", "link", home=sb["home"])
        assert r.returncode == 0 and "created 0, already there 4" in r.stdout, r.stdout

        (sb["shared"] / "demo-b" / "SKILL.md").write_text(VALID_SKILL.format(name="demo-b"))
        r = run("audit.py", home=sb["home"])
        assert r.returncode == 0 and "stale: none" in r.stdout, r.stdout + r.stderr


def test_empty_tools_disable_discovery():
    with tempfile.TemporaryDirectory() as td:
        sb = make_sandbox(Path(td))
        home = sb["home"]
        (sb["shared"] / "demo-b" / "SKILL.md").write_text(VALID_SKILL.format(name="demo-b"))
        known = home / ".codex" / "skills"
        local = known / "mine"
        local.mkdir(parents=True)
        (local / "SKILL.md").write_bytes(b"mine")
        sb["config"].write_text('{"tools": {}}')
        for flags in (["--dry-run"], []):
            r = run("sync.py", "link", *flags, home=home)
            assert r.returncode == 1 and "no tools" in r.stdout, r.stdout
        r = run("audit.py", home=home)
        assert r.returncode == 0 and "codex" not in r.stdout, r.stdout
        assert list(known.iterdir()) == [local]
        sb["config"].write_text("{}")
        r = run("sync.py", "link", home=home)
        assert r.returncode == 0 and "created 2" in r.stdout, r.stdout
        r = run("audit.py", home=home)
        assert r.returncode == 0 and "tools:  codex" in r.stdout, r.stdout
        assert (local / "SKILL.md").read_bytes() == b"mine"
        assert not (sb["shared"] / "mine").exists()


def test_partial_tools_and_overrides():
    with tempfile.TemporaryDirectory() as td:
        sb = make_sandbox(Path(td))
        home = sb["home"]
        known = home / ".codex" / "skills"
        known.mkdir(parents=True)
        selected, other = sb["tools"].values()
        sb["config"].write_text(json.dumps({"tools": {"one": str(selected)}}))
        r = run("sync.py", "link", "--dry-run", home=home)
        assert r.returncode == 0 and "would create 2" in r.stdout and "in: one" in r.stdout, r.stdout
        env = {"SKILLS_TOOLS": f"one={other}"}
        r = run("sync.py", "link", "demo-a", home=home, extra_env=env)
        assert r.returncode == 0 and (other / "demo-a").samefile(sb["shared"] / "demo-a")
        assert not list(selected.iterdir())
        sb["config"].write_text('{"tools": {}}')
        r = run("sync.py", "link", "--dry-run", home=home, extra_env=env)
        assert r.returncode == 0 and "would create 1" in r.stdout and "in: one" in r.stdout, r.stdout
        r = run("sync.py", "link", "--tool", f"only={selected}", home=home, extra_env=env)
        assert r.returncode == 0 and "created 2" in r.stdout, r.stdout
        assert not (other / "demo-b").exists() and not list(known.iterdir())


def test_cross_drive_error_or_failed_junction():
    with tempfile.TemporaryDirectory() as td:
        sb = make_sandbox(Path(td))
        # Simulate a drive mismatch. On Windows also simulate mklink claiming
        # success without installing a junction.
        (sb["home"] / "sitecustomize.py").write_text("""
import os, subprocess
def cross_drive(*args, **kwargs):
    raise ValueError('different drives')
os.path.relpath = cross_drive
if os.name == 'nt':
    subprocess.run = lambda *args, **kwargs: subprocess.CompletedProcess(args, 0)
""")
        r = run("sync.py", "link", "demo-a", home=sb["home"],
                extra_env={"PYTHONPATH": str(sb["home"])})
        assert r.returncode == 1 and "cannot link demo-a" in r.stderr, r.stdout + r.stderr
        assert "Traceback" not in r.stderr and "created 0" in r.stdout
        for tool in sb["tools"].values():
            assert not list(tool.iterdir())


def test_link_verifies_created_target():
    with tempfile.TemporaryDirectory() as td:
        sb = make_sandbox(Path(td))
        (sb["home"] / "sitecustomize.py").write_text("""
import os, subprocess
create = os.symlink
def misdirect(src, dst, **kwargs):
    if os.name == 'nt':
        subprocess.check_call(['cmd', '/c', 'mklink', '/J', dst, os.environ['HOME']])
    else:
        create(os.environ['HOME'], dst, **kwargs)
os.symlink = misdirect
""")
        r = run("sync.py", "link", "demo-a", home=sb["home"],
                extra_env={"PYTHONPATH": str(sb["home"])})
        assert r.returncode == 1 and "created 0" in r.stdout, r.stdout + r.stderr
        assert "cannot link" in r.stderr and "Traceback" not in r.stderr


def test_link_preserves_wrong_and_broken_targets():
    with tempfile.TemporaryDirectory() as td:
        sb = make_sandbox(Path(td))
        home = sb["home"]
        r = run("sync.py", "link", home=home)
        assert r.returncode == 0, r.stderr
        tool = sb["tools"]["t1"]
        wrong = tool / "demo-b"
        broken = tool / "demo-a"
        other = home / "other"
        shutil.copytree(sb["shared"], other)
        (sb["shared"] / "demo-a").rename(sb["shared"] / ".saved")
        for flags in (["--dry-run"], []):
            r = run("sync.py", "link", "--shared", str(other), *flags, home=home)
            assert r.returncode == 1 and "wrong or broken" in r.stderr, r.stdout + r.stderr
        r = run("audit.py", "--shared", str(other), home=home)
        assert r.returncode == 1 and "points elsewhere" in r.stdout and "broken link" in r.stdout, r.stdout
        assert wrong.samefile(sb["shared"] / "demo-b")
        assert os.path.lexists(broken) and not broken.exists()


def test_windows_cross_drive_junction():
    if os.name != "nt":
        raise Skip("requires Windows and a second writable local volume")
    with tempfile.TemporaryDirectory() as td:
        sb = make_sandbox(Path(td))
        home = sb["home"]
        (sb["shared"] / "demo-b" / "SKILL.md").write_text(VALID_SKILL.format(name="demo-b"))
        # Hosted Windows jobs typically have their checkout and temp on D:.
        for drive in ("C:/", "D:/"):
            if Path(drive).drive.lower() == home.drive.lower() or not Path(drive).is_dir():
                continue
            try:
                temp = tempfile.TemporaryDirectory(dir=drive)
            except OSError:
                continue
            with temp as directory:
                tools = Path(directory) / "tool skills"
                flags = ["--tool", f"other={tools}"]
                for expected in ("created 2", "already there 2"):
                    r = run("sync.py", "link", *flags, home=home)
                    assert r.returncode == 0 and expected in r.stdout, r.stdout + r.stderr
                    link = tools / "demo-a"
                    assert not link.is_symlink() and link.samefile(sb["shared"] / "demo-a")
                r = run("audit.py", *flags, home=home)
                assert r.returncode == 0, r.stdout + r.stderr
                return
        raise Skip("no writable second volume on C: or D:")


def test_audit_inactive_links_alongside_active_problems():
    with tempfile.TemporaryDirectory() as td:
        sb = make_sandbox(Path(td))
        home = sb["home"]
        old = home / ".retired" / "skills"
        r = run("sync.py", "link", "--tool", f"old={old}", home=home)
        assert r.returncode == 0, r.stderr
        (old / "private").mkdir()
        (old / "private" / "mine").write_bytes(b"local")
        (sb["shared"] / "demo-a").rename(sb["shared"] / ".saved")
        sb["tools"]["t2"].rmdir()

        def snapshot(path):
            try:
                return os.readlink(path)
            except OSError:
                if path.is_dir():
                    return {p.name: snapshot(p) for p in path.iterdir()}
                return path.read_bytes()

        before = snapshot(home)
        r = run("audit.py", home=home)
        assert r.returncode == 1 and "frontmatter invalid" in r.stdout, r.stdout
        assert "t1: demo-b not linked" in r.stdout and "t2: skills dir missing" in r.stdout
        assert ".retired: 1 live, 1 broken" in r.stdout and "OK (active tools)" not in r.stdout, r.stdout
        assert snapshot(home) == before

        (sb["shared"] / "demo-b" / "SKILL.md").write_text(VALID_SKILL.format(name="demo-b"))
        r = run("sync.py", "link", home=home)
        assert r.returncode == 0, r.stderr
        before = snapshot(home)
        r = run("audit.py", home=home)
        assert r.returncode == 0 and ".retired: 1 live, 1 broken" in r.stdout, r.stdout
        assert snapshot(home) == before


def test_tool_flag_replaces_configured_tools():
    with tempfile.TemporaryDirectory() as td:
        sb = make_sandbox(Path(td))
        (sb["shared"] / "demo-b" / "SKILL.md").write_text(VALID_SKILL.format(name="demo-b"))
        run("sync.py", "link", home=sb["home"])
        r = run("audit.py", "--shared", str(sb["shared"]),
                "--tool", f"only={sb['tools']['t1']}", home=sb["home"])
        assert r.returncode == 0, r.stdout + r.stderr
        assert "tools:  only" in r.stdout and "t2" not in r.stdout, r.stdout


def test_real_folder_is_never_overwritten():
    with tempfile.TemporaryDirectory() as td:
        sb = make_sandbox(Path(td))
        conflict = sb["tools"]["t1"] / "demo-a"
        conflict.mkdir()
        (conflict / "SKILL.md").write_text("mine\n")
        r = run("sync.py", "link", home=sb["home"])
        assert r.returncode == 1, r.stdout + r.stderr
        assert "demo-a is a real folder, leaving untouched" in r.stderr, r.stderr
        assert (conflict / "SKILL.md").read_text() == "mine\n"
        assert not conflict.is_symlink()


def test_compare_degrades_without_lock():
    with tempfile.TemporaryDirectory() as td:
        sb = make_sandbox(Path(td))
        r = run("compare.py", "--offline", home=sb["home"])
        assert r.returncode == 0 and "local 2" in r.stdout, r.stdout + r.stderr
        for mode in ([], ["--offline"]):
            r = run("compare.py", *mode, home=sb["home"])
            assert r.returncode == 0, r.stdout + r.stderr
            assert "LOCAL" in r.stdout


def test_compare_unreadable_upstream_exits_2():
    with tempfile.TemporaryDirectory() as td:
        sb = make_sandbox(Path(td))
        lock = sb["home"] / ".agents" / ".skill-lock.json"
        lock.write_text(json.dumps({"version": 1, "skills": {"demo-a": {
            "source": "owner/repo", "skillPath": "demo-a/SKILL.md", "ref": "v1",
        }}}))
        stub = Path(td) / "bin"
        stub.mkdir()
        fake_gh = stub / "gh"
        fake_gh.write_text("#!/bin/sh\necho 'HTTP 503 Service Unavailable' >&2\nexit 1\n")
        fake_gh.chmod(fake_gh.stat().st_mode | stat.S_IEXEC)

        (stub / "gh.cmd").write_text("@echo HTTP 503 Service Unavailable 1>&2\n@exit /b 1\n")
        r = run("compare.py", home=sb["home"], path_prefix=stub)
        assert r.returncode == 2, r.stdout + r.stderr
        assert "upstream unreadable" in r.stderr, r.stderr
        assert "FORKED" not in r.stdout and "GONE" not in r.stdout, r.stdout


def test_upgrade_behind_to_newest_tag_online():
    """Positive upgrade case: old tag -> newest tag, from a real GitHub repo."""
    if os.environ.get("GITHUB_ACTIONS") or os.environ.get("CI"):
        raise Skip("live checks require a trusted local checkout")
    if shutil.which("git") is None:
        raise Skip("git not found")
    if shutil.which("gh") is None:
        raise Skip("gh not found")
    if subprocess.run(["gh", "auth", "status"], capture_output=True).returncode != 0:
        raise Skip("gh not authenticated")

    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        src = work / "src"
        clone = subprocess.run(
            ["git", "clone", "-q", "--depth", "1", "--branch", "v1.4.3",
             "https://github.com/KKKKhazix/khazix-skills.git", str(src)],
            capture_output=True, text=True,
        )
        if clone.returncode != 0:
            raise AssertionError("fixture clone failed, check network and fixture tag availability")
        if not (src / "neat-freak/SKILL.md").is_file():
            raise AssertionError("outdated fixture: skill missing at the old tag")

        sb = make_sandbox(work)
        shutil.rmtree(sb["shared"] / "demo-a")
        shutil.rmtree(sb["shared"] / "demo-b")
        shutil.copytree(src / "neat-freak", sb["shared"] / "neat-freak")
        old_tree, _ = local_tree(sb["shared"] / "neat-freak")
        lock = sb["home"] / ".agents" / ".skill-lock.json"
        lock.write_text(json.dumps({"version": 1, "skills": {"neat-freak": {
            "source": "KKKKhazix/khazix-skills",
            "sourceUrl": "https://github.com/KKKKhazix/khazix-skills.git",
            "skillPath": "neat-freak/SKILL.md",
            "skillFolderHash": old_tree,
            "ref": "v1.4.3",
        }}}))

        r = run("compare.py", home=sb["home"], live=True)
        if r.returncode == 2:
            raise AssertionError("upstream unreadable during initial comparison")
        if r.returncode == 0 or "GONE" in r.stdout or "FORKED" in r.stdout:
            raise AssertionError("outdated fixture: select a clean tag older than the target")
        assert r.returncode == 1, "initial comparison failed"
        assert "BEHIND" in r.stdout and "neat-freak" in r.stdout, "unexpected live CLI verdict"
        assert "target v1.4.3" not in r.stdout, "unexpected live CLI verdict"

        r = run("sync.py", "upgrade", "neat-freak", home=sb["home"], live=True)
        assert r.returncode == 0, "live command failed or upstream unreadable"
        assert "UPGRADED neat-freak" in r.stdout, "unexpected live CLI verdict"

        meta = json.loads(lock.read_text())["skills"]["neat-freak"]
        new_tree, _ = local_tree(sb["shared"] / "neat-freak")
        assert meta["ref"] != "v1.4.3", "unexpected lock metadata"
        assert meta["skillFolderHash"] == new_tree != old_tree, "unexpected lock metadata"
        link = sb["tools"]["t1"] / "neat-freak"
        assert link.resolve() == (sb["shared"] / "neat-freak").resolve()

        r = run("compare.py", home=sb["home"], live=True)
        assert r.returncode == 0, "live command failed or upstream unreadable"
        assert "SAME" in r.stdout and "neat-freak" in r.stdout, "unexpected live CLI verdict"
        print(f"BEHIND v1.4.3 -> {meta['ref']} -> SAME (tree and link verified)")


def main() -> int:
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--offline", action="store_true")
    modes.add_argument("--online-only", action="store_true")
    args = parser.parse_args()
    tests = [name for name in sorted(globals()) if name.startswith("test_")]
    online = test_upgrade_behind_to_newest_tag_online.__name__
    if args.online_only:
        tests = [online]
    elif args.offline:
        tests.remove(online)
    failed = skipped = 0
    for name in tests:
        try:
            globals()[name]()
        except Skip as exc:
            skipped += 1
            print(f"skip  {name}: {exc}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL  {name}: {exc}")
        else:
            print(f"ok    {name}")
    passed = len(tests) - failed - skipped
    print(f"\n{passed}/{len(tests)} passed, {skipped} skipped")
    if args.online_only:
        return 1 if failed else (77 if skipped else 0)
    lifecycle = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-v",
                                "-s", str(ROOT / "tests"), "-p", "test_lifecycle.py"])
    return 1 if failed or lifecycle.returncode else 0


if __name__ == "__main__":
    sys.exit(main())
