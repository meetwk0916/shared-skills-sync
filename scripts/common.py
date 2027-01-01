#!/usr/bin/env python3
"""Shared configuration, tool discovery and filesystem helpers.

Standard library only. Works on macOS, Linux and Windows.

Configuration (all optional) is read from ``~/.agents/skills-sync.json``:

    {
      "shared": "~/.agents/skills",
      "lock":   "~/.agents/.skill-lock.json",
      "tools":  { "cursor": "~/.cursor/skills", "codex": "~/.codex/skills" }
    }

Precedence: command-line flag > environment variable > config file > default.
Environment variables: SKILLS_SHARED, SKILLS_LOCK, SKILLS_TOOLS ("name=path,name=path").
"""
from __future__ import annotations

import hashlib
import re
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HOME = Path.home()
DEFAULT_SHARED = HOME / ".agents" / "skills"
DEFAULT_LOCK = HOME / ".agents" / ".skill-lock.json"
DEFAULT_CONFIG = HOME / ".agents" / "skills-sync.json"
SKIP = {".DS_Store", "Thumbs.db"}

# Common personal skill directories of Agent Skills capable tools.
# A tool is active when its directory exists; override in the config file
# under "tools" whenever a tool keeps skills somewhere else.
KNOWN_TOOLS = {
    "claude": (".claude", "skills"),
    "codex": (".codex", "skills"),
    "cursor": (".cursor", "skills"),
    "gemini": (".gemini", "skills"),
    "copilot": (".copilot", "skills"),
    "opencode": (".config", "opencode", "skills"),
    "windsurf": (".codeium", "windsurf", "skills"),
    "amp": (".config", "amp", "skills"),
    "qwen": (".qwen", "skills"),
    "kiro": (".kiro", "skills"),
    "hermes": (".hermes", "skills"),
    "workbuddy": (".workbuddy", "skills"),
}


def expand(raw: str | os.PathLike[str]) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(str(raw))))


def is_junction(path: Path) -> bool:
    checker = getattr(os.path, "isjunction", None)
    if checker:
        return bool(checker(path))
    if os.name == "nt" and os.path.lexists(path):
        import stat
        return getattr(path.lstat(), "st_reparse_tag", None) == stat.IO_REPARSE_TAG_MOUNT_POINT
    return False


def is_link(path: Path) -> bool:
    """Symlink or Windows directory junction."""
    return path.is_symlink() or is_junction(path)


def load_config(config_path: str | os.PathLike[str] | None = None) -> dict:
    path = expand(config_path) if config_path else DEFAULT_CONFIG
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise SystemExit(f"cannot read config {path}: {exc}")
    if not isinstance(data, dict):
        raise SystemExit(f"config {path} must be a JSON object")
    return data


def parse_tool_pairs(raw: str) -> dict[str, Path]:
    pairs: dict[str, Path] = {}
    for chunk in raw.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "=" not in chunk:
            raise SystemExit(f"bad tool spec {chunk!r}; expected name=path")
        name, target = chunk.split("=", 1)
        pairs[name.strip()] = expand(target.strip())
    return pairs


def resolve(
    config_path: str | None = None,
    shared: str | None = None,
    lock: str | None = None,
    extra_tools: list[str] | None = None,
) -> tuple[Path, Path, dict[str, Path]]:
    """Return (shared_dir, lock_file, {tool: skills_dir})."""
    cfg = load_config(config_path)

    shared_dir = expand(
        shared or os.environ.get("SKILLS_SHARED") or cfg.get("shared") or DEFAULT_SHARED
    )
    lock_file = expand(
        lock or os.environ.get("SKILLS_LOCK") or cfg.get("lock") or DEFAULT_LOCK
    )

    cfg_tools = cfg.get("tools")
    if "tools" in cfg:
        if not isinstance(cfg_tools, dict):
            raise SystemExit("config tools must be a JSON object")
        tools = {str(name): expand(path) for name, path in cfg_tools.items()}
    else:
        tools = {
            name: HOME.joinpath(*parts)
            for name, parts in KNOWN_TOOLS.items()
            if HOME.joinpath(*parts).is_dir()
        }

    if os.environ.get("SKILLS_TOOLS"):
        tools.update(parse_tool_pairs(os.environ["SKILLS_TOOLS"]))
    if extra_tools:
        # --tool replaces the tool set outright, so a run with explicit tools
        # never touches dirs the config or auto-detection brought in.
        tools = parse_tool_pairs(",".join(extra_tools))
    return shared_dir, lock_file, tools


