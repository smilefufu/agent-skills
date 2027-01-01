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
        os.environ.pop("GEMINI_API_KEY", None)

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


if __name__ == "__main__":
    unittest.main()
