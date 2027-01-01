# shared-skills-sync

**English** · [简体中文](README.zh-CN.md)

Share one copy of a skill across coding agents. Edit it once in `~/.agents/skills` and each linked tool reads the same files.

```text
~/.agents/skills/demo/
  ├── SKILL.md
  └── scripts/

~/.codex/skills/demo   → ~/.agents/skills/demo
~/.claude/skills/demo  → ~/.agents/skills/demo
~/.cursor/skills/demo  → ~/.agents/skills/demo
```

Use the shared library for common workflows. Keep agent-specific skills in their own tool directories. The example shows three links to a single skill. You can also configure GitHub Copilot CLI, Gemini CLI, OpenCode, Windsurf, Amp, Qwen Code, Kiro, Hermes, WorkBuddy or any tool that reads a skills directory.

## Quick start

You need **Python 3.9+** and **Git** on your PATH. The scripts use the Python standard library. For upstream checks and upgrades, install GitHub CLI and run `gh auth login`.

Use a POSIX shell or Git Bash on Windows. Substitute `python` for `python3` if needed. Start with an empty destination. For an existing clone, skip the clone command. You can also replace the URL with a local Git bundle path.

```sh
git clone https://github.com/meetwk0916/shared-skills-sync.git ~/.agents/skills/shared-skills-sync
cd ~/.agents/skills/shared-skills-sync
python3 scripts/audit.py
python3 scripts/sync.py link --dry-run
```

The first audit may exit with code 1 because links are missing. Check the preview before continuing. Linking creates missing links for **every shared skill** in each selected tool. Existing folders and conflicting links stay in place.

```sh
python3 scripts/sync.py link
python3 scripts/audit.py
```

