#!/usr/bin/env python3
"""Audit the shared skill library: links, frontmatter, membership.

Usage: python3 scripts/audit.py [--config FILE] [--shared DIR] [--tool NAME=PATH ...]

Exit 0 when every active tool links every shared skill and every SKILL.md parses.
Exit 1 for active problems. Inactive link counts are informational.
"""
from __future__ import annotations

import argparse
import os
import re
import sys

from common import HOME, is_link, link_problem, resolve, shared_skills

KEY = re.compile(r"[A-Za-z0-9_./-]+")
BLOCK_SCALARS = {">", ">-", ">+", "|", "|-", "|+"}


class FrontmatterError(ValueError):
    pass


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def line_no(index: int) -> int:
    return index + 2


def parse_quoted(raw: str, index: int) -> str:
    quote = raw[0]
    out = []
    i = 1
    while i < len(raw):
        ch = raw[i]
        if quote == "'":
            if ch == "'":
                if i + 1 < len(raw) and raw[i + 1] == "'":
                    out.append("'")
                    i += 2
                    continue
                if raw[i + 1:].strip():
                    raise FrontmatterError(f"line {line_no(index)}: text after closing quote")
                return "".join(out)
            out.append(ch)
            i += 1
            continue

        if ch == "\\":
            if i + 1 >= len(raw):
                raise FrontmatterError(f"line {line_no(index)}: unclosed double-quoted scalar")
            esc = raw[i + 1]
            escapes = {'"': '"', "\\": "\\", "n": "\n", "r": "\r", "t": "\t"}
            if esc not in escapes:
                raise FrontmatterError(f"line {line_no(index)}: unsupported escape \\{esc}")
            out.append(escapes[esc])
            i += 2
            continue
        if ch == '"':
            if raw[i + 1:].strip():
                raise FrontmatterError(f"line {line_no(index)}: text after closing quote")
            return "".join(out)
        out.append(ch)
        i += 1
    kind = "single" if quote == "'" else "double"
    raise FrontmatterError(f"line {line_no(index)}: unclosed {kind}-quoted scalar")


def parse_scalar(raw: str, index: int):
    value = raw.strip()
    if not value:
        return None
    if value[0] in "'\"":
        return parse_quoted(value, index)
    if re.search(r":[ \t]", value) or value.endswith(":"):
        raise FrontmatterError(
            f"line {line_no(index)}: plain scalar contains a mapping colon; quote the value"
        )
    lowered = value.lower()
    if lowered in {"null", "~"}:
        return None
    if lowered in {"true", "false"}:
        return lowered == "true"
    if re.fullmatch(r"[-+]?\d+", value):
        try:
            return int(value)
        except ValueError:
            pass
    if re.fullmatch(r"[-+]?(?:\d+\.\d*|\d*\.\d+)", value):
        try:
            return float(value)
        except ValueError:
            pass
    return value


def consume_block_scalar(lines: list[str], pos: int, parent_indent: int, style: str) -> tuple[str, int]:
    rows: list[tuple[str, bool]] = []
    block_indent: int | None = None
    while pos < len(lines):
        line = lines[pos]
        if not line.strip():
            rows.append(("", True))
            pos += 1
            continue
        indent = indent_of(line)
        if indent <= parent_indent:
            break
        if block_indent is None:
            block_indent = indent
        text = line[block_indent:] if len(line) >= block_indent else ""
        rows.append((text, False))
        pos += 1

    while rows and rows[-1][1]:
        rows.pop()
    if style.startswith(">"):
        parts = []
        paragraph = []
        for text, blank in rows:
            if blank:
                if paragraph:
                    parts.append(" ".join(paragraph))
                    paragraph = []
                parts.append("")
            else:
                paragraph.append(text)
        if paragraph:
            parts.append(" ".join(paragraph))
        value = "\n".join(parts)
    else:
        value = "\n".join(text for text, _ in rows)
    if style.endswith("+"):
        value += "\n"
    elif not style.endswith("-") and value:
        value += "\n"
    return value, pos


