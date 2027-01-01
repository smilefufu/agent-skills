#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "yt-dlp>=2025.1.1",
#   "google-genai>=1.17.0",
# ]
# ///
"""YouTube Analyst CLI for cross-agent video understanding, Q&A, and channel watching."""

from __future__ import annotations

import argparse
import getpass
import html
import importlib.util
import json
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable


USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_CONFIG: dict[str, Any] = {
    "engine": "auto",
    "onboarding_completed": False,
    "gemini_model": "gemini-2.5-flash",
    "default_fps": 0.25,
    "chunk_minutes": 45,
    "lang_priority": ["zh-Hans", "zh-Hant", "zh", "en"],
    "cookies_from_browser": None,
    "proxy": None,
    "notify": {"type": "stdout"},
}

DEFAULT_SUBSCRIPTIONS: dict[str, Any] = {
    "channels": [],
    "pending_live": {},
}

SECRET_KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")
VIDEO_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{11}$")
CHANNEL_ID_PATTERN = re.compile(r"^UC[a-zA-Z0-9_-]{22}$")
SENSITIVE_CONFIG_KEYS = {
    "gemini_api_key",
    "api_key",
    "telegram_bot_token",
    "bot_token",
    "secret",
    "token",
}

DIGEST_PROMPT_TEMPLATE = """请结合视频画面（图表、PPT、板书、字幕、K线走势与关键价位）和语音讲解，输出结构化中文分析笔记。

要求：
1. 使用精确时间戳 `[MM:SS]`（或超过1小时用 `[HH:MM:SS]`）标注核心节点。
2. 明确区分：主播明确给出的数值/区间/条件 vs 你从画面直接读出的图表信息。
3. 若视频包含交易计划、行情分析或技术教程，务必把关键参数/价格区间/命令提取成表格。
4. 按以下结构输出 Markdown：

## 核心结论（Executive Summary）
- 3~5 条高密度核心观点

## 关键要点与操作/行动清单
- 分点列出核心结论、依据和前提条件

## 时间轴分段精要
- **[MM:SS - MM:SS] 章节主题**
  - 口播重点：...
  - 画面关键信息：...

## 关键图表 / 数据 / 价位汇总表（若适用）
| 标的/主题 | 关键指标/价位 | 条件/触发规则 | 对应时间 |
| :--- | :--- | :--- | :--- |

## 风险提示与观点失效条件
- 明确列出何种情况下原观点失效或需要重新评估
"""


class CliError(Exception):
    """Structured error raised for expected CLI failure modes."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "error",
        exit_code: int = 1,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.exit_code = exit_code
        self.details = details or {}


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp compatible with Python 3.10+."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_yt_agent_home() -> Path:
    """Return the writable data/cache/venv home directory."""
    raw = os.environ.get("YT_AGENT_HOME", "~/.yt-agent")
    return Path(raw).expanduser()


def get_config_dir() -> Path:
    """Return the secrets configuration directory."""
    raw = os.environ.get("YT_AGENT_CONFIG_DIR", "~/.config/yt-agent")
    return Path(raw).expanduser()


def get_env_path() -> Path:
    return get_config_dir() / "env"


def get_config_path() -> Path:
    return get_yt_agent_home() / "config.json"


def get_subscriptions_path() -> Path:
    return get_yt_agent_home() / "subscriptions.json"


def get_notes_dir() -> Path:
    return get_yt_agent_home() / "notes"


def get_cache_dir() -> Path:
    return get_yt_agent_home() / "cache"


def get_venv_dir() -> Path:
    return get_yt_agent_home() / ".venv"


def get_venv_python() -> Path:
    return get_venv_dir() / "bin" / "python"


def _unquote_shell_val(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and val[0] == "'" and val[-1] == "'":
        return val[1:-1].replace("'\\''", "'")
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        inner = val[1:-1]
        return inner.replace('\\"', '"').replace("\\\\", "\\")
    return val


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines from an env file without executing shell code."""
    if not path.is_file():
        return {}
    result: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[7:].strip()
        if "=" not in stripped:
            continue
        key, val = stripped.split("=", 1)
        key = key.strip()
        if SECRET_KEY_PATTERN.match(key):
            result[key] = _unquote_shell_val(val)
    return result


def load_env_into_process() -> None:
    """Populate os.environ with missing keys from $YT_AGENT_CONFIG_DIR/env."""
    for key, val in parse_env_file(get_env_path()).items():
        os.environ.setdefault(key, val)


def atomic_write_text(path: Path, content: str, *, mode: int | None = None) -> None:
    """Write text atomically via a temporary file in the target directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        if mode is not None:
            os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_path, path)
        if mode is not None:
            os.chmod(path, mode)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def deep_merge_defaults(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = json.loads(json.dumps(base))
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = deep_merge_defaults(merged[k], v)
        else:
            merged[k] = v
    return merged


def load_config() -> dict[str, Any]:
    path = get_config_path()
    if not path.is_file():
        return json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return deep_merge_defaults(DEFAULT_CONFIG, raw)
    except json.JSONDecodeError as exc:
        raise CliError(f"Invalid config.json at {path}: {exc}", code="invalid_config") from exc
    return json.loads(json.dumps(DEFAULT_CONFIG))


def save_config(cfg: dict[str, Any]) -> None:
    atomic_write_text(
        get_config_path(),
        json.dumps(cfg, indent=2, ensure_ascii=False) + "\n",
    )


def load_subscriptions() -> dict[str, Any]:
    path = get_subscriptions_path()
    if not path.is_file():
        return json.loads(json.dumps(DEFAULT_SUBSCRIPTIONS))
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            channels = raw.get("channels") if isinstance(raw.get("channels"), list) else []
            pending = raw.get("pending_live") if isinstance(raw.get("pending_live"), dict) else {}
            return {"channels": channels, "pending_live": pending}
    except json.JSONDecodeError as exc:
        raise CliError(f"Invalid subscriptions.json at {path}: {exc}", code="invalid_subscriptions") from exc
    return json.loads(json.dumps(DEFAULT_SUBSCRIPTIONS))


def save_subscriptions(subs: dict[str, Any]) -> None:
    atomic_write_text(
        get_subscriptions_path(),
        json.dumps(subs, indent=2, ensure_ascii=False) + "\n",
    )


def extract_video_id(url_or_id: str) -> str:
    """Extract an 11-character YouTube video ID from a URL or bare ID."""
    candidate = (url_or_id or "").strip()
    if not candidate:
        raise CliError("Empty YouTube URL or video ID.", code="invalid_url")
    if VIDEO_ID_PATTERN.match(candidate):
        return candidate

    if "://" not in candidate and any(
        candidate.startswith(prefix)
        for prefix in ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "music.youtube.com")
    ):
        candidate = f"https://{candidate}"

    parsed = urllib.parse.urlparse(candidate)
    host = (parsed.netloc or "").lower().split(":", 1)[0]
    allowed_hosts = {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtube-nocookie.com",
        "www.youtube-nocookie.com",
        "youtu.be",
    }
    if host not in allowed_hosts:
        raise CliError(
            f"Unsupported URL host '{host or candidate}'. Expected a YouTube URL or 11-char video ID.",
            code="invalid_url",
        )

    if host == "youtu.be":
        seg = parsed.path.strip("/").split("/", 1)[0]
        if VIDEO_ID_PATTERN.match(seg):
            return seg
        raise CliError(f"Could not extract video ID from '{url_or_id}'.", code="invalid_url")

    qs = urllib.parse.parse_qs(parsed.query)
    if "v" in qs and qs["v"]:
        vid = qs["v"][0].strip()
        if VIDEO_ID_PATTERN.match(vid):
            return vid

    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) >= 2 and parts[0] in {"live", "shorts", "embed", "v"}:
        vid = parts[1].strip()
        if VIDEO_ID_PATTERN.match(vid):
            return vid

    raise CliError(f"Could not extract YouTube video ID from '{url_or_id}'.", code="invalid_url")


def normalize_youtube_url(url_or_id: str) -> tuple[str, str]:
    """Return (video_id, canonical_watch_url) for any supported YouTube URL or ID."""
    vid = extract_video_id(url_or_id)
    return vid, f"https://www.youtube.com/watch?v={vid}"


def parse_timestamp(value: str) -> int:
    """Parse SS, SSs, MM:SS, or HH:MM:SS into integer seconds >= 0."""
    raw = (value or "").strip()
    if not raw:
        raise CliError("Timestamp cannot be empty.", code="invalid_timestamp")
    if raw.endswith(("s", "S")) and ":" not in raw:
        raw = raw[:-1].strip()

    if ":" not in raw:
        if not re.match(r"^\d+(\.\d+)?$", raw):
            raise CliError(f"Invalid timestamp '{value}'. Use SS, MM:SS, or HH:MM:SS.", code="invalid_timestamp")
        secs = int(float(raw))
        if secs < 0:
            raise CliError(f"Timestamp cannot be negative: '{value}'.", code="invalid_timestamp")
        return secs

    parts = raw.split(":")
    if len(parts) not in (2, 3) or any(not re.match(r"^\d+$", p) for p in parts):
        raise CliError(f"Invalid timestamp '{value}'. Use SS, MM:SS, or HH:MM:SS.", code="invalid_timestamp")
    nums = [int(p) for p in parts]
    if len(nums) == 2:
        minutes, seconds = nums
        if seconds >= 60:
            raise CliError(f"Seconds must be < 60 in '{value}'.", code="invalid_timestamp")
        return minutes * 60 + seconds
    hours, minutes, seconds = nums
    if minutes >= 60 or seconds >= 60:
        raise CliError(f"Minutes/seconds must be < 60 in '{value}'.", code="invalid_timestamp")
    return hours * 3600 + minutes * 60 + seconds


def format_timestamp(seconds: int | float) -> str:
    """Format seconds as MM:SS or HH:MM:SS."""
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def build_rss_url(channel_id: str, filter_mode: str = "all") -> str:
    """Construct official YouTube Atom/RSS feed URL for all, videos (no shorts), or lives."""
    cid = (channel_id or "").strip()
    if not CHANNEL_ID_PATTERN.match(cid):
        raise CliError(f"Invalid YouTube channel ID '{channel_id}'. Expected UC... (24 chars).", code="invalid_channel_id")
    mode = (filter_mode or "all").strip().lower()
    if mode == "all":
        return f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"
    if mode == "videos":
        return f"https://www.youtube.com/feeds/videos.xml?playlist_id=UULF{cid[2:]}"
    if mode == "lives":
        return f"https://www.youtube.com/feeds/videos.xml?playlist_id=UULV{cid[2:]}"
    raise CliError(f"Invalid filter '{filter_mode}'. Choose from: all, videos, lives.", code="invalid_filter")


def parse_rss_feed(xml_text: str) -> dict[str, Any]:
    """Parse a YouTube Atom/RSS XML feed into channel info and entry dicts."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise CliError(f"Failed to parse YouTube RSS XML: {exc}", code="rss_parse_error") from exc

    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
        "media": "http://search.yahoo.com/mrss/",
    }

    channel_title = (root.findtext("atom:title", default="", namespaces=ns) or "").strip()
    channel_id = (root.findtext("yt:channelId", default="", namespaces=ns) or "").strip()
    entries: list[dict[str, Any]] = []

    for entry in root.findall("atom:entry", ns):
        vid = (entry.findtext("yt:videoId", default="", namespaces=ns) or "").strip()
        if not vid:
            raw_id = (entry.findtext("atom:id", default="", namespaces=ns) or "").strip()
            if raw_id.startswith("yt:video:"):
                vid = raw_id.split(":", 2)[2]
        if not vid:
            continue

        title = (entry.findtext("atom:title", default="", namespaces=ns) or "").strip()
        published = (entry.findtext("atom:published", default="", namespaces=ns) or "").strip()
        updated = (entry.findtext("atom:updated", default="", namespaces=ns) or "").strip()
        author = (entry.findtext("atom:author/atom:name", default="", namespaces=ns) or channel_title).strip()
        entry_cid = (entry.findtext("yt:channelId", default="", namespaces=ns) or channel_id).strip()
        link_el = entry.find("atom:link[@rel='alternate']", ns)
        raw_url = link_el.attrib.get("href", "") if link_el is not None else ""
        url = f"https://www.youtube.com/watch?v={vid}"
        if raw_url and "/watch?" in raw_url:
            url = raw_url

        entries.append(
            {
                "video_id": vid,
                "url": url,
                "title": title,
                "published": published,
                "updated": updated,
                "author": author,
                "channel_id": entry_cid,
            }
        )

    return {"channel_title": channel_title, "channel_id": channel_id, "entries": entries}


