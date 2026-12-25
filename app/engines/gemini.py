"""Движок Google Gemini: распознавание (gemini-transcribe-1) и запросы к LLM.

В отличие от Groq/OpenAI, API не Whisper-совместимый: аудио уходит в
generateContent, а ответ — это части (parts) с текстом, меткой спикера и
таймкодами слов. Спикеров Gemini определяет сам, pyannote не нужен.
"""
from __future__ import annotations

import base64
import re
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests

from ..core import chunking, ffmpeg_utils
from ..core.models import AppError, JobCancelled, Segment, Transcript, Word
from .base import EngineCallbacks, TranscriptionEngine

LABEL = "Google Gemini"
BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
STT_MODEL = "gemini-transcribe-1"
LLM_MODEL = "gemini-helium"

# Со спикерами API принимает не больше 15 минут за запрос, и метки в каждом
# запросе свои. Поэтому части берутся с нахлёстом: по общему куску метки
# новой части сопоставляются с уже известными спикерами.
DIARIZE_CHUNK_SEC = 12 * 60
DIARIZE_OVERLAP_SEC = 120

# Границы сегментов (субтитров), которые собираются из слов
MAX_SEGMENT_SEC = 12.0
MAX_SEGMENT_CHARS = 160
MAX_WORD_GAP_SEC = 1.0
_SENTENCE_END = re.compile(r"[.!?…。！？][\"'»”’)\]]*$")

_ATTEMPTS = 4
_MAX_RETRY_WAIT = 90.0


# -- HTTP -------------------------------------------------------------------


def _sleep(seconds: float, cb: EngineCallbacks) -> None:
    """Пауза, которую можно прервать отменой задания."""
    deadline = time.monotonic() + seconds
    while True:
        if cb.is_cancelled():
            raise JobCancelled()
        left = deadline - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(0.5, left))


def _error_info(resp) -> Tuple[str, str, Optional[float], bool]:
    """(сообщение, причина, через сколько секунд повторить, исчерпан ли дневной лимит)."""
    try:
        err = resp.json()["error"]
        message, details = err.get("message", ""), err.get("details") or []
    except Exception:
        return resp.text[:300], "", None, False
    reason, delay, daily = "", None, False
    for d in details:
        reason = d.get("reason") or reason
        if d.get("retryDelay"):
            delay = _seconds(d["retryDelay"])
        for v in d.get("violations") or []:
            if "perday" in str(v.get("quotaId", "")).lower():
                daily = True
    return message[:300], reason, delay, daily


def generate(api_key: str, model: str, body: dict, cb: EngineCallbacks) -> dict:
    """Вызвать generateContent с повторами при временных ошибках."""
    # Ключ — только в заголовке: из URL он попал бы в тексты ошибок
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    url = f"{BASE_URL}/models/{model}:generateContent"
    for attempt in range(_ATTEMPTS):
        if cb.is_cancelled():
            raise JobCancelled()
        last = attempt == _ATTEMPTS - 1
        try:
            resp = requests.post(url, headers=headers, json=body, timeout=900)
        except requests.RequestException as e:
            if last:
                raise AppError(f"Нет соединения с {LABEL}: {e}")
            _sleep(2 * (attempt + 1), cb)
            continue
        if resp.status_code == 200:
            return resp.json()

        message, reason, delay, daily = _error_info(resp)
        status = resp.status_code
        if reason == "API_KEY_INVALID" or status == 401:
            raise AppError(f"{LABEL}: неверный API-ключ. Проверьте ключ в настройках.")
        if status == 403:
            raise AppError(f"{LABEL}: доступ запрещён (403):\n{message}")
        if status == 429 and daily:
            raise AppError(f"{LABEL}: исчерпан дневной лимит запросов. Повторите завтра "
                           "или выберите другого провайдера в Настройках.")
        wait = delay + 1 if delay is not None else 3.0 * (attempt + 1)
        if status in (429, 500, 502, 503, 504) and not last and wait <= _MAX_RETRY_WAIT:
            if status == 429:
                cb.message(f"{LABEL}: лимит запросов, повтор через {int(wait)} с…")
            _sleep(wait, cb)
            continue
        if status == 429:
            raise AppError(f"{LABEL}: превышен лимит запросов (429). Подождите и повторите.")
        raise AppError(f"{LABEL}: ошибка API {status}:\n{message}")
    raise AssertionError("unreachable")


