---
name: shared-skills-sync
description: >-
  One source of truth for third-party agent skills across every AI coding tool on a machine. Keep each skill once in a shared library (default ~/.agents/skills), link it into every tool's own skills directory (Claude Code, Codex, Cursor, Gemini CLI, Copilot, OpenCode, Windsurf, Hermes, WorkBuddy, ...), audit the wiring, and track upstream GitHub versions with compare/upgrade/pin. Use when installing, updating or removing a shared skill, adding a new AI tool, or when one tool's skills look stale or missing compared to another.
metadata:
  version: "5.1.0"
---

# Shared skills sync

One copy of each common skill, linked into every active tool. Classify by purpose. Keep agent-specific skills with their agent. A skill edited or upgraded once is immediately current everywhere; nothing is duplicated.

## Layout

- Shared library: `~/.agents/skills/<name>/SKILL.md` — the single source of truth.
- Active tools: each tool's own skills dir, e.g. `~/.claude/skills`, `~/.codex/skills`, `~/.cursor/skills`, `~/.gemini/skills`. Each shared skill is a relative symlink `<tool>/skills/<name> -> <relative path to shared>/<name>` (on Windows a verified directory junction across local drives or when symlink creation fails).
- Config (optional): `~/.agents/skills-sync.json`

  ```json
  {
    "shared": "~/.agents/skills",
    "tools": { "claude": "~/.claude/skills", "cursor": "~/.cursor/skills" }
  }
  ```

  Precedence: CLI flag (`--shared`, `--lock`, `--tool NAME=PATH`) > env (`SKILLS_SHARED`, `SKILLS_LOCK`, `SKILLS_TOOLS="name=path,..."`) > config file > defaults. Omit `tools` to discover known tool directories. Use `"tools": {}` to select none. `SKILLS_TOOLS` adds or overrides individual entries. `--tool` replaces the tool set outright: a run that names tools never touches dirs the config or auto-detection brought in, and an isolated run (`--shared`/`--lock`/`--tool` or any `SKILLS_*` override) links nothing during `upgrade` unless `--tool` names the targets.
- Upstream lock (optional): `~/.agents/.skill-lock.json` in the shape written by the `skills` CLI (`skills` map with `source`, `skillPath`, `ref`, `skillFolderHash`, optional `pinRef` and `pinTree`). Entries without `source` are local-only skills: linked and audited like any other, just never compared upstream.

