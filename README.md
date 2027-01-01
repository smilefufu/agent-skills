# smilefufu/agent-skills

Cross-agent skills packaged in standard Anthropic Agent Skills format (`SKILL.md + scripts/ + references/`) for **Antigravity (`agy`)**, **Claude Code**, and **Crabot**.

## Skill Catalog

| Skill | Description | Entrypoint |
| :--- | :--- | :--- |
| **youtube-analyst** | Self-bootstrapping YouTube video & `/live/` replay understanding, K-line/chart Q&A, and zero-key RSS UP主 channel watcher with live-stream replay guard | [SKILL.md](./skills/youtube-analyst/SKILL.md) |

---

## Quick Install Across Agents

### 1. Crabot
1. Open Crabot Admin -> **Skills** -> **Import from GitHub**
2. Paste repository URL:
   ```text
   https://github.com/smilefufu/agent-skills
   ```
3. Select **`youtube-analyst`** and import.

### 2. Antigravity (`agy`) & Claude Code (macOS / Linux)
```bash
curl -fsSL https://raw.githubusercontent.com/smilefufu/agent-skills/main/install.sh | bash -s -- youtube-analyst
```
*(Or omit `youtube-analyst` to install all skills in this repository. Add `--force` to back up and replace an existing non-symlink skill directory.)*

### 3. Zero-Manual-Step Agent Prompt (Copy & Paste on Any New Device)
Send this message directly to `agy`, `Claude Code`, or `Crabot` on another machine:

> 请安装 `https://github.com/smilefufu/agent-skills` 中的 `youtube-analyst` skill（运行 `install.sh` 或拉取到 `~/.agents/skills/youtube-analyst`），然后按 `SKILL.md` 完成本机配置。

---

## Updating Installed Skills

```bash
git -C ~/.agent-skills-repo pull --ff-only
# Or re-run the one-line installer:
curl -fsSL https://raw.githubusercontent.com/smilefufu/agent-skills/main/install.sh | bash -s -- youtube-analyst
```
