#!/usr/bin/env python3
"""Compare the shared skill library against its lock file and against upstream.

Usage: python3 scripts/compare.py [--offline] [--json] [--config FILE] [--shared DIR] [--lock FILE]

`SKILLS_SHARED` and `SKILLS_LOCK` env vars or the config file override the two
paths, so a single skill can be staged in a temp dir and classified without
touching the real library.

Two questions per skill, both answered on folder tree hashes rather than files.

Offline: does the folder still hash to the `skillFolderHash` recorded at
install? A mismatch means something wrote into the copy after it was installed.

Online: does upstream's tree for the target ref differ? The target ref is the
latest release tag, then the first API tag, then the default branch.
Works against any lock file shaped like the `skills` CLI lock
(`~/.agents/.skill-lock.json`); entries without a GitHub `source` are reported
as local-only, and a missing lock file degrades to the offline check.

Verdicts: same (nothing to do), behind (ancestor of target), ahead
(descendant), unknown (cannot prove direction), forked (matches no tag, so it carries local edits; the note lists
which paths differ), pinned (a fork blessed at `pinRef`, quiet until upstream moves),
gone (path absent upstream), local (no upstream recorded, or offline without
drift), drift (local edits since install; also flagged "changed since install"
beside an online verdict).

Exit 0 only when every skill is same/local/pinned and no copy has drifted.
Exit 2 when upstream cannot be read (gh missing, gh failure after retries,
missing or truncated tree): an unreadable upstream is never turned into a verdict.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import json
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from audit import parse_frontmatter
from common import load_lock, untracked_content, local_tree, resolve, shared_skills, skill_directory


class UpstreamError(RuntimeError):
    """Upstream could not be read; distinct from a path being absent."""


def gh(path: str, raw: bool = False, *, page: int = 0) -> str | None:
    """GET one API path. None only for a genuine 404; other failures raise."""
    executable = shutil.which("gh")
    if executable is None:
        raise UpstreamError("GitHub CLI `gh` not found on PATH (see https://cli.github.com)")
    cmd = [executable, "api"] + (["-H", "Accept: application/vnd.github.raw"] if raw else [])
    if page:
        cmd.extend(["-X", "GET", "-f", "per_page=100", "-f", f"page={page}"])
    cmd.append(path)
    err = ""
    for _ in range(3):
        out = subprocess.run(cmd, capture_output=True, text=True)
        if out.returncode == 0:
            return out.stdout
        if "HTTP 404" in out.stderr or "404 Not Found" in out.stderr:
            return None
        err = out.stderr.strip()
    raise UpstreamError(f"gh api {path}: {err[:200] or 'failed'}")


def api_json(path: str, *, page: int = 0):
    body = gh(path, page=page)
    if body is None:
        return None
    try:
        return json.loads(body)
    except ValueError as exc:
        raise UpstreamError(f"invalid response for {path}") from exc


def tag_names(repo: str) -> list[str]:
    tags = []
    seen = set()
    page = 1
    while True:
        batch = api_json(f"repos/{repo}/tags", page=page)
        if not isinstance(batch, list):
            raise UpstreamError(f"cannot list tags for {repo}")
        for tag in batch:
            name = tag.get("name") if isinstance(tag, dict) else None
            if not isinstance(name, str) or not name or name in seen:
                raise UpstreamError(f"invalid or changing tag list for {repo}")
            tags.append(name)
            seen.add(name)
        if len(batch) < 100:
            return tags
        page += 1


class Upstream:
    """Per-repo cache: target ref, tag list, metadata, and tree lookups."""

    def __init__(self) -> None:
        self.cache: dict[str, dict] = {}
        self.lock = threading.Lock()

    def load(self, repo: str) -> dict:
        with self.lock:
            if repo in self.cache:
                return self.cache[repo]

        with ThreadPoolExecutor(max_workers=3) as pool:
            info_future = pool.submit(api_json, f"repos/{repo}")
            release_future = pool.submit(api_json, f"repos/{repo}/releases/latest")
            tags_future = pool.submit(tag_names, repo)
            info = info_future.result() or {}
            rel = release_future.result() or {}
            tags = tags_future.result()

        default_branch = info.get("default_branch")
        if not isinstance(default_branch, str) or not default_branch:
            raise UpstreamError(f"missing default branch for {repo}")
        target = rel.get("tag_name") or (tags[0] if tags else default_branch)
        published_at = (rel.get("published_at") or "")[:10]
        ahead_by = None
        if target != default_branch:
            comparison = api_json(f"repos/{repo}/compare/{quote(target, safe='')}...{quote(default_branch, safe='')}?per_page=1") or {}
            value = comparison.get("ahead_by")
            if isinstance(value, int):
                ahead_by = value

        rec = {
            "target": target,
            "tags": tags,
            "trees": {},
            "default_branch": default_branch,
            "published_at": published_at,
            "ahead_by": ahead_by,
        }
        with self.lock:
            return self.cache.setdefault(repo, rec)

    def direction(self, repo: str, installed: str, target: str) -> tuple[str, str]:
        base = self.revision_at(repo, installed)
        head = self.revision_at(repo, target)
        comparison = api_json(f"repos/{repo}/compare/{base}...{head}?per_page=1")
        if comparison is not None and not isinstance(comparison, dict):
            raise UpstreamError(f"invalid comparison for {repo}@{installed}")
        # GitHub describes the head (our target) relative to the installed base.
        if comparison and comparison.get("status") == "behind":
            return "ahead", f"{installed} is newer than target {target}"
        if comparison and comparison.get("status") == "ahead":
            return "behind", f"{installed} is older than target {target}"
        if comparison and comparison.get("status") == "diverged":
            return "unknown", f"{installed} and target {target} diverged"
        return "unknown", f"history unavailable for {installed} and target {target}"

    def preload(self, repos: set[str]) -> None:
        """Load repo metadata and each target's recursive tree concurrently."""
        def load_target(repo: str) -> None:
            rec = self.load(repo)
            self._snapshot(repo, rec["target"])

        if not repos:
            return
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(load_target, sorted(repos)))

    def _snapshot(self, repo: str, ref: str):
        rec = self.load(repo)
        with self.lock:
            cached = rec["trees"].get(ref)
        if cached is not None:
            return cached

        # A tree requested by tag can echo a commit SHA. Resolve once, then
        # query the immutable tree so nested entries and the root agree.
        commit = api_json(f"repos/{repo}/commits/{quote(ref, safe='')}") or {}
        tree = commit.get("commit", {}).get("tree", {}).get("sha")
        if not tree or not commit.get("sha"):
            raise UpstreamError(f"missing revision for {repo}@{ref}")
        body = api_json(f"repos/{repo}/git/trees/{tree}?recursive=1")
        if body is None:
            raise UpstreamError(f"tree {repo}@{ref} not found")
        if body.get("truncated"):
            raise UpstreamError(f"tree {repo}@{ref} truncated; cannot classify from it")
        if body.get("sha") != tree or not isinstance(body.get("tree"), list):
            raise UpstreamError(f"incomplete tree {repo}@{ref}")
        body["revision"] = commit["sha"]
        with self.lock:
            return rec["trees"].setdefault(ref, body)

    def revision_at(self, repo: str, ref: str) -> str:
        return self._snapshot(repo, ref)["revision"]

    def manifest_issue(self, repo: str, ref: str, rdir: str) -> str | None:
        snapshot = self._snapshot(repo, ref)
        path = f"{rdir}/SKILL.md" if rdir else "SKILL.md"
        entry = next((e for e in snapshot["tree"] if e["path"] == path), None)
        if not entry:
            return "gone"
        if entry["type"] != "blob" or entry.get("mode") == "120000":
            return "invalid"
        cache = snapshot.setdefault("manifests", {})
        sha = entry["sha"]
        if sha not in cache:
            blob = api_json(f"repos/{repo}/git/blobs/{sha}") or {}
            if blob.get("encoding") != "base64" or not isinstance(blob.get("content"), str):
                raise UpstreamError(f"unreadable manifest at {repo}@{ref}")
            try:
                data = base64.b64decode("".join(blob["content"].split()), validate=True)
            except (binascii.Error, ValueError) as exc:
                raise UpstreamError(f"invalid blob response at {repo}@{ref}") from exc
            _, error = parse_frontmatter(data.decode("utf-8", errors="replace"))
            cache[sha] = "invalid" if error else None
        return cache[sha]

    def tree_at(self, repo: str, ref: str, rdir: str) -> str | None:
        """Tree sha of rdir at ref, or None when the path is absent. Never masks a failed fetch."""
        snapshot = self._snapshot(repo, ref)
        if self.manifest_issue(repo, ref, rdir):
            return None
        if not rdir:
            return snapshot["sha"]
        entries = snapshot["tree"]
        return {e["path"]: e["sha"] for e in entries
                if e["type"] == "tree"}.get(rdir)

    def files_at(self, repo: str, ref: str, rdir: str) -> dict[str, str]:
        """{relpath: blob sha} of blobs under rdir at ref."""
        entries = self._snapshot(repo, ref)["tree"]
        prefix = rdir + "/" if rdir else ""
        return {e["path"][len(prefix):]: e["sha"] for e in entries
                if e["type"] == "blob" and e["path"].startswith(prefix)}


