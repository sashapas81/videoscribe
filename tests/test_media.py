"""Тесты скачивания: запасной способ при ошибке 403 (без сети).

Запуск из корня проекта:  python -m unittest tests.test_media -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yt_dlp  # noqa: E402

from app.core import media  # noqa: E402
from app.core.models import AppError  # noqa: E402

FORBIDDEN = yt_dlp.utils.DownloadError("ERROR: unable to download video data: HTTP Error 403: Forbidden")


class DownloadTest(unittest.TestCase):
    def download(self, url, failures):
        """failures — ошибки первых попыток, дальше скачивание удаётся."""
        used, failures = [], list(failures)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        class FakeYDL:
            def __init__(self, opts):
                used.append(opts.get("extractor_args"))

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download):
                if download:
                    if failures:
                        raise failures.pop(0)
                    (Path(tmp.name) / "source.webm").write_bytes(b"x")
                return {"title": "T", "duration": 5}

            def prepare_filename(self, info):
                return str(Path(tmp.name) / "source.webm")

        with mock.patch.object(yt_dlp, "YoutubeDL", FakeYDL):
            try:
                return media.download_audio(url, tmp.name), used
            finally:
                self.used = used

    def test_403_retries_with_other_clients(self):
        (path, title, dur), used = self.download("https://youtu.be/x", [FORBIDDEN])
        self.assertEqual((Path(path).name, title, dur), ("source.webm", "T", 5))
        self.assertEqual(used, [None, {"youtube": {"player_client": media._YOUTUBE_FALLBACK_CLIENTS}}])

    def test_403_twice_explains_what_to_do(self):
        with self.assertRaisesRegex(AppError, "yt-dlp"):
            self.download("https://www.youtube.com/watch?v=x", [FORBIDDEN, FORBIDDEN])

    def test_no_retry_for_other_sites_and_errors(self):
        for url, err in (("https://vimeo.com/1", FORBIDDEN),
                         ("https://youtu.be/x", yt_dlp.utils.DownloadError("Private video"))):
            with self.assertRaises(AppError):
                self.download(url, [err])
            self.assertEqual(len(self.used), 1)


if __name__ == "__main__":
    unittest.main()