If no tools are detected, [configure them](#configuration) or append `--tool codex=~/.codex/skills` to each audit and link command. Restart your tool and check its skill menu. Audit verifies files and links. Remote sessions may use a different filesystem.

## Day-to-day commands

Run these from the repository directory. Replace `demo` with a skill name.

| Task | Command |
|---|---|
| Check manifests and links | `python3 scripts/audit.py` |
| Preview missing links | `python3 scripts/sync.py link --dry-run` |
| Create missing links | `python3 scripts/sync.py link` |
| Check for local changes without a network request | `python3 scripts/compare.py --offline` |
| Compare with upstream | `python3 scripts/compare.py` |
| Append JSON to the comparison report | `python3 scripts/compare.py --json` |
| Preview all clean upgrades | `python3 scripts/sync.py upgrade --all-behind --dry-run` |
| Apply all clean upgrades | `python3 scripts/sync.py upgrade --all-behind` |
| Preview a single upgrade | `python3 scripts/sync.py upgrade demo --dry-run` |
| Accept a reviewed local fork | `python3 scripts/sync.py pin demo` |

Audit is read-only. Missing active tools, invalid shared content and missing or conflicting active links cause exit 1. The separate `stale` section counts live and broken links in inactive `~/.<tool>/skills` directories even when active checks fail. Those counts alone do not fail audit. Leave agent-specific folders with their owners and review historical links before changing them.

## Platform notes

macOS and Linux use relative symlinks. Windows tries a relative directory symlink first. Across drives or without symlink privileges it tries a directory junction (`mklink /J`) to an absolute local target. Use drives that support junctions and allow writes. Moving the library can break junctions. Link verifies the destination and reports conflicts or failures without replacing existing entries. Check discovery in the application separately.

Update this working clone with Git. Managed skills are ordinary directories copied from upstream without Git metadata. Upgrade refuses independent working copies, linked destinations and linked library roots. Update those at their source.

## Configuration

Everything is optional. Put a JSON file at `~/.agents/skills-sync.json`:

```json
{
  "shared": "~/.agents/skills",
  "lock": "~/.agents/.skill-lock.json",
  "tools": {
    "claude": "~/.claude/skills",
    "codex": "~/.codex/skills",
    "cursor": "~/.cursor/skills",
    "opencode": "~/.config/opencode/skills"
  }
}
```

Precedence: CLI flags (`--shared`, `--lock`, `--tool NAME=PATH`) > environment (`SKILLS_SHARED`, `SKILLS_LOCK`, `SKILLS_TOOLS="name=path,name=path"`) > config file > defaults. `tools` in the config lists the tools to manage; omit it to auto-detect every known tool directory that exists. Drop tools you do not use — audit demands every listed tool link every skill. Passing `--tool` replaces the whole tool set, so a run with explicit tools never writes into dirs named in the config.

Use `{"tools": {}}` to disable discovery. Audit still checks shared content. Link and its preview report no tools (exit 1). Opt in with `{"tools": {"codex": "~/.codex/skills"}}` or pass `--tool codex=~/.codex/skills` for one run. `SKILLS_TOOLS` adds or replaces named entries for link and audit. Isolated upgrades (any `--shared`, `--lock`, `--tool` or `SKILLS_*` override) link only to explicit `--tool` targets.

## Choosing an upgrade

The target is GitHub’s latest release tag, falling back to the first tag returned by GitHub, then the default branch if there are no tags. This policy selects a target without assuming that the API sorts tags by age or version number.

| Result | What to do |
|---|---|
| `same` | The installed tree matches the target. No upgrade needed. |
| `behind` | The installed revision is an ancestor of the target. Preview the upgrade. |
| `ahead` | Keep the newer installation. |
| `unknown` | Check tag and commit history before deciding what to do. |
| `forked` | Review local differences before accepting a fork. |
| `pinned` | Keep the reviewed local copy and watch for upstream changes. |
| `gone` / `invalid` | The upstream manifest is missing or unusable. Pin and force are blocked. |
| `missing` | Check the installation path. |
| `local` / `drift` | Online checks label skills without an upstream as `local` and flag drift alongside the verdict. Offline checks report `drift` or `local` for installed skills. |

For unpinned copies that differ from the target, compare checks the recorded tag against the installed tree. Without a matching ref it checks tag history across all pages. GitHub compares the resolved commits. An installed ancestor is `behind` and a descendant is `ahead`. A recorded tag that no longer matches a clean installation, diverged commits, conflicting matches or an unavailable comparison (404) yield `unknown`. A failed API request exits 2 without verdicts.

Preview with `upgrade --all-behind --dry-run`. Both preview and automatic upgrade explain exclusions and select only clean `behind` copies. Review `ahead` and `unknown` in the text or appended `--json` report and check the release and tag history upstream. Explicit upgrades refuse both verdicts even with `--force`.

## Upstream lock format

`compare.py` and `sync.py upgrade/pin` read a lock file shaped like the one written by the [`skills`](https://github.com/vercel-labs/skills) CLI: `~/.agents/.skill-lock.json` with a `skills` map whose entries carry `source` (`owner/repo`), `skillPath` (path to `SKILL.md` in the repo), `ref`, `skillFolderHash`, and optional `pinRef` and `pinTree`. Entries without `source` are treated as local-only. A missing lock still allows local comparison, linking and audit. A malformed lock stops compare, pin and upgrade before network access or changes. Repair the reported entry before retrying.

An explicit `skillPath` of `SKILL.md` selects the repository root. Use `collection/demo/SKILL.md` for a nested skill. Omitting the path selects the directory named after the skill. Without an upstream source the skill can still be linked and audited. An upgrade with explicit paths or environment overrides only links tools explicitly named with `--tool`.

The selected directory must contain a usable skill manifest. A missing manifest yields `gone` even when other files remain. An unusable one yields `invalid`. Neither can be pinned or forced. Large repositories use sparse checkout above 50 MB only when all requested skills are nested. Clones are reused within a batch for the same repository, source URL and target.

## Upgrades and recovery

Compare first. A changed installed hash is drift. Review differences before accepting a fork with `pin`. A pin stores the target name and upstream skill tree separately from the installed hash. An identical target tree always yields `same` before checking pins. For a differing tree, a moved ref or changed skill requires review. For a legacy pin without a tree baseline, inspect differences and pin again explicitly.

Use `--force` only to discard reviewed edits. Force copies existing folders to dated backups under `.backups` beside the shared library and checks contents before replacement. Files excluded by global or local Git rules count as protected drift, except disposable `.DS_Store` and `Thumbs.db` metadata.

Run one writer at a time. The upgrade verifies the entire batch before swapping folders. Changes to installed contents, newly occupied destinations and lock changes stop the batch even with force. Each swap rechecks the original. A late conflict rolls back safe replacements and leaves independently edited copies and recovery evidence intact. These checks cannot prevent a simultaneous write between a check and a filesystem operation. Tool links are created after the lock commits. Resolve conflicts manually and rerun link.

If a write reports `.upgrade-pending` in the shared library, stop all writers. Preserve a copy of the library, pending directory and lock before proceeding.

1. Inspect `plan.json` and the indicated lock. If no plan exists and no originals are in `previous`, no swaps started or cleanup was interrupted. Verify the current lock and installed files before proceeding. Stop for manual inspection if evidence is inconsistent.
2. If every planned timestamp matches the current lock and installed hashes verify, keep the committed batch. Otherwise confirm the lock matches `lock.before`. Move replacements aside and restore each saved folder from `previous`. Leave originally present folders without a saved copy in place. Move newly created folders aside for entries marked originally absent. Restore the original lock from `lock.before` if necessary. Never discard a conflicting or independently edited lock.
3. Move the pending directory intact outside the library. Check `compare.py --offline` against known prior drift, re-run link and audit, then retry the upgrade if needed. Keep the recovery archive until verified.

## Exit codes

| code | meaning |
|---|---|
| 0 | all good (audit clean / everything `same`, `local` or `pinned` with no drift) |
| 1 | problems found (audit issues; or compare found `behind`/`ahead`/`unknown`/`forked`/`drift`/`gone`/`invalid`/`missing`) |
| 2 | upstream unreadable (`gh` missing or failing after retries, missing or truncated tree) — no verdicts were produced |

## Verification

```sh
python3 -B tests/smoke.py --offline
python3 -B tests/smoke.py --online-only
```

The offline suite uses disposable homes, local Git repositories and controlled upstream responses. The Actions matrix targets Linux, macOS and Windows with Python 3.9 and 3.13. Inspect each run before claiming platform support. macOS and Linux use relative links. Windows attempts symlinks first, then directory junctions. Windows tests simulate missing symlink privileges and exercise cross-drive linking when two writable volumes are available. Individual applications may ignore junctions.

Run the second command only in a trusted local checkout with GitHub CLI authenticated for read access to the public fixture. Prefer a short-lived read-only token scoped to this command. Never put tokens in logs. The test starts from an older tag and checks the upgrade, installed hash, resolved link and final comparison. A skip exits 77 and cannot qualify a release. If the fixture is outdated, review and choose an older matching tag. If the upstream is unreadable, check authentication, connectivity and rate limits, then retry without forcing an upgrade.

See the [release checklist](RELEASE-CHECKLIST.md) for publication gates.

## License

[MIT](LICENSE) © 2026–2027 Heisenberg.