def _vtt_time_to_seconds(ts: str) -> int:
    clean = ts.strip().replace(",", ".")
    parts = clean.split(":")
    if len(parts) == 2:
        m, s = parts
        return int(m) * 60 + int(float(s))
    if len(parts) == 3:
        h, m, s = parts
        return int(h) * 3600 + int(m) * 60 + int(float(s))
    return 0


def parse_vtt_to_transcript(vtt_text: str) -> str:
    """Clean WebVTT/SRT text and deduplicate YouTube rolling auto-captions."""
    lines = vtt_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    time_re = re.compile(r"^(\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}\s*-->\s*(\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}")
    tag_re = re.compile(r"<[^>]+>")

    entries: list[tuple[int, str]] = []
    current_start: int | None = None
    buf: list[str] = []

    def flush() -> None:
        nonlocal current_start, buf
        if current_start is None or not buf:
            current_start = None
            buf = []
            return
        for raw_line in buf:
            cleaned = tag_re.sub("", raw_line)
            cleaned = html.unescape(cleaned)
            cleaned = re.sub(r"\s+", " ", cleaned).strip()
            if not cleaned:
                continue
            if entries:
                prev_ts, prev_text = entries[-1]
                if cleaned == prev_text:
                    continue
                if cleaned.startswith(prev_text) and len(cleaned) > len(prev_text):
                    entries[-1] = (prev_ts, cleaned)
                    continue
                if prev_text.endswith(cleaned):
                    continue
            entries.append((current_start, cleaned))
        current_start = None
        buf = []

    skip_block = False
    for line in lines:
        s = line.strip()
        if not s:
            flush()
            skip_block = False
            continue
        if s.startswith(("WEBVTT", "Kind:", "Language:", "NOTE", "STYLE", "REGION")):
            skip_block = True
            continue
        if skip_block:
            continue
        if re.match(r"^\d+$", s) and current_start is None:
            continue
        m = time_re.match(s)
        if m:
            flush()
            start_str = s.split("-->", 1)[0].strip().split()[0]
            current_start = _vtt_time_to_seconds(start_str)
            continue
        if current_start is not None:
            buf.append(line)

    flush()
    return "\n".join(f"[{format_timestamp(ts)}] {txt}" for ts, txt in entries)


def get_effective_proxy(cfg: dict[str, Any] | None = None) -> str | None:
    for env_key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    if cfg and cfg.get("proxy"):
        return str(cfg["proxy"]).strip()
    return None


def _build_url_opener(proxy: str | None = None) -> urllib.request.OpenerDirector:
    handlers: list[urllib.request.BaseHandler] = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def http_get_text(url: str, *, timeout: int = 20, proxy: str | None = None) -> str:
    opener = _build_url_opener(proxy or get_effective_proxy())
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
        return raw.decode(charset, errors="replace")


def http_post_json(
    url: str,
    payload: dict[str, Any],
    *,
    timeout: int = 20,
    headers: dict[str, str] | None = None,
    proxy: str | None = None,
) -> tuple[int, str]:
    opener = _build_url_opener(proxy or get_effective_proxy())
    data = json.dumps(payload).encode("utf-8")
    req_headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    with opener.open(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def _package_importable(mod_name: str) -> bool:
    return importlib.util.find_spec(mod_name) is not None


def _check_venv_packages(venv_py: Path) -> dict[str, bool]:
    if not venv_py.is_file() or not os.access(venv_py, os.X_OK):
        return {"yt_dlp": False, "google_genai": False}
    if Path(sys.executable).resolve() == venv_py.resolve():
        return {"yt_dlp": _package_importable("yt_dlp"), "google_genai": _package_importable("google.genai")}
    code = (
        "import importlib.util, json; "
        "print(json.dumps({"
        "'yt_dlp': importlib.util.find_spec('yt_dlp') is not None, "
        "'google_genai': importlib.util.find_spec('google.genai') is not None"
        "}))"
    )
    proc = subprocess.run([str(venv_py), "-c", code], capture_output=True, text=True, timeout=10)
    if proc.returncode == 0:
        try:
            data = json.loads(proc.stdout.strip())
            return {"yt_dlp": bool(data.get("yt_dlp")), "google_genai": bool(data.get("google_genai"))}
        except json.JSONDecodeError:
            pass
    return {"yt_dlp": False, "google_genai": False}


def _redact_proxy(proxy_url: str | None) -> str | None:
    if not proxy_url:
        return None
    parsed = urllib.parse.urlparse(proxy_url)
    if parsed.username or parsed.password:
        host_port = parsed.hostname or ""
        if parsed.port:
            host_port = f"{host_port}:{parsed.port}"
        return f"{parsed.scheme}://***@{host_port}"
    return proxy_url


def run_doctor(*, check_network: bool = False) -> dict[str, Any]:
    """Inspect runtime dependencies, secrets, storage, and readiness without modifying state."""
    home = get_yt_agent_home()
    cfg_dir = get_config_dir()
    env_path = get_env_path()
    cfg_path = get_config_path()
    subs_path = get_subscriptions_path()
    notes_dir = get_notes_dir()
    venv_dir = get_venv_dir()
    venv_py = get_venv_python()

    env_vars = parse_env_file(env_path)
    gemini_key = os.environ.get("GEMINI_API_KEY") or env_vars.get("GEMINI_API_KEY", "")
    youtube_key = os.environ.get("YOUTUBE_API_KEY") or env_vars.get("YOUTUBE_API_KEY", "")
    env_mode: str | None = None
    if env_path.exists():
        env_mode = oct(stat.S_IMODE(env_path.stat().st_mode)).replace("0o", "0")

    current_yt_dlp = _package_importable("yt_dlp")
    current_genai = _package_importable("google.genai")
    venv_pkgs = _check_venv_packages(venv_py)

    yt_dlp_ready = current_yt_dlp or venv_pkgs["yt_dlp"]
    genai_ready = current_genai or venv_pkgs["google_genai"]

    tools = {
        "uv": shutil.which("uv"),
        "ffmpeg": shutil.which("ffmpeg"),
        "mlx_whisper": shutil.which("mlx_whisper"),
        "whisper": shutil.which("whisper"),
        "fyim": shutil.which("fyim"),
        "osascript": shutil.which("osascript"),
    }

    cfg = load_config() if cfg_path.is_file() else json.loads(json.dumps(DEFAULT_CONFIG))
    proxy_val = get_effective_proxy(cfg)

    notes_count = len(list(notes_dir.glob("*.md"))) if notes_dir.is_dir() else 0

    auto_fixable: list[str] = []
    needs_user_action: list[str] = []

    if not cfg_path.is_file() or not subs_path.is_file() or not notes_dir.is_dir():
        auto_fixable.append("Initialize ~/.yt-agent directories and default config/subscriptions JSON via `yt-agent setup`.")
    if not venv_py.is_file() or not yt_dlp_ready or not genai_ready:
        auto_fixable.append("Create isolated venv and install `yt-dlp` + `google-genai` via `yt-agent setup`.")
    if env_path.exists() and env_mode not in ("0600", "0400"):
        auto_fixable.append(f"Tighten permissions on {env_path} from {env_mode} to 0600.")

    onboarding_completed = bool(cfg.get("onboarding_completed", False))
    configured_engine = str(cfg.get("engine") or "auto")
    gemini_ready = genai_ready and bool(gemini_key)

    if auto_fixable:
        onboarding_status = "needs_setup"
    elif not onboarding_completed:
        onboarding_status = "needs_user_decision"
    elif configured_engine == "gemini" and not gemini_ready:
        onboarding_status = "needs_user_decision"
    else:
        onboarding_status = "completed"

    ready_for_use = onboarding_status == "completed"

    if onboarding_completed and configured_engine in ("gemini", "local"):
        recommended_engine = "undecided" if (configured_engine == "gemini" and not gemini_ready) else configured_engine
    elif gemini_ready:
        recommended_engine = "gemini"
    elif not onboarding_completed:
        recommended_engine = "undecided"
    else:
        recommended_engine = "local"

    blocking_action_required: str | None = None
    if not onboarding_completed or onboarding_status == "needs_user_decision":
        blocking_action_required = (
            "STOP: First-time onboarding is NOT complete. Run 'setup' if auto_fixable is non-empty, "
            "then ASK the user to choose Engine A (free GEMINI_API_KEY) or Engine B (Zero-Key Local + optional cookies_from_browser) "
            "and optional notification channel, guide them through configuring their choice, and run "
            "'onboard-complete --engine <gemini|local>' BEFORE analyzing any video or adding subscriptions."
        )
    elif auto_fixable:
        blocking_action_required = "STOP: Local environment setup is incomplete. Run 'yt-agent setup --json' first."

    if proxy_val and not gemini_key and not cfg.get("cookies_from_browser"):
        needs_user_action.append(
            "Proxy detected with neither GEMINI_API_KEY nor cookies_from_browser configured: anonymous yt-dlp requests on proxy exits frequently trigger YouTube bot checks. Choose either (A) free GEMINI_API_KEY for zero-cookie Engine A, or (B) authorize cookies_from_browser (e.g. chrome/safari) for zero-key Engine B."
        )
    if not gemini_key:
        needs_user_action.append(
            "Optional (Recommended for charts/live replays): Obtain a free GEMINI_API_KEY from Google AI Studio and save via `yt-agent set-secret GEMINI_API_KEY`."
        )
    if not tools["ffmpeg"]:
        needs_user_action.append(
            "Optional (For local keyframe screenshots / Whisper audio): Install ffmpeg (e.g. `brew install ffmpeg`)."
        )

    network_status: dict[str, Any] | None = None
    if check_network:
        network_status = {}
        for name, target in (
            ("youtube_rss", "https://www.youtube.com/feeds/videos.xml?channel_id=UC_x5XG1OV2P6uZZ5FSM9Ttw"),
            ("gemini_api", "https://generativelanguage.googleapis.com/"),
        ):
            try:
                opener = _build_url_opener(proxy_val)
                req = urllib.request.Request(target, headers={"User-Agent": USER_AGENT}, method="GET")
                with opener.open(req, timeout=5) as resp:
                    network_status[name] = {"reachable": True, "status": resp.status}
            except urllib.error.HTTPError as exc:
                # 4xx from Gemini root endpoint still proves TLS/API reachability
                network_status[name] = {"reachable": exc.code < 500, "status": exc.code}
            except Exception as exc:
                network_status[name] = {"reachable": False, "error": str(exc)}

    secret_keys = sorted(
        {k for k in env_vars if SECRET_KEY_PATTERN.match(k)}
        | ({"GEMINI_API_KEY"} if gemini_key else set())
        | ({"YOUTUBE_API_KEY"} if youtube_key else set())
    )

    return {
        "python": {
            "version": platform.python_version(),
            "executable": sys.executable,
            "arch": platform.machine(),
        },
        "venv": {
            "path": str(venv_dir),
            "exists": venv_py.is_file(),
            "python": str(venv_py) if venv_py.is_file() else None,
        },
        "packages": {
            "yt_dlp": yt_dlp_ready,
            "google_genai": genai_ready,
            "faster_whisper": _package_importable("faster_whisper"),
        },
        "tools": {k: {"installed": bool(v), "path": v} for k, v in tools.items()},
        "secrets": {
            "env_file": str(env_path),
            "env_file_exists": env_path.is_file(),
            "env_file_mode": env_mode,
            "gemini_api_key_present": bool(gemini_key),
            "gemini_api_key_length": len(gemini_key) if gemini_key else 0,
            "youtube_api_key_present": bool(youtube_key),
            "youtube_api_key_length": len(youtube_key) if youtube_key else 0,
            "configured_secret_keys": secret_keys,
        },
        "cookies_from_browser": cfg.get("cookies_from_browser"),
        "proxy": {
            "configured": bool(proxy_val),
            "value": _redact_proxy(proxy_val),
        },
        "storage": {
            "yt_agent_home": str(home),
            "config_dir": str(cfg_dir),
            "config_exists": cfg_path.is_file(),
            "subscriptions_exists": subs_path.is_file(),
            "notes_count": notes_count,
        },
        "config": cfg,
        "onboarding_completed": onboarding_completed,
        "onboarding_status": onboarding_status,
        "ready_for_use": ready_for_use,
        "recommended_engine": recommended_engine,
        "blocking_action_required": blocking_action_required,
        "auto_fixable": auto_fixable,
        "needs_user_action": needs_user_action,
        "network": network_status,
    }


def run_setup(*, no_install: bool = False, force: bool = False, index_url: str | None = None) -> dict[str, Any]:
    """Bootstrap local dirs, config/subscriptions, and optional isolated venv."""
    home = get_yt_agent_home()
    cfg_dir = get_config_dir()
    notes_dir = get_notes_dir()
    cache_dir = get_cache_dir()
    logs_dir = home / "logs"

    for d in (home, notes_dir, cache_dir, logs_dir):
        d.mkdir(parents=True, exist_ok=True)
    cfg_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cfg_dir, 0o700)

    env_path = get_env_path()
    if env_path.is_file():
        os.chmod(env_path, 0o600)

    cfg_path = get_config_path()
    created_files: list[str] = []
    if not cfg_path.is_file():
        save_config(json.loads(json.dumps(DEFAULT_CONFIG)))
        created_files.append(str(cfg_path))
    else:
        save_config(load_config())

    subs_path = get_subscriptions_path()
    if not subs_path.is_file():
        save_subscriptions(json.loads(json.dumps(DEFAULT_SUBSCRIPTIONS)))
        created_files.append(str(subs_path))

    install_info: dict[str, Any] = {"skipped": no_install}
    if not no_install:
        venv_dir = get_venv_dir()
        venv_py = get_venv_python()
        uv_bin = shutil.which("uv")

        if force and venv_dir.exists():
            shutil.rmtree(venv_dir)

        if not venv_py.is_file():
            if uv_bin:
                proc = subprocess.run([uv_bin, "venv", str(venv_dir)], capture_output=True, text=True)
            else:
                proc = subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], capture_output=True, text=True)
            if proc.returncode != 0:
                raise CliError(
                    f"Failed to create venv at {venv_dir}: {proc.stderr or proc.stdout}",
                    code="venv_create_failed",
                )

        eff_index_url = (index_url or os.environ.get("UV_INDEX_URL") or os.environ.get("PIP_INDEX_URL") or "").strip()
        if uv_bin:
            base_cmd = [uv_bin, "pip", "install", "--python", str(venv_py), "-U"]
        else:
            base_cmd = [str(venv_py), "-m", "pip", "install", "-U"]

        cmd = list(base_cmd)
        if eff_index_url:
            cmd.extend(["--index-url", eff_index_url])
        cmd.extend(["yt-dlp", "google-genai"])
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0 and not eff_index_url:
            fallback_mirror = "https://pypi.tuna.tsinghua.edu.cn/simple"
            retry_cmd = list(base_cmd) + ["--index-url", fallback_mirror, "yt-dlp", "google-genai"]
            retry_proc = subprocess.run(retry_cmd, capture_output=True, text=True)
            if retry_proc.returncode == 0:
                proc = retry_proc
                eff_index_url = fallback_mirror
        if proc.returncode != 0:
            raise CliError(
                f"Failed to install dependencies into {venv_dir}: {proc.stderr or proc.stdout}",
                code="pip_install_failed",
            )
        install_info = {
            "skipped": False,
            "installer": "uv" if uv_bin else "pip",
            "index_url": eff_index_url or None,
            "venv_python": str(venv_py),
            "packages": _check_venv_packages(venv_py),
        }

    return {
        "ok": True,
        "yt_agent_home": str(home),
        "config_dir": str(cfg_dir),
        "created_files": created_files,
        "install": install_info,
    }


