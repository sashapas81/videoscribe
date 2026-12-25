"""Сборка сегментов (субтитров) из отдельных слов."""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

from .models import Segment, Word

MAX_SEGMENT_SEC = 12.0
MAX_SEGMENT_CHARS = 160
MAX_WORD_GAP_SEC = 1.0
_SENTENCE_END = re.compile(r"[.!?…。！？][\"'»”’)\]]*$")


def build_segments(items: List[Tuple[Word, str]], speaker: Optional[str] = None) -> List[Segment]:
    """Сгруппировать слова в сегменты по предложениям, паузам и длине.

    items — слово и его кусок исходного текста (с пробелами и пунктуацией).
    """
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
