# UP主 Channel Watcher, Live-Stream Guard & Notification Recipes

## 1. Zero-Key RSS Subscription Modes

`yt-agent watch` uses official YouTube Atom/RSS feeds (`feeds/videos.xml`), which require **0 API keys** and have **no YouTube Data API quota cost**.

| `--filter` | Underlying Feed URL | What It Captures |
| :--- | :--- | :--- |
| `all` *(default)* | `https://www.youtube.com/feeds/videos.xml?channel_id=UC...` | Videos, Live Streams, and Shorts |
| `videos` | `https://www.youtube.com/feeds/videos.xml?playlist_id=UULF...` | Standard long-form videos & finished streams (excludes Shorts) |
| `lives` | `https://www.youtube.com/feeds/videos.xml?playlist_id=UULV...` | Live streams only |

---

## 2. Live-Stream Replay Guard Lifecycle

YouTube publishes live streams to RSS **before** the stream ends. Analyzing an ongoing broadcast fails or misses the second half, so `watch poll` runs a 2-step state machine in `~/.yt-agent/subscriptions.json`:

1. When a new RSS entry has `live_status` in `("is_live", "is_upcoming")`, `watch poll` puts it into `pending_live` instead of `new_ready` or `seen_ids`.
2. On subsequent polls, `pending_live` entries are re-checked first. Once the broadcast ends and YouTube finishes transcoding (`was_live` / `not_live`), it moves into `new_ready`.
3. Only after digestion completes (or `watch mark-seen <id>` is called) is the ID recorded in `seen_ids` and removed from `pending_live`.

---

## 3. Scheduling Recipes Across Your 3 Agents

### A. Crabot (Works with Both Engine A & Zero-Key Engine B!)

Create a recurring **Schedule Task** in Crabot (e.g. every 30 minutes) targeting your preferred IM channel (Feishu / WeChat / Telegram / Matrix), with this instruction:

> Run `bash <SKILL_DIR>/scripts/yt-agent watch poll --json` (or `bash ~/.agents/skills/youtube-analyst/scripts/yt-agent watch poll --json`).
> - If `new_ready` is non-empty:
>   - If Gemini API is configured (`recommended_engine == "gemini"`), run `digest <url> --json` for each video.
>   - Otherwise (Engine B), run `extract <url> --transcribe-if-missing --json`, read the transcript, write a structured Chinese summary with `[MM:SS]` timestamps, and save it via `notes save <url> --stdin`.
>   - Send the summary + video link to the user in this Crabot channel, then run `watch mark-seen <video_id>`.

### B. Antigravity (`agy`)

- **Interactive session cron**: Use `/schedule` (daemon cron, e.g. `*/30 * * * *`) with a prompt instructing the agent to run `watch poll --auto-digest --notify --json` (or Engine B `extract` + summarize + `notify send` + `watch mark-seen`).
- **Always-on background macOS `launchd`** (runs even if `agy` is closed): pair with `fyim` or Webhook notifications below.

### C. macOS `launchd` Background Watcher (Recommended for Always-On Engine A)

Save as `~/Library/LaunchAgents/com.yt-agent.watch.plist` (replace `<YOUR_HOME>` with your actual home directory path, e.g. `/Users/<you>`; macOS `launchd` runs missed intervals automatically after wake from sleep):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.yt-agent.watch</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>-lc</string>
    <string>bash &lt;YOUR_HOME&gt;/.agents/skills/youtube-analyst/scripts/yt-agent watch poll --auto-digest --notify --json</string>
  </array>
  <key>StartInterval</key>
  <integer>1800</integer>
  <key>RunAtLoad</key>
  <true/>
  <key>StandardOutPath</key>
  <string>&lt;YOUR_HOME&gt;/.yt-agent/logs/watch.out.log</string>
  <key>StandardErrorPath</key>
  <string>&lt;YOUR_HOME&gt;/.yt-agent/logs/watch.err.log</string>
</dict>
</plist>
```

Load / unload commands:
```bash
launchctl load -w ~/Library/LaunchAgents/com.yt-agent.watch.plist
# Unload:
launchctl unload -w ~/Library/LaunchAgents/com.yt-agent.watch.plist
```

### D. Linux `crontab`

```cron
*/30 * * * * bash "$HOME/.agents/skills/youtube-analyst/scripts/yt-agent" watch poll --auto-digest --notify --json >> "$HOME/.yt-agent/logs/watch.log" 2>&1
```

---

## 4. Configuring Notification Channels

Configure non-secret channel type via `yt-agent config set` and secret URLs/tokens via `yt-agent set-secret`:

### `fyim` (Optional Matrix CLI, if installed)
```bash
yt-agent config set notify.type '"fyim"'
# Optional: send to a specific room instead of --owner DM
yt-agent config set notify.room '"!roomid:example.com"'
yt-agent notify test
```

### Feishu / DingTalk / WeCom / Slack / Discord Webhook
```bash
yt-agent config set notify.type '"feishu"'   # or dingtalk | wecom | slack | discord | webhook
printf '%s' "https://open.feishu.cn/open-apis/bot/v2/hook/..." | yt-agent set-secret NOTIFY_WEBHOOK_URL
yt-agent notify test
```

### Telegram Bot
```bash
yt-agent config set notify.type '"telegram"'
yt-agent config set notify.chat_id '"123456789"'
printf '%s' "123456:ABC-DEF..." | yt-agent set-secret TELEGRAM_BOT_TOKEN
yt-agent notify test
```

### macOS Notification Center
```bash
yt-agent config set notify.type '"macos"'
yt-agent notify test
```
