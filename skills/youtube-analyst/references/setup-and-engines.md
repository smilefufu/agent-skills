# Setup, Engines & Note Template Reference

## 1. Engine Comparison

| Dimension | Engine A: Gemini API (`digest` / `clip`) | Engine B: Zero-Key Local (`extract` / `frames`) |
| :--- | :--- | :--- |
| **API Keys Needed** | **1 free Google AI Studio key** (`GEMINI_API_KEY`, no credit card); **zero `yt-dlp` & zero browser cookies needed** (metadata uses YouTube Data API v3 or official oEmbed fallback) | **0 keys** (uses host agent's own LLM & Vision) |
| **Visual & Chart Fidelity** | Native multimodal audio + video frames (`low`/`high` resolution) | Transcript (`yt-dlp` captions or `mlx_whisper`) + on-demand HD `ffmpeg` screenshots |
| **YouTube Anti-Bot Risk** | **Immune on your machine** (Google fetches public YouTube streams on its side) | Medium on shared/proxy IPs (if blocked, authorize `cookies_from_browser` or switch exit node) |
| **Long Videos (>1h)** | Auto-chunks via `start_offset`/`end_offset` + Map-Reduce synthesis | Works offline after subtitle/audio download; fast for pure talk |
| **Free Quota / Cost** | Free tier allows ~8h YouTube/day; paid tier billed per multimodal token | Zero external API cost (uses host agent's existing subscription/model) |

---

## 2. How to Get a Free `GEMINI_API_KEY` (4 Steps for User)

Share these steps verbatim when the user wants Engine A:

1. Open Google AI Studio: <https://aistudio.google.com/apikey> and sign in with a regular Google account.
2. Click **Create API key** (choose a new or existing Google Cloud project — free tier requires **no credit card**).
3. Copy the generated API key.
4. Save it securely into `~/.config/yt-agent/env` (`chmod 600`) without saving it to shell history or chat logs if running locally:
   ```bash
   # In your terminal (you'll be prompted invisibly without echoing):
   bash ~/.agents/skills/youtube-analyst/scripts/yt-agent set-secret GEMINI_API_KEY
   ```
   *(Or paste it to your agent once and let the agent pipe it via stdin to `set-secret` without echoing it back.)*

> **Optional `YOUTUBE_API_KEY` (10,000 free units/day)**: From the same Google Cloud project, you may optionally enable **YouTube Data API v3** and save an API key via `yt-agent set-secret YOUTUBE_API_KEY`. This gives Engine A exact video duration (for auto-chunking >45m videos), chapters/description, and live-stream status without ever touching `yt-dlp`. Without it, Engine A automatically falls back to YouTube's official `oEmbed` API whenever `yt-dlp` is missing or bot-blocked.

---

## 3. Standard Structured Video Note Template

Both Engine A and Engine B write notes to `~/.yt-agent/notes/<video_id>.md` using this format so multi-turn Q&A is fast, structured, and timestamp-grounded:

```markdown
---
video_id: "E2Zc8D1GpLw"
url: "https://www.youtube.com/watch?v=E2Zc8D1GpLw"
title: "..."
channel: "..."
upload_date: "YYYYMMDD"
duration: "HH:MM:SS"
engine: "gemini | local"
model: "gemini-2.5-flash | host-agent"
analyzed_at: "YYYY-MM-DDTHH:MM:SSZ"
---

# <Video Title>

## 核心结论（Executive Summary）
- 3~5 条高密度核心观点（不遗漏主结论、前提与核心数字）

## 关键要点与操作/行动清单
- 分点列出核心论据、逻辑链条与行动建议

## 时间轴分段精要
- **[00:00 - 08:30] 主题名称**
  - 口播重点：...
  - 画面关键信息：...

## 关键图表 / 数据 / 价位汇总表（若适用）
| 标的/主题 | 关键指标/价位 | 条件/触发规则 | 对应时间 |
| :--- | :--- | :--- | :--- |

## 风险提示与观点失效条件
- 明确列出原观点何时失效、需要注意哪些风险边界
```

---

## 4. Proxy, PyPI Mirror & YouTube Bot-Check Troubleshooting

- **Slow or failing PyPI install during `setup`**:
  ```bash
  bash ~/.agents/skills/youtube-analyst/scripts/yt-agent setup --index-url https://pypi.tuna.tsinghua.edu.cn/simple --json
  ```
- **Network reachability / proxy**:
  If `doctor --network` fails to reach YouTube or Gemini API:
  ```bash
  # Save proxy URL (example Clash local proxy)
  yt-agent config set proxy "http://127.0.0.1:7890"
  # Or store authenticated proxy in secrets env:
  printf '%s' "http://user:pass@127.0.0.1:7890" | yt-agent set-secret HTTPS_PROXY
  ```
- **YouTube `Sign in to confirm you're not a bot` (Engine B `yt-dlp`)**:
  1. Preferred: Enable **Engine A** (`GEMINI_API_KEY`) so Google processes the public YouTube URL natively.
  2. Or pass browser cookies to `yt-dlp`:
     ```bash
     yt-agent config set cookies_from_browser '"chrome"'
     ```
     (Supported: `chrome`, `safari`, `firefox`, `edge`, `brave`.)
- **No subtitles & no `mlx_whisper`**:
  On Apple Silicon macOS, install local Whisper via `brew install mlx-whisper ffmpeg`, or use Engine A.

---

## 5. Installing This Skill Across Agents

Source repository: <https://github.com/smilefufu/agent-skills>

- **Crabot**:
  - Open Crabot Admin -> **Skills** -> **Import from GitHub**, paste `https://github.com/smilefufu/agent-skills` and select `youtube-analyst` (or **Import Local Directory** from `~/.agents/skills/youtube-analyst`).
- **Antigravity (`agy`) & Claude Code (macOS / Linux)**:
  ```bash
  curl -fsSL https://raw.githubusercontent.com/smilefufu/agent-skills/main/install.sh | bash -s -- youtube-analyst
  ```
  This installs/updates `~/.agents/skills/youtube-analyst` and links `~/.claude/skills/youtube-analyst`.
- Because `yt-agent` stores state in `~/.yt-agent` and `~/.config/yt-agent`, notes and subscriptions are automatically shared across `agy`, `claude code`, and `crabot` on the same machine.
