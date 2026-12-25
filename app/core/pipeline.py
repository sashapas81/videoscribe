"""Пайплайн задания: субтитры сайта либо медиа -> аудио -> транскрибация -> диаризация."""
from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import List, Optional

from ..config import AppConfig, app_data_dir
from ..engines.base import EngineCallbacks, TranscriptionEngine
from ..engines.cloud import CloudEngine
from ..engines.gemini import GeminiEngine
from ..engines.local_whisper import LocalWhisperEngine
from ..translate import translate_transcript
from . import diarize, ffmpeg_utils, media, subtitles
from .models import AppError, JobCancelled, JobSpec, ServiceUnavailable, Transcript

# Кэш локального движка между заданиями — модель не перезагружается
_local_engine_cache: Optional[LocalWhisperEngine] = None

# Куда переходить при исчерпании лимита. OpenAI здесь нет: он только платный,
# тратить деньги без явного выбора пользователя нельзя.
FALLBACK_ORDER = ("groq", "gemini", "local")


def build_engine(cfg: AppConfig, name: str, native_diarization: bool = False) -> TranscriptionEngine:
    """Движок по имени: "local" или облачный провайдер."""
    global _local_engine_cache
    if name == "gemini":
        return GeminiEngine(cfg.gemini_api_key, diarize=native_diarization)
    if name != "local":
        return CloudEngine(name, cfg.api_key(name))
    e = _local_engine_cache
    if (e is None or e.model_name != cfg.local_model
            or e.device_pref != cfg.device or e.vad_filter != cfg.vad_filter):
        e = LocalWhisperEngine(cfg.local_model, cfg.device, cfg.vad_filter)
        _local_engine_cache = e
    return e


def engine_chain(cfg: AppConfig, spec: JobSpec) -> List[str]:
    """Выбранный движок и запасные — в порядке использования."""
    primary = "local" if cfg.engine == "local" else cfg.cloud_provider
    if primary == "local" or not cfg.auto_fallback:
        return [primary]
    if spec.diarize and not (diarize.is_available() and cfg.hf_token.strip()):
        return [primary]    # запасным движкам нечем определить спикеров
    return [primary] + [n for n in FALLBACK_ORDER
                        if n != primary and (n == "local" or cfg.api_key(n).strip())]


def translate_to_english(t: Transcript, cfg: AppConfig, cb: EngineCallbacks) -> Transcript:
    """Перевод через LLM — для источников, которые сами не переводят."""
    providers = cfg.translation_providers()
    if not providers:
        raise AppError("Эта модель не переводит на английский. Выберите другую модель Whisper "
                       "или добавьте в Настройках ключ Groq либо Google Gemini.")
    if not t.segments:
        return t
    for i, provider in enumerate(providers):
        try:
            out = translate_transcript(t, "английский", provider, cfg.api_key(provider), cb)
            out.title, out.language = t.title, "en"
            return out
        except ServiceUnavailable:
            if i == len(providers) - 1:
                raise
    raise AssertionError("unreachable")


def _shift(t: Transcript, offset: float) -> None:
    for s in t.segments:
        s.start += offset
        s.end += offset
        for w in s.words:
            w.start += offset
            w.end += offset


