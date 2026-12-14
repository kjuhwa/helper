"""숏츠 자막용 음성 인식 (faster-whisper, 이 PC에서 실행).

모델은 처음 쓸 때 한 번 내려받는다 (small 약 0.5GB). HELPER_WHISPER_MODEL 로 바꾼다
(tiny/base/small/medium/large-v3 — 클수록 정확하지만 느리다).
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

log = logging.getLogger(__name__)
_model = None
_lock = threading.Lock()


def _get_model():
    global _model
    with _lock:
        if _model is None:
            from faster_whisper import WhisperModel

            name = os.getenv("HELPER_WHISPER_MODEL", "small")
            log.info("Whisper 모델 준비: %s (처음이면 내려받습니다)", name)
            _model = WhisperModel(name, device="cpu", compute_type="int8")
        return _model


def _load_wav(wav: Path):
    """16kHz 모노 16bit wav → float32 배열.

    파일 경로를 넘기면 faster-whisper 가 PyAV 로 여는데, PyAV 버전에 따라 open() 인자가 달라
    깨진다. media.extract_wav 가 이미 16kHz 모노로 만들어 주므로 직접 읽는다.
    """
    import wave

    import numpy as np

    with wave.open(str(wav), "rb") as w:
        if w.getframerate() != 16000 or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError("16kHz 모노 16bit wav가 아닙니다")
        data = w.readframes(w.getnframes())
    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe(wav: Path) -> list[dict]:
    """[{start, end, text}] (초, 클립 기준). 인식기를 쓸 수 없으면 빈 목록."""
    try:
        model = _get_model()
    except Exception as e:
        log.warning("음성 인식을 쓸 수 없습니다: %s", e)
        return []
    segments, _ = model.transcribe(_load_wav(wav), language=os.getenv("HELPER_WHISPER_LANG") or None,
                                   vad_filter=True, beam_size=5)
    return [{"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()}
            for s in segments if s.text.strip()]
