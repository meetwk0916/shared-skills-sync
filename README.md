# shared-skills-sync

Keep common agent skills in **one shared library** and link them into every AI coding tool you use. Edit or upgrade a skill once and every tool sees the same copy — no duplicated folders drifting apart.

Configure tools that read a personal skills directory, for example Claude Code, OpenAI Codex, Cursor, Gemini CLI, GitHub Copilot CLI, OpenCode, Windsurf, Amp, Qwen Code, Kiro, Hermes, WorkBuddy, … and any custom tool you point it at.

## What it does

- **`audit.py`** — checks that every active tool links every shared skill, that links resolve, and that each `SKILL.md` has valid frontmatter. Reports links found in tool dirs outside the active list without touching them.
- **`sync.py link`** — creates the symlinks (relative on macOS/Linux, directory junctions on Windows when symlinks are not allowed) and onboards a new tool in one command.
- **`compare.py`** — classifies each skill against its upstream GitHub repo by git tree hash: `same`, `behind`, `ahead`, `unknown`, `forked`, `pinned`, `gone`, `local`, `invalid`, or `missing`. Online checks flag drift alongside the verdict. Offline checks report `drift` or `local` for installed skills. An unreadable upstream exits 2 without verdicts.
- **`sync.py upgrade`** — overwrites `behind` skills from the selected upstream target, verifies the tree hash and updates the lock. Refuses to overwrite local edits unless `--force` (which backs up first).
- **`sync.py pin`** — accepts a local fork at the current upstream ref so it stays quiet until upstream actually moves.

## Requirements

- Python 3.9+ (standard library only)
- `git` on `PATH` (used for tree hashing and cloning)
- For upstream checks: a logged-in GitHub CLI — `gh auth login` (public repos work with any account)

## Quick start

Use the shared library for skills that work across agents, including your own common workflows. Keep agent-specific skills in that agent's directory. The sync command leaves real folders alone. Inspect any existing installation before making changes.

Start with an empty destination. At the prompt, paste the clone URL of this repository or the absolute path to a local Git bundle. Run these commands in a POSIX shell. On Windows use Git Bash and replace `python3` with `python` if needed.

```sh
printf 'Repository URL or bundle path: '
read -r source
git clone -- "$source" ~/.agents/skills/shared-skills-sync
cd ~/.agents/skills/shared-skills-sync
python3 scripts/audit.py
python3 scripts/sync.py link --dry-run
python3 scripts/sync.py link
python3 scripts/audit.py
```

The first audit can exit 1 for missing links. Check the preview before applying changes. With no detected tools, create a configuration or pass `--tool codex=~/.codex/skills` to both link and audit. Restart each tool. Audit verifies file structure and resolved links. Check discovery separately in that tool's UI, especially in remote sessions.

Windows tries a relative directory symlink first. Across drives or without symlink privileges it tries a directory junction (`mklink /J`) to an absolute local target. Use drives that support junctions and allow writes. Moving the library can break junctions. Link verifies the destination and reports conflicts or failures without replacing existing entries. Check discovery in the application separately.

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

## Day-to-day

```sh
python3 scripts/audit.py                      # is the wiring intact?
python3 scripts/compare.py                    # what is new upstream?
python3 scripts/compare.py --offline          # network-free drift check
python3 scripts/sync.py upgrade --all-behind  # pull clean updates
python3 scripts/sync.py upgrade foo --dry-run # preview one
python3 scripts/sync.py pin foo               # accept my local edits as a fork
```

## Choosing an upgrade

The target is GitHub’s latest release tag, falling back to the first tag returned by GitHub, then the default branch if there are no tags. This policy selects a target without assuming that the API sorts tags by age or version number.

An identical target tree is `same`. For other unpinned copies, compare checks the recorded tag against the installed tree. Without a matching ref it checks tag history across all pages. GitHub compares the resolved commits. An installed ancestor is `behind` and a descendant is `ahead`. A recorded tag that no longer matches a clean installation, diverged commits, conflicting matches or an unavailable comparison (404) yield `unknown`. A failed API request exits 2 without verdicts.

Preview with `upgrade --all-behind --dry-run`. Both preview and automatic upgrade explain exclusions and select only clean `behind` copies. Review `ahead` and `unknown` in the text or appended `--json` report and check the release and tag history upstream. Explicit upgrades refuse both verdicts even with `--force`.

Audit is read-only. Missing active tools, invalid shared content and missing or conflicting active links cause exit 1. The separate `stale` section counts live and broken links in inactive `~/.<tool>/skills` directories even when active checks fail. Those counts alone do not fail audit. Leave agent-specific folders with their owners and review historical links before changing them.

## Upstream lock format

`compare.py` and `sync.py upgrade/pin` read a lock file shaped like the one written by the [`skills`](https://github.com/vercel-labs/skills) CLI: `~/.agents/.skill-lock.json` with a `skills` map whose entries carry `source` (`owner/repo`), `skillPath` (path to `SKILL.md` in the repo), `ref`, `skillFolderHash`, and optional `pinRef` and `pinTree`. Entries without `source` are treated as local-only. A missing lock still allows local comparison, linking and audit. A malformed lock stops compare, pin and upgrade before network access or changes. Repair the reported entry before retrying.

An explicit `skillPath` of `SKILL.md` selects the repository root. Use `collection/demo/SKILL.md` for a nested skill. Omitting the path selects the directory named after the skill. Without an upstream source the skill can still be linked and audited. An upgrade with explicit paths or environment overrides only links tools explicitly named with `--tool`.

The selected directory must contain a usable skill manifest. A missing manifest yields `gone` even when other files remain. An unusable one yields `invalid`. Neither can be pinned or forced. Large repositories use sparse checkout above 50 MB only when all requested skills are nested. Clones are reused within a batch for the same repository, source URL and target.

## Upgrades and recovery

Compare first. A changed installed hash is drift. Review differences before accepting a fork with `pin`. A pin stores the target name and upstream skill tree separately from the installed hash. An identical target tree always yields `same` before checking pins. For a differing tree, a moved ref or changed skill requires review. For a legacy pin without a tree baseline, inspect differences and pin again explicitly. Use `--force` only to discard reviewed edits. Force copies existing folders to dated backups under `.backups` beside the shared library and checks contents before replacement. Files excluded by global or local Git rules count as protected drift, except disposable `.DS_Store` and `Thumbs.db` metadata.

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

The offline suite uses disposable homes, local Git repositories and controlled upstream responses. The Actions matrix targets Linux, macOS and Windows with Python 3.9 and 3.13. Inspect each run before claiming platform support. macOS and Linux use relative links. Windows attempts symlinks first, then directory junctions. The Windows test simulates missing symlink permission. Individual applications may ignore junctions.

Run the second command only in a trusted local checkout with GitHub CLI authenticated for read access to the public fixture. Prefer a short-lived read-only token scoped to this command. Never put tokens in logs. The test starts from an older tag and checks the upgrade, installed hash, resolved link and final comparison. A skip exits 77 and cannot qualify a release. If the fixture is outdated, review and choose an older matching tag. If the upstream is unreadable, check authentication, connectivity and rate limits, then retry without forcing an upgrade.

See the [release checklist](RELEASE-CHECKLIST.md) for publication gates.

## License

[MIT](LICENSE) © 2026–2027 Heisenberg.
