---
name: youtube-analyst
description: >-
  Self-bootstrapping YouTube video understanding, chart/keyframe Q&A, and
  creator (UP主) subscription monitor for Antigravity (agy), Claude Code, and
  Crabot. Use when the user wants to install or configure YouTube video
  analysis capabilities, summarize or ask questions about a YouTube video or
  /live/ replay, extract key chart levels/timestamps, or watch YouTube channels
  for new uploads and notify automatically.
---

# YouTube Analyst Skill (`yt-agent`)

Cross-agent skill + standalone CLI (`scripts/yt-agent`) supporting **Antigravity (`agy`)**, **Claude Code**, and **Crabot** with zero MCP server setup.

> **Why CLI + Skill instead of MCP?**
> All three agents natively read `SKILL.md + scripts/ + references/`. Background schedulers (Crabot Schedule, Agy `/schedule`, `launchd`, `cron`) invoke `scripts/yt-agent` directly, and local Vision mode (`frames`) saves JPEG files that the host agent inspects natively without bloating MCP JSON payloads.

Resolve all relative paths below against this skill directory (the folder containing this `SKILL.md`). Let `<SKILL_DIR>` be that directory and `<CLI>` be `<SKILL_DIR>/scripts/yt-agent`.

> **Cross-Platform / Zip-Import Note:** Some skill importers (including Crabot Git/zip archive extraction) may strip POSIX `+x` execute bits on scripts. Always invoke `<CLI>` via `bash "<CLI>"` (or run `chmod +x "<SKILL_DIR>/scripts/yt-agent" "<SKILL_DIR>/scripts/yt_agent.py"` during setup).

---

## MANDATORY ONBOARDING GATE (DO NOT SKIP)

1. **Before running ANY video command (`meta`, `digest`, `extract`, `clip`, `frames`) or subscription command (`watch add/poll`)**, ALWAYS run:
   ```bash
   chmod +x "<SKILL_DIR>/scripts/yt-agent" "<SKILL_DIR>/scripts/yt_agent.py" 2>/dev/null || true
   bash "<CLI>" doctor --json --network
   ```
2. **If `ready_for_use` is `false` OR `onboarding_status != "completed"` — STOP IMMEDIATELY!**
   Even if the user included a YouTube link in the very same message (e.g., *"帮我配置好并看这个视频"*), **DO NOT silently fall back to `local` and DO NOT jump into analyzing the video yet.** Follow **Step 0** below and wait for the user's choice.
3. **Only proceed to Workflow 1 / Workflow 2** after `doctor --json` reports `ready_for_use == true` (i.e., after `onboard-complete` has succeeded).

---

## Step 0: Self-Bootstrapping & Interactive Setup Wizard

Follow these 4 steps in order whenever `ready_for_use` is `false` (or when the user asks to configure/reconfigure the skill):

1. **Auto-fix deterministic local prerequisites**:
   If `auto_fixable` is non-empty (missing `~/.yt-agent`, missing isolated `.venv`, missing `yt-dlp` / `google-genai`), run:
   ```bash
   bash "<CLI>" setup --json
   ```
   *(Installs dependencies only inside `~/.yt-agent/.venv`, auto-falling back to Tsinghua PyPI mirror if default PyPI fails. Tell the user briefly what was installed locally.)*

2. **STOP AND ASK the user to choose their setup** (if your agent runtime provides a multiple-choice prompt tool like `ask_question`, use it; otherwise present clean numbered choices and wait for their reply):
   - **Q1 — 视频理解方案（必选）**：
     - **方案 A（推荐）：Google Gemini API** — 原生“看画面 + 听语音”，精准识别 K 线/图表/PPT/直播回放，**且完全不受本机代理的 YouTube 机器人校验影响**；只需去 Google AI Studio 免费申请 1 个 `GEMINI_API_KEY`（无需绑卡）。
     - **方案 B：纯零 API Key 本地模式** — 不需要任何 Google Key，用 `yt-dlp` 字幕 / 本地 `mlx_whisper` + `ffmpeg` 截图交给当前 Agent 自己解读。*(若 `doctor.proxy.configured == true`，必须同时告知用户：代理出口常触发 YouTube 登录风控，询问是否授权复用已登录浏览器的 Cookie，如 `chrome`/`safari`，或使用直连/干净节点。)*
   - **Q2 — 定期关注 UP 主与新视频通知（可选）**：
     - **暂不需要**（仅手动发链接让 Agent 看视频）
     - **需要**（询问通知目标：`Crabot IM` / 飞书·钉钉·企业微信·Telegram·Slack·Discord Webhook / `fyim` / `macos` 通知中心）