def diff_note(local: dict[str, str], upstream: dict[str, str]) -> str:
    """Which paths make a folder differ from upstream: local-only / missing / differs."""
    def short(names):
        names = sorted(names)
        return ",".join(names[:4]) + ("…" if len(names) > 4 else "")
    parts = []
    if x := set(local) - set(upstream):
        parts.append("local-only " + short(x))
    if x := set(upstream) - set(local):
        parts.append("missing " + short(x))
    if x := {f for f in set(local) & set(upstream) if local[f] != upstream[f]}:
        parts.append("differs " + short(x))
    return "; ".join(parts)


def classify(name: str, meta: dict, up: Upstream, offline: bool, shared_dir) -> tuple[str, str, bool]:
    folder = shared_dir / name
    if not folder.is_dir():
        return "missing", "not in the shared library", False
    tree, files = local_tree(folder)
    recorded = meta.get("skillFolderHash")
    ignored = untracked_content(folder, files)
    drift = ignored or (bool(recorded) and tree != recorded)
    tail = ", changed since install" if drift else ""

    if ignored:
        tail += ", protected ignored content"
    if offline:
        return ("drift" if drift else "local"), "no network check" + tail, drift

    repo = meta.get("source")
    if not repo:
        return "local", "no upstream recorded" + tail, drift

    rdir = skill_directory(name, meta)
    rec = up.load(repo)
    target = rec["target"]
    want = up.tree_at(repo, target, rdir)
    if want is None:
        issue = up.manifest_issue(repo, target, rdir) or "gone"
        return issue, f"{issue} SKILL.md at {target}, check name and description", drift
    if tree == want:
        note = target + tail
        if meta.get("ref") and meta["ref"] != target:
            note += f", lock ref {meta['ref']}"
        return "same", note, drift

    pin = meta.get("pinRef")
    if pin:
        if pin == target and meta.get("pinTree") == want:
            return "pinned", f"fork on {pin}, upstream unmoved" + tail, drift
        diff = diff_note(files, up.files_at(repo, target, rdir))
        if pin != target:
            reason = f"upstream moved {pin} -> {target}, re-diff"
        elif not meta.get("pinTree"):
            reason = "legacy pin, revalidate and pin again"
        else:
            reason = f"upstream skill changed at {target}, re-diff"
        return "forked", reason + tail + "; " + diff, drift

    ref = meta.get("ref")
    if ref in rec["tags"] and ref != target and up.tree_at(repo, ref, rdir) == tree:
        verdict, reason = up.direction(repo, ref, target)
        return verdict, reason + tail, drift

    if ref in rec["tags"] and recorded == tree:
        return "unknown", f"{ref} no longer matches this installation, review target {target}", drift

    # With no matching recorded ref, a reverted skill can occur on both
    # sides of the target. All matching tags must agree on direction.
    match = None
    for tag in rec["tags"]:
        if tag in {target, ref}:
            continue
        if up.tree_at(repo, tag, rdir) == tree:
            verdict, reason = up.direction(repo, tag, target)
            if verdict == "unknown":
                return verdict, reason + tail, drift
            if match and match[0] != verdict:
                return "unknown", f"conflicting tag history for target {target}" + tail, drift
            match = verdict, reason + tail, drift
    if match:
        return match

    diff = diff_note(files, up.files_at(repo, target, rdir))
    return "forked", f"no tag matches, target {target}" + tail + "; " + diff, drift


