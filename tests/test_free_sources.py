"""Тесты готовых субтитров, автоперехода между сервисами и модели turbo (без сети).

Запуск из корня проекта:  python -m unittest tests.test_free_sources -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import AppConfig  # noqa: E402
from app.core import chunking, diarize, ffmpeg_utils, pipeline, subtitles  # noqa: E402
from app.core.models import (  # noqa: E402
    AppError, JobSpec, Segment, ServiceUnavailable, Transcript, Word,
)
from app.engines import cloud  # noqa: E402
from app.engines.base import EngineCallbacks  # noqa: E402
from app.engines.local_whisper import LocalWhisperEngine  # noqa: E402


def track(ext="json3", data="x"):
    return [{"ext": "vtt", "data": "v"}, {"ext": ext, "data": data}]


class SubtitlesTest(unittest.TestCase):
    def choose(self, mode="any", lang=None, **info):
        got = subtitles.choose_track(info, lang, mode)
        return got and (got[0]["data"], got[1], got[2])

    def test_choose(self):
        manual, auto = {"en": track(data="en"), "ru": track(data="ru")}, {"ru-orig": track(data="auto")}
        self.assertEqual(self.choose(language="ru", subtitles=manual, automatic_captions=auto),
                         ("ru", "ru", False))
        # перевод вместо оригинала не берём
        self.assertIsNone(self.choose("manual", language="ru", subtitles={"en": track()}))
        self.assertIsNone(self.choose(subtitles={"en": track()}))
        # автоматические — только в режиме any и только на языке ролика
        self.assertIsNone(self.choose("manual", automatic_captions=auto))
        self.assertEqual(self.choose(automatic_captions=auto), ("auto", "ru", True))
        self.assertIsNone(self.choose(lang="en", automatic_captions={**auto, "en": track()}))

    def test_json3_auto_words(self):
        raw = json.dumps({"events": [
            {"tStartMs": 0, "dDurationMs": 5000, "id": 1},
            {"tStartMs": 1000, "dDurationMs": 4000, "segs": [
                {"utf8": "привет"}, {"utf8": " мир", "tOffsetMs": 400}]},
            {"tStartMs": 2000, "aAppend": 1, "segs": [{"utf8": "\n"}]},
            {"tStartMs": 2000, "dDurationMs": 4000, "segs": [{"utf8": "как дела"}]},
            {"tStartMs": 9000, "dDurationMs": 1000, "segs": [{"utf8": "пока"}]}]})
        segs = subtitles.parse_json3(raw, True)
        self.assertEqual([(s.start, s.end, s.text) for s in segs],
                         [(1, 3, "привет мир как дела"), (9, 10, "пока")])
        self.assertEqual(subtitles.parse_json3(raw, False)[0].text, "привет мир")

    def test_vtt(self):
        raw = ("WEBVTT\r\n\r\n1\r\n00:01.000 --> 00:02.500 align:start\r\n<i>Тома &amp; Джерри</i>\r\nтут\r\n\r\n"
               "01:00:00.000 --> 01:00:01.000\r\nКонец\r\n")
        self.assertEqual([(s.start, s.end, s.text) for s in subtitles.parse_vtt(raw)],
                         [(1, 2.5, "Тома & Джерри тут"), (3600, 3601, "Конец")])

    def fetch(self, info):
        ydl = mock.MagicMock()
        ydl.__enter__.return_value = ydl
        if isinstance(info, Exception):
            ydl.extract_info.side_effect = info
        else:
            ydl.extract_info.return_value = info
        with mock.patch.dict(sys.modules, yt_dlp=types.SimpleNamespace(YoutubeDL=lambda o: ydl)):
            return subtitles.fetch("https://x", None, "manual")

    def test_fetch_coverage_and_failures(self):
        vtt = "WEBVTT\n\n00:00.000 --> 00:05.000\nа\n\n00:50.000 --> 00:59.000\nб\n"
        info = {"title": "T", "language": "ru", "subtitles": {"ru": [{"ext": "vtt", "data": vtt}]}}
        self.assertEqual(self.fetch({**info, "duration": 60}).title, "T")
        self.assertIsNone(self.fetch({**info, "duration": 600}))    # субтитры неполные
        self.assertIsNone(self.fetch(RuntimeError("нет сети")))


class GroqResponse:
    def __init__(self, status, payload=None, headers=None):
        self.status_code, self.payload, self.headers = status, payload, headers or {}
        self.text = "limit"

    def json(self):
        return self.payload


class FakeEngine:
    """Движок, который записывает вызовы и отдаёт заданный результат."""

    def __init__(self, result, can_translate=True):
        self.result, self.can_translate, self.calls = result, can_translate, []

    def transcribe(self, wav, *, language, task, cb):
        self.calls.append((ffmpeg_utils.get_duration(wav), language, task))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def said(text, start=1, engine="E", lang="ru"):
    return Transcript([Segment(start, start + 1, text, words=[Word(start, start + 1, text)])],
                      language=lang, engine=engine)


def limit(at, partial=None):
    e = ServiceUnavailable("Groq: лимит")
    e.resume_at, e.partial = at, partial
    return e


class FallbackTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.wav = str(self.tmp / "a.wav")
        ffmpeg_utils._run([ffmpeg_utils.find_ffmpeg(), "-loglevel", "error", "-f", "lavfi", "-i",
                           "sine=frequency=300:duration=30", "-ar", "16000", "-ac", "1", self.wav])
        self.cfg = AppConfig(engine="cloud", cloud_provider="groq", groq_api_key="g",
                             gemini_api_key="m", openai_api_key="o", output_dir="x")

    def recognize(self, engines, **opts):
        with mock.patch.object(pipeline, "build_engine", side_effect=lambda c, n, **k: engines[n]):
            return pipeline.recognize(self.wav, 30, JobSpec("file", "a", **opts), self.cfg,
                                      self.tmp, EngineCallbacks())

    def test_chain(self):
        chain = lambda **o: pipeline.engine_chain(self.cfg, JobSpec("file", "a", **o))  # noqa: E731
        self.assertEqual(chain(), ["groq", "gemini", "local"])      # платного openai нет
        self.cfg.gemini_api_key = ""
        self.assertEqual(chain(), ["groq", "local"])
        with mock.patch.object(diarize, "is_available", return_value=False):
            self.assertEqual(chain(diarize=True), ["groq"])
        self.cfg.auto_fallback = False
        self.assertEqual(chain(), ["groq"])
        self.cfg.engine = "local"
        self.assertEqual(chain(), ["local"])

    def test_resume_twice_with_correct_times(self):
        e = {"groq": FakeEngine(limit(10, said("раз", engine="Groq"))),
             "gemini": FakeEngine(limit(5, said("два", engine="Gemini"))),
             "local": FakeEngine(said("три", engine="Local"))}
        t = self.recognize(e)
        self.assertEqual([(s.start, s.text, s.words[0].start) for s in t.segments],
                         [(1, "раз", 1), (11, "два", 11), (16, "три", 16)])
        self.assertEqual((t.engine, t.duration, t.language), ("Groq → Gemini → Local", 30, "ru"))
        self.assertAlmostEqual(e["gemini"].calls[0][0], 20, delta=.1)
        self.assertAlmostEqual(e["local"].calls[0][0], 15, delta=.1)
        self.assertEqual(e["local"].calls[0][1], "ru")

    def test_limit_before_first_chunk_and_wrong_key(self):
        t = self.recognize({"groq": FakeEngine(limit(0)), "gemini": FakeEngine(said("всё"))})
        self.assertEqual(t.full_text(), "всё")
        # неверный ключ — ошибка пользователя, её нельзя скрывать переходом
        with self.assertRaisesRegex(AppError, "ключ"):
            self.recognize({"groq": FakeEngine(AppError("неверный ключ"))})

    def test_mixed_engines_diarize_whole_recording(self):
        with mock.patch.object(diarize, "is_available", return_value=True), \
                mock.patch.object(diarize, "run_diarization",
                                  return_value=[(0, 8, "A"), (8, 30, "B")]) as run:
            self.cfg.hf_token = "h"
            t = self.recognize({"groq": FakeEngine(limit(10, said("раз"))),
                                "gemini": FakeEngine(said("два"))}, diarize=True)
        self.assertEqual([s.speaker for s in t.segments], ["Спикер 1", "Спикер 2"])
        self.assertEqual(run.call_args.args[0], self.wav)

    def test_translate_only_part_that_needs_it(self):
        def tr(t, lang, provider, key, cb):
            return Transcript([Segment(s.start, s.end, "EN " + s.text) for s in t.segments])
        with mock.patch.object(pipeline, "translate_transcript", side_effect=tr):
            t = self.recognize({"groq": FakeEngine(limit(10, said("one", lang="en"))),
                                "gemini": FakeEngine(said("два"), can_translate=False)},
                               translate_to_en=True)
        self.assertEqual([(s.start, s.text) for s in t.segments], [(1, "one"), (11, "EN два")])
        self.assertEqual(t.language, "en")

    def test_turbo_translation_needs_key(self):
        self.assertFalse(LocalWhisperEngine("large-v3-turbo").can_translate)
        self.assertTrue(LocalWhisperEngine("large-v3").can_translate)
        self.cfg.engine, self.cfg.groq_api_key, self.cfg.gemini_api_key = "local", "", ""
        engine = FakeEngine(said("x"), can_translate=False)
        with self.assertRaisesRegex(AppError, "не переводит"):
            self.recognize({"local": engine}, translate_to_en=True)
        self.assertEqual(engine.calls, [])

    def test_groq_limit_keeps_finished_chunk(self):
        ok = GroqResponse(200, {"language": "russian", "words": [],
                                "segments": [{"start": 1, "end": 2, "text": " раз"}]})
        with mock.patch.object(chunking, "plan_chunks", return_value=[(0, 20), (20, 30)]), \
                mock.patch.object(cloud.requests, "post", side_effect=[
                    ok, GroqResponse(429, headers={"retry-after": "900"})]) as post:
            with self.assertRaises(ServiceUnavailable) as ctx:
                cloud.CloudEngine("groq", "g").transcribe(self.wav)
        self.assertEqual(post.call_count, 2)    # 15 минут не ждём
        self.assertEqual((ctx.exception.resume_at, ctx.exception.partial.full_text(),
                          ctx.exception.partial.language), (20, "раз", "ru"))


class JobTest(unittest.TestCase):
    def test_subtitles_replace_download(self):
        cfg = AppConfig(output_dir="x")
        subs = said("из субтитров")
        run = lambda **o: pipeline.run_job(JobSpec("url", "https://x", **o), cfg, EngineCallbacks())  # noqa: E731
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(pipeline, "app_data_dir", return_value=Path(d)), \
                mock.patch.object(subtitles, "fetch", return_value=subs) as fetch, \
                mock.patch.object(pipeline.media, "download_audio", side_effect=AppError("скачивание")):
            self.assertEqual(run(subtitles="manual").full_text(), "из субтитров")
            fetch.reset_mock()
            for opts in ({"subtitles": "off"}, {"subtitles": "any", "diarize": True}):
                with self.assertRaisesRegex(AppError, "скачивание"):
                    run(**opts)
            fetch.assert_not_called()
            fetch.return_value = None
            with self.assertRaisesRegex(AppError, "скачивание"):
                run(subtitles="manual")


if __name__ == "__main__":
    unittest.main()
