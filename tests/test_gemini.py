"""Тесты движка Gemini без сети и ключа (API подменён).

Запуск из корня проекта:  python -m unittest tests.test_gemini -v
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import AppConfig  # noqa: E402
from app.core import ffmpeg_utils, pipeline, segmenting  # noqa: E402
from app.core.models import AppError, JobCancelled, JobSpec, Segment  # noqa: E402
from app.engines import gemini  # noqa: E402
from app.engines.base import EngineCallbacks  # noqa: E402


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status
        self.text = json.dumps(payload)

    def json(self):
        return self.payload


def part(text, words, speaker=None, lang="ru-RU"):
    tr = {"text": text, "languageCode": lang, "words": [
        {"word": w, "startOffset": f"{s}s", "endOffset": f"{e}s"} for w, s, e in words]}
    if speaker:
        tr["speakerLabel"] = speaker
    return {"text": text, "audioTranscription": tr}


def answer(*parts, finish="STOP"):
    return {"candidates": [{"content": {"parts": list(parts)}, "finishReason": finish}]}


def error(status, message="", details=()):
    return FakeResponse({"error": {"message": message, "details": list(details)}}, status)


class ParseTest(unittest.TestCase):
    def test_sentences_offsets_and_punctuation(self):
        p = part("Привет, мир! Как дела?",
                 [("Привет", 0, .5), ("мир", .6, 1), ("Как", 1.2, 1.4), ("дела", 1.5, 2)])
        segs, lang = gemini.parse_transcription(answer(p), 100, 110)
        self.assertEqual([s.text for s in segs], ["Привет, мир!", "Как дела?"])
        self.assertEqual((segs[1].start, segs[1].end), (101.2, 102))
        self.assertEqual(lang, "ru-RU")

    def test_no_text_lost(self):
        text = "Раз два три четыре пять " * 40
        words = [(w, i * .4, i * .4 + .3) for i, w in enumerate(text.split())]
        segs, _ = gemini.parse_transcription(answer(part(text, words)), 0, 100)
        self.assertEqual(" ".join(s.text for s in segs), text.strip())
        self.assertTrue(all(s.end - s.start <= segmenting.MAX_SEGMENT_SEC for s in segs))

    def test_unmatched_word_and_text_without_spaces(self):
        p = part("Цена 25 долларов.", [("Цена", 0, .5), ("двадцать пять", .5, 1), ("долларов", 1, 2)])
        self.assertEqual(gemini.parse_transcription(answer(p), 0, 9)[0][0].text, "Цена 25 долларов.")
        p = part("你好世界。", [("你好", 0, .5), ("世界", .5, 1)])
        self.assertEqual(gemini.parse_transcription(answer(p), 0, 9)[0][0].text, "你好世界。")

    def test_omitted_zero_offset_and_missing_words(self):
        p = part("Да.", [("Да", 0, 1)])
        del p["audioTranscription"]["words"][0]["startOffset"]
        segs, _ = gemini.parse_transcription(answer(p, {"text": "Нет."}), 5, 9)
        self.assertEqual([(s.start, s.end, s.text) for s in segs], [(5, 6, "Да."), (6, 9, "Нет.")])

    def test_silence_blocked_truncated(self):
        self.assertEqual(gemini.parse_transcription({"candidates": []}, 0, 1), ([], None))
        for bad in ({"promptFeedback": {"blockReason": "SAFETY"}},
                    answer(part("а", [("а", 0, 1)]), finish="MAX_TOKENS")):
            with self.assertRaises(AppError):
                gemini.parse_transcription(bad, 0, 1)

    def test_match_speakers(self):
        known = [Segment(0, 5, "a", "Спикер 1"), Segment(5, 9, "b", "Спикер 2")]
        new = [Segment(0, 5, "a", "spk:1"), Segment(5, 9, "b", "spk:0"), Segment(20, 22, "c", "spk:2")]
        self.assertEqual(gemini.match_speakers(known, new), {"spk:1": "Спикер 1", "spk:0": "Спикер 2"})


class HttpTest(unittest.TestCase):
    def call(self, *responses, cb=None):
        with mock.patch.object(gemini.requests, "post", side_effect=responses) as post, \
                mock.patch.object(gemini, "_sleep") as sleep:
            try:
                return gemini.generate("KEY", "m", {}, cb or EngineCallbacks()), post, sleep
            finally:
                self.post = post

    def test_key_only_in_header(self):
        _, post, _ = self.call(FakeResponse({}))
        self.assertNotIn("KEY", post.call_args.args[0])
        self.assertEqual(post.call_args.kwargs["headers"]["x-goog-api-key"], "KEY")

    def test_retry_uses_server_delay(self):
        _, post, sleep = self.call(error(429, details=[{"retryDelay": "30s"}]), FakeResponse({}))
        self.assertEqual(post.call_count, 2)
        self.assertEqual(sleep.call_args.args[0], 31)

    def test_fatal_errors_are_not_retried(self):
        for resp, text in (
                (error(400, details=[{"reason": "API_KEY_INVALID"}]), "неверный API-ключ"),
                (error(429, details=[{"violations": [{"quotaId": "RequestsPerDayPerProject"}]}]), "дневной"),
                (error(400, "bad field"), "bad field")):
            with self.assertRaisesRegex(AppError, text):
                self.call(resp)
            self.assertEqual(self.post.call_count, 1)

    def test_cancel_during_wait(self):
        with self.assertRaises(JobCancelled):
            gemini._sleep(60, EngineCallbacks(is_cancelled=lambda: True))


class PipelineTest(unittest.TestCase):
    """Задание целиком: настоящий ffmpeg, подменён только HTTP."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.tmp.name, "APPDATA": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.src = str(Path(self.tmp.name) / "talk.wav")
        subprocess.run([ffmpeg_utils.find_ffmpeg(), "-loglevel", "error", "-f", "lavfi",
                        "-i", "sine=frequency=300:duration=30", "-ac", "1", self.src], check=True)
        self.cfg = AppConfig(engine="cloud", cloud_provider="gemini", gemini_api_key="KEY",
                             output_dir=self.tmp.name)

    def run_job(self, responses, **opts):
        with mock.patch.object(gemini.requests, "post",
                               side_effect=[FakeResponse(r) for r in responses]) as post:
            t = pipeline.run_job(JobSpec("file", self.src, **opts), self.cfg, EngineCallbacks())
        return t, [c.kwargs["json"] for c in post.call_args_list]

    def test_plain(self):
        t, sent = self.run_job([answer(part("Привет.", [("Привет", 1, 2)]))], language="ru")
        self.assertEqual((t.full_text(), t.language, t.title), ("Привет.", "ru", "talk"))
        cfg = sent[0]["generationConfig"]["audioTranscriptionConfig"]
        self.assertEqual(cfg, {"mode": "VERBATIM", "wordTimestamp": True, "languageCodes": ["ru"]})
        audio = base64.b64decode(sent[0]["contents"][0]["parts"][0]["inlineData"]["data"])
        self.assertGreater(len(audio), 1000)

    def test_speakers_across_chunks(self):
        # Части 0-20 и 20-30 c; вторая запрашивается с 10-й секунды, метки в ней переставлены
        first = answer(part("Анна тут.", [("Анна", 11, 12), ("тут", 12, 13)], "spk:0"),
                       part("Борис тут.", [("Борис", 15, 16), ("тут", 16, 17)], "spk:1"))
        second = answer(part("Анна тут.", [("Анна", 1, 2), ("тут", 2, 3)], "spk:1"),
                        part("Борис тут.", [("Борис", 5, 6), ("тут", 6, 7)], "spk:0"),
                        part("Анна снова.", [("Анна", 12, 13), ("снова", 13, 14)], "spk:1"),
                        part("Вера.", [("Вера", 16, 17)], "spk:2"))
        with mock.patch.object(gemini, "DIARIZE_CHUNK_SEC", 20), \
                mock.patch.object(gemini, "DIARIZE_OVERLAP_SEC", 10):
            t, sent = self.run_job([first, second], diarize=True)
        self.assertEqual([(s.speaker, s.text, s.start) for s in t.segments], [
            ("Спикер 1", "Анна тут.", 11), ("Спикер 2", "Борис тут.", 15),
            ("Спикер 1", "Анна снова.", 22), ("Спикер 3", "Вера.", 26)])
        self.assertTrue(sent[0]["generationConfig"]["audioTranscriptionConfig"]["diarization"])

    def test_translate_to_english(self):
        t, sent = self.run_job([
            answer(part("Привет.", [("Привет", 1, 2)], "spk:0")),
            answer({"text": '[{"i": 0, "t": "Hello."}]'}),
        ], translate_to_en=True, diarize=True)
        self.assertEqual((t.segments[0].text, t.segments[0].speaker, t.language, t.title),
                         ("Hello.", "Спикер 1", "en", "talk"))
        self.assertIn("systemInstruction", sent[1])


if __name__ == "__main__":
    unittest.main()