def complete_onboarding(
    *,
    engine: str,
    cookies_from_browser: str | None = None,
    notify_type: str | None = None,
) -> dict[str, Any]:
    """Validate selected engine prerequisites and mark first-time onboarding complete."""
    chosen = (engine or "").strip().lower()
    if chosen not in ("gemini", "local"):
        raise CliError("Engine must be 'gemini' or 'local'.", code="invalid_engine")

    venv_pkgs = _check_venv_packages(get_venv_python())
    yt_dlp_ready = _package_importable("yt_dlp") or venv_pkgs["yt_dlp"]
    genai_ready = _package_importable("google.genai") or venv_pkgs["google_genai"]
    env_vars = parse_env_file(get_env_path())
    gemini_key = os.environ.get("GEMINI_API_KEY") or env_vars.get("GEMINI_API_KEY", "")

    if chosen == "gemini":
        if not gemini_key:
            raise CliError(
                "GEMINI_API_KEY is missing. Save your free Google AI Studio key via `yt-agent set-secret GEMINI_API_KEY` before completing Gemini onboarding.",
                code="missing_gemini_api_key",
            )
        if not genai_ready:
            raise CliError(
                "google-genai is not installed yet. Run `yt-agent setup` first.",
                code="missing_google_genai",
            )
    elif not yt_dlp_ready:
        raise CliError(
            "yt-dlp is not installed yet. Run `yt-agent setup` first.",
            code="missing_yt_dlp",
        )

    cfg = load_config()
    cfg["engine"] = chosen
    cfg["onboarding_completed"] = True
    if cookies_from_browser is not None:
        cleaned_browser = cookies_from_browser.strip()
        cfg["cookies_from_browser"] = None if cleaned_browser.lower() in ("", "none", "null") else cleaned_browser
    if notify_type is not None:
        notify_cfg = cfg.get("notify") if isinstance(cfg.get("notify"), dict) else {}
        notify_cfg["type"] = notify_type.strip().lower()
        cfg["notify"] = notify_cfg
    save_config(cfg)

    return {
        "ok": True,
        "onboarding_completed": True,
        "engine": chosen,
        "cookies_from_browser": cfg.get("cookies_from_browser"),
        "notify_type": cfg["notify"]["type"],
        "ready_for_use": True,
    }


def _parse_config_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def cmd_config_set(dotted_key: str, raw_value: str) -> dict[str, Any]:
    parts = [p.strip() for p in dotted_key.split(".") if p.strip()]
    if not parts:
        raise CliError("Config key cannot be empty.", code="invalid_key")
    if any(p.lower() in SENSITIVE_CONFIG_KEYS for p in parts):
        raise CliError(
            "Do not store secrets in config.json. Use `yt-agent set-secret GEMINI_API_KEY` via stdin instead.",
            code="secret_in_config_forbidden",
        )
    cfg = load_config()
    cursor: dict[str, Any] = cfg
    for part in parts[:-1]:
        nxt = cursor.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cursor[part] = nxt
        cursor = nxt
    parsed_val = _parse_config_value(raw_value)
    cursor[parts[-1]] = parsed_val
    save_config(cfg)
    return {"ok": True, "key": dotted_key, "value": parsed_val, "config_path": str(get_config_path())}


def set_secret(key_name: str, secret_value: str) -> dict[str, Any]:
    """Safely persist a secret key into $YT_AGENT_CONFIG_DIR/env with mode 0600."""
    key = (key_name or "").strip()
    if not SECRET_KEY_PATTERN.match(key):
        raise CliError(
            f"Invalid secret key name '{key_name}'. Use uppercase letters, digits, and underscores (e.g. GEMINI_API_KEY).",
            code="invalid_secret_key",
        )
    val = secret_value.strip()
    if not val:
        raise CliError("Secret value from stdin cannot be empty.", code="empty_secret")
    if "\n" in val or "\r" in val:
        raise CliError("Secret value must be a single line.", code="multiline_secret")

    cfg_dir = get_config_dir()
    cfg_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cfg_dir, 0o700)
    env_path = get_env_path()

    existing_lines: list[str] = []
    if env_path.is_file():
        existing_lines = env_path.read_text(encoding="utf-8", errors="replace").splitlines()

    quoted_line = f"{key}={shlex.quote(val)}"
    replaced = False
    new_lines: list[str] = []
    for line in existing_lines:
        stripped = line.strip()
        lhs = stripped[7:].strip() if stripped.startswith("export ") else stripped
        if "=" in lhs and lhs.split("=", 1)[0].strip() == key:
            if not replaced:
                new_lines.append(quoted_line)
                replaced = True
        else:
            new_lines.append(line)
    if not replaced:
        new_lines.append(quoted_line)

    atomic_write_text(env_path, "\n".join(new_lines) + "\n", mode=0o600)
    os.environ[key] = val
    return {
        "ok": True,
        "key": key,
        "env_path": str(env_path),
        "length": len(val),
        "mode": "0600",
    }


def _import_yt_dlp() -> Any:
    try:
        import yt_dlp  # type: ignore

        return yt_dlp
    except ImportError as exc:
        raise CliError(
            "yt-dlp is not installed in the active environment. Run `yt-agent setup` first.",
            code="missing_yt_dlp",
        ) from exc


def _import_genai() -> tuple[Any, Any]:
    try:
        from google import genai  # type: ignore
        from google.genai import types  # type: ignore

        return genai, types
    except ImportError as exc:
        raise CliError(
            "google-genai is not installed in the active environment. Run `yt-agent setup` first.",
            code="missing_google_genai",
        ) from exc


def _summarize_caption_tracks(raw_tracks: dict[str, Any] | None, priority: list[str]) -> list[str]:
    if not isinstance(raw_tracks, dict):
        return []
    keys = list(raw_tracks.keys())
    ordered: list[str] = []
    for pref in priority:
        if pref in raw_tracks and pref not in ordered:
            ordered.append(pref)
    for k in keys:
        if k not in ordered:
            ordered.append(k)
        if len(ordered) >= 15:
            break
    return ordered


def _yt_dlp_base_opts(cfg: dict[str, Any], cookies_from_browser: str | None = None) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "nocheckcertificate": False,
    }
    if os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"):
        opts["compat_opts"] = ["no-certifi"]
    proxy = get_effective_proxy(cfg)
    if proxy:
        opts["proxy"] = proxy
    browser = cookies_from_browser or cfg.get("cookies_from_browser")
    if browser:
        opts["cookiesfrombrowser"] = (str(browser),)
    return opts