def next_content(lines: list[str], pos: int) -> int | None:
    while pos < len(lines):
        if lines[pos].strip() and not lines[pos].lstrip().startswith("#"):
            return pos
        pos += 1
    return None


def parse_list(lines: list[str], pos: int, indent: int) -> tuple[list, int]:
    values = []
    while pos < len(lines):
        line = lines[pos]
        if not line.strip() or line.lstrip().startswith("#"):
            pos += 1
            continue
        current = indent_of(line)
        if current < indent:
            break
        body = line[current:]
        if current != indent or not (body == "-" or body.startswith("- ")):
            break
        item = body[1:].strip()
        values.append(parse_scalar(item, pos) if item else None)
        pos += 1
    return values, pos


def parse_mapping(lines: list[str], pos: int, indent: int) -> tuple[dict[str, object], int]:
    values: dict[str, object] = {}
    while pos < len(lines):
        line = lines[pos]
        if not line.strip() or line.lstrip().startswith("#"):
            pos += 1
            continue
        current = indent_of(line)
        if current < indent:
            break
        if current > indent:
            raise FrontmatterError(f"line {line_no(pos)}: unexpected indentation")
        body = line[current:]
        if body == "-" or body.startswith("- "):
            break
        match = re.fullmatch(r"([A-Za-z0-9_./-]+):(?:[ ]+(.*))?", body)
        if not match:
            key = body.split(":", 1)[0]
            if not KEY.fullmatch(key):
                raise FrontmatterError(f"line {line_no(pos)}: invalid key {key!r}")
            raise FrontmatterError(f"line {line_no(pos)}: expected key: value")
        key, raw = match.groups()
        if key in values:
            raise FrontmatterError(f"line {line_no(pos)}: duplicate key {key!r}")
        raw = raw or ""
        pos += 1

        if raw in BLOCK_SCALARS:
            value, pos = consume_block_scalar(lines, pos, current, raw)
        elif raw:
            value = parse_scalar(raw, pos - 1)
        else:
            following = next_content(lines, pos)
            if following is not None:
                next_indent = indent_of(lines[following])
                next_body = lines[following][next_indent:]
                if next_indent > current:
                    value, pos = parse_block(lines, pos, next_indent)
                    values[key] = value
                    continue
                if next_indent == current and (next_body == "-" or next_body.startswith("- ")):
                    value, pos = parse_list(lines, pos, current)
                    values[key] = value
                    continue
            value = None
        values[key] = value
    return values, pos


def parse_block(lines: list[str], pos: int, indent: int) -> tuple[object, int]:
    following = next_content(lines, pos)
    if following is not None:
        body = lines[following][indent_of(lines[following]):]
        if indent_of(lines[following]) == indent and (body == "-" or body.startswith("- ")):
            return parse_list(lines, pos, indent)
    return parse_mapping(lines, pos, indent)


def validate_tabs(lines: list[str]) -> str | None:
    for index, line in enumerate(lines):
        prefix = line[: len(line) - len(line.lstrip())]
        if "\t" in prefix:
            return f"line {line_no(index)}: tab indentation"
    return None


def parse_frontmatter(text: str) -> tuple[dict[str, object], str | None]:
    """Parse the YAML-frontmatter subset SKILL.md files use, without PyYAML."""
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        return {}, "missing opening ---"
    close = None
    for index in range(1, len(lines)):
        if lines[index] == "---":
            close = index
            break
    if close is None:
        return {}, "missing closing ---"

    frontmatter = lines[1:close]
    if err := validate_tabs(frontmatter):
        return {}, err
    try:
        parsed, pos = parse_mapping(frontmatter, 0, 0)
        trailing = next_content(frontmatter, pos)
        if trailing is not None:
            raise FrontmatterError(f"line {line_no(trailing)}: unexpected content")
    except FrontmatterError as err:
        return {}, str(err)

    for required in ("name", "description"):
        value = parsed.get(required)
        if not isinstance(value, str) or not value.strip():
            return parsed, f"missing or empty {required}"
    return parsed, None


