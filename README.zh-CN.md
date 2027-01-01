# shared-skills-sync

[English](README.md) · **简体中文**

把通用技能放在 `~/.agents/skills`，让多个编程助手通过链接读取同一份文件。修改一次，所有已链接的工具都能读到更新。

```text
~/.agents/skills/demo/
  ├── SKILL.md
  └── scripts/

~/.codex/skills/demo   → ~/.agents/skills/demo
~/.claude/skills/demo  → ~/.agents/skills/demo
~/.cursor/skills/demo  → ~/.agents/skills/demo
```

上图中，Codex、Claude Code 和 Cursor 共用一份 `demo` 技能。只给某个助手用的技能，继续留在它自己的目录里。你也可以配置 GitHub Copilot CLI、Gemini CLI、OpenCode、Windsurf、Amp、Qwen Code、Kiro、Hermes、WorkBuddy，或其他从目录读取技能的工具。

## 快速开始

请先安装 **Python 3.9+** 和 **Git**，确保能从命令行调用。脚本仅使用 Python 标准库。要联网检查上游或升级技能，还需安装 GitHub CLI 并运行 `gh auth login`。

以下命令适用于 POSIX Shell。Windows 用户可使用 Git Bash，必要时把 `python3` 换成 `python`。首次安装请使用空目录。已有仓库副本时跳过第一行。也可以把仓库地址换成本地 Git bundle 的路径。

```sh
git clone https://github.com/meetwk0916/shared-skills-sync.git ~/.agents/skills/shared-skills-sync
cd ~/.agents/skills/shared-skills-sync
python3 scripts/audit.py
python3 scripts/sync.py link --dry-run
```

初次审计时，缺少链接会返回退出码 1。请先核对预览里的工具和路径。下一步会为每个选中的工具补齐**全部共享技能**的链接，已有的真实目录和冲突链接会保留。

```sh
python3 scripts/sync.py link
python3 scripts/audit.py
```