def parse_iso8601_duration(raw: str | None) -> int | None:
    """Parse ISO-8601 duration strings (e.g. PT1H2M3S, P1DT2H) into integer seconds."""
    text = (raw or "").strip().upper()
    if not text:
        return None
    m = re.match(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$", text)
    if not m or not any(m.groups()):
        return None
    days = int(m.group(1) or 0)
    hours = int(m.group(2) or 0)
    minutes = int(m.group(3) or 0)
    seconds = int(m.group(4) or 0)
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def _is_bot_check_error(exc: Exception | str | None) -> bool:
    msg = str(exc or "").lower()
    return any(
        needle in msg
        for needle in (
            "not a bot",
            "confirm you",
            "sign in to confirm",
            "use --cookies-from-browser",
        )
    )


def _bot_check_cli_error(meta: dict[str, Any] | None = None) -> CliError:
    meta_dict = meta or {}
    return CliError(
        "YouTube requested sign-in / bot verification on this exit IP. Compliant options: "
        "(1) Recommended: configure free GEMINI_API_KEY via `set-secret GEMINI_API_KEY` and use `digest` / `clip` (Engine A, no yt-dlp or browser cookies needed); "
        "(2) For zero-key Engine B: sign in to YouTube in your browser and authorize `config set cookies_from_browser '\"chrome\"'` (or safari/firefox/edge/brave), or switch to a clean proxy exit.",
        code="youtube_bot_check",
        details={
            "meta_source": meta_dict.get("source"),
            "title": meta_dict.get("title"),
        },
    )


def _fetch_metadata_youtube_api(
    video_id: str,
    norm_url: str,
    api_key: str,
    cfg: dict[str, Any],
) -> dict[str, Any]:
    api_url = (
        "https://www.googleapis.com/youtube/v3/videos"
        f"?part=snippet,contentDetails,liveStreamingDetails&id={urllib.parse.quote(video_id, safe='')}"
        f"&key={urllib.parse.quote(api_key, safe='')}"
    )
    payload = json.loads(http_get_text(api_url, timeout=15, proxy=get_effective_proxy(cfg)))
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise CliError(f"YouTube Data API v3 returned no item for video '{video_id}'.", code="video_not_found")
    item = items[0]
    snippet = item.get("snippet") or {}
    content_details = item.get("contentDetails") or {}
    live_details = item.get("liveStreamingDetails") or {}

    duration = parse_iso8601_duration(content_details.get("duration"))
    broadcast = str(snippet.get("liveBroadcastContent") or "none").lower()
    if broadcast == "live":
        live_status = "is_live"
        is_live = True
        was_live = False
    elif broadcast == "upcoming":
        live_status = "is_upcoming"
        is_live = False
        was_live = False
    elif live_details.get("actualEndTime"):
        live_status = "was_live"
        is_live = False
        was_live = True
    else:
        live_status = "not_live"
        is_live = False
        was_live = False

    published_at = str(snippet.get("publishedAt") or "")
    upload_date = published_at[:10].replace("-", "") if len(published_at) >= 10 else ""
    channel_id = str(snippet.get("channelId") or "")
    channel_url = f"https://www.youtube.com/channel/{channel_id}" if channel_id else ""

    return {
        "id": video_id,
        "normalized_url": norm_url,
        "title": snippet.get("title") or "",
        "channel": snippet.get("channelTitle") or "",
        "channel_id": channel_id,
        "channel_url": channel_url,
        "upload_date": upload_date,
        "duration": duration,
        "duration_string": format_timestamp(duration) if duration is not None else "",
        "live_status": live_status,
        "is_live": is_live,
        "was_live": was_live,
        "description": snippet.get("description") or "",
        "chapters": [],
        "subtitles": [],
        "automatic_captions": [],
        "fetched_at": utc_now_iso(),
        "source": "youtube_api_v3",
        "from_cache": False,
    }


def _fetch_metadata_oembed(
    video_id: str,
    norm_url: str,
    cfg: dict[str, Any],
    *,
    yt_dlp_error: str | None = None,
) -> dict[str, Any]:
    oembed_url = f"https://www.youtube.com/oembed?url={urllib.parse.quote(norm_url, safe='')}&format=json"
    raw_json = http_get_text(oembed_url, timeout=15, proxy=get_effective_proxy(cfg))
    oembed = json.loads(raw_json)
    return {
        "id": video_id,
        "normalized_url": norm_url,
        "title": oembed.get("title") or "",
        "channel": oembed.get("author_name") or "",
        "channel_id": "",
        "channel_url": oembed.get("author_url") or "",
        "upload_date": "",
        "duration": None,
        "duration_string": "",
        "live_status": None,
        "is_live": False,
        "was_live": False,
        "description": "",
        "chapters": [],
        "subtitles": [],
        "automatic_captions": [],
        "fetched_at": utc_now_iso(),
        "source": "oembed_fallback",
        "yt_dlp_blocked": _is_bot_check_error(yt_dlp_error),
        "yt_dlp_error": yt_dlp_error[:300] if yt_dlp_error else None,
        "from_cache": False,
    }


def fetch_video_metadata(
    url_or_id: str,
    *,
    refresh: bool = False,
    save_cache: bool = True,
    cookies_from_browser: str | None = None,
) -> dict[str, Any]:
    """Fetch video metadata via 3-tier chain: YouTube API v3 -> yt-dlp -> official oEmbed."""
    video_id, norm_url = normalize_youtube_url(url_or_id)
    cfg = load_config()
    meta_path = get_notes_dir() / f"{video_id}.meta.json"
    yt_api_key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    has_cookies = bool(cookies_from_browser or cfg.get("cookies_from_browser"))

    if not refresh and meta_path.is_file():
        try:
            cached = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and cached.get("id") == video_id:
                if cached.get("source") == "oembed_fallback" and (yt_api_key or has_cookies):
                    pass
                else:
                    cached["from_cache"] = True
                    return cached
        except json.JSONDecodeError:
            pass

    lang_priority = cfg.get("lang_priority") or DEFAULT_CONFIG["lang_priority"]
    meta: dict[str, Any] | None = None
    tier_errors: list[str] = []

    # Tier 1: Official YouTube Data API v3 (if YOUTUBE_API_KEY is configured)
    if yt_api_key:
        try:
            meta = _fetch_metadata_youtube_api(video_id, norm_url, yt_api_key, cfg)
        except Exception as exc:
            tier_errors.append(f"youtube_api_v3: {exc}")

    # Tier 2: yt-dlp extraction (skipped only if Tier 1 succeeded)
    yt_dlp_err: str | None = None
    if meta is None:
        try:
            yt_dlp = _import_yt_dlp()
            opts = _yt_dlp_base_opts(cfg, cookies_from_browser=cookies_from_browser)
            opts.update({"skip_download": True, "extract_flat": False})
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(norm_url, download=False)
            duration = info.get("duration")
            meta = {
                "id": info.get("id") or video_id,
                "normalized_url": norm_url,
                "title": info.get("title") or "",
                "channel": info.get("channel") or info.get("uploader") or "",
                "channel_id": info.get("channel_id") or "",
                "channel_url": info.get("channel_url") or info.get("uploader_url") or "",
                "upload_date": info.get("upload_date") or "",
                "duration": duration,
                "duration_string": info.get("duration_string") or (format_timestamp(duration) if duration else ""),
                "live_status": info.get("live_status"),
                "is_live": bool(info.get("is_live", False)),
                "was_live": bool(info.get("was_live", False)),
                "description": info.get("description") or "",
                "chapters": info.get("chapters") or [],
                "subtitles": _summarize_caption_tracks(info.get("subtitles"), lang_priority),
                "automatic_captions": _summarize_caption_tracks(info.get("automatic_captions"), lang_priority),
                "fetched_at": utc_now_iso(),
                "source": "yt-dlp",
                "from_cache": False,
            }
        except Exception as exc:
            yt_dlp_err = str(exc)
            tier_errors.append(f"yt-dlp: {yt_dlp_err}")

    # Tier 3: Official YouTube oEmbed fallback (resilient to missing yt-dlp and bot checks)
    if meta is None:
        try:
            meta = _fetch_metadata_oembed(video_id, norm_url, cfg, yt_dlp_error=yt_dlp_err)
        except Exception as oe_exc:
            tier_errors.append(f"oembed: {oe_exc}")
            raise CliError(
                f"All metadata tiers failed for {norm_url}: {'; '.join(tier_errors)}",
                code="metadata_fetch_failed",
            ) from oe_exc

    if save_cache:
        atomic_write_text(meta_path, json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
    return meta


def is_live_unfinished(meta: dict[str, Any]) -> bool:
    return bool(meta.get("is_live")) or meta.get("live_status") in {"is_live", "is_upcoming"}


def _build_note_document(
    *,
    video_id: str,
    normalized_url: str,
    meta: dict[str, Any],
    engine: str,
    model: str,
    body: str,
) -> str:
    title = str(meta.get("title") or video_id).replace('"', "'")
    channel = str(meta.get("channel") or "").replace('"', "'")
    channel_id = str(meta.get("channel_id") or "")
    duration_str = str(meta.get("duration_string") or "")
    upload_date = str(meta.get("upload_date") or "")
    frontmatter = "\n".join(
        [
            "---",
            f'video_id: "{video_id}"',
            f'url: "{normalized_url}"',
            f'title: "{title}"',
            f'channel: "{channel}"',
            f'channel_id: "{channel_id}"',
            f'upload_date: "{upload_date}"',
            f'duration: "{duration_str}"',
            f'engine: "{engine}"',
            f'model: "{model}"',
            f'analyzed_at: "{utc_now_iso()}"',
            "---",
            "",
        ]
    )
    clean_body = body.strip()
    if not clean_body.startswith("#"):
        heading = f"# {meta.get('title') or video_id}\n\n"
    else:
        heading = ""
    return frontmatter + heading + clean_body + "\n"


def _gemini_generate_video_part(
    client: Any,
    types: Any,
    *,
    model: str,
    normalized_url: str,
    prompt: str,
    fps: float,
    high_res: bool,
    start_sec: int | None = None,
    end_sec: int | None = None,
) -> str:
    video_meta_kwargs: dict[str, Any] = {"fps": fps}
    if start_sec is not None:
        video_meta_kwargs["start_offset"] = f"{start_sec}s"
    if end_sec is not None:
        video_meta_kwargs["end_offset"] = f"{end_sec}s"

    resolution = (
        types.MediaResolution.MEDIA_RESOLUTION_HIGH
        if high_res
        else types.MediaResolution.MEDIA_RESOLUTION_LOW
    )
    part = types.Part(
        file_data=types.FileData(file_uri=normalized_url),
        video_metadata=types.VideoMetadata(**video_meta_kwargs),
    )
    response = client.models.generate_content(
        model=model,
        contents=types.Content(parts=[part, types.Part(text=prompt)]),
        config=types.GenerateContentConfig(media_resolution=resolution),
    )
    text = getattr(response, "text", None)
    if not text:
        raise CliError("Gemini returned an empty response for video analysis.", code="gemini_empty_response")
    return text.strip()


def digest_video(
    url_or_id: str,
    *,
    model: str | None = None,
    fps: float | None = None,
    chunk_min: int | None = None,
    high_res: bool = False,
    focus: str | None = None,
    save_note: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """Analyze a YouTube video or ended live replay using Gemini API native URL support."""
    video_id, norm_url = normalize_youtube_url(url_or_id)
    note_path = get_notes_dir() / f"{video_id}.md"

    if not force and save_note and note_path.is_file():
        return {
            "ok": True,
            "status": "cached",
            "video_id": video_id,
            "normalized_url": norm_url,
            "note_path": str(note_path),
            "note": note_path.read_text(encoding="utf-8"),
        }

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise CliError(
            "GEMINI_API_KEY is not configured. Save a free Google AI Studio key via `yt-agent set-secret GEMINI_API_KEY`, "
            "or use zero-key Engine B via `yt-agent extract`.",
            code="missing_gemini_api_key",
        )
    genai, types = _import_genai()

    cfg = load_config()
    eff_model = model or cfg.get("gemini_model") or "gemini-2.5-flash"
    eff_fps = fps if fps is not None else float(cfg.get("default_fps") or 0.25)
    eff_chunk_min = chunk_min if chunk_min is not None else int(cfg.get("chunk_minutes") or 45)

    meta = fetch_video_metadata(norm_url, refresh=force, save_cache=save_note)
    if is_live_unfinished(meta):
        return {
            "ok": False,
            "status": "live_not_finished",
            "video_id": video_id,
            "normalized_url": norm_url,
            "live_status": meta.get("live_status"),
            "title": meta.get("title"),
            "message": "Video is currently live or upcoming; Gemini API only supports finished and transcoded replays.",
        }

    context_header = (
        f"视频元数据参考：\n"
        f"- 标题：{meta.get('title') or '未知'}\n"
        f"- 频道：{meta.get('channel') or '未知'}\n"
        f"- 时长：{meta.get('duration_string') or '未知'}\n"
    )
    if meta.get("description"):
        desc_snippet = str(meta["description"])[:1200]
        context_header += f"- 简介节选：\n{desc_snippet}\n"
    if focus:
        context_header += f"\n用户重点关注方向：{focus}\n"

    client = genai.Client(api_key=api_key)
    duration = meta.get("duration")
    chunk_sec = max(5, eff_chunk_min) * 60

    if not duration or duration <= chunk_sec:
        prompt = f"{context_header}\n\n{DIGEST_PROMPT_TEMPLATE}"
        body = _gemini_generate_video_part(
            client,
            types,
            model=eff_model,
            normalized_url=norm_url,
            prompt=prompt,
            fps=eff_fps,
            high_res=high_res,
        )
        chunks_used = 1
    else:
        overlap = 30
        ranges: list[tuple[int, int]] = []
        start = 0
        while start < duration:
            end = min(int(duration), start + chunk_sec)
            ranges.append((start, end))
            if end >= duration:
                break
            start = max(start + 1, end - overlap)

        chunk_notes: list[str] = []
        for idx, (s_sec, e_sec) in enumerate(ranges, 1):
            c_prompt = (
                f"{context_header}\n"
                f"这是完整视频的第 {idx}/{len(ranges)} 个分片，时间范围为 "
                f"{format_timestamp(s_sec)} - {format_timestamp(e_sec)}。\n"
                f"请严格按原视频真实时间轴标注 `[MM:SS]` 或 `[HH:MM:SS]`，"
                f"详细提取该时间段内主播口播要点与画面关键数据/图表信息。"
            )
            part_text = _gemini_generate_video_part(
                client,
                types,
                model=eff_model,
                normalized_url=norm_url,
                prompt=c_prompt,
                fps=eff_fps,
                high_res=high_res,
                start_sec=s_sec,
                end_sec=e_sec,
            )
            chunk_notes.append(f"### 分片 {idx} ({format_timestamp(s_sec)} - {format_timestamp(e_sec)})\n{part_text}")

        merge_prompt = (
            f"{context_header}\n以下是同一视频各时间分片的详细分析笔记，请合并去重，"
            f"按要求整理成一份完整、连贯的最终分析笔记：\n\n{DIGEST_PROMPT_TEMPLATE}\n\n"
            + "\n\n---\n\n".join(chunk_notes)
        )
        merged = client.models.generate_content(model=eff_model, contents=merge_prompt)
        body = (getattr(merged, "text", None) or "\n\n".join(chunk_notes)).strip()
        chunks_used = len(ranges)

    full_doc = _build_note_document(
        video_id=video_id,
        normalized_url=norm_url,
        meta=meta,
        engine="gemini",
        model=eff_model,
        body=body,
    )
    if save_note:
        atomic_write_text(note_path, full_doc)

    return {
        "ok": True,
        "status": "digested",
        "video_id": video_id,
        "normalized_url": norm_url,
        "title": meta.get("title"),
        "channel": meta.get("channel"),
        "metadata_source": meta.get("source"),
        "model": eff_model,
        "chunks_used": chunks_used,
        "note_path": str(note_path) if save_note else None,
        "note": full_doc,
    }


def clip_video(
    url_or_id: str,
    *,
    start: str,
    end: str,
    question: str,
    fps: float = 1.0,
    high_res: bool = True,
    model: str | None = None,
) -> dict[str, Any]:
    """Inspect a specific timestamp window in detail using Gemini API."""
    video_id, norm_url = normalize_youtube_url(url_or_id)
    start_sec = parse_timestamp(start)
    end_sec = parse_timestamp(end)
    if end_sec <= start_sec:
        raise CliError(f"--end ({end}) must be strictly greater than --start ({start}).", code="invalid_range")

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise CliError(
            "GEMINI_API_KEY is not configured. Use `yt-agent set-secret GEMINI_API_KEY`, or use `yt-agent frames` for zero-key inspection.",
            code="missing_gemini_api_key",
        )
    genai, types = _import_genai()
    cfg = load_config()
    eff_model = model or cfg.get("gemini_model") or "gemini-2.5-flash"

    prompt = (
        f"请重点观察视频片段 [{format_timestamp(start_sec)} - {format_timestamp(end_sec)}] 的画面与语音细节，"
        f"准确读出屏幕上可见的关键数字、价格区间、文字或图表线条，并回答以下问题：\n\n{question}"
    )
    client = genai.Client(api_key=api_key)
    answer = _gemini_generate_video_part(
        client,
        types,
        model=eff_model,
        normalized_url=norm_url,
        prompt=prompt,
        fps=fps,
        high_res=high_res,
        start_sec=start_sec,
        end_sec=end_sec,
    )
    return {
        "ok": True,
        "video_id": video_id,
        "normalized_url": norm_url,
        "start_sec": start_sec,
        "end_sec": end_sec,
        "fps": fps,
        "high_res": high_res,
        "model": eff_model,
        "answer": answer,
    }


def _find_best_subtitle_file(cache_dir: Path, video_id: str, langs: list[str]) -> Path | None:
    candidates = sorted(
        list(cache_dir.glob(f"{video_id}*.vtt")) + list(cache_dir.glob(f"{video_id}*.srt"))
    )
    if not candidates:
        return None
    for lang in langs:
        for c in candidates:
            if f".{lang}." in c.name:
                return c
    return candidates[0]


def _transcribe_audio_with_whisper(audio_path: Path, cache_dir: Path) -> str:
    mlx_bin = shutil.which("mlx_whisper")
    if mlx_bin:
        out_dir = cache_dir / "whisper_out"
        out_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [mlx_bin, str(audio_path), "--output-format", "vtt", "--output-dir", str(out_dir)],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            vtts = list(out_dir.glob("*.vtt"))
            if vtts:
                return parse_vtt_to_transcript(vtts[0].read_text(encoding="utf-8", errors="replace"))

    whisper_bin = shutil.which("whisper")
    if whisper_bin:
        out_dir = cache_dir / "whisper_out"
        out_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [whisper_bin, str(audio_path), "--output_format", "vtt", "--output_dir", str(out_dir)],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            vtts = list(out_dir.glob("*.vtt"))
            if vtts:
                return parse_vtt_to_transcript(vtts[0].read_text(encoding="utf-8", errors="replace"))

    if _package_importable("faster_whisper"):
        from faster_whisper import WhisperModel  # type: ignore

        model = WhisperModel("small", compute_type="int8")
        segments, _ = model.transcribe(str(audio_path))
        return "\n".join(f"[{format_timestamp(seg.start)}] {seg.text.strip()}" for seg in segments if seg.text.strip())

    raise CliError(
        "No local Whisper transcriber found (`mlx_whisper`, `whisper`, or `faster_whisper`).",
        code="missing_whisper",
    )


def _extract_single_frame(
    stream_url: str,
    timestamp_sec: int,
    out_path: Path,
    *,
    norm_url: str,
    cfg: dict[str, Any],
    cookies_from_browser: str | None = None,
) -> bool:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise CliError("ffmpeg is required for frame extraction. Install via `brew install ffmpeg`.", code="missing_ffmpeg")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-loglevel",
            "error",
            "-ss",
            str(timestamp_sec),
            "-i",
            stream_url,
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(out_path),
        ],
        capture_output=True,
        text=True,
        timeout=45,
    )
    if proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0:
        return True

    # Fallback: download a narrow 4-second clip via yt-dlp --download-sections and extract frame
    yt_dlp = _import_yt_dlp()
    with tempfile.TemporaryDirectory() as tmpdir:
        start_w = max(0, timestamp_sec - 2)
        end_w = timestamp_sec + 2
        opts = _yt_dlp_base_opts(cfg, cookies_from_browser=cookies_from_browser)
        opts.update(
            {
                "format": "bestvideo[height<=1080][ext=mp4]/bestvideo[height<=1080]/best[height<=1080]/best",
                "outtmpl": str(Path(tmpdir) / "seg.%(ext)s"),
                "download_ranges": yt_dlp.utils.download_range_func(None, [(start_w, end_w)]),
                "force_keyframes_at_cuts": True,
            }
        )
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([norm_url])
        segs = list(Path(tmpdir).glob("seg.*"))
        if not segs:
            return False
        offset = max(0, timestamp_sec - start_w)
        proc2 = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-loglevel",
                "error",
                "-ss",
                str(offset),
                "-i",
                str(segs[0]),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(out_path),
            ],
            capture_output=True,
            text=True,
            timeout=45,
        )
        return proc2.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0