def recognize(wav: str, duration: float, spec: JobSpec, cfg: AppConfig, tmp: Path,
              cb: EngineCallbacks) -> Transcript:
    """Распознать запись. Если сервис исчерпал лимит, остаток распознаёт следующий."""
    chain = engine_chain(cfg, spec)
    parts: List[Transcript] = []
    used: List[str] = []
    offset, language = 0.0, spec.language or None

    for i, name in enumerate(chain):
        engine = build_engine(cfg, name, native_diarization=spec.diarize and i == 0)
        llm_translate = spec.translate_to_en and not engine.can_translate
        if llm_translate and not cfg.translation_providers():
            translate_to_english(Transcript(), cfg, cb)     # понятная ошибка до долгой работы
        src = wav
        if offset > 0:
            src = str(tmp / f"rest_{i}.wav")
            ffmpeg_utils.cut_wav(wav, offset, src)
        task = "translate" if spec.translate_to_en and not llm_translate else "transcribe"
        failure: Optional[ServiceUnavailable] = None
        try:
            part = engine.transcribe(src, language=language, task=task, cb=cb)
        except ServiceUnavailable as e:
            if i == len(chain) - 1:
                raise
            failure, part = e, e.partial or Transcript()

        # Язык уже распознанной части помогает следующему движку
        if not language and task == "transcribe" and len(part.language or "") == 2:
            language = part.language
        if part.segments:
            if llm_translate:
                part = translate_to_english(part, cfg, cb)
            _shift(part, offset)
            parts.append(part)
            used.append(name)
        elif not failure:
            parts.append(part)
        if not failure:
            break
        offset += failure.resume_at
        cb.message(f"{failure.args[0].splitlines()[0]} Продолжаю: {cfg.provider_label(chain[i + 1])}…")

    result = parts[0]
    result.segments = [s for p in parts for s in p.segments]
    result.engine = " → ".join(p.engine for p in parts if p.engine)
    result.language = "en" if spec.translate_to_en else next(
        (p.language for p in parts if p.language), spec.language)
    result.duration = duration

    # Gemini размечает спикеров сам, но только если распознал запись целиком
    if spec.diarize and result.segments and used != ["gemini"]:
        for s in result.segments:
            s.speaker = None
        turns = diarize.run_diarization(wav, cfg.hf_token, num_speakers=spec.num_speakers, cb=cb)
        result = diarize.merge_speakers(result, turns)
    return result


def _site_subtitles(spec: JobSpec, cfg: AppConfig, cb: EngineCallbacks) -> Optional[Transcript]:
    if spec.source_type != "url" or spec.subtitles == "off" or spec.diarize:
        return None     # спикеров в субтитрах нет
    if spec.translate_to_en and not cfg.translation_providers():
        return None
    cb.stage("Поиск готовых субтитров")
    cb.progress(None)
    t = subtitles.fetch(spec.source, spec.language, spec.subtitles)
    if cb.is_cancelled():
        raise JobCancelled()
    if t and spec.translate_to_en and t.language != "en":
        t = translate_to_english(t, cfg, cb)
    return t


def run_job(spec: JobSpec, cfg: AppConfig, cb: EngineCallbacks) -> Transcript:
    """Выполнить задание целиком. Может занимать много времени — звать из фонового потока."""
    tmp = app_data_dir() / "tmp" / uuid.uuid4().hex[:12]
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        # 1. Готовые субтитры — тогда ни скачивать, ни распознавать не нужно
        transcript = _site_subtitles(spec, cfg, cb)
        if transcript is None:
            # 2. Исходный файл
            if spec.source_type == "url":
                cb.stage("Скачивание видео")
                cb.progress(0.0)
                src_path, title, _dur = media.download_audio(
                    spec.source, str(tmp),
                    progress=cb.progress, message=cb.message, cancelled=cb.is_cancelled,
                )
            else:
                p = Path(spec.source)
                if not p.is_file():
                    raise AppError(f"Файл не найден: {spec.source}")
                src_path, title = str(p), p.stem

            # 3. Аудиодорожка WAV 16 кГц моно
            cb.stage("Извлечение аудио")
            cb.progress(0.0)
            wav = str(tmp / "audio.wav")
            ffmpeg_utils.extract_wav(src_path, wav, progress=cb.progress,
                                     cancelled=cb.is_cancelled)

            # 4. Транскрибация, перевод и спикеры
            transcript = recognize(wav, ffmpeg_utils.get_duration(wav), spec, cfg, tmp, cb)
            transcript.title = title

        transcript.source = spec.source
        cb.stage("Готово")
        cb.progress(100.0)
        return transcript
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