如果没有检测到工具，可以[手动配置](#配置)，也可以在每条审计和链接命令末尾加上 `--tool codex=~/.codex/skills`。重启工具后，在技能菜单里确认是否可用。审计只能验证文件和链接，远程会话可能使用另一套文件系统。

## 日常命令

在仓库目录中执行。请把 `demo` 替换成实际技能名。

| 用途 | 命令 |
|---|---|
| 检查技能清单和链接 | `python3 scripts/audit.py` |
| 预览要创建的链接 | `python3 scripts/sync.py link --dry-run` |
| 补齐缺失的链接 | `python3 scripts/sync.py link` |
| 离线检查本地改动 | `python3 scripts/compare.py --offline` |
| 与上游版本比较 | `python3 scripts/compare.py` |
| 在比较报告后附加 JSON | `python3 scripts/compare.py --json` |
| 预览全部可安全升级的技能 | `python3 scripts/sync.py upgrade --all-behind --dry-run` |
| 批量升级没有本地改动的落后版本 | `python3 scripts/sync.py upgrade --all-behind` |
| 预览单个技能的升级 | `python3 scripts/sync.py upgrade demo --dry-run` |
| 确认保留已审查的本地分支版本 | `python3 scripts/sync.py pin demo` |

审计只读。启用的工具目录缺失、共享技能格式无效、链接缺失或冲突时，退出码为 1。`stale` 单独统计未启用的 `~/.<tool>/skills` 目录中仍然有效和已失效的历史链接。即使当前工具检查失败，也会列出这些记录。历史链接本身不会导致审计失败，改动前请先确认用途。

## 平台说明

macOS 和 Linux 使用相对符号链接。Windows 优先尝试相对目录符号链接。跨盘或权限不足时，脚本会尝试用 `mklink /J` 创建指向本地绝对路径的目录联接。目标卷需支持目录联接且允许写入。移动共享库可能导致联接失效。脚本会验证链接指向，并报告冲突或创建失败的条目。

用 Git 更新这个仓库本身。升级命令管理的是从上游复制、不含 Git 元数据的普通技能目录。独立 Git 工作副本、链接形式的目标目录或共享库根目录需要在源位置更新。

## 配置

配置文件 `~/.agents/skills-sync.json` 可选，各字段都可以省略。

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

路径按命令行参数（`--shared`、`--lock`）、环境变量（`SKILLS_SHARED`、`SKILLS_LOCK`）、配置文件、默认值的顺序取值。每个选中的工具都应链接全部共享技能。

- 省略 `tools` 时，自动发现已存在的已知工具目录。
- 设置 `{"tools": {}}` 可关闭自动发现。审计仍会检查共享技能。此时链接和预览命令会提示没有目标工具，退出码为 1。
- 仅管理 Codex 时，可设置 `{"tools": {"codex": "~/.codex/skills"}}`。
- 对链接和审计命令，`SKILLS_TOOLS="name=path,name=path"` 按名称补充或覆盖工具。命令行的 `--tool NAME=PATH` 会替换整组目标，可重复传入。
- 升级时只要指定 `--shared`、`--lock`、`--tool` 或以上任一 `SKILLS_*` 环境变量，就只向显式指定的 `--tool` 目录创建链接。

## 如何选择升级版本

脚本优先采用 GitHub 最新正式 Release 对应的标签。没有 Release 时取 GitHub 返回的第一个标签，没有标签时取默认分支。标签的返回顺序不能用来判断版本新旧。

| 比较结果 | 含义与操作 |
|---|---|
| `same` | 本地技能目录与目标文件树相同，无需升级。 |
| `behind` | 已安装版本是目标提交的祖先。没有本地改动时可以批量升级。 |
| `ahead` | 已安装版本比目标更新，保留当前版本。 |
| `unknown` | 无法确定升级方向，请检查提交历史和标签。 |
| `forked` | 本地内容与上游版本不同，确认差异后再决定是否保留。 |
| `pinned` | 已确认保留本地版本，继续跟踪上游变化。 |
| `gone` / `invalid` | 上游清单缺失或无效，不能固定或强制升级。 |
| `missing` | 本地缺少安装目录。 |
| `local` / `drift` | 联网时，无上游来源的技能标为 `local`，本地改动会另行标注。离线检查已安装技能时，有改动显示 `drift`，否则显示 `local`。 |

对内容不同且未固定的技能，脚本先核对记录的标签和本地文件树，必要时分页查找全部历史标签，再由 GitHub 比较提交的祖先关系。标签被移动后与未改动的安装内容不符、提交历史分叉、匹配结果冲突或比较接口返回 404，都可能得到 `unknown`。其他上游读取失败会返回退出码 2，不输出部分判定结果。

先用 `upgrade --all-behind --dry-run` 预览。预览和批量升级都会说明跳过原因，只选择没有本地改动的 `behind` 技能。遇到 `ahead` 或 `unknown`，请检查文本报告或 `--json` 输出。即使指定技能名并加上 `--force` 也不能覆盖这两类版本。

## 上游锁文件

`compare.py`、`sync.py upgrade` 和 `sync.py pin` 读取 `~/.agents/.skill-lock.json`，格式与 [skills CLI](https://github.com/vercel-labs/skills) 写入的锁文件一致。`skills` 对象以技能名为键，条目包含 `source`（`owner/repo`）、`skillPath`、`ref`、`skillFolderHash`，以及可选的 `pinRef` 和 `pinTree`。

缺少 `source` 的技能按本地技能处理。没有锁文件仍可进行本地比较、链接和审计。如果锁文件格式错误，比较、固定和升级会在联网或写入前停止。请先修复报错条目。

- `skillPath` 为 `SKILL.md` 时选择仓库根目录，嵌套技能可写成 `collection/demo/SKILL.md`。省略时默认选择与技能同名的目录。
- 目标目录必须包含有效的 `SKILL.md`。即使还留有 README 等文件，缺少清单仍会判为 `gone`。
- 仓库超过 50 MB 且所选技能全部位于子目录时，脚本才使用稀疏检出。同一批次中，仓库、来源 URL 和目标版本均相同的技能共用一次克隆。

## 升级与恢复

**先比较，再决定是否覆盖。** 安装内容的哈希发生变化意味着存在本地改动。要保留本地版本，请先审查差异，再运行 `pin`。它会分别记录上游目标名称、上游技能文件树和本地哈希。内容相同时优先判为 `same`。内容不同时，如果上游引用移动或技能内容变化，需要重新审查。旧版固定记录缺少上游文件树时，请核对差异后重新执行 `pin`。

只有确认要舍弃本地改动时才使用 `--force`。脚本会先把已有目录备份到共享库旁的 `.backups`，按日期命名并核验内容。全局或仓库 Git 忽略规则排除的文件也会受到保护，`.DS_Store` 和 `Thumbs.db` 除外。

**同一时间只运行一个写入进程。** 升级会在替换前检查整个批次，并在每次替换前复核原件。安装内容变化、目标被占用或锁文件变化都会中止升级，强制模式也一样。发生冲突时，只回滚能安全恢复的部分，保留其他编辑和恢复记录。检查和实际写入之间仍可能发生并发修改。工具链接在锁文件提交后创建，遇到链接冲突请手动处理并重新运行链接命令。

如果写入时提示共享库中存在 `.upgrade-pending`，先停止所有写入进程，另存共享库、待恢复目录和锁文件的副本。

1. 检查 `plan.json` 以及其中指向的锁文件。如果没有计划文件，且 `previous` 中没有原件，可能尚未开始替换，或清理过程被中断。先核对当前锁文件和安装内容。证据不一致时停止操作，手动检查。
2. 如果所有计划时间戳与当前锁文件一致，且安装哈希均通过验证，可保留已提交的批次。否则，先确认锁文件与 `lock.before` 是否一致。将替换后的副本移到别处，再从 `previous` 恢复已保存的原件。原本存在但没有备份的目录留在原位。原本不存在的新增目录先移到别处。必要时从 `lock.before` 恢复原锁，务必保留有冲突或被独立修改过的锁文件。
3. 将整个待恢复目录移出共享库。运行 `compare.py --offline`，与升级前已知的本地改动核对。重新链接并审计，必要时重试升级。验证完毕前请保留恢复副本。

## 退出码

| 退出码 | 含义 |
|---|---|
| 0 | 审计通过，或比较仅得到无本地改动的 `same`、`local`、`pinned`。 |
| 1 | 审计发现问题，或比较发现版本差异、本地改动、清单异常或安装缺失。 |
| 2 | 无法读取上游，例如缺少 `gh`、重试失败、文件树缺失或被截断。此时不输出判定结果。 |

## 验证

```sh
python3 -B tests/smoke.py --offline
python3 -B tests/smoke.py --online-only
```

离线测试使用临时用户目录、本地 Git 仓库和模拟的上游响应。GitHub Actions 覆盖 Linux、macOS 和 Windows 的 Python 3.9、3.13。Windows 会模拟没有符号链接权限的情况，有两个可写卷时还会实际测试跨盘链接。部分应用可能不识别目录联接。

第二条命令仅应在可信的本地副本中运行。GitHub CLI 需具有读取公开测试仓库的权限。优先使用仅供本次命令使用的短期只读令牌，避免把令牌写进日志。测试从旧标签开始，检查升级结果、安装哈希、链接目标和最终比较结果。跳过时退出码为 77，不能算作发布验收通过。测试样本过期时，请选用更早的匹配标签。上游读取失败时，请检查认证、网络和请求限额后重试，避免强制升级。

发布前请核对[发布检查表](RELEASE-CHECKLIST.md)。

## 许可证

[MIT](LICENSE) © 2026–2027 Heisenberg。