def response_parts(payload: dict) -> List[dict]:
    """Части ответа. Заблокированный или оборванный ответ — ошибка, а не потеря текста."""
    blocked = (payload.get("promptFeedback") or {}).get("blockReason")
    if blocked:
        raise AppError(f"{LABEL} отклонил запрос ({blocked}). Попробуйте другого провайдера.")
    candidates = payload.get("candidates") or []
    if not candidates:
        return []
    reason = candidates[0].get("finishReason") or "STOP"
    if reason not in ("STOP", "FINISH_REASON_UNSPECIFIED"):
        raise AppError(f"{LABEL} не завершил ответ ({reason}). "
                       "Попробуйте ещё раз или выберите другого провайдера.")
    return (candidates[0].get("content") or {}).get("parts") or []


def chat(api_key: str, system: str, user: str, schema: dict, cb: EngineCallbacks) -> str:
    """Запрос к текстовой модели, ответ — JSON по заданной схеме."""
    payload = generate(api_key, LLM_MODEL, {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": schema,
            "thinkingConfig": {"thinkingLevel": "LOW"},
        },
    }, cb)
    return "".join(p.get("text") or "" for p in response_parts(payload) if not p.get("thought"))


# -- разбор ответа ------------------------------------------------------------


def _seconds(value) -> Optional[float]:
    """Длительность protobuf ("3.5s") -> секунды."""
    try:
        return float(str(value).rstrip("s"))
    except ValueError:
        return None


def _align_words(text: str, infos: List[dict], start: float, end: float) -> List[Tuple[Word, str]]:
    """Слова с таймкодами и их кусок исходного текста (с пунктуацией и пробелами)."""
    spans: List[int] = []
    pos = 0
    low = text.lower()
    for info in infos:
        token = (info.get("word") or "").strip().lower()
        found = low.find(token, pos) if token else -1
        if found < 0 or found - pos > 40:   # слово не нашлось рядом — остаёмся на месте
            found = pos
        else:
            pos = found + len(token)
        spans.append(found)
    if spans:
        spans[0] = 0

    out: List[Tuple[Word, str]] = []
    prev_end = start
    for i, info in enumerate(infos):
        piece = text[spans[i]:spans[i + 1] if i + 1 < len(infos) else len(text)]
        ws, we = _seconds(info.get("startOffset")), _seconds(info.get("endOffset"))
        # нулевое смещение protobuf может опустить
        w_start = min(end, start + ws) if ws is not None else prev_end
        w_end = max(w_start, min(end, start + we)) if we is not None else w_start
        prev_end = w_end
        out.append((Word(start=w_start, end=w_end, text=piece.strip()), piece))
    return out


def _build_segments(items: List[Tuple[Word, str]], speaker: Optional[str]) -> List[Segment]:
    """Сгруппировать слова в сегменты по предложениям, паузам и длине."""
    segments: List[Segment] = []
    words: List[Word] = []
    text = ""

    def flush():
        nonlocal words, text
        if text.strip():
            segments.append(Segment(start=words[0].start, end=words[-1].end, text=text.strip(),
                                    speaker=speaker, words=[w for w in words if w.text]))
        words, text = [], ""

    for w, piece in items:
        if words and (w.start - words[-1].end > MAX_WORD_GAP_SEC
                      or w.end - words[0].start > MAX_SEGMENT_SEC
                      or len(text) + len(piece) > MAX_SEGMENT_CHARS):
            flush()
        words.append(w)
        text += piece
        if _SENTENCE_END.search(text.rstrip()):
            flush()
    flush()
    return segments


def parse_transcription(payload: dict, start: float, end: float) -> Tuple[List[Segment], Optional[str]]:
    """Ответ API для фрагмента [start, end) -> сегменты и код языка."""
    segments: List[Segment] = []
    language: Optional[str] = None
    parts = [p.get("audioTranscription") or {"text": p.get("text")}
             for p in response_parts(payload)]
    for tr in parts:
        text = (tr.get("text") or "").strip()
        if not text:
            continue
        language = language or tr.get("languageCode")
        speaker = tr.get("speakerLabel") or None
        if tr.get("words"):
            items = _align_words(text, tr["words"], start, end)
            for w, _ in items:
                w.speaker = speaker
            segments.extend(_build_segments(items, speaker))
        else:
            # Без таймкодов слов известны только границы: конец предыдущей реплики и фрагмента
            seg_start = segments[-1].end if segments else start
            segments.append(Segment(start=seg_start, end=end, text=text, speaker=speaker))
    # реплика без таймкодов не должна перекрывать следующую
    for a, b in zip(segments, segments[1:]):
        if not a.words and a.end > b.start:
            a.end = max(a.start, b.start)
    return segments, language


# -- спикеры между частями ------------------------------------------------------