def shared_skills(root: Path) -> list[str]:
    if not root.is_dir():
        return []
    return sorted(
        entry.name
        for entry in root.iterdir()
        if not entry.name.startswith(".") and (entry.is_dir() or entry.is_symlink())
    )


def link_problem(link: Path, target: Path) -> str | None:
    """Return a diagnostic for an absent, conflicting or misdirected link."""
    try:
        if not is_link(link):
            return "is a real folder" if link.exists() else "not linked"
        if not link.exists():
            return "is a broken link"
        if not link.samefile(target):
            return f"points elsewhere ({link.resolve()})"
    except (OSError, RuntimeError) as exc:
        return f"cannot verify link ({exc})"
    return None


def ensure_link(link: Path, target: Path, dry_run: bool = False) -> str:
    """Create a relative symlink (POSIX) or junction fallback (Windows).

    Returns one of: "exists", "planned", "symlink", "junction".
    Never overwrites an existing entry.
    """
    if link.exists() or is_link(link):
        problem = link_problem(link, target)
        if problem:
            if is_link(link):
                problem = f"has a wrong or broken link ({problem})"
            raise OSError(f"{link} {problem}, leaving untouched")
        return "exists"
    if dry_run:
        return "planned"
    link.parent.mkdir(parents=True, exist_ok=True)
    resolved = target.resolve()
    try:
        rel = os.path.relpath(str(resolved), str(link.parent.resolve()))
        os.symlink(rel, str(link), target_is_directory=True)
        kind = "symlink"
    except (OSError, ValueError) as exc:
        if os.name != "nt":
            raise OSError(str(exc)) from exc
        # Pass paths as quoted variable expansions, including spaces and
        # literal percent signs. Disable cmd startup scripts and delayed expansion.
        env = dict(os.environ, LINK_PATH=str(link.absolute()), LINK_TARGET=str(resolved))
        done = subprocess.run(
            'cmd.exe /d /v:off /c mklink /J "%LINK_PATH%" "%LINK_TARGET%"',
            env=env, capture_output=True,
        )
        if done.returncode:
            raise OSError(f"junction failed for {link} -> {resolved} (mklink exit {done.returncode})")
        kind = "junction"
    problem = link_problem(link, resolved)
    if problem:
        raise OSError(f"{kind} verification failed for {link} -> {resolved}: {problem}")
    return kind