def _resolve_video_stream_url(
    norm_url: str,
    *,
    height: int = 1080,
    cfg: dict[str, Any],
    cookies_from_browser: str | None = None,
) -> str:
    yt_dlp = _import_yt_dlp()
    opts = _yt_dlp_base_opts(cfg, cookies_from_browser=cookies_from_browser)
    opts.update(
        {
            "skip_download": True,
            "format": f"bestvideo[height<={height}][ext=mp4]/bestvideo[height<={height}]/best[height<={height}]/best",
        }
    )
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(norm_url, download=False)
    stream_url = info.get("url")
    if not stream_url and isinstance(info.get("requested_formats"), list) and info["requested_formats"]:
        stream_url = info["requested_formats"][0].get("url")
    if not stream_url:
        raise CliError(f"Could not resolve playable video stream URL for {norm_url}.", code="stream_url_not_found")
    return str(stream_url)


def extract_local_assets(
    url_or_id: str,
    *,
    langs: list[str] | None = None,
    transcribe_if_missing: bool = False,
    frames_interval: int = 0,
    max_frames: int = 12,
    cookies_from_browser: str | None = None,
) -> dict[str, Any]:
    """Engine B: extract metadata, clean subtitles/ASR transcript, and optional periodic frames."""
    video_id, norm_url = normalize_youtube_url(url_or_id)
    cfg = load_config()
    eff_langs = langs or cfg.get("lang_priority") or DEFAULT_CONFIG["lang_priority"]

    meta = fetch_video_metadata(norm_url, save_cache=True, cookies_from_browser=cookies_from_browser)
    meta_path = get_notes_dir() / f"{video_id}.meta.json"
    if is_live_unfinished(meta):
        return {
            "ok": False,
            "status": "live_not_finished",
            "video_id": video_id,
            "normalized_url": norm_url,
            "meta_path": str(meta_path),
            "message": "Video is currently live or upcoming; wait until the replay finishes.",
        }
    if meta.get("yt_dlp_blocked") and not (cookies_from_browser or cfg.get("cookies_from_browser")):
        raise _bot_check_cli_error(meta)

    yt_dlp = _import_yt_dlp()
    cache_dir = get_cache_dir() / video_id
    cache_dir.mkdir(parents=True, exist_ok=True)

    sub_opts = _yt_dlp_base_opts(cfg, cookies_from_browser=cookies_from_browser)
    sub_opts.update(
        {
            "skip_download": True,
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": eff_langs,
            "subtitlesformat": "vtt/srt/best",
            "outtmpl": str(cache_dir / "%(id)s.%(ext)s"),
        }
    )
    try:
        with yt_dlp.YoutubeDL(sub_opts) as ydl:
            ydl.download([norm_url])
    except Exception as exc:
        if _is_bot_check_error(exc):
            raise _bot_check_cli_error(meta) from exc
        raise CliError(f"Failed to download subtitles for {norm_url}: {exc}", code="subtitle_download_failed") from exc

    sub_file = _find_best_subtitle_file(cache_dir, video_id, eff_langs)
    transcript_path = cache_dir / "transcript.txt"
    transcript_text = ""
    transcript_source = "none"

    if sub_file and sub_file.is_file():
        raw_sub = sub_file.read_text(encoding="utf-8", errors="replace")
        transcript_text = parse_vtt_to_transcript(raw_sub)
        transcript_source = "subtitles"
    elif transcribe_if_missing:
        audio_opts = _yt_dlp_base_opts(cfg, cookies_from_browser=cookies_from_browser)
        audio_opts.update(
            {
                "format": "bestaudio/best",
                "outtmpl": str(cache_dir / "audio.%(ext)s"),
            }
        )
        try:
            with yt_dlp.YoutubeDL(audio_opts) as ydl:
                ydl.download([norm_url])
        except Exception as exc:
            if _is_bot_check_error(exc):
                raise _bot_check_cli_error(meta) from exc
            raise CliError(f"Failed to download audio stream for {norm_url}: {exc}", code="audio_download_failed") from exc
        audio_files = sorted(cache_dir.glob("audio.*"))
        if not audio_files:
            raise CliError("Failed to download audio stream for local transcription.", code="audio_download_failed")
        transcript_text = _transcribe_audio_with_whisper(audio_files[0], cache_dir)
        transcript_source = "whisper"

    if transcript_text:
        atomic_write_text(transcript_path, transcript_text + "\n")

    frames_saved: list[str] = []
    if frames_interval > 0:
        duration = int(meta.get("duration") or 0)
        if duration > 0 and max_frames > 0:
            try:
                stream_url = _resolve_video_stream_url(
                    norm_url, height=720, cfg=cfg, cookies_from_browser=cookies_from_browser
                )
            except Exception as exc:
                if _is_bot_check_error(exc):
                    raise _bot_check_cli_error(meta) from exc
                raise
            frames_dir = cache_dir / "frames"
            ts = 0
            count = 0
            while ts < duration and count < max_frames:
                out_jpg = frames_dir / f"frame_{ts:05d}.jpg"
                try:
                    if _extract_single_frame(
                        stream_url, ts, out_jpg, norm_url=norm_url, cfg=cfg, cookies_from_browser=cookies_from_browser
                    ):
                        frames_saved.append(str(out_jpg))
                except Exception as exc:
                    if _is_bot_check_error(exc):
                        raise _bot_check_cli_error(meta) from exc
                    raise
                ts += frames_interval
                count += 1

    return {
        "ok": True,
        "status": "extracted",
        "video_id": video_id,
        "normalized_url": norm_url,
        "title": meta.get("title"),
        "duration": meta.get("duration"),
        "meta_path": str(meta_path),
        "transcript_path": str(transcript_path) if transcript_text else None,
        "transcript_source": transcript_source,
        "transcript_chars": len(transcript_text),
        "frames": frames_saved,
        "note_target_path": str(get_notes_dir() / f"{video_id}.md"),
    }