def match_speakers(known: List[Segment], new: List[Segment]) -> Dict[str, str]:
    """Метки новой части -> уже известные спикеры, по совпадению речи во времени."""
    scores: Dict[Tuple[str, str], float] = {}
    for n in new:
        for k in known:
            if n.speaker and k.speaker:
                overlap = min(n.end, k.end) - max(n.start, k.start)
                if overlap > 0:
                    key = (n.speaker, k.speaker)
                    scores[key] = scores.get(key, 0.0) + overlap
    mapping: Dict[str, str] = {}
    for (label, name), _ in sorted(scores.items(), key=lambda kv: -kv[1]):
        if label not in mapping and name not in mapping.values():
            mapping[label] = name
    return mapping


def _drop_before(segments: List[Segment], t: float) -> List[Segment]:
    """Убрать речь до момента t (она уже есть из предыдущей части)."""
    out: List[Segment] = []
    for s in segments:
        if not s.words:
            if (s.start + s.end) / 2 >= t:
                out.append(s)
            continue
        words = [w for w in s.words if (w.start + w.end) / 2 >= t]
        if len(words) == len(s.words):
            out.append(s)
        elif words:
            out.append(Segment(start=words[0].start, end=s.end, speaker=s.speaker,
                               text=" ".join(w.text for w in words), words=words))
    return out


# -- движок ---------------------------------------------------------------------


class GeminiEngine(TranscriptionEngine):
    name = "gemini"

    def __init__(self, api_key: str, diarize: bool = False):
        if not api_key.strip():
            raise AppError("Не задан API-ключ Google Gemini. Откройте Настройки и вставьте ключ.")
        self.api_key = api_key.strip()
        self.diarize = diarize

    def _request(self, mp3_path: str, language: Optional[str], cb: EngineCallbacks) -> dict:
        config = {"mode": "VERBATIM", "wordTimestamp": True}
        if self.diarize:
            config["diarization"] = True
        if language:
            config["languageCodes"] = [language]
        audio = base64.b64encode(Path(mp3_path).read_bytes()).decode("ascii")
        return generate(self.api_key, STT_MODEL, {
            "contents": [{"role": "user", "parts": [
                {"inlineData": {"mimeType": "audio/mp3", "data": audio}}]}],
            "generationConfig": {"audioTranscriptionConfig": config},
        }, cb)

    def transcribe(self, wav_path: str, *,
                   language: Optional[str] = None,
                   task: str = "transcribe",
                   cb: Optional[EngineCallbacks] = None) -> Transcript:
        if task != "transcribe":
            raise AppError(f"{LABEL} не переводит при распознавании.")
        cb = cb or EngineCallbacks()
        duration = ffmpeg_utils.get_duration(wav_path)

        cb.stage("Подготовка аудио")
        cb.progress(None)
        max_chunk = DIARIZE_CHUNK_SEC if self.diarize else chunking.MAX_CHUNK_SEC
        silences = ffmpeg_utils.detect_silences(wav_path) if duration > max_chunk else []
        chunks = chunking.plan_chunks(duration, silences, max_chunk)

        segments: List[Segment] = []
        detected: Optional[str] = None
        speakers = 0
        cb.stage("Транскрибация (Gemini)")
        with tempfile.TemporaryDirectory(prefix="vsgemini_") as tmp:
            for i, (start, end) in enumerate(chunks):
                if cb.is_cancelled():
                    raise JobCancelled()
                if len(chunks) > 1:
                    cb.message(f"Часть {i + 1} из {len(chunks)}…")
                cb.progress(start / duration * 100 if duration else None)

                req_start = max(0.0, start - DIARIZE_OVERLAP_SEC) if self.diarize else start
                mp3 = str(Path(tmp) / f"chunk_{i:03d}.mp3")
                ffmpeg_utils.encode_chunk_mp3(wav_path, req_start, end, mp3)
                part, lang = parse_transcription(
                    self._request(mp3, language, cb), req_start, end)
                detected = detected or lang

                if self.diarize:
                    mapping = match_speakers(
                        [s for s in segments if s.end > req_start], part)
                    part = _drop_before(part, start) if i else part
                    for s in part:
                        if not s.speaker:
                            continue
                        if s.speaker not in mapping:
                            speakers += 1
                            mapping[s.speaker] = f"Спикер {speakers}"
                        s.speaker = mapping[s.speaker]
                        for w in s.words:
                            w.speaker = s.speaker
                segments.extend(part)

        cb.progress(100.0)
        return Transcript(
            segments=segments,
            language=(detected or language or "").split("-")[0] or None,
            duration=duration,
            engine=f"{LABEL} {STT_MODEL}",
        )