def repo_summary_lines(up: Upstream, repos: set[str]) -> list[str]:
    lines = []
    for repo in sorted(repos):
        rec = up.load(repo)
        target = rec["target"]
        if rec["tags"]:
            line = f"  - {repo}: {target}"
            if rec["published_at"]:
                line += f" ({rec['published_at']})"
            if rec["ahead_by"] is not None:
                noun = "commit" if rec["ahead_by"] == 1 else "commits"
                line += f", {rec['default_branch']} +{rec['ahead_by']} {noun}"
        else:
            line = f"  - {repo}: {target} (default branch)"
        lines.append(line)
    return lines


def run(offline: bool, as_json: bool, shared_dir, lock_path) -> int:
    document, _ = load_lock(lock_path)
    lock = document["skills"]
    up = Upstream()
    repos = {meta["source"] for meta in lock.values()
             if isinstance(meta, dict) and meta.get("source")} if not offline else set()
    if not offline:
        up.preload(repos)

    names = sorted(set(shared_skills(shared_dir)) | set(lock))
    rows = []
    for name in names:
        meta = lock.get(name) if isinstance(lock.get(name), dict) else {}
        verdict, note, drift = classify(name, meta, up, offline, shared_dir)
        rows.append((verdict, name, note, drift))

    order = {"forked": 0, "behind": 1, "drift": 2, "gone": 3, "missing": 4,
             "pinned": 5, "same": 6, "local": 7}
    rows.sort(key=lambda r: (order.get(r[0], 9), r[1]))
    width = max((len(r[1]) for r in rows), default=0) + 2
    for verdict, name, note, _ in rows:
        print(f"{verdict.upper():8s} {name:{width}s} {note}")

    counts: dict[str, int] = {}
    for verdict, _, _, _ in rows:
        counts[verdict] = counts.get(verdict, 0) + 1
    print("\n" + ("  ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "no skills found"))
    if not offline and repos:
        print("repos:")
        for line in repo_summary_lines(up, repos):
            print(line)
    if as_json:
        print(json.dumps([
            {"verdict": verdict, "name": name, "note": note, "drift": drift}
            for verdict, name, note, drift in rows
        ], indent=1))
    return 0 if all(
        verdict in {"same", "local", "pinned"} and not drift
        for verdict, _, _, drift in rows
    ) else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compare the shared skill library against its lock and against upstream."
    )
    parser.add_argument("--offline", action="store_true",
                        help="only check local drift against skillFolderHash; no network")
    parser.add_argument("--json", action="store_true",
                        help="also print one JSON object per skill")
    parser.add_argument("--config", help="config file (default ~/.agents/skills-sync.json)")
    parser.add_argument("--shared", help="shared skill library (default ~/.agents/skills)")
    parser.add_argument("--lock", help="lock file (default ~/.agents/.skill-lock.json)")
    args = parser.parse_args()
    shared_dir, lock_path, _tools = resolve(args.config, args.shared, args.lock)
    if not shared_dir.is_dir():
        print(f"shared library not found: {shared_dir}", file=sys.stderr)
        return 1
    try:
        return run(args.offline, args.json, shared_dir, lock_path)
    except UpstreamError as exc:
        print(f"upstream unreadable: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