def extract_frames_at_timestamps(
    url_or_id: str,
    *,
    timestamps: list[str],
    height: int = 1080,
    cookies_from_browser: str | None = None,
) -> dict[str, Any]:
    """Extract high-resolution JPEG frames at specific timestamps for host-agent Vision inspection."""
    video_id, norm_url = normalize_youtube_url(url_or_id)
    secs = [parse_timestamp(t) for t in timestamps]
    if not secs:
        raise CliError("At least one timestamp is required.", code="invalid_timestamp")

    cfg = load_config()
    try:
        stream_url = _resolve_video_stream_url(
            norm_url, height=height, cfg=cfg, cookies_from_browser=cookies_from_browser
        )
    except Exception as exc:
        if _is_bot_check_error(exc):
            raise _bot_check_cli_error() from exc
        raise CliError(f"Failed to resolve stream URL for frames: {exc}", code="stream_url_not_found") from exc

    frames_dir = get_cache_dir() / video_id / "frames"
    results: list[dict[str, Any]] = []
    for sec in secs:
        out_jpg = frames_dir / f"hd_{sec:05d}.jpg"
        try:
            ok = _extract_single_frame(
                stream_url, sec, out_jpg, norm_url=norm_url, cfg=cfg, cookies_from_browser=cookies_from_browser
            )
        except Exception as exc:
            if _is_bot_check_error(exc):
                raise _bot_check_cli_error() from exc
            raise
        results.append(
            {
                "timestamp_sec": sec,
                "timestamp": format_timestamp(sec),
                "ok": ok,
                "path": str(out_jpg) if ok else None,
            }
        )
    return {
        "ok": any(r["ok"] for r in results),
        "video_id": video_id,
        "normalized_url": norm_url,
        "height": height,
        "frames": results,
    }


def _parse_frontmatter(md_text: str) -> dict[str, str]:
    if not md_text.startswith("---\n"):
        return {}
    end_idx = md_text.find("\n---\n", 4)
    if end_idx == -1:
        return {}
    block = md_text[4:end_idx]
    parsed: dict[str, str] = {}
    for line in block.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        parsed[k.strip()] = v.strip().strip('"').strip("'")
    return parsed


def resolve_note_id(id_or_url: str) -> str:
    candidate = (id_or_url or "").strip()
    if VIDEO_ID_PATTERN.match(candidate):
        return candidate
    return extract_video_id(candidate)


