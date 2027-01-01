"""Unit and CLI smoke tests for yt_agent.py and the yt-agent launcher."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SCRIPT_DIR = Path(__file__).resolve().parent
LAUNCHER = SCRIPT_DIR / "yt-agent"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import yt_agent  # noqa: E402


SAMPLE_ATOM_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">
  <yt:channelId>UC1234567890abcdefghijkl</yt:channelId>
  <title>Crypto Chart Lab</title>
  <entry>
    <id>yt:video:E2Zc8D1GpLw</id>
    <yt:videoId>E2Zc8D1GpLw</yt:videoId>
    <yt:channelId>UC1234567890abcdefghijkl</yt:channelId>
    <title>以太坊上涨趋势仍有延续空间，但我的交易计划已经转向等待回撤！</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=E2Zc8D1GpLw"/>
    <author><name>Crypto Chart Lab</name></author>
    <published>2026-12-31T12:00:00+00:00</published>
    <updated>2026-12-31T14:00:00+00:00</updated>
  </entry>
  <entry>
    <id>yt:video:AbCdEfGhIjK</id>
    <yt:videoId>AbCdEfGhIjK</yt:videoId>
    <yt:channelId>UC1234567890abcdefghijkl</yt:channelId>
    <title>BTC 周线复盘</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=AbCdEfGhIjK"/>
    <author><name>Crypto Chart Lab</name></author>
    <published>2026-12-30T10:00:00+00:00</published>
  </entry>
</feed>
"""


