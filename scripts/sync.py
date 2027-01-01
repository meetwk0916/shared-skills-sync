#!/usr/bin/env python3
"""Link, upgrade or pin third-party skills in the shared library and update the lockfile.

Usage:
  python3 scripts/sync.py link [<name>...] [--dry-run] [--config FILE] [--shared DIR] [--tool NAME=PATH]
  python3 scripts/sync.py upgrade [<name>...] [--all-behind] [--force] [--dry-run]
  python3 scripts/sync.py pin <name...> [--dry-run]

`link` makes every active tool point at every shared skill (the same command
also onboards a brand-new tool once its skills dir is in the config).
`upgrade` / `pin` need a GitHub `gh` CLI login and a lock file shaped like the
`skills` CLI lock (`~/.agents/.skill-lock.json`).

Config resolution matches compare.py: flags > SKILLS_SHARED / SKILLS_LOCK /
SKILLS_TOOLS > config file > defaults.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

sys.dont_write_bytecode = True

from audit import parse_frontmatter
from common import load_lock, inventory, ensure_link, is_link, local_tree, parse_tool_pairs, resolve, shared_skills, skill_directory
from compare import Upstream, UpstreamError, api_json, classify


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def atomic_write_json(path, data: dict, expected: bytes | None = None) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".skill-lock.", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        if expected is not None:
            check_lock(path, expected)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def backup_folder(name: str, folder, shared_dir) -> str:
    backups_root = os.path.join(os.path.dirname(os.path.abspath(shared_dir)), ".backups")
    os.makedirs(backups_root, exist_ok=True)
    date = datetime.date.today().isoformat()
    base = os.path.join(backups_root, f"{date}-{name}")
    dest = base
    suffix = 1
    while os.path.exists(dest):
        dest = f"{base}-{suffix}"
        suffix += 1
    original = inventory(folder)
    shutil.copytree(folder, dest, symlinks=True)
    if inventory(Path(dest)) != original or inventory(folder) != original:
        sys.exit(f"backup verification failed for {name}; installation retained")
    return dest


def link_skill(name: str, shared_dir, tools: dict, dry_run: bool = False) -> tuple[int, int, list[str]]:
    """Link one shared skill into every active tool.

    Returns (created, already_there, warnings). Never overwrites a real folder.
    """
    created = existing = 0
    warnings = []
    target = shared_dir / name
    for tool, tool_dir in tools.items():
        link = tool_dir / name
        try:
            result = ensure_link(link, target, dry_run)
        except OSError as exc:
            warnings.append(f"{tool}: cannot link {name} ({exc})")
            continue
        if result == "exists":
            existing += 1
        else:
            created += 1
    return created, existing, warnings


def check_destination(dest: Path) -> None:
    if is_link(dest.parent):
        sys.exit(f"{dest.parent} is a link; manage its source library directly")
    if is_link(dest):
        sys.exit(f"{dest} is a link; update its source directly")
    if os.path.lexists(dest / ".git"):
        sys.exit(f"{dest} is a Git working copy; update it with Git")
    if dest.exists() and not dest.is_dir():
        sys.exit(f"{dest} is not a directory")


def stage_skill(src: Path, staged: Path, expected: str) -> dict:
    shutil.copytree(src, staged, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    root = staged.resolve()
    for path in staged.rglob("*"):
        if not path.is_symlink():
            continue
        target = path.readlink()
        # Windows can leave ".." uncollapsed when resolving a missing target.
        relative = path.relative_to(staged)
        lexical = Path(os.path.normpath(root / relative.parent / target))
        if (target.anchor or not lexical.is_relative_to(root)
                or not path.resolve().is_relative_to(root)):
            sys.exit(f"unsafe link in {staged.name}: {relative}")
    snapshot = inventory(staged)
    actual, _ = local_tree(staged)
    if actual != expected:
        sys.exit(f"tree hash mismatch for {staged.name}: staged {actual} != upstream {expected}")

    manifest = staged / "SKILL.md"
    if not manifest.is_file() or is_link(manifest) or parse_frontmatter(
            manifest.read_text(encoding="utf-8", errors="replace"))[1]:
        sys.exit(f"invalid staged SKILL.md for {staged.name}")
    if snapshot is None or inventory(staged) != snapshot:
        raise OSError(f"staged contents changed for {staged.name}")
    return snapshot


def pending_path(shared: Path) -> Path:
    return shared / ".upgrade-pending"


def stop_if_pending(shared: Path) -> None:
    work = pending_path(shared)
    if os.path.lexists(work):
        sys.exit(f"Upgrade active or interrupted at {work}. Stop other writers. "
                 "Back up the library and lock. Check plan.json and lock.before, "
                 "restore originals from previous/ and the old lock if uncommitted. "
                 "Move the pending directory aside only after verification. See README.")


@dataclass(frozen=True)
class Upgrade:
    name: str
    verdict: str
    target: str
    backup: bool
    directory: str
    original: dict | None

    def check_original(self, shared: Path) -> None:
        dest = shared / self.name
        if is_link(shared) or inventory(dest) != self.original:
            raise OSError(f"{self.name} changed during upgrade; review and retry")


def check_lock(lock: Path, original: bytes) -> None:
    if not lock.is_file() or lock.read_bytes() != original:
        raise OSError("lock changed during upgrade; review and retry")


def commit_batch(work, shared, lock, document, plan, original_lock, prepared):
    for item in plan:
        item.check_original(shared)
    check_lock(lock, original_lock)
    names = [item.name for item in plan]
    old, new = work / "previous", work / "new"
    old.mkdir()
    (work / "lock.before").write_bytes(original_lock)
    atomic_write_json(work / "plan.json", {
        "lock": str(lock.absolute()),
        "installed": {name: (shared / name).exists() for name in names},
        "updated": {name: document["skills"][name]["updatedAt"] for name in names},
    })
    originals = {item.name: item.original for item in plan}
    moved = []
    installed = set()
    try:
        for name in names:
            if inventory(new / name) != prepared[name]:
                raise OSError(f"staged contents changed for {name}")
        for item in plan:
            name = item.name
            item.check_original(shared)
            dest = shared / name
            check_destination(dest)
            if dest.exists():
                dest.rename(old / name)
            moved.append(name)
            if os.path.lexists(dest):
                raise OSError(f"{name} appeared during replacement")
            (new / name).rename(dest)
            installed.add(name)
        for item in plan:
            if (inventory(shared / item.name) != prepared[item.name]
                    or inventory(old / item.name) != item.original):
                raise OSError(f"{item.name} changed during replacement")
        atomic_write_json(lock, document, original_lock)
    except Exception:
        # Signals intentionally leave the journal for manual inspection.
        # A replaced lock may have committed before an I/O error surfaced.
        if lock.is_file() and lock.read_bytes() != original_lock:
            try:
                if json.loads(lock.read_bytes()) == document:
                    raise OSError("lock already committed; verify recovery plan")
            except ValueError:
                pass
        conflicts = []
        for name in reversed(moved):
            dest = shared / name
            if inventory(old / name) != originals[name]:
                conflicts.append(name)
                continue
            if name in installed:
                if inventory(dest) != prepared[name]:
                    conflicts.append(name)
                    continue
                dest.rename(new / name)
            if os.path.lexists(dest):
                conflicts.append(name)
                continue
            if (old / name).exists():
                (old / name).rename(dest)
        if conflicts:
            raise OSError(f"independent edits preserved for {', '.join(conflicts)}; inspect {work}")
        shutil.rmtree(work, ignore_errors=True)
        raise


def clone_target(repo: str, source_url: str, target: str, rdirs: list[str], dest: str) -> None:
    try:
        info = api_json(f"repos/{repo}") or {}
    except UpstreamError:
        info = {}
    size_kb = info.get("size") or 0
    if isinstance(size_kb, int) and size_kb > 50_000 and "" not in rdirs:
        cmd = [
            "git", "clone", "--filter=blob:none", "--sparse",
            "--depth", "1", "--branch", target, source_url, dest,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            sys.exit(f"git clone failed for {repo}@{target}: {res.stderr.strip()}")
        sc = subprocess.run(
            ["git", "-C", dest, "sparse-checkout", "set", *sorted(set(rdirs))],
            capture_output=True, text=True,
        )
        if sc.returncode != 0:
            sys.exit(f"git sparse-checkout failed for {repo}@{target}: {sc.stderr.strip()}")
        return

    cmd = ["git", "clone", "--depth", "1", "--branch", target, source_url, dest]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        sys.exit(f"git clone failed for {repo}@{target}: {res.stderr.strip()}")


def cmd_link(args: argparse.Namespace) -> int:
    shared_dir, _lock, tools = resolve(args.config, args.shared, extra_tools=args.tool)
    names = args.names or shared_skills(shared_dir)
    if not names:
        print(f"no skills found in {shared_dir}")
        return 0
    if not tools:
        print("no tools configured or detected; pass --tool name=path or edit ~/.agents/skills-sync.json")
        return 1

    missing = [n for n in names if not (shared_dir / n).is_dir()]
    warnings = [f"{n}: not in {shared_dir}" for n in missing]
    names = [n for n in names if n not in missing]

    created = existing = 0
    for name in names:
        made, kept, found = link_skill(name, shared_dir, tools, args.dry_run)
        created += made
        existing += kept
        warnings.extend(found)

    if args.dry_run:
        print(f"DRY-RUN  would create {created} link(s) for {len(names)} skill(s) in: {', '.join(tools)}")
    else:
        print(f"linked: created {created}, already there {existing} ({len(names)} skills x {len(tools)} tools)")
    for warning in warnings:
        print(f"WARN     {warning}", file=sys.stderr)
    return 1 if warnings else 0


def cmd_upgrade(args: argparse.Namespace) -> int:
    shared_dir, lock_path, tools = resolve(args.config, args.shared, args.lock, extra_tools=args.tool)
    lock_doc, original_lock = load_lock(lock_path)
    skills: dict[str, dict] = lock_doc["skills"]
    if original_lock is None:
        print(f"no lock file at {lock_path}; nothing to upgrade")
        return 0

    unknown = [n for n in args.names if n not in skills]
    if unknown:
        print(f"unknown skill(s) not in lock: {', '.join(unknown)}", file=sys.stderr)
        return 1

    if not args.names and not args.all_behind:
        print("specify skill name(s) or --all-behind", file=sys.stderr)
        return 1

    for name in args.names:
        if not skills[name].get("source"):
            print(f"{name} has no upstream recorded (local-only skill)", file=sys.stderr)
            return 1

    explicit = set(args.names)
    candidates = list(dict.fromkeys(args.names))
    if args.all_behind:
        candidates.extend(sorted(set(skills) - explicit))

    originals = {}
    for name in candidates:
        dest = shared_dir / name
        if name in explicit:
            check_destination(dest)
        if skills[name].get("source") and not is_link(dest) and dest.is_dir():
            originals[name] = inventory(dest)

    up = Upstream()
    up.preload({skills[n]["source"] for n in candidates if skills[n].get("source")})
    plan: list[Upgrade] = []
    skips = []
    for name in candidates:
        meta = skills[name]
        verdict, note, drift = classify(name, meta, up, offline=False, shared_dir=shared_dir)
        if name not in explicit and (verdict != "behind" or drift):
            skips.append(f"SKIP     {name}  {verdict}: {note}")
            continue
        directory = skill_directory(name, meta)
        check_destination(shared_dir / name)
        original = originals.get(name)
        target = up.load(meta["source"])["target"]
        if verdict == "missing":
            issue = up.manifest_issue(meta["source"], target, skill_directory(name, meta))
            if issue:
                sys.exit(f"cannot install {name}: {issue} upstream SKILL.md")
        if verdict in {"gone", "invalid", "ahead", "unknown"}:
            print(f"cannot upgrade {name}: {verdict}: {note}", file=sys.stderr)
            return 1
        if (verdict in {"forked", "pinned"} or drift) and not args.force:
            print(
                f"refusing to overwrite {name} ({verdict}: {note}); pass --force to overwrite",
                file=sys.stderr,
            )
            return 1
        if verdict == "same" and not drift and meta.get("ref") == target and not args.force:
            skips.append(f"SKIP     {name}  already at {target}")
            continue
        needs_backup = args.force and (shared_dir / name).is_dir()
        plan.append(Upgrade(name, verdict, target, needs_backup, directory, original))

    for item in plan:
        item.check_original(shared_dir)
    check_lock(lock_path, original_lock)
    for message in skips:
        print(message)
    if not plan:
        if not explicit:
            print("nothing to upgrade")
        return 0

    if args.dry_run:
        for item in plan:
            old_ref = skills[item.name].get("ref") or "unrecorded"
            extra = " (would backup)" if item.backup else ""
            print(f"DRY-RUN  {item.name}  {item.verdict}: {old_ref} -> {item.target}{extra}")
        return 0

    grouped: dict[tuple[str, str, str], list[Upgrade]] = {}
    for item in plan:
        meta = skills[item.name]
        url = meta.get("sourceUrl") or f"https://github.com/{meta['source']}.git"
        grouped.setdefault((meta["source"], url, item.target), []).append(item)

    # Isolated runs (any explicit --shared/--lock/--tool or SKILLS_* override)
    # must not fall through to the configured tool dirs: link only into tools
    # named explicitly with --tool, otherwise leave tools alone.
    isolated = bool(
        args.shared or args.lock or args.tool
        or any(os.environ.get(k) for k in ("SKILLS_SHARED", "SKILLS_LOCK", "SKILLS_TOOLS"))
    )
    link_tools = parse_tool_pairs(",".join(args.tool)) if args.tool else ({} if isolated else tools)

    shared_dir.mkdir(parents=True, exist_ok=True)
    work = pending_path(shared_dir)
    work.mkdir(mode=0o700)
    try:
        (work / "new").mkdir()
        reports, prepared = prepare_batch(grouped, skills, shared_dir, work, up)
        commit_batch(work, shared_dir, lock_path, lock_doc, plan, original_lock, prepared)
    except BaseException:
        if (work / "plan.json").exists():
            print(f"Upgrade interrupted. Inspect recovery files at {work}", file=sys.stderr)
        elif work.exists():
            shutil.rmtree(work, ignore_errors=True)
        raise
    shutil.rmtree(work, ignore_errors=True)
    for name, message in reports.items():
        print(message)
        _, _, warnings = link_skill(name, shared_dir, link_tools)
        for warning in warnings:
            print(f"WARN     {warning}", file=sys.stderr)
    return 0


def prepare_batch(grouped, skills, shared_dir, work, up):
    now = utc_now()
    reports = {}
    prepared = {}
    with tempfile.TemporaryDirectory(prefix="shared-skill-sync.") as tmp:
        for idx, ((repo, source_url, target), items) in enumerate(grouped.items()):
            clone_dir = os.path.join(tmp, f"repo-{idx}")
            rdirs = [item.directory for item in items]
            snapshot = up.revision_at(repo, target)
            clone_target(repo, source_url, target, rdirs, clone_dir)
            checkout = Path(clone_dir).resolve()
            revision = subprocess.check_output(
                ["git", "-C", clone_dir, "rev-parse", "HEAD"], text=True
            ).strip()
            if revision != snapshot:
                sys.exit(f"snapshot mismatch for {repo}@{target}; retry the upgrade")

            for item in items:
                name, rdir = item.name, item.directory
                meta = skills[name]
                src = (checkout / rdir).resolve()
                expected = up.tree_at(repo, target, rdir)
                if not expected or not src.is_relative_to(checkout) or not src.is_dir():
                    sys.exit(f"missing or invalid {rdir} in {repo}@{target}")
                try:
                    prepared[name] = stage_skill(src, work / "new" / name, expected)
                    backup_path = backup_folder(name, shared_dir / name, shared_dir) if item.backup else None
                except OSError as exc:
                    sys.exit(f"upgrade failed for {name}: {exc}")

                old_ref = meta.get("ref") or "unrecorded"
                meta["ref"] = target
                meta["skillFolderHash"] = expected
                meta["updatedAt"] = now
                meta.pop("pinRef", None)
                meta.pop("pinTree", None)

                note = f" (backup: {backup_path})" if backup_path else ""
                reports[name] = f"UPGRADED {name}  {old_ref} -> {target}  {expected}{note}"
    return reports, prepared


def cmd_pin(args: argparse.Namespace) -> int:
    shared_dir, lock_path, _tools = resolve(args.config, args.shared, args.lock)
    lock_doc, original_lock = load_lock(lock_path)
    skills: dict[str, dict] = lock_doc["skills"]
    if original_lock is None:
        print(f"no lock file at {lock_path}; nothing to pin", file=sys.stderr)
        return 1

    unknown = [n for n in args.names if n not in skills]
    if unknown:
        print(f"unknown skill(s) not in lock: {', '.join(unknown)}", file=sys.stderr)
        return 1

    up = Upstream()
    repos = {skills[n]["source"] for n in args.names if skills[n].get("source")}
    up.preload(repos)

    now = utc_now()
    for name in dict.fromkeys(args.names):
        folder = shared_dir / name
        if not folder.is_dir():
            print(f"missing skill folder: {folder}", file=sys.stderr)
            return 1
        meta = skills[name]
        if not meta.get("source"):
            print(f"{name} has no upstream recorded (local-only skill)", file=sys.stderr)
            return 1
        target = up.load(meta["source"])["target"]
        baseline = up.tree_at(meta["source"], target, skill_directory(name, meta))
        if not baseline:
            issue = up.manifest_issue(meta["source"], target, skill_directory(name, meta))
            sys.exit(f"cannot pin {name}: {issue or 'gone'} SKILL.md at {target}")
        tree_sha, _ = local_tree(folder)
        if args.dry_run:
            print(f"DRY-RUN  pin {name}  pinRef={target}  tree={tree_sha}")
            continue
        meta["pinTree"] = baseline
        meta["pinRef"] = target
        meta["ref"] = target
        meta["skillFolderHash"] = tree_sha
        meta["updatedAt"] = now
        print(f"PINNED   {name}  pinRef={target}  tree={tree_sha}")

    if not args.dry_run:
        atomic_write_json(lock_path, lock_doc, original_lock)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Link, upgrade or pin shared third-party skills.")
    sub = parser.add_subparsers(dest="command", required=True)

    link_cmd = sub.add_parser("link", help="Link shared skills into every active tool.")
    link_cmd.add_argument("names", nargs="*", help="Skill names to link (default: all).")
    link_cmd.add_argument("--dry-run", action="store_true")
    link_cmd.add_argument("--config", help="config file (default ~/.agents/skills-sync.json)")
    link_cmd.add_argument("--shared", help="shared skill library (default ~/.agents/skills)")
    link_cmd.add_argument("--tool", action="append", default=[], metavar="NAME=PATH",
                          help="override the tool set entirely (NAME=PATH); repeatable")

    up_cmd = sub.add_parser("upgrade", help="Upgrade behind (or forced) skills from upstream target ref.")
    up_cmd.add_argument("names", nargs="*", help="Skill names to upgrade.")
    up_cmd.add_argument("--all-behind", action="store_true", help="Upgrade every clean BEHIND skill.")
    up_cmd.add_argument("--force", action="store_true", help="Allow overwriting forked/pinned/drifted copies (backs up first).")
    up_cmd.add_argument("--dry-run", action="store_true", help="Show planned changes without modifying files.")
    up_cmd.add_argument("--config", help="config file (default ~/.agents/skills-sync.json)")
    up_cmd.add_argument("--shared", help="shared skill library (default ~/.agents/skills)")
    up_cmd.add_argument("--lock", help="lock file (default ~/.agents/.skill-lock.json)")
    up_cmd.add_argument("--tool", action="append", default=[], metavar="NAME=PATH",
                        help="override the tool set entirely (NAME=PATH); repeatable")

    pin_cmd = sub.add_parser("pin", help="Accept local fork edits at the current upstream target ref.")
    pin_cmd.add_argument("names", nargs="+", help="Skill names to pin.")
    pin_cmd.add_argument("--dry-run", action="store_true", help="Show planned lockfile updates without writing.")
    pin_cmd.add_argument("--config", help="config file (default ~/.agents/skills-sync.json)")
    pin_cmd.add_argument("--shared", help="shared skill library (default ~/.agents/skills)")
    pin_cmd.add_argument("--lock", help="lock file (default ~/.agents/.skill-lock.json)")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        shared, _, _ = resolve(args.config, args.shared, getattr(args, "lock", None))
        stop_if_pending(shared)
        if args.command == "link":
            return cmd_link(args)
        if args.command == "upgrade":
            return cmd_upgrade(args)
        return cmd_pin(args)
    except OSError as exc:
        print(f"write failed: {exc}", file=sys.stderr)
        return 1
    except UpstreamError as exc:
        print(f"upstream unreadable: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