def cmd_notes_list() -> list[dict[str, Any]]:
    notes_dir = get_notes_dir()
    if not notes_dir.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for md_file in sorted(notes_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
        text = md_file.read_text(encoding="utf-8", errors="replace")
        fm = _parse_frontmatter(text)
        st = md_file.stat()
        items.append(
            {
                "video_id": fm.get("video_id") or md_file.stem,
                "title": fm.get("title") or md_file.stem,
                "channel": fm.get("channel") or "",
                "engine": fm.get("engine") or "",
                "analyzed_at": fm.get("analyzed_at") or "",
                "duration": fm.get("duration") or "",
                "path": str(md_file),
                "size_bytes": st.st_size,
            }
        )
    return items


def cmd_notes_save(id_or_url: str, *, file_path: str | None = None, content: str | None = None) -> dict[str, Any]:
    video_id = resolve_note_id(id_or_url)
    if file_path:
        body = Path(file_path).expanduser().read_text(encoding="utf-8")
    elif content is not None:
        body = content
    else:
        raise CliError("Provide --file or --stdin with note content.", code="missing_note_content")
    if not body.strip():
        raise CliError("Note content cannot be empty.", code="empty_note")

    note_path = get_notes_dir() / f"{video_id}.md"
    if not body.lstrip().startswith("---\n"):
        meta_path = get_notes_dir() / f"{video_id}.meta.json"
        meta: dict[str, Any] = {}
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                meta = {}
        body = _build_note_document(
            video_id=video_id,
            normalized_url=f"https://www.youtube.com/watch?v={video_id}",
            meta=meta,
            engine="local",
            model="host-agent",
            body=body,
        )
    atomic_write_text(note_path, body)
    return {"ok": True, "video_id": video_id, "path": str(note_path), "size_bytes": len(body.encode("utf-8"))}


def resolve_channel_id(target: str) -> tuple[str, str]:
    """Resolve channel URL, @handle, video URL, or UC... ID into (channel_id, channel_name)."""
    raw = (target or "").strip()
    if not raw:
        raise CliError("Channel URL, @handle, or ID cannot be empty.", code="invalid_channel")
    if CHANNEL_ID_PATTERN.match(raw):
        return raw, ""

    m_chan = re.search(r"youtube\.com/channel/(UC[a-zA-Z0-9_-]{22})", raw)
    if m_chan:
        return m_chan.group(1), ""

    # If it looks like a video URL, check video metadata first (supports yt-dlp, YouTube API v3, or oEmbed channel_url)
    fallback_name = ""
    try:
        vid = extract_video_id(raw)
        meta = fetch_video_metadata(vid, save_cache=False)
        cid = str(meta.get("channel_id") or "")
        if CHANNEL_ID_PATTERN.match(cid):
            return cid, str(meta.get("channel") or "")
        fallback_name = str(meta.get("channel") or "")
        channel_url = str(meta.get("channel_url") or "")
        if channel_url:
            m_embed_chan = re.search(r"youtube\.com/channel/(UC[a-zA-Z0-9_-]{22})", channel_url)
            if m_embed_chan:
                return m_embed_chan.group(1), fallback_name
            raw = channel_url
    except CliError as exc:
        if exc.code not in {"invalid_url", "missing_yt_dlp", "metadata_fetch_failed"}:
            raise

    if raw.startswith("@"):
        url = f"https://www.youtube.com/{raw}"
    elif "://" not in raw:
        url = f"https://www.youtube.com/@{raw.lstrip('@')}"
    else:
        url = raw

    cfg = load_config()
    proxy = get_effective_proxy(cfg)
    try:
        html_text = http_get_text(url, timeout=20, proxy=proxy)
        for pat in (
            r'"channelId"\s*:\s*"(UC[a-zA-Z0-9_-]{22})"',
            r'"externalId"\s*:\s*"(UC[a-zA-Z0-9_-]{22})"',
            r'youtube\.com/channel/(UC[a-zA-Z0-9_-]{22})',
        ):
            m = re.search(pat, html_text)
            if m:
                cid = m.group(1)
                title_m = re.search(r'<meta\s+property="og:title"\s+content="([^"]+)"', html_text)
                cname = html.unescape(title_m.group(1)) if title_m else fallback_name
                return cid, (cname or fallback_name)
    except Exception:
        pass

    # Fallback via yt-dlp flat extraction
    yt_dlp = _import_yt_dlp()
    opts = _yt_dlp_base_opts(cfg)
    opts.update({"skip_download": True, "extract_flat": True, "playlist_items": "1"})
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    cid = str(info.get("channel_id") or info.get("uploader_id") or "")
    if not CHANNEL_ID_PATTERN.match(cid):
        raise CliError(f"Could not resolve UC... channel ID from '{target}'.", code="channel_not_found")
    return cid, str(info.get("channel") or info.get("uploader") or "")


def watch_add(
    target: str,
    *,
    name: str | None = None,
    filter_mode: str = "all",
    analyze_latest: int = 0,
) -> dict[str, Any]:
    cid, resolved_name = resolve_channel_id(target)
    rss_url = build_rss_url(cid, filter_mode)
    feed = parse_rss_feed(http_get_text(rss_url, timeout=20))
    entries = feed["entries"]
    channel_name = (name or resolved_name or feed["channel_title"] or cid).strip()

    keep_unseen = max(0, analyze_latest)
    seen_ids = [e["video_id"] for e in entries[keep_unseen:]]

    subs = load_subscriptions()
    channels: list[dict[str, Any]] = subs["channels"]
    existing = next((c for c in channels if c.get("channel_id") == cid and c.get("filter", "all") == filter_mode), None)
    record = {
        "channel_id": cid,
        "name": channel_name,
        "filter": filter_mode,
        "rss_url": rss_url,
        "added_at": existing.get("added_at") if existing else utc_now_iso(),
        "last_polled_at": utc_now_iso(),
        "seen_ids": list(dict.fromkeys((existing.get("seen_ids", []) if existing else []) + seen_ids)),
    }
    if existing:
        channels[channels.index(existing)] = record
    else:
        channels.append(record)
    save_subscriptions(subs)

    return {
        "ok": True,
        "channel_id": cid,
        "name": channel_name,
        "filter": filter_mode,
        "rss_url": rss_url,
        "feed_entries_count": len(entries),
        "seeded_seen_count": len(seen_ids),
        "queued_latest_count": min(keep_unseen, len(entries)),
    }


def watch_remove(target: str) -> dict[str, Any]:
    subs = load_subscriptions()
    needle = target.strip().lower()
    before = len(subs["channels"])
    kept: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    for ch in subs["channels"]:
        if ch.get("channel_id", "").lower() == needle or ch.get("name", "").lower() == needle:
            removed.append(ch)
        else:
            kept.append(ch)
    if len(kept) == before:
        raise CliError(f"No subscription matched '{target}'.", code="subscription_not_found")
    subs["channels"] = kept
    save_subscriptions(subs)
    return {"ok": True, "removed": removed}


def watch_mark_seen(video_id_or_url: str, *, channel_id: str | None = None) -> dict[str, Any]:
    vid = resolve_note_id(video_id_or_url)
    subs = load_subscriptions()
    removed_pending = subs["pending_live"].pop(vid, None)
    target_cid = channel_id or (removed_pending.get("channel_id") if isinstance(removed_pending, dict) else None)
    updated_channels: list[str] = []
    for ch in subs["channels"]:
        if target_cid and ch.get("channel_id") != target_cid:
            continue
        seen = ch.setdefault("seen_ids", [])
        if vid not in seen:
            seen.append(vid)
            # Cap seen_ids length to keep subscriptions.json trim while retaining latest 200
            if len(seen) > 200:
                ch["seen_ids"] = seen[-200:]
            updated_channels.append(ch["channel_id"])
    save_subscriptions(subs)
    return {
        "ok": True,
        "video_id": vid,
        "removed_from_pending_live": bool(removed_pending),
        "updated_channels": updated_channels,
    }


def watch_queue_live(url_or_id: str, *, channel_id: str | None = None) -> dict[str, Any]:
    vid, norm_url = normalize_youtube_url(url_or_id)
    meta = fetch_video_metadata(norm_url, save_cache=False)
    subs = load_subscriptions()
    subs["pending_live"][vid] = {
        "video_id": vid,
        "url": norm_url,
        "title": meta.get("title") or vid,
        "channel_id": channel_id or meta.get("channel_id") or "",
        "channel": meta.get("channel") or "",
        "live_status": meta.get("live_status") or "is_live",
        "detected_at": utc_now_iso(),
        "last_checked_at": utc_now_iso(),
    }
    save_subscriptions(subs)
    return {"ok": True, "queued": subs["pending_live"][vid]}


def _default_rss_fetcher(rss_url: str) -> dict[str, Any]:
    return parse_rss_feed(http_get_text(rss_url, timeout=20))


def _default_status_checker(url: str) -> dict[str, Any]:
    return fetch_video_metadata(url, refresh=True, save_cache=False)


def poll_subscriptions(
    *,
    auto_digest: bool = False,
    notify: bool = False,
    max_new: int = 5,
    rss_fetcher: Callable[[str], dict[str, Any]] | None = None,
    status_checker: Callable[[str], dict[str, Any]] | None = None,
    digester: Callable[[str], dict[str, Any]] | None = None,
    notifier: Callable[[str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Poll subscribed RSS feeds, enforce live-stream replay guard, and optionally digest/notify."""
    fetch_rss = rss_fetcher or _default_rss_fetcher
    check_status = status_checker or _default_status_checker
    run_digest_fn = digester or (lambda u: digest_video(u, save_note=True))
    send_notify_fn = notifier or (lambda t, b: send_notification(title=t, body=b))

    subs = load_subscriptions()
    pending_live: dict[str, dict[str, Any]] = subs["pending_live"]
    channels: list[dict[str, Any]] = subs["channels"]

    new_ready: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    seen_in_this_poll: set[str] = set()

    # 1. Re-check previously deferred pending_live items
    for vid, item in list(pending_live.items()):
        url = item.get("url") or f"https://www.youtube.com/watch?v={vid}"
        try:
            meta = check_status(url)
            if is_live_unfinished(meta):
                item["live_status"] = meta.get("live_status") or "is_live"
                item["last_checked_at"] = utc_now_iso()
            else:
                ready_item = {
                    "video_id": vid,
                    "url": url,
                    "title": meta.get("title") or item.get("title") or vid,
                    "channel": meta.get("channel") or item.get("channel") or "",
                    "channel_id": item.get("channel_id") or meta.get("channel_id") or "",
                    "published": item.get("published") or "",
                    "live_status": meta.get("live_status") or "was_live",
                    "from_pending_live": True,
                }
                new_ready.append(ready_item)
                seen_in_this_poll.add(vid)
        except Exception as exc:
            errors.append({"scope": f"pending_live:{vid}", "error": str(exc)})

    # 2. Poll each channel RSS feed
    for ch in channels:
        cid = ch.get("channel_id", "")
        rss_url = ch.get("rss_url") or build_rss_url(cid, ch.get("filter", "all"))
        seen_set = set(ch.get("seen_ids", []))
        try:
            feed = fetch_rss(rss_url)
            ch["last_polled_at"] = utc_now_iso()
            for entry in feed.get("entries", []):
                vid = entry["video_id"]
                if vid in seen_set or vid in pending_live or vid in seen_in_this_poll:
                    continue
                if len(new_ready) >= max_new:
                    break
                try:
                    meta = check_status(entry["url"])
                except Exception as exc:
                    errors.append({"scope": f"status:{vid}", "error": str(exc)})
                    continue

                if is_live_unfinished(meta):
                    pending_live[vid] = {
                        "video_id": vid,
                        "url": entry["url"],
                        "title": meta.get("title") or entry.get("title") or vid,
                        "channel_id": cid,
                        "channel": meta.get("channel") or ch.get("name") or entry.get("author") or "",
                        "published": entry.get("published") or "",
                        "live_status": meta.get("live_status") or "is_live",
                        "detected_at": utc_now_iso(),
                        "last_checked_at": utc_now_iso(),
                    }
                else:
                    new_ready.append(
                        {
                            "video_id": vid,
                            "url": entry["url"],
                            "title": meta.get("title") or entry.get("title") or vid,
                            "channel": meta.get("channel") or ch.get("name") or entry.get("author") or "",
                            "channel_id": cid,
                            "published": entry.get("published") or "",
                            "live_status": meta.get("live_status") or "not_live",
                            "from_pending_live": False,
                        }
                    )
                    seen_in_this_poll.add(vid)
        except Exception as exc:
            errors.append({"scope": f"channel:{cid}", "error": str(exc)})

    save_subscriptions(subs)

    digested: list[dict[str, Any]] = []
    notified: list[dict[str, Any]] = []

    if auto_digest and new_ready:
        for item in new_ready[:max_new]:
            vid = item["video_id"]
            try:
                res = run_digest_fn(item["url"])
                if res.get("ok"):
                    watch_mark_seen(vid, channel_id=item.get("channel_id"))
                    digested.append(
                        {
                            "video_id": vid,
                            "title": item["title"],
                            "note_path": res.get("note_path"),
                            "status": res.get("status"),
                        }
                    )
                    if notify:
                        note_preview = str(res.get("note") or "")[:2500]
                        title = f"[YouTube 新片精读] {item.get('channel')}: {item.get('title')}"
                        body = f"链接: {item['url']}\n笔记路径: {res.get('note_path')}\n\n{note_preview}"
                        notified.append(send_notify_fn(title, body))
                else:
                    errors.append({"scope": f"digest:{vid}", "error": str(res.get("message") or res)})
            except Exception as exc:
                errors.append({"scope": f"digest:{vid}", "error": str(exc)})
    elif notify and new_ready:
        lines = [f"- [{it.get('channel')}] {it.get('title')} ({it['url']})" for it in new_ready]
        title = f"[YouTube 更新提醒] 发现 {len(new_ready)} 个新视频"
        body = "\n".join(lines)
        try:
            notified.append(send_notify_fn(title, body))
        except Exception as exc:
            errors.append({"scope": "notify", "error": str(exc)})

    latest_subs = load_subscriptions()
    return {
        "ok": True,
        "polled_channels": len(channels),
        "new_ready": new_ready,
        "pending_live": list(latest_subs["pending_live"].values()),
        "digested": digested,
        "notified": notified,
        "errors": errors,
    }


def send_notification(
    *,
    title: str,
    body: str,
    notify_type: str | None = None,
) -> dict[str, Any]:
    """Send a notification across supported local & webhook channels."""
    cfg = load_config()
    notify_cfg = cfg.get("notify") if isinstance(cfg.get("notify"), dict) else {}
    ntype = (notify_type or notify_cfg.get("type") or "stdout").strip().lower()
    full_text = f"{title}\n\n{body}".strip() if title else body

    if ntype == "stdout":
        print(full_text)
        return {"ok": True, "type": "stdout"}

    if ntype == "macos":
        osa = shutil.which("osascript")
        if not osa:
            raise CliError("osascript not found (macOS notifications require macOS).", code="missing_osascript")
        short_body = body.replace("\n", " ")[:240]
        script = "on run argv\n  display notification (item 2 of argv) with title (item 1 of argv)\nend run\n"
        proc = subprocess.run([osa, "-e", script, title[:120], short_body], capture_output=True, text=True)
        if proc.returncode != 0:
            raise CliError(f"osascript failed: {proc.stderr}", code="notify_failed")
        return {"ok": True, "type": "macos"}

    if ntype == "fyim":
        fyim_bin = shutil.which("fyim")
        if not fyim_bin:
            raise CliError("fyim CLI not found in PATH.", code="missing_fyim")
        cmd = [fyim_bin, "send"]
        room = notify_cfg.get("room")
        if room:
            cmd.extend(["--room", str(room)])
        else:
            cmd.append("--owner")
        cmd.append("--stdin")
        proc = subprocess.run(cmd, input=full_text, capture_output=True, text=True)
        if proc.returncode != 0:
            raise CliError(f"fyim send failed: {proc.stderr or proc.stdout}", code="notify_failed")
        return {"ok": True, "type": "fyim", "stdout": proc.stdout.strip()}

    if ntype in {"feishu", "dingtalk", "wecom", "slack", "discord", "webhook"}:
        webhook_url = os.environ.get("NOTIFY_WEBHOOK_URL") or str(notify_cfg.get("webhook_url") or "")
        if not webhook_url:
            raise CliError(
                f"Webhook URL missing for '{ntype}'. Set via `yt-agent set-secret NOTIFY_WEBHOOK_URL`.",
                code="missing_webhook_url",
            )
        if ntype == "feishu":
            payload: dict[str, Any] = {"msg_type": "text", "content": {"text": full_text}}
        elif ntype in {"dingtalk", "wecom"}:
            payload = {"msgtype": "text", "text": {"content": full_text}}
        elif ntype == "slack":
            payload = {"text": full_text}
        elif ntype == "discord":
            payload = {"content": full_text[:1950]}
        else:
            payload = {"title": title, "body": body}
        status, resp_body = http_post_json(webhook_url, payload, proxy=get_effective_proxy(cfg))
        return {"ok": 200 <= status < 300, "type": ntype, "status": status, "response": resp_body[:300]}

    if ntype == "telegram":
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.environ.get("TELEGRAM_CHAT_ID") or str(notify_cfg.get("chat_id") or "")
        if not token or not chat_id:
            raise CliError(
                "Telegram requires TELEGRAM_BOT_TOKEN (via `set-secret`) and chat_id (`config set notify.chat_id ...`).",
                code="missing_telegram_config",
            )
        tg_url = f"https://api.telegram.org/bot{token}/sendMessage"
        status, resp_body = http_post_json(
            tg_url,
            {"chat_id": chat_id, "text": full_text[:4000]},
            proxy=get_effective_proxy(cfg),
        )
        return {"ok": 200 <= status < 300, "type": "telegram", "status": status, "response": resp_body[:300]}

    if ntype == "command":
        custom_cmd = str(notify_cfg.get("command") or "").strip()
        if not custom_cmd:
            raise CliError("Set `notify.command` in config.json for command notifications.", code="missing_notify_command")
        env = dict(os.environ)
        env["YT_NOTIFY_TITLE"] = title
        env["YT_NOTIFY_BODY"] = body
        proc = subprocess.run(shlex.split(custom_cmd), input=full_text, capture_output=True, text=True, env=env)
        if proc.returncode != 0:
            raise CliError(f"Custom notify command failed: {proc.stderr}", code="notify_failed")
        return {"ok": True, "type": "command"}

    raise CliError(f"Unsupported notification type '{ntype}'.", code="invalid_notify_type")


def _print_output(data: Any, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return
    if isinstance(data, str):
        print(data)
        return
    print(json.dumps(data, indent=2, ensure_ascii=False))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yt-agent",
        description="Cross-agent YouTube video understanding, Q&A, and channel watcher CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_norm = sub.add_parser("normalize", help="Normalize a YouTube URL (including /live/) to canonical watch?v=.")
    p_norm.add_argument("url")
    p_norm.add_argument("--json", action="store_true")

    p_doc = sub.add_parser("doctor", help="Check runtime environment, tools, secrets, and network readiness.")
    p_doc.add_argument("--json", action="store_true")
    p_doc.add_argument("--network", action="store_true", help="Probe YouTube RSS and Gemini API connectivity.")

    p_setup = sub.add_parser("setup", help="Create ~/.yt-agent dirs, default config, and isolated venv.")
    p_setup.add_argument("--no-install", action="store_true", help="Only create directories and config files.")
    p_setup.add_argument("--force", action="store_true", help="Recreate isolated venv and reinstall packages.")
    p_setup.add_argument("--index-url", default=None, help="Optional PyPI index URL (e.g. Tsinghua mirror).")
    p_setup.add_argument("--json", action="store_true")

    p_onboard = sub.add_parser(
        "onboard-complete",
        help="Persist user-chosen engine/cookies/notify settings and mark onboarding complete.",
    )
    p_onboard.add_argument("--engine", required=True, choices=["gemini", "local"])
    p_onboard.add_argument("--cookies-from-browser", default=None)
    p_onboard.add_argument("--notify-type", default=None)
    p_onboard.add_argument("--json", action="store_true")

    p_cfg = sub.add_parser("config", help="View or update non-secret configuration.")
    cfg_sub = p_cfg.add_subparsers(dest="config_cmd", required=True)
    cfg_sub.add_parser("show", help="Print current config.json.")
    p_cfg_set = cfg_sub.add_parser("set", help="Set a dotted config key.")
    p_cfg_set.add_argument("key")
    p_cfg_set.add_argument("value")

    p_sec = sub.add_parser("set-secret", help="Securely store a secret in ~/.config/yt-agent/env (reads stdin).")
    p_sec.add_argument("key_name")

    p_meta = sub.add_parser("meta", help="Fetch YouTube video metadata.")
    p_meta.add_argument("url")
    p_meta.add_argument("--refresh", action="store_true")
    p_meta.add_argument("--cookies-from-browser", default=None)
    p_meta.add_argument("--json", action="store_true")

    p_dig = sub.add_parser("digest", help="Engine A: Summarize and index a video with Gemini API.")
    p_dig.add_argument("url")
    p_dig.add_argument("--model", default=None)
    p_dig.add_argument("--fps", type=float, default=None)
    p_dig.add_argument("--chunk-min", type=int, default=None)
    p_dig.add_argument("--high-res", action="store_true")
    p_dig.add_argument("--focus", default=None)
    p_dig.add_argument("--no-save", action="store_true")
    p_dig.add_argument("--force", action="store_true")
    p_dig.add_argument("--json", action="store_true")

    p_clip = sub.add_parser("clip", help="Engine A: Inspect a specific timestamp window in detail.")
    p_clip.add_argument("url")
    p_clip.add_argument("--start", required=True)
    p_clip.add_argument("--end", required=True)
    p_clip.add_argument("--question", required=True)
    p_clip.add_argument("--fps", type=float, default=1.0)
    p_clip.add_argument("--high-res", action="store_true", default=True)
    p_clip.add_argument("--low-res", action="store_true")
    p_clip.add_argument("--model", default=None)
    p_clip.add_argument("--json", action="store_true")

    p_ext = sub.add_parser("extract", help="Engine B (Zero-Key): Extract transcript and optional periodic frames.")
    p_ext.add_argument("url")
    p_ext.add_argument("--lang", default=None, help="Comma-separated language codes, e.g. zh-Hans,zh,en")
    p_ext.add_argument("--transcribe-if-missing", action="store_true")
    p_ext.add_argument("--frames-interval", type=int, default=0)
    p_ext.add_argument("--max-frames", type=int, default=12)
    p_ext.add_argument("--cookies-from-browser", default=None)
    p_ext.add_argument("--json", action="store_true")

    p_frm = sub.add_parser("frames", help="Engine B (Zero-Key): Extract HD JPEG frames at exact timestamps.")
    p_frm.add_argument("url")
    p_frm.add_argument("--timestamps", required=True, help="Comma-separated timestamps, e.g. 05:10,24:15")
    p_frm.add_argument("--height", type=int, default=1080)
    p_frm.add_argument("--cookies-from-browser", default=None)
    p_frm.add_argument("--json", action="store_true")

    p_notes = sub.add_parser("notes", help="Manage cached structured video notes.")
    notes_sub = p_notes.add_subparsers(dest="notes_cmd", required=True)
    p_nl = notes_sub.add_parser("list")
    p_nl.add_argument("--json", action="store_true")
    p_nr = notes_sub.add_parser("read")
    p_nr.add_argument("target")
    p_np = notes_sub.add_parser("path")
    p_np.add_argument("target")
    p_ns = notes_sub.add_parser("save")
    p_ns.add_argument("target")
    p_ns.add_argument("--file", default=None)
    p_ns.add_argument("--stdin", action="store_true")

    p_watch = sub.add_parser("watch", help="Zero-Key RSS channel subscription and polling.")
    watch_sub = p_watch.add_subparsers(dest="watch_cmd", required=True)
    p_wa = watch_sub.add_parser("add")
    p_wa.add_argument("target")
    p_wa.add_argument("--name", default=None)
    p_wa.add_argument("--filter", choices=["all", "videos", "lives"], default="all")
    p_wa.add_argument("--analyze-latest", type=int, default=0)
    p_wa.add_argument("--json", action="store_true")

    p_wl = watch_sub.add_parser("list")
    p_wl.add_argument("--json", action="store_true")

    p_wr = watch_sub.add_parser("remove")
    p_wr.add_argument("target")

    p_wq = watch_sub.add_parser("queue-live")
    p_wq.add_argument("url")
    p_wq.add_argument("--channel-id", default=None)

    p_wm = watch_sub.add_parser("mark-seen")
    p_wm.add_argument("video_id")
    p_wm.add_argument("--channel-id", default=None)

    p_wp = watch_sub.add_parser("poll")
    p_wp.add_argument("--auto-digest", action="store_true")
    p_wp.add_argument("--notify", action="store_true")
    p_wp.add_argument("--max-new", type=int, default=5)
    p_wp.add_argument("--json", action="store_true")

    p_not = sub.add_parser("notify", help="Send or test notifications.")
    not_sub = p_not.add_subparsers(dest="notify_cmd", required=True)
    p_n_send = not_sub.add_parser("send")
    p_n_send.add_argument("--title", required=True)
    p_n_send.add_argument("--body", default=None)
    p_n_send.add_argument("--stdin", action="store_true")
    p_n_send.add_argument("--type", default=None)
    p_n_test = not_sub.add_parser("test")
    p_n_test.add_argument("--type", default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    load_env_into_process()
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False))

    try:
        if args.command == "normalize":
            vid, norm_url = normalize_youtube_url(args.url)
            if as_json:
                _print_output({"video_id": vid, "normalized_url": norm_url, "input": args.url}, as_json=True)
            else:
                print(norm_url)
            return 0

        if args.command == "doctor":
            report = run_doctor(check_network=args.network)
            _print_output(report, as_json=as_json or True)
            return 0

        if args.command == "setup":
            res = run_setup(no_install=args.no_install, force=args.force, index_url=args.index_url)
            _print_output(res, as_json=as_json or True)
            return 0

        if args.command == "onboard-complete":
            res = complete_onboarding(
                engine=args.engine,
                cookies_from_browser=args.cookies_from_browser,
                notify_type=args.notify_type,
            )
            _print_output(res, as_json=as_json or True)
            return 0

        if args.command == "config":
            if args.config_cmd == "show":
                _print_output(load_config(), as_json=True)
                return 0
            if args.config_cmd == "set":
                _print_output(cmd_config_set(args.key, args.value), as_json=True)
                return 0

        if args.command == "set-secret":
            if sys.stdin.isatty():
                secret_val = getpass.getpass(f"Enter secret value for {args.key_name}: ")
            else:
                secret_val = sys.stdin.read()
            _print_output(set_secret(args.key_name, secret_val), as_json=True)
            return 0

        if args.command == "meta":
            res = fetch_video_metadata(
                args.url, refresh=args.refresh, cookies_from_browser=args.cookies_from_browser
            )
            _print_output(res, as_json=as_json or True)
            return 0

        if args.command == "digest":
            res = digest_video(
                args.url,
                model=args.model,
                fps=args.fps,
                chunk_min=args.chunk_min,
                high_res=args.high_res,
                focus=args.focus,
                save_note=not args.no_save,
                force=args.force,
            )
            if res.get("status") == "live_not_finished":
                _print_output(res, as_json=True)
                return 2
            if as_json:
                _print_output(res, as_json=True)
            else:
                print(res["note"])
            return 0

        if args.command == "clip":
            high_res = False if args.low_res else bool(args.high_res)
            res = clip_video(
                args.url,
                start=args.start,
                end=args.end,
                question=args.question,
                fps=args.fps,
                high_res=high_res,
                model=args.model,
            )
            if as_json:
                _print_output(res, as_json=True)
            else:
                print(res["answer"])
            return 0

        if args.command == "extract":
            langs = [s.strip() for s in args.lang.split(",") if s.strip()] if args.lang else None
            res = extract_local_assets(
                args.url,
                langs=langs,
                transcribe_if_missing=args.transcribe_if_missing,
                frames_interval=args.frames_interval,
                max_frames=args.max_frames,
                cookies_from_browser=args.cookies_from_browser,
            )
            _print_output(res, as_json=as_json or True)
            return 2 if res.get("status") == "live_not_finished" else 0

        if args.command == "frames":
            ts_list = [t.strip() for t in args.timestamps.split(",") if t.strip()]
            res = extract_frames_at_timestamps(
                args.url,
                timestamps=ts_list,
                height=args.height,
                cookies_from_browser=args.cookies_from_browser,
            )
            _print_output(res, as_json=as_json or True)
            return 0

        if args.command == "notes":
            if args.notes_cmd == "list":
                _print_output(cmd_notes_list(), as_json=as_json or True)
                return 0
            if args.notes_cmd == "path":
                vid = resolve_note_id(args.target)
                print(str(get_notes_dir() / f"{vid}.md"))
                return 0
            if args.notes_cmd == "read":
                vid = resolve_note_id(args.target)
                note_path = get_notes_dir() / f"{vid}.md"
                if not note_path.is_file():
                    raise CliError(f"Note not found for video '{vid}' at {note_path}.", code="note_not_found")
                print(note_path.read_text(encoding="utf-8"))
                return 0
            if args.notes_cmd == "save":
                stdin_content = sys.stdin.read() if args.stdin else None
                res = cmd_notes_save(args.target, file_path=args.file, content=stdin_content)
                _print_output(res, as_json=True)
                return 0

        if args.command == "watch":
            if args.watch_cmd == "add":
                res = watch_add(
                    args.target,
                    name=args.name,
                    filter_mode=args.filter,
                    analyze_latest=args.analyze_latest,
                )
                _print_output(res, as_json=as_json or True)
                return 0
            if args.watch_cmd == "list":
                _print_output(load_subscriptions(), as_json=as_json or True)
                return 0
            if args.watch_cmd == "remove":
                _print_output(watch_remove(args.target), as_json=True)
                return 0
            if args.watch_cmd == "queue-live":
                _print_output(watch_queue_live(args.url, channel_id=args.channel_id), as_json=True)
                return 0
            if args.watch_cmd == "mark-seen":
                _print_output(watch_mark_seen(args.video_id, channel_id=args.channel_id), as_json=True)
                return 0
            if args.watch_cmd == "poll":
                res = poll_subscriptions(
                    auto_digest=args.auto_digest,
                    notify=args.notify,
                    max_new=args.max_new,
                )
                _print_output(res, as_json=as_json or True)
                return 0

        if args.command == "notify":
            if args.notify_cmd == "send":
                body = sys.stdin.read() if args.stdin else (args.body or "")
                res = send_notification(title=args.title, body=body, notify_type=args.type)
                _print_output(res, as_json=True)
                return 0
            if args.notify_cmd == "test":
                res = send_notification(
                    title="YouTube Analyst 测试通知",
                    body=f"通知通道测试成功 ({utc_now_iso()})",
                    notify_type=args.type,
                )
                _print_output(res, as_json=True)
                return 0

    except CliError as exc:
        err_payload = {"ok": False, "code": exc.code, "error": exc.message, **exc.details}
        if as_json:
            print(json.dumps(err_payload, indent=2, ensure_ascii=False))
        else:
            print(f"[{exc.code}] {exc.message}", file=sys.stderr)
        return exc.exit_code

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