class TestYtAgent(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.home_dir = self.tmp_path / "yt-agent-home"
        self.cfg_dir = self.tmp_path / "yt-agent-cfg"
        self._old_env = dict(os.environ)
        os.environ["YT_AGENT_HOME"] = str(self.home_dir)
        os.environ["YT_AGENT_CONFIG_DIR"] = str(self.cfg_dir)
        for k in ("GEMINI_API_KEY", "YOUTUBE_API_KEY", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            os.environ.pop(k, None)

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self._old_env)
        self._tmp.cleanup()

    def test_normalize_youtube_url(self) -> None:
        cases = [
            ("https://www.youtube.com/live/E2Zc8D1GpLw", "E2Zc8D1GpLw"),
            ("https://www.youtube.com/live/E2Zc8D1GpLw?si=abc123", "E2Zc8D1GpLw"),
            ("https://www.youtube.com/watch?v=E2Zc8D1GpLw&t=30", "E2Zc8D1GpLw"),
            ("https://youtu.be/E2Zc8D1GpLw?t=45", "E2Zc8D1GpLw"),
            ("https://www.youtube.com/shorts/E2Zc8D1GpLw", "E2Zc8D1GpLw"),
            ("https://m.youtube.com/watch?v=E2Zc8D1GpLw", "E2Zc8D1GpLw"),
            ("E2Zc8D1GpLw", "E2Zc8D1GpLw"),
        ]
        for raw, expected_id in cases:
            vid, norm = yt_agent.normalize_youtube_url(raw)
            self.assertEqual(vid, expected_id)
            self.assertEqual(norm, f"https://www.youtube.com/watch?v={expected_id}")

        for bad in ("", "https://vimeo.com/123456", "https://www.youtube.com/watch?v=short", "not-a-url"):
            with self.assertRaises(yt_agent.CliError):
                yt_agent.normalize_youtube_url(bad)

    def test_parse_timestamp(self) -> None:
        self.assertEqual(yt_agent.parse_timestamp("24:15"), 24 * 60 + 15)
        self.assertEqual(yt_agent.parse_timestamp("1:02:03"), 3723)
        self.assertEqual(yt_agent.parse_timestamp("90"), 90)
        self.assertEqual(yt_agent.parse_timestamp("90s"), 90)

        for bad in ("", "-5", "10:75", "1:90:00", "abc", "1:2:3:4"):
            with self.assertRaises(yt_agent.CliError):
                yt_agent.parse_timestamp(bad)

    def test_build_rss_url(self) -> None:
        cid = "UC1234567890abcdefghijkl"
        self.assertEqual(
            yt_agent.build_rss_url(cid, "all"),
            f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}",
        )
        self.assertEqual(
            yt_agent.build_rss_url(cid, "videos"),
            "https://www.youtube.com/feeds/videos.xml?playlist_id=UULF1234567890abcdefghijkl",
        )
        self.assertEqual(
            yt_agent.build_rss_url(cid, "lives"),
            "https://www.youtube.com/feeds/videos.xml?playlist_id=UULV1234567890abcdefghijkl",
        )
        with self.assertRaises(yt_agent.CliError):
            yt_agent.build_rss_url("bad-id", "all")

    def test_parse_rss_feed(self) -> None:
        parsed = yt_agent.parse_rss_feed(SAMPLE_ATOM_XML)
        self.assertEqual(parsed["channel_id"], "UC1234567890abcdefghijkl")
        self.assertEqual(parsed["channel_title"], "Crypto Chart Lab")
        self.assertEqual(len(parsed["entries"]), 2)
        first = parsed["entries"][0]
        self.assertEqual(first["video_id"], "E2Zc8D1GpLw")
        self.assertIn("以太坊", first["title"])
        self.assertEqual(first["author"], "Crypto Chart Lab")
        self.assertEqual(first["published"], "2026-12-31T12:00:00+00:00")

    def test_parse_vtt_to_transcript(self) -> None:
        vtt = (
            "WEBVTT\n"
            "Kind: captions\n"
            "Language: zh-Hans\n\n"
            "00:00:01.000 --> 00:00:03.000 align:start position:0%\n"
            "大家好 &amp; 欢迎来到\n\n"
            "00:00:03.000 --> 00:00:05.000\n"
            "大家好 &amp; 欢迎来到<00:00:03.500><c> 今天的盘面复盘</c>\n\n"
            "00:00:05.000 --> 00:00:07.000\n"
            "今天的盘面复盘\n\n"
            "00:00:08.000 --> 00:00:10.000\n"
            "ETH 支撑位看 3200\n"
        )
        transcript = yt_agent.parse_vtt_to_transcript(vtt)
        lines = transcript.splitlines()
        self.assertEqual(
            lines,
            [
                "[00:01] 大家好 & 欢迎来到 今天的盘面复盘",
                "[00:08] ETH 支撑位看 3200",
            ],
        )

    def test_set_secret_and_doctor_redaction_via_launcher(self) -> None:
        secret = "test-secret-gemini-value-never-leak-12345"
        env = dict(os.environ)
        env["YT_AGENT_HOME"] = str(self.home_dir)
        env["YT_AGENT_CONFIG_DIR"] = str(self.cfg_dir)
        env.pop("GEMINI_API_KEY", None)

        proc_sec = subprocess.run(
            [str(LAUNCHER), "set-secret", "GEMINI_API_KEY"],
            input=secret + "\n",
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertNotIn(secret, proc_sec.stdout)
        self.assertNotIn(secret, proc_sec.stderr)

        env_file = self.cfg_dir / "env"
        self.assertTrue(env_file.is_file())
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)

        proc_doc = subprocess.run(
            [str(LAUNCHER), "doctor", "--json"],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertNotIn(secret, proc_doc.stdout)
        self.assertNotIn(secret, proc_doc.stderr)
        report = json.loads(proc_doc.stdout)
        self.assertTrue(report["secrets"]["gemini_api_key_present"])
        self.assertEqual(report["secrets"]["gemini_api_key_length"], len(secret))
        self.assertEqual(report["secrets"]["env_file_mode"], "0600")
        # Read-only doctor must not initialize YT_AGENT_HOME
        self.assertFalse(self.home_dir.exists())

    def test_watch_live_stream_state_machine(self) -> None:
        yt_agent.run_setup(no_install=True)
        cid = "UC1234567890abcdefghijkl"
        subs = {
            "channels": [
                {
                    "channel_id": cid,
                    "name": "Crypto Chart Lab",
                    "filter": "all",
                    "rss_url": yt_agent.build_rss_url(cid, "all"),
                    "added_at": "2026-12-30T00:00:00Z",
                    "last_polled_at": None,
                    "seen_ids": ["AbCdEfGhIjK"],
                }
            ],
            "pending_live": {},
        }
        yt_agent.save_subscriptions(subs)

        # Poll 1: E2Zc8D1GpLw is currently live -> deferred to pending_live, not new_ready
        poll1 = yt_agent.poll_subscriptions(
            rss_fetcher=lambda _: yt_agent.parse_rss_feed(SAMPLE_ATOM_XML),
            status_checker=lambda _: {
                "id": "E2Zc8D1GpLw",
                "title": "ETH Live",
                "channel": "Crypto Chart Lab",
                "channel_id": cid,
                "live_status": "is_live",
                "is_live": True,
            },
        )
        self.assertEqual(poll1["new_ready"], [])
        self.assertEqual(len(poll1["pending_live"]), 1)
        self.assertEqual(poll1["pending_live"][0]["video_id"], "E2Zc8D1GpLw")

        # Poll 2: Stream ended -> moves to new_ready
        poll2 = yt_agent.poll_subscriptions(
            rss_fetcher=lambda _: yt_agent.parse_rss_feed(SAMPLE_ATOM_XML),
            status_checker=lambda _: {
                "id": "E2Zc8D1GpLw",
                "title": "ETH Live Replay",
                "channel": "Crypto Chart Lab",
                "channel_id": cid,
                "live_status": "was_live",
                "is_live": False,
                "was_live": True,
            },
        )
        self.assertEqual(len(poll2["new_ready"]), 1)
        self.assertEqual(poll2["new_ready"][0]["video_id"], "E2Zc8D1GpLw")
        self.assertTrue(poll2["new_ready"][0]["from_pending_live"])

        # Mark seen -> added to channel seen_ids and removed from pending_live
        mark = yt_agent.watch_mark_seen("E2Zc8D1GpLw")
        self.assertTrue(mark["removed_from_pending_live"])
        latest_subs = yt_agent.load_subscriptions()
        self.assertEqual(latest_subs["pending_live"], {})
        self.assertIn("E2Zc8D1GpLw", latest_subs["channels"][0]["seen_ids"])

    def test_notes_save_list_read_roundtrip(self) -> None:
        yt_agent.run_setup(no_install=True)
        url = "https://www.youtube.com/live/E2Zc8D1GpLw"
        saved = yt_agent.cmd_notes_save(url, content="## 核心结论\n- ETH 等待回撤 3200\n")
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["video_id"], "E2Zc8D1GpLw")

        listed = yt_agent.cmd_notes_list()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["video_id"], "E2Zc8D1GpLw")

        note_path = yt_agent.get_notes_dir() / "E2Zc8D1GpLw.md"
        text = note_path.read_text(encoding="utf-8")
        self.assertIn('video_id: "E2Zc8D1GpLw"', text)
        self.assertIn("ETH 等待回撤 3200", text)

    def test_yt_dlp_base_opts_respects_ssl_cert_env(self) -> None:
        os.environ.pop("SSL_CERT_FILE", None)
        os.environ.pop("SSL_CERT_DIR", None)
        opts_default = yt_agent._yt_dlp_base_opts({})
        self.assertFalse(opts_default["nocheckcertificate"])
        self.assertNotIn("compat_opts", opts_default)

        os.environ["SSL_CERT_FILE"] = "/tmp/custom-ca.pem"
        opts_cert_file = yt_agent._yt_dlp_base_opts({})
        self.assertFalse(opts_cert_file["nocheckcertificate"])
        self.assertEqual(opts_cert_file["compat_opts"], ["no-certifi"])

        os.environ.pop("SSL_CERT_FILE", None)
        os.environ["SSL_CERT_DIR"] = "/tmp/custom-certs"
        opts_cert_dir = yt_agent._yt_dlp_base_opts({})
        self.assertFalse(opts_cert_dir["nocheckcertificate"])
        self.assertEqual(opts_cert_dir["compat_opts"], ["no-certifi"])

    def test_parse_iso8601_duration(self) -> None:
        self.assertEqual(yt_agent.parse_iso8601_duration("PT45S"), 45)
        self.assertEqual(yt_agent.parse_iso8601_duration("PT12M3S"), 12 * 60 + 3)
        self.assertEqual(yt_agent.parse_iso8601_duration("PT1H2M3S"), 3600 + 120 + 3)
        self.assertEqual(yt_agent.parse_iso8601_duration("P1DT2H"), 86400 + 7200)
        self.assertIsNone(yt_agent.parse_iso8601_duration(""))
        self.assertIsNone(yt_agent.parse_iso8601_duration("INVALID"))
        self.assertIsNone(yt_agent.parse_iso8601_duration("PT"))

    def test_fetch_metadata_three_tier_fallback(self) -> None:
        yt_agent.run_setup(no_install=True)
        # Tier 1: YOUTUBE_API_KEY present
        os.environ["YOUTUBE_API_KEY"] = "test-yt-api-key"
        api_resp = json.dumps(
            {
                "items": [
                    {
                        "snippet": {
                            "title": "ETH Live Analysis",
                            "channelTitle": "Chart Lab",
                            "channelId": "UC1234567890abcdefghijkl",
                            "publishedAt": "2026-12-31T10:00:00Z",
                            "description": "ETH levels",
                            "liveBroadcastContent": "none",
                        },
                        "contentDetails": {"duration": "PT1H5M10S"},
                        "liveStreamingDetails": {"actualEndTime": "2026-12-31T11:05:10Z"},
                    }
                ]
            }
        )
        with patch.object(yt_agent, "http_get_text", return_value=api_resp):
            meta1 = yt_agent.fetch_video_metadata("https://www.youtube.com/live/E2Zc8D1GpLw", refresh=True)
        self.assertEqual(meta1["source"], "youtube_api_v3")
        self.assertEqual(meta1["duration"], 3910)
        self.assertEqual(meta1["live_status"], "was_live")
        self.assertTrue(meta1["was_live"])
        self.assertFalse(meta1["is_live"])

        # Tier 2 -> Tier 3: yt-dlp hits bot check, falls back cleanly to official oEmbed
        os.environ.pop("YOUTUBE_API_KEY", None)
        fake_ydl = MagicMock()
        fake_ydl.__enter__.return_value.extract_info.side_effect = RuntimeError(
            "Sign in to confirm you're not a bot. Use --cookies-from-browser"
        )
        fake_yt_dlp = MagicMock()
        fake_yt_dlp.YoutubeDL.return_value = fake_ydl
        oembed_resp = json.dumps(
            {
                "title": "以太坊上涨趋势仍有延续空间",
                "author_name": "百萬Eric | 比特幣",
                "author_url": "https://www.youtube.com/@cyclestudiesBTC",
            }
        )
        with patch.object(yt_agent, "_import_yt_dlp", return_value=fake_yt_dlp):
            with patch.object(yt_agent, "http_get_text", return_value=oembed_resp):
                meta3 = yt_agent.fetch_video_metadata("https://www.youtube.com/live/E2Zc8D1GpLw", refresh=True)
        self.assertEqual(meta3["source"], "oembed_fallback")
        self.assertTrue(meta3["yt_dlp_blocked"])
        self.assertEqual(meta3["title"], "以太坊上涨趋势仍有延续空间")
        self.assertEqual(meta3["channel_url"], "https://www.youtube.com/@cyclestudiesBTC")

    def test_resolve_channel_id_video_url_via_oembed_fallback(self) -> None:
        oembed_meta = {
            "id": "E2Zc8D1GpLw",
            "channel_id": "",
            "channel": "百萬Eric | 比特幣",
            "channel_url": "https://www.youtube.com/@cyclestudiesBTC",
            "source": "oembed_fallback",
        }
        channel_html = '<html><script>var ytInitialData = {"channelId":"UC1234567890abcdefghijkl"};</script></html>'
        with patch.object(yt_agent, "fetch_video_metadata", return_value=oembed_meta):
            with patch.object(yt_agent, "http_get_text", return_value=channel_html) as mock_get:
                cid, cname = yt_agent.resolve_channel_id("https://www.youtube.com/live/E2Zc8D1GpLw")
        self.assertEqual(cid, "UC1234567890abcdefghijkl")
        self.assertEqual(cname, "百萬Eric | 比特幣")
        mock_get.assert_called_once()
        self.assertEqual(mock_get.call_args[0][0], "https://www.youtube.com/@cyclestudiesBTC")

    def test_extract_raises_structured_bot_check_error(self) -> None:
        yt_agent.run_setup(no_install=True)
        blocked_meta = {
            "id": "E2Zc8D1GpLw",
            "normalized_url": "https://www.youtube.com/watch?v=E2Zc8D1GpLw",
            "title": "Blocked Test",
            "is_live": False,
            "live_status": None,
            "source": "oembed_fallback",
            "yt_dlp_blocked": True,
        }
        with patch.object(yt_agent, "fetch_video_metadata", return_value=blocked_meta):
            with self.assertRaises(yt_agent.CliError) as ctx:
                yt_agent.extract_local_assets("https://www.youtube.com/live/E2Zc8D1GpLw")
        self.assertEqual(ctx.exception.code, "youtube_bot_check")
        self.assertIn("GEMINI_API_KEY", ctx.exception.message)

    def test_doctor_proxy_proactive_warning(self) -> None:
        os.environ["HTTPS_PROXY"] = "http://127.0.0.1:8080"
        report = yt_agent.run_doctor()
        self.assertTrue(report["proxy"]["configured"])
        self.assertIsNone(report["cookies_from_browser"])
        self.assertTrue(
            any("Proxy detected with neither GEMINI_API_KEY nor cookies_from_browser" in msg for msg in report["needs_user_action"])
        )

    def test_doctor_reports_undecided_before_onboarding(self) -> None:
        yt_agent.run_setup(no_install=True)
        with patch.object(yt_agent, "_package_importable", return_value=False):
            report = yt_agent.run_doctor()
        self.assertFalse(report["onboarding_completed"])
        self.assertEqual(report["onboarding_status"], "needs_setup")
        self.assertFalse(report["ready_for_use"])
        self.assertEqual(report["recommended_engine"], "undecided")
        self.assertIsNotNone(report["blocking_action_required"])
        self.assertTrue(report["blocking_action_required"].startswith("STOP:"))

        # When packages and venv exist (auto_fixable empty) but onboarding not yet completed -> needs_user_decision
        venv_py = yt_agent.get_venv_python()
        venv_py.parent.mkdir(parents=True, exist_ok=True)
        venv_py.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        venv_py.chmod(0o755)
        with patch.object(yt_agent, "_check_venv_packages", return_value={"yt_dlp": True, "google_genai": True}):
            with patch.object(yt_agent, "_package_importable", return_value=True):
                report2 = yt_agent.run_doctor()
        self.assertEqual(report2["auto_fixable"], [])
        self.assertFalse(report2["onboarding_completed"])
        self.assertEqual(report2["onboarding_status"], "needs_user_decision")
        self.assertFalse(report2["ready_for_use"])
        self.assertEqual(report2["recommended_engine"], "undecided")
        self.assertTrue(report2["blocking_action_required"].startswith("STOP:"))

    def test_onboard_complete_validation_and_completion(self) -> None:
        yt_agent.run_setup(no_install=True)

        # Gemini without GEMINI_API_KEY must fail clearly
        with self.assertRaises(yt_agent.CliError) as ctx:
            yt_agent.complete_onboarding(engine="gemini")
        self.assertEqual(ctx.exception.code, "missing_gemini_api_key")

        # Complete Gemini onboarding once key + package exist
        yt_agent.set_secret("GEMINI_API_KEY", "test-secret-gemini-value-never-leak-12345")
        with patch.object(yt_agent, "_package_importable", return_value=True):
            res_gemini = yt_agent.complete_onboarding(engine="gemini")
        self.assertTrue(res_gemini["ok"])
        self.assertTrue(res_gemini["onboarding_completed"])
        self.assertEqual(res_gemini["engine"], "gemini")

        venv_py = yt_agent.get_venv_python()
        venv_py.parent.mkdir(parents=True, exist_ok=True)
        venv_py.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        venv_py.chmod(0o755)
        with patch.object(yt_agent, "_check_venv_packages", return_value={"yt_dlp": True, "google_genai": True}):
            with patch.object(yt_agent, "_package_importable", return_value=True):
                doc_gemini = yt_agent.run_doctor()
        self.assertTrue(doc_gemini["onboarding_completed"])
        self.assertEqual(doc_gemini["onboarding_status"], "completed")
        self.assertTrue(doc_gemini["ready_for_use"])
        self.assertEqual(doc_gemini["recommended_engine"], "gemini")
        self.assertIsNone(doc_gemini["blocking_action_required"])

        # Complete Local onboarding with cookies_from_browser + notify_type
        with patch.object(yt_agent, "_package_importable", return_value=True):
            res_local = yt_agent.complete_onboarding(
                engine="local",
                cookies_from_browser="chrome",
                notify_type="macos",
            )
        self.assertTrue(res_local["ok"])
        self.assertEqual(res_local["engine"], "local")
        self.assertEqual(res_local["cookies_from_browser"], "chrome")
        self.assertEqual(res_local["notify_type"], "macos")
        cfg = yt_agent.load_config()
        self.assertTrue(cfg["onboarding_completed"])
        self.assertEqual(cfg["engine"], "local")
        self.assertEqual(cfg["cookies_from_browser"], "chrome")
        self.assertEqual(cfg["notify"]["type"], "macos")


if __name__ == "__main__":
    unittest.main()