def local_tree(path: str | os.PathLike[str]) -> tuple[str, dict[str, str]]:
    """(tree sha, {relpath: blob sha}) of a folder, hashed with a throwaway index."""
    path = str(path)
    if not os.path.isdir(path):
        return "", {}
    with tempfile.TemporaryDirectory() as tmp:
        git_dir = os.path.join(tmp, "g")
        os.makedirs(os.path.join(git_dir, "info"), exist_ok=True)
        with open(os.path.join(git_dir, "info", "exclude"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(sorted(SKIP)) + "\n")
        env = dict(
            os.environ,
            GIT_DIR=git_dir,
            GIT_WORK_TREE=path,
            GIT_INDEX_FILE=os.path.join(tmp, "index"),
        )
        proc = subprocess.run(["git", "init", "-q"], env=env, capture_output=True)
        if proc.returncode != 0:
            raise RuntimeError(
                f"git is required for hashing but failed to start: {proc.stderr.decode(errors='replace')[:200]}"
            )
        add = subprocess.run(["git", "add", "-A"], env=env, capture_output=True, text=True)
        if add.returncode != 0:
            sys.exit(f"git add failed for {path}: {add.stderr.strip()[:200]}")
        tree = subprocess.check_output(["git", "write-tree"], env=env, text=True).strip()
        out = subprocess.check_output(["git", "ls-files", "--stage", "-z"], env=env)
    files = {}
    for entry in out.split(b"\0"):
        if entry:
            metadata, name = entry.split(b"\t", 1)
            files[os.fsdecode(name)] = metadata.split()[1].decode("ascii")
    return tree, files


def inventory(folder: Path) -> dict | None:
    """Physical contents, independent of Git filters. Never follow directory links."""
    if not os.path.lexists(folder):
        return None
    if is_link(folder) or not folder.is_dir():
        raise OSError(f"unexpected installation type: {folder}")
    result = {}

    def visit(directory):
        for item in directory.iterdir():
            key = item.relative_to(folder).as_posix()
            if is_link(item):
                result[key] = ("link", os.readlink(item))
            elif item.is_dir():
                result[key] = ("directory",)
                visit(item)
            elif item.is_file():
                digest = hashlib.sha256()
                with item.open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                result[key] = ("file", item.stat().st_mode, digest.digest())
            else:
                raise OSError(f"unsupported file type in {folder}")

    visit(folder)
    return result


def untracked_content(folder: Path, indexed: dict) -> bool:
    # Working clones and linked installs are protected separately by upgrade.
    if is_link(folder) or os.path.lexists(folder / ".git"):
        return False
    contents = inventory(folder)
    if contents is None:
        raise OSError(f"installation disappeared: {folder}")
    return any(kind[0] != "directory" and name not in indexed and Path(name).name not in SKIP
               for name, kind in contents.items())


def skill_directory(name: str, meta: dict) -> str:
    """POSIX path in the upstream tree. Empty means the repository root."""
    manifest = meta.get("skillPath") or f"{name}/SKILL.md"
    parts = manifest.replace("\\", "/").split("/")
    if parts[0] == ".":
        parts = parts[1:]
    if (not name or name.startswith(".") or any(c in name for c in "/\\:")
            or not parts or parts[-1] != "SKILL.md"
            or any(p in ("", ".", "..") or p.lower() == ".git" or ":" in p for p in parts)):
        raise SystemExit(f"invalid skill location: {name} {manifest}")
    return "/".join(parts[:-1])


def load_lock(path: Path) -> tuple[dict, bytes | None]:
    """Validate once, keeping the exact input for optimistic change detection."""
    try:
        raw = path.read_bytes()
        document = json.loads(raw)
    except FileNotFoundError:
        return {"version": 1, "skills": {}}, None
    except (OSError, ValueError) as exc:
        raise SystemExit(f"cannot read lock file {path}: {exc}")
    if not isinstance(document, dict) or not isinstance(document.get("skills"), dict):
        raise SystemExit(f"lock file {path} requires a skills map")
    fields = ("source", "sourceUrl", "skillPath", "ref", "skillFolderHash", "pinRef", "pinTree")
    for index, (name, entry) in enumerate(document["skills"].items(), 1):
        if not isinstance(entry, dict):
            raise SystemExit(f"invalid lock entry {index}: expected an object")
        for field in fields:
            if field in entry and not isinstance(entry[field], str):
                raise SystemExit(f"invalid lock entry {index}: expected string for {field}")
        source = entry.get("source")
        if source and (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", source)
                       or source.split("/")[1] in {".", ".."}):
            raise SystemExit(f"invalid lock entry {index}: expected owner/repository")
        if "\x00" in name or any("\x00" in entry.get(k, "") for k in fields):
            raise SystemExit(f"invalid lock entry {index}: null character")
        try:
            skill_directory(name, entry)
        except SystemExit:
            raise SystemExit(f"invalid skill location in lock entry {index}") from None
    return document, raw