3. **Guide the user step-by-step through their chosen option**:
   - **If they chose Engine A**: Give them the 4-step Google AI Studio guide in [setup-and-engines.md](./references/setup-and-engines.md) and wait for them to either run `bash "<CLI>" set-secret GEMINI_API_KEY` in their terminal or provide the key once for you to store via stdin (`printf '%s' "$USER_KEY" | bash "<CLI>" set-secret GEMINI_API_KEY`, never echo/log it).
   - **If they chose Engine B**: Confirm `ffmpeg` status (`brew install ffmpeg` if missing). Only if they explicitly authorized browser cookies, configure `cookies_from_browser` (`--cookies-from-browser chrome`); never read browser cookies without permission.
   - **If they requested UP主 notifications**: Configure `notify.type` (and webhook/token via `set-secret` if applicable), test with `bash "<CLI>" notify test`, and share the scheduler setup from [watcher-and-notify.md](./references/watcher-and-notify.md).
   - **If `--network` failed**: Ask for their HTTP/SOCKS proxy URL and save via `config set proxy "..."` or `set-secret HTTPS_PROXY`.

4. **Lock in completed state & resume**:
   Run `onboard-complete` with the user's chosen options:
   ```bash
   bash "<CLI>" onboard-complete --engine <gemini|local> [--cookies-from-browser <browser>] [--notify-type <type>] --json
   ```
   Once `ready_for_use == true`, verify with `bash "<CLI>" doctor --json` and **immediately continue** with any video URL or channel subscription the user originally asked for!

---

## Workflow 1: Single Video Understanding & Multi-Turn Q&A

When the user sends a YouTube URL (including `/live/`, `youtu.be/`, `/shorts/`, or `/watch?v=`):

1. **Normalize & Inspect Metadata (with Live-Stream Guard)**:
   ```bash
   bash "<CLI>" meta "<URL>" --json
   ```
   - Notice `normalized_url` converts `/live/ID` -> `https://www.youtube.com/watch?v=ID` (required by Gemini API).
   - `meta` uses a 3-tier chain (`YouTube Data API v3` if `YOUTUBE_API_KEY` is set -> `yt-dlp` -> official YouTube `oEmbed` fallback). If `meta` returns `source: "oembed_fallback"` (`yt_dlp_blocked: true`), **do NOT stop if Engine A (`GEMINI_API_KEY`) is configured** — proceed directly with `digest` / `clip`! Only Engine B (`extract` / `frames`) requires `cookies_from_browser` or an unblocked IP.
   - **Live Guard**: If `is_live` is `true` or `live_status` is `"is_live"` or `"is_upcoming"`, explain to the user that the broadcast has not finished/transcoded yet. Offer to queue it (`bash "<CLI>" watch queue-live "<URL>"`) so the watcher picks it up once the replay is ready.