def check_content(root, names: list[str]) -> list[str]:
    problems = []
    for name in names:
        path = root / name / "SKILL.md"
        if not path.is_file():
            problems.append(f"{name}: no SKILL.md")
            continue
        with open(path, encoding="utf-8", errors="replace") as fh:
            _, err = parse_frontmatter(fh.read())
        if err:
            problems.append(f"{name}: SKILL.md frontmatter invalid ({err})")
    return problems


def check_links(root, names: list[str], tools: dict) -> list[str]:
    problems = []
    for name in names:
        target = root / name
        if is_link(target) and not target.exists():
            problems.append(f"shared: {name} is a broken link")

    for tool, tool_dir in tools.items():
        if not tool_dir.is_dir():
            problems.append(f"{tool}: skills dir missing ({tool_dir})")
            continue
        for name in names:
            link = tool_dir / name
            target = root / name
            problem = link_problem(link, target)
            if problem:
                problems.append(f"{tool}: {name} {problem}")
    return problems


def stale_roots(active) -> list[tuple[str, int, int]]:
    """Link counts for ~/.<tool>/skills dirs this run does not manage."""
    if not HOME.is_dir():
        return []
    active_keys = {os.path.normpath(str(path)) for path in active}
    found = []
    for entry in sorted(HOME.iterdir(), key=lambda p: p.name):
        if not entry.name.startswith("."):
            continue
        skills_dir = entry / "skills"
        if os.path.normpath(str(skills_dir)) in active_keys:
            continue
        if not skills_dir.is_dir():
            continue
        live = dead = 0
        try:
            children = list(skills_dir.iterdir())
        except OSError:
            continue
        for path in children:
            if not is_link(path):
                continue
            if path.exists():
                live += 1
            else:
                dead += 1
        if live or dead:
            found.append((entry.name, live, dead))
    return found


def print_stale(found: list[tuple[str, int, int]], limit: int = 6) -> None:
    dead_total = sum(dead for _, _, dead in found)
    if not found:
        print("\nstale: none")
        return
    print(f"\nstale: {len(found)} dir(s) outside the active list, {dead_total} broken link(s)")
    ranked = sorted(found, key=lambda row: (-row[2], -row[1], row[0]))
    for entry, live, dead in ranked[:limit]:
        print(f"  - {entry}: {live} live, {dead} broken")
    if len(ranked) > limit:
        print(f"  … and {len(ranked) - limit} more dir(s)")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Audit the shared skill library: links, frontmatter, membership."
    )
    parser.add_argument("--config", help="config file (default ~/.agents/skills-sync.json)")
    parser.add_argument("--shared", help="shared skill library (default ~/.agents/skills)")
    parser.add_argument("--tool", action="append", default=[], metavar="NAME=PATH",
                        help="override the tool set entirely (NAME=PATH); repeatable")
    args = parser.parse_args()

    root, _lock, tools = resolve(args.config, args.shared, extra_tools=args.tool)
    stale = stale_roots([*tools.values(), root])
    if not root.is_dir():
        print(f"shared library not found: {root}")
        print_stale(stale)
        return 1

    names = shared_skills(root)
    content = check_content(root, names)
    links = check_links(root, names, tools)

    print(f"shared: {len(names)} skills in {root}")
    print(f"tools:  {', '.join(tools) if tools else '(none configured or detected)'}")
    for label, problems in (("content", content), ("links", links)):
        if problems:
            print(f"\n{label}: {len(problems)} problem(s)")
            for line in problems:
                print(f"  - {line}")
    print_stale(stale)
    if content or links:
        return 1
    print("\nOK (active tools): every skill parses and every tool links every shared skill")
    return 0


if __name__ == "__main__":
    sys.exit(main())
