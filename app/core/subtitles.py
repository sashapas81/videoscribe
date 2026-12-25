"""Готовые субтитры ролика вместо распознавания: мгновенно и без лимитов.

Берутся только субтитры на языке самого видео: авторские, а в режиме "any" —
и автоматические. Машинные переводы YouTube не используются.
"""
from __future__ import annotations

import html
import json
import re
from typing import List, Optional, Tuple

from .models import Segment, Transcript, Word
from .segmenting import build_segments

MODES = [
    ("Субтитры сайта: авторские", "manual"),
    ("Субтитры сайта: любые", "any"),
    ("Субтитры сайта: не брать", "off"),
]

# Если субтитры покрывают меньшую долю ролика, они неполные — лучше распознать
MIN_COVERAGE = 0.5
_MAX_WORD_SEC = 1.0
_TIME = r"(?:(\d+):)?(\d\d):(\d\d)[.,](\d{3})"
_VTT_CUE = re.compile(_TIME + r"\s*-->\s*" + _TIME)


def _base(lang: Optional[str]) -> str:
    return (lang or "").lower().removesuffix("-orig").split("-")[0]


def choose_track(info: dict, language: Optional[str], mode: str) -> Optional[Tuple[dict, str, bool]]:
    """(дорожка, язык, автоматическая ли) либо None."""
    manual = info.get("subtitles") or {}
    auto = info.get("automatic_captions") or {}
    original = _base(info.get("language")) or next(
        (_base(k) for k in auto if k.endswith("-orig")), "")
    wanted = _base(language) or original
    if not wanted:
        return None     # язык видео неизвестен — можно взять перевод вместо оригинала

    def find(tracks: dict, exts: Tuple[str, ...]) -> Optional[dict]:
        # "ru-orig" и "ru" раньше региональных вариантов
        keys = sorted((k for k in tracks if _base(k) == wanted),
                      key=lambda k: (not k.endswith("-orig"), k.lower() != wanted, k))
        for key in keys:
            for ext in exts:
                for t in tracks[key] or []:
                    if t.get("ext") == ext and "m3u8" not in (t.get("protocol") or "") \
                            and (t.get("data") or t.get("url")):
                        return t
        return None

    track = find(manual, ("json3", "vtt"))
    if track:
        return track, wanted, False
    # автоматические на другом языке — это машинный перевод
    if mode == "any" and (not original or wanted == original):
        track = find(auto, ("json3",))
        if track:
            return track, wanted, True
    return None


def parse_json3(raw: str, auto: bool) -> List[Segment]:
    """Формат YouTube json3. У автоматических субтитров время есть у каждого слова."""
    events = [e for e in json.loads(raw).get("events") or [] if e.get("segs")]
    if not auto:
        out = []
        for e in events:
            text = " ".join("".join(s.get("utf8") or "" for s in e["segs"]).split())
            if text:
                start = (e.get("tStartMs") or 0) / 1000
                out.append(Segment(start, start + (e.get("dDurationMs") or 0) / 1000, text))
        return out

    items: List[Tuple[Word, str]] = []
    for e in events:
        start = (e.get("tStartMs") or 0) / 1000
        first = True
        for s in e["segs"]:
            piece = (s.get("utf8") or "").replace("\n", " ")
            if not piece.strip():
                continue
            if first and not piece.startswith(" "):
                piece = " " + piece
            first = False
            t = start + (s.get("tOffsetMs") or 0) / 1000
            items.append((Word(t, t + _MAX_WORD_SEC, piece.strip()), piece))
    items.sort(key=lambda it: it[0].start)
    for (a, _), (b, _) in zip(items, items[1:]):
        a.end = min(a.end, b.start)
    return build_segments(items)


def parse_vtt(raw: str) -> List[Segment]:
    def sec(h, m, s, ms):
        return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000

    out: List[Segment] = []
    for block in re.split(r"\n\s*\n", raw.replace("\r\n", "\n")):
        m = _VTT_CUE.search(block)
        if not m:
            continue
        body = block[m.end():].partition("\n")[2]   # остаток строки — настройки позиции
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", "", body)).split())
        if text:
            out.append(Segment(sec(*m.groups()[:4]), sec(*m.groups()[4:]), text))
    return out


def fetch(url: str, language: Optional[str], mode: str) -> Optional[Transcript]:
    """Субтитры ролика или None, если подходящих нет.

    Любая неудача здесь не ошибка: ролик будет распознан обычным путём.
    """
    try:
        import yt_dlp  # type: ignore

        opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 30,
                "writesubtitles": True, "writeautomaticsub": True}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if info.get("_type") == "playlist":
                info = next(iter(info.get("entries") or []), None) or {}
            chosen = choose_track(info, language, mode)
            if not chosen:
                return None
            track, lang, auto = chosen
            raw = track.get("data") or ydl.urlopen(track["url"]).read().decode("utf-8", "replace")
        segments = parse_json3(raw, auto) if track["ext"] == "json3" else parse_vtt(raw)
    except Exception:
        return None

    duration = float(info.get("duration") or 0)
    if not segments or segments[-1].end - segments[0].start < duration * MIN_COVERAGE:
        return None
    return Transcript(
        segments=segments, language=lang, duration=duration or segments[-1].end,
        title=info.get("title") or "video",
        engine="Автоматические субтитры сайта" if auto else "Авторские субтитры сайта",
    )
