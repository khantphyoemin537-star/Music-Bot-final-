import tests._bootstrap  # noqa: F401
import logging
import os
import unittest
from types import SimpleNamespace
from unittest import mock

import config
from platforms import resolver, telegram_file
from utils import security
from utils.errors import TrackUnavailable, UserError
from utils.security import clean_text, host_in, safe_filename, validate_public_url


class UrlValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_literal_ip_is_allowed(self):
        parsed = await validate_public_url("https://8.8.8.8/stream.mp3")
        self.assertEqual(parsed.hostname, "8.8.8.8")

    async def test_private_loopback_metadata_and_cgnat_are_blocked(self):
        for url in (
            "http://127.0.0.1:10000/health", "http://localhost/x", "http://10.0.0.5/a.mp3",
            "http://192.168.1.1/a", "http://169.254.169.254/latest/meta-data/", "http://[::1]/a",
            "http://100.64.0.1/a", "http://0.0.0.0/a", "http://2130706433/a",   # decimal form of 127.0.0.1
            "http://[::ffff:127.0.0.1]/a",
        ):
            with self.subTest(url=url), self.assertRaises(UserError):
                await validate_public_url(url)

    async def test_hostname_resolving_to_private_address_is_blocked(self):
        with mock.patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("10.1.2.3", 0))]):
            with self.assertRaises(UserError):
                await validate_public_url("http://internal.example/a.mp3")

    async def test_one_private_answer_among_public_ones_blocks(self):
        answers = [(2, 1, 6, "", ("93.184.216.34", 0)), (2, 1, 6, "", ("127.0.0.1", 0))]
        with mock.patch("socket.getaddrinfo", return_value=answers):
            with self.assertRaises(UserError):
                await validate_public_url("http://rebind.example/a.mp3")

    async def test_public_hostname_is_allowed(self):
        with mock.patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]):
            await validate_public_url("https://radio.example/live.mp3")

    async def test_unresolvable_host_is_a_user_error(self):
        with mock.patch("socket.getaddrinfo", side_effect=OSError("nope")):
            with self.assertRaises(UserError):
                await validate_public_url("http://does-not-exist.example/a")

    async def test_structurally_bad_urls(self):
        for url in (
            "ftp://example.com/a", "file:///etc/passwd", "javascript:alert(1)", "http://user:pw@example.com/a",
            "http://exa mple.com/a", "https://", "", "http://example.com:99999/a", "http://x.com/" + "a" * 3000,
            "http://example.com/a\nHost: evil",
        ):
            with self.subTest(url=url[:40]), self.assertRaises(UserError):
                await validate_public_url(url)

    async def test_private_urls_allowed_only_with_explicit_override(self):
        with mock.patch.object(config, "ALLOW_PRIVATE_URLS", True):
            await validate_public_url("http://127.0.0.1/test.mp3")


class HostMatchingTests(unittest.TestCase):
    def test_exact_and_subdomain_only(self):
        yt = ("youtube.com", "youtu.be")
        for host in ("youtube.com", "www.youtube.com", "music.youtube.com", "YOUTU.BE", "youtube.com."):
            self.assertTrue(host_in(host, yt), host)
        for host in ("notyoutube.com", "youtube.com.evil.com", "evil.com", "", None, "youtu.be.evil.io"):
            self.assertFalse(host_in(host, yt), host)


class TextSanitisingTests(unittest.TestCase):
    def test_safe_filename_cannot_escape(self):
        for name in ("../../etc/passwd", "..\\..\\windows\\x.mp3", "/abs/path.mp3", "a/b/c.mp3", "..", ".", ""):
            result = safe_filename(name)
            self.assertNotIn("/", result)
            self.assertNotIn("\\", result)
            self.assertNotIn("..", result)
            self.assertTrue(result)
        self.assertEqual(safe_filename("song.mp3"), "song.mp3")
        self.assertLessEqual(len(safe_filename("x" * 500 + ".mp3")), 80)

    def test_clean_text_strips_controls_and_bidi_overrides(self):
        self.assertEqual(clean_text("a\x00b\u202ec\n  d"), "abc d")
        self.assertEqual(len(clean_text("x" * 500, 50)), 50)
        self.assertEqual(clean_text(None), "")


class RedactionTests(unittest.TestCase):
    def test_known_and_pattern_secrets_are_scrubbed(self):
        token = "123456789:" + "A" * 35
        self.assertNotIn(token, security.redact(f"token {token}"))
        self.assertNotIn("hunter2", security.redact("mongodb+srv://admin:hunter2@cluster0.x.mongodb.net/db"))
        security.register_secret("my-very-secret-session")
        self.assertNotIn("my-very-secret-session", security.redact("oops my-very-secret-session leaked"))
        self.assertNotIn("Z" * 250, security.redact("blob " + "Z" * 250))
        self.assertIn("ordinary text", security.redact("ordinary text"))

    def test_log_filter_redacts_message_args_and_tracebacks(self):
        security.register_secret("SECRET-VALUE-12345")
        flt = security.RedactingFilter()
        try:
            raise ValueError("boom SECRET-VALUE-12345")
        except ValueError:
            import sys
            record = logging.LogRecord("t", logging.ERROR, __file__, 1, "failed with %s", ("SECRET-VALUE-12345",), sys.exc_info())
        flt.filter(record)
        self.assertNotIn("SECRET-VALUE-12345", record.getMessage())
        self.assertNotIn("SECRET-VALUE-12345", record.exc_text or "")


class ResolverRoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.yt = mock.patch.object(resolver.youtube, "resolve", mock.AsyncMock(return_value="YT"))
        self.dl = mock.patch.object(resolver.direct_link, "resolve", mock.AsyncMock(return_value="DL"))
        self.yt_mock, self.dl_mock = self.yt.start(), self.dl.start()
        self.msg = SimpleNamespace(reply_to_message=None)

    def tearDown(self):
        self.yt.stop()
        self.dl.stop()

    async def test_lookalike_hosts_never_reach_yt_dlp(self):
        for url in ("http://evil.example/?x=youtube.com", "https://youtube.com.evil.example/watch?v=1",
                    "https://notyoutube.com/watch?v=1"):
            self.yt_mock.reset_mock()
            result = await resolver.resolve(None, self.msg, url)
            self.assertEqual(result, ["DL"], url)
            self.yt_mock.assert_not_called()

    async def test_real_youtube_hosts_and_plain_text_go_to_youtube(self):
        for query in ("https://www.youtube.com/watch?v=abc", "https://youtu.be/abc", "lofi hip hop"):
            self.assertEqual(await resolver.resolve(None, self.msg, query), ["YT"], query)

    async def test_video_flag_reaches_youtube_resolver(self):
        await resolver.resolve(None, self.msg, "https://youtu.be/abc", video=True)
        self.yt_mock.assert_awaited_with("https://youtu.be/abc", True)

    async def test_spotify_without_credentials_is_a_clear_error(self):
        with mock.patch.object(config, "SPOTIFY_CLIENT_ID", ""), mock.patch.object(config, "SPOTIFY_CLIENT_SECRET", ""):
            with self.assertRaises(UserError) as ctx:
                await resolver.resolve(None, self.msg, "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC")
        self.assertIn("Spotify", ctx.exception.message)

    async def test_bad_schemes_rejected_before_any_network_access(self):
        with self.assertRaises(UserError):
            await resolver.resolve(None, self.msg, "http://user:pw@example.com/a.mp3")
        self.dl_mock.assert_not_called()

    async def test_empty_query_explains_usage(self):
        with self.assertRaises(UserError):
            await resolver.resolve(None, self.msg, "")

    async def test_reply_to_text_is_used_as_query(self):
        msg = SimpleNamespace(reply_to_message=SimpleNamespace(text="https://youtu.be/xyz extra words", caption=None,
                                                              audio=None, voice=None, video=None, video_note=None, document=None))
        self.assertEqual(await resolver.resolve(None, msg, ""), ["YT"])
        self.yt_mock.assert_awaited_with("https://youtu.be/xyz", False)

    def test_extract_query_works_for_media_captions(self):
        caption_msg = SimpleNamespace(text=None, caption="/play  some song ")
        self.assertEqual(resolver.extract_query(caption_msg), "some song")
        self.assertEqual(resolver.extract_query(SimpleNamespace(text="/play", caption=None)), "")


class TelegramFileTests(unittest.IsolatedAsyncioTestCase):
    def doc(self, **kw):
        media = SimpleNamespace(file_name=kw.get("file_name"), mime_type=kw.get("mime_type"),
                                file_size=kw.get("file_size", 1000), duration=0, title=None, performer=None)
        return SimpleNamespace(audio=None, voice=None, video=None, video_note=None, document=media)

    async def test_sender_controlled_filename_never_becomes_a_path(self):
        message = self.doc(file_name="../../app/bot.py.mp3", mime_type="audio/mpeg")
        captured = {}

        async def download_media(msg, file_name):
            captured["dest"] = file_name
            return file_name

        client = SimpleNamespace(download_media=download_media)
        track = await telegram_file.resolve(client, message)
        dest = captured["dest"]
        self.assertEqual(os.path.dirname(os.path.abspath(dest)), os.path.abspath(config.DOWNLOAD_DIR))
        self.assertNotIn("..", dest)
        self.assertTrue(os.path.basename(dest).startswith("tg_"))
        self.assertEqual(track.platform, "telegram")

    async def test_non_media_documents_are_rejected(self):
        message = self.doc(file_name="archive.zip", mime_type="application/zip")
        self.assertFalse(telegram_file.has_playable_media(message))
        with self.assertRaises(TrackUnavailable):
            await telegram_file.resolve(SimpleNamespace(), message)

    async def test_oversized_files_are_rejected_before_download(self):
        message = self.doc(file_name="big.mp3", mime_type="audio/mpeg", file_size=10**10)
        client = SimpleNamespace(download_media=mock.AsyncMock())
        with self.assertRaises(TrackUnavailable):
            await telegram_file.resolve(client, message)
        client.download_media.assert_not_called()


if __name__ == "__main__":
    unittest.main()