A real folder inside a tool dir that the shared library does not carry is tool-local (self-built, or dropped in by that tool's installer). Leave it there; never move or overwrite it. Tool-managed subdirs (e.g. `~/.cursor/skills-cursor`) are off limits.

Requirements: Python 3.9+ and `git` on PATH. Online checks and upgrades also need an authenticated GitHub CLI (`gh auth login`); public repos work with any GitHub account.

## Commands

Run from the skill folder (`python3 scripts/<script>.py`):

| Goal | Command |
|---|---|
| Check wiring and frontmatter | `python3 scripts/audit.py` |
| Link every shared skill into every active tool (also after adding a tool) | `python3 scripts/sync.py link [--dry-run]` |
| Local drift check (no network) | `python3 scripts/compare.py --offline` |
| Compare against upstream | `python3 scripts/compare.py [--json]` |
| Upgrade behind skills | `python3 scripts/sync.py upgrade --all-behind` (or `upgrade <name...>`) |
| Accept a local fork | `python3 scripts/sync.py pin <name...>` |
| Overwrite a forked/pinned/drifted copy (backs up first) | `python3 scripts/sync.py upgrade <name> --force` |

Add a new tool: add its skills dir to the config (or pass `--tool name=path`), then run `sync.py link`, then restart the tool so it picks the links up.

## Upstream verdicts

`compare.py` holds each skill to its **target ref** — GitHub’s latest release tag, then the first API tag, then the default branch — and returns one verdict per skill; the verdict fixes the action:

| verdict | meaning | action |
|---|---|---|
| **same** | folder tree equals upstream at the target ref | nothing |
| **behind** | installed tag commit is an ancestor of the target | preview clean updates with `upgrade --all-behind --dry-run` |
| **ahead** | installed tag commit descends from the target | keep installed copy, review releases |
| **unknown** | moved tag or ambiguous or unavailable history | inspect upstream history |
| **forked** | matches no tag, so it carries local edits | `diff` it, report what the local lines do, carry them over |
| **pinned** | a fork the user accepted; target ref and upstream skill tree are unchanged | nothing until upstream moves |
| **gone** | manifest absent upstream | keep the installed copy |
| **invalid** | unusable manifest | repair upstream before retrying |
| **local** | no upstream recorded, or offline mode | nothing to compare |
| **missing** | lock mentions it, shared library does not have it | reinstall via `upgrade --force <name>` or remove the lock entry |

Compare uses commit ancestry and paginated tag history. Tag order alone cannot prove an upgrade. Compare exits 1 for `ahead` and `unknown` with reasons in text and JSON. Automatic upgrades explain skipped entries and apply only clean `behind` updates. Even explicit `--force` refuses `ahead` and `unknown`.

A folder that no longer hashes to its recorded value carries `changed since install` beside its verdict. When `gh` fails after its retries or a tree comes back missing/truncated, compare.py prints `upstream unreadable` and exits 2 with no verdicts — retry; never read that as `gone` or `forked`.

An identical tree yields `same` before pin checks. When the user accepts a fork, run `python3 scripts/sync.py pin <name...>`: stores the current target ref in `pinRef` and the upstream skill tree in `pinTree` and refreshes `skillFolderHash` to the local tree. That keeps the verdict quiet, still catches a later hand edit as `changed since install`, and returns the skill to `forked` with the move spelled out (`upstream moved v1.3.2 -> v1.3.3`) when the ref or skill contents change. Review legacy pins without a tree baseline before explicitly pinning again.

Comparison uses Git tree hashes and fetches upstream manifests for validation. Compare folders, never files: file-level blob hashes call a skill modified whenever the installed copy materialised something upstream stores as a short pointer (an `AGENTS.md` whose content is the text `CLAUDE.md`), or where a local `evals` run wrote into its fixtures.

## Upgrade behaviour

`upgrade` checks repo size (switching to `git clone --filter=blob:none --sparse` above 50 MB when all selected skills are nested), clones each `(repo, source URL, target)` once, checks the checkout against the selected Git tree, verifies a staged copy before replacing the skill (removing stale files), ensures the tool links, and updates `ref`, `skillFolderHash`, `updatedAt` atomically. It refuses to overwrite `forked`, `pinned`, or `changed since install` copies unless `--force` is passed, snapshotting them to `~/.agents/.backups/<date>-<name>/` first. Without git, `gh api -H 'Accept: application/vnd.github.raw' repos/<owner>/<repo>/contents/<path>?ref=<ref>` fetches single files.

A root `SKILL.md` selects the whole repository without Git metadata. Update independent clones with Git and linked installations at their source. The full batch is staged before replacement. A handled failure rolls back installed folders. Links follow the lock commit. If writes stop at `.upgrade-pending`, preserve that directory and follow the recovery steps in README before retrying. Run one writer at a time.

Hermes-style bundles managed by the tool's own hub update through that hub; only hand-installed skills belong here.

## When a skill doesn't show up in a tool

Correct links only prove the files are there; each surface loads its own set of roots, and cloud/remote sessions load none of the local ones (commit the skill into the repo's `.agents/skills/` or `.claude/skills/` instead). Check the tool's docs for the roots it reads, confirm the tool is in the active config, then restart it. Windows junction fallback handles link creation failures. A tool may still ignore a valid junction or symlink.

Verify with structure, not a paid engine probe: links resolve (`audit.py`) and frontmatter parses. If a CLI probe is cheap (e.g. `devin skills list`), it is the engine's own enumeration and worth one run.

## Notes

- Restart a tool after linking or upgrading so it picks up changes.
- After editing the scripts run `python3 tests/smoke.py --offline` and separately from a trusted local checkout `python3 tests/smoke.py --online-only`: throwaway HOME per case, covers audit/link/compare/exit codes plus one real `upgrade` that clones an older tag from GitHub. The live check needs git, authenticated `gh` and network. A skip does not qualify a release.
- Even on active failures, audit's informational `stale` section counts live and broken links in `~/.<tool>/skills` dirs outside the active list; read it, don't auto-migrate. A copy there may be a real install for a tool you simply don't use anymore.
- Never delete a real folder to make room for a link: `diff -rq` it against the shared copy, and only after the user agrees move the old one to the trash/Recycle Bin.

### Manifest checks

A directory without its skill manifest is gone even if it still contains documentation. Invalid manifests require repair upstream. Compare, pin and upgrade use the same frontmatter requirements as audit. Force cannot bypass this check.

Physical files excluded by Git still count as protected local content, except disposable .DS_Store and Thumbs.db metadata. Force verifies a complete backup against the original bytes and link targets before replacement.

Compare, pin and upgrade reject malformed locks before network access or writes. A missing lock still allows local comparison, linking and auditing.

The upgrade plan records installed contents, missing destinations and lock bytes. If staging overlaps a change, review the new state and retry. Force does not waive this check.

Before committing the lock, upgrade checks each destination again. If rollback would overwrite independent edits, follow the recovery message and keep both copies. Run one writer at a time. Checks cannot exclude a write in the interval between a final check and a filesystem operation.