2. **Check Cached Note First**:
   ```bash
   bash "<CLI>" notes read "<URL>"
   ```
   If a cached note already exists (and the user didn't ask to re-analyze), answer directly from the cached note to save time and tokens!

3. **Run Analysis (Pick Engine A or Engine B)**:
   Check `recommended_engine` from `doctor --json` (or `config.engine`):
   - **Path A — Engine A (Gemini Native Video Understanding)**:
     ```bash
     bash "<CLI>" digest "<URL>" --json
     ```
     - Automatically chunks long videos (>45 min by default) via `start_offset`/`end_offset` + `fps=0.25` and saves `~/.yt-agent/notes/<video_id>.md`.
     - Pass `--focus "重点关注ETH/BTC点位"` if the user specified a focus, or `--force` to regenerate.
   - **Path B — Engine B (Zero-Key Local Fallback)**:
     ```bash
     bash "<CLI>" extract "<URL>" --transcribe-if-missing --json
     ```
     - Read the generated `meta_path` and `transcript_path` (`~/.yt-agent/cache/<video_id>/transcript.txt`).
     - If `transcript_chars == 0` and no Whisper transcriber is available, explain why (no captions + no local whisper) and extract periodic frames (`--frames-interval 180 --max-frames 10`) or recommend setting up a free `GEMINI_API_KEY`.
     - Summarize using the standard template in [setup-and-engines.md](./references/setup-and-engines.md) (with `[MM:SS]` timestamps) and persist it:
       ```bash
       bash "<CLI>" notes save "<URL>" --stdin <<'EOF'
       ...structured markdown note...
       EOF
       ```

4. **Multi-Turn Q&A & Precision Visual Re-Inspection**:
   - **Normal questions**: Answer directly from the cached Markdown note (`~/.yt-agent/notes/<video_id>.md`), citing `[MM:SS]` timestamps.
   - **Visual / chart / exact-number follow-ups** (e.g., *"What exact ETH support level did he draw at 24:15?"*):
     - **Engine A**: Call `bash "<CLI>" clip` on just that narrow window at high resolution:
       ```bash
       bash "<CLI>" clip "<URL>" --start 23:50 --end 24:40 --high-res --fps 1.0 --question "屏幕K线上画出的ETH支撑位与压力位具体数值是多少？" --json
       ```
     - **Engine B**: Extract 1–3 HD frames around that timestamp and inspect them directly with your file/image reading tool:
       ```bash
       bash "<CLI>" frames "<URL>" --timestamps "24:05,24:15,24:25" --height 1080 --json
       ```
       Then read the returned `.jpg` paths to verify exact chart prices/slides before answering.

---

## Workflow 2: Subscribe & Monitor Creators (UP主)

Zero API keys required for monitoring (uses official YouTube Atom/RSS feeds). Full recipes in [watcher-and-notify.md](./references/watcher-and-notify.md).

1. **Manage Subscriptions**:
   - Add channel (accepts `@handle`, channel URL, `UC...`, or even any video URL from that creator):
     ```bash
     bash "<CLI>" watch add "https://www.youtube.com/@handle" --filter all --json
     ```
     (`--filter`: `all` | `videos` [excludes Shorts] | `lives` [live streams only]; add `--analyze-latest 1` to also queue the latest existing upload).
   - List / remove: `bash "<CLI>" watch list --json`, `bash "<CLI>" watch remove "<name_or_id>"`.

2. **Poll & Auto-Digest**:
   - **Engine A (fully autonomous CLI)**:
     ```bash
     bash "<CLI>" watch poll --auto-digest --notify --json
     ```
     Automatically defers active `is_live`/`is_upcoming` streams into `pending_live`, digests finished videos/replays, marks them `seen`, and sends notifications.
   - **Engine B (Host-Agent driven — great for Crabot / Agy scheduled turns)**:
     1. Run `bash "<CLI>" watch poll --json`.
     2. For each item in `new_ready`: run `extract`, generate structured note with your own LLM, run `notes save`, send alert (via host IM channel or `notify send`), then run `bash "<CLI>" watch mark-seen "<video_id>"`.
     3. Never mark `pending_live` items as seen; the next poll automatically checks whether the stream has ended into a replay.

3. **Schedule Periodic Runs**:
   Configure the user's preferred scheduler using the exact platform recipe in [watcher-and-notify.md](./references/watcher-and-notify.md) (Crabot Schedule, Agy `/schedule`, macOS `launchd`, or Linux `cron`).

---

## Security & Token Hygiene Rules

1. **Never expose secrets**: Never read, print, or commit `~/.config/yt-agent/env` or echo `GEMINI_API_KEY` / webhook tokens in output or notes. Always write secrets via `bash "<CLI>" set-secret <KEY>` reading from stdin.
2. **Never store secrets in `config.json`**: `config set` explicitly rejects sensitive keys.
3. **Avoid bulk image loading**: In Engine B `frames`, inspect only 1–3 targeted HD timestamps per question so you do not bloat context or trigger image-cache penalties.
4. **Always normalize `/live/` links** before passing URIs to Gemini API or `meta`.
