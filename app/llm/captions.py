"""숏츠 아래쪽 문구: 장면마다 바뀌는 재밌는 멘트 + 말하는 구간 자막.

노래 가사는 저작권이 있어 자막으로 넣지 않는다. 음성 인식 결과에서 노래 부분은 버리고
가수가 말하는 부분(멘트·팬과 대화)만 자막으로 정리한다.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import client

SYSTEM = """너는 K-pop 숏츠 편집자다. 숏츠 화면 아래쪽에 넣을 예능 자막 느낌의 문구를 만든다.

1) comments: 클립이 흐르는 동안 바뀌어 가는 짧은 멘트 3~4개 [{start, text}].
   - 한 화면에 계속 같은 글이 떠 있으면 정적이다. 장면이 바뀌는 흐름을 따라 멘트도 바뀌어야 한다.
   - 각 멘트는 주어진 프레임 중 하나(시각이 함께 적혀 있다)에 실제로 보이는 장면에서 소재를 찾고,
     start 는 그 프레임 시각 무렵(초)으로 한다. 첫 멘트는 0초.
   - 한국어 15자 안팎(최대 20자)의 짧고 센 한마디. 예능 자막처럼 감탄·드립·리액션 톤.
     이모지 쓰지 말 것 (영상 글꼴이 이모지를 못 그린다). 문장부호 ?! 정도는 좋다.
   - 대형, 동작, 클로즈업, 조명·무대 연출, 의상, 관객 반응 등 화면에서 소재를 찾아라.
     영상 전체 이야기(오프닝, 곡 수 등)를 반복하지 마라.
   - 멘트끼리, 그리고 '이미 쓴 멘트'와 소재·표현·문장 구조가 겹치면 안 된다.
   - 사실을 지어내지 마라. 얼굴만 보고 멤버가 누구인지 판단하지 마라
     (멤버 이름은 화면 글자나 주어진 정보에 있을 때만). 가사를 인용하지 마라.
2) speech: 음성 인식 구간 중 '말하는' 부분만 자막으로 정리한다 (MC 멘트, 팬과 대화, 인사, 감탄 등).
   - 노래하는 부분(가사)은 절대 넣지 마라. 노래인지 애매하면 넣지 않는다.
   - 시간(start, end)은 주어진 구간 값을 그대로 쓰고, 한 구간이 길면 문장 단위로 나눠 시간도 나눈다.
   - 명백한 인식 오류만 고치고 내용은 바꾸지 마라. 한 자막은 30자 이내.
   - 말하는 부분이 없으면 빈 배열."""

_TIMED = {
    "type": "object",
    "additionalProperties": False,
    "required": ["start", "text"],
    "properties": {"start": {"type": "number"}, "text": {"type": "string"}},
}

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["comments", "speech"],
    "properties": {
        "comments": {"type": "array", "items": _TIMED},
        "speech": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["start", "end", "text"],
                "properties": {"start": {"type": "number"}, "end": {"type": "number"},
                               "text": {"type": "string"}},
            },
        },
    },
}

MAX_COMMENTS = 5
MIN_GAP = 4.0          # 멘트가 너무 빨리 바뀌면 못 읽는다
COMMENT_MAX_CHARS = 22


def song_line(meta: dict) -> str:
    """노래 구간에 띄울 '♪ 곡 - 아티스트'."""
    s = meta.get("song") or {}
    title = s.get("title_ko") or s.get("title_en") or ""
    artist = s.get("artist_ko") or s.get("artist_en") or ""
    if title and artist:
        return f"♪ {title} - {artist}"
    return f"♪ {title or artist}" if title or artist else ""


def generate(meta: dict, segments: list[dict], length: float, frames: list | None = None,
             position: dict | None = None, avoid: list[str] | None = None,
             frame_times: list[float] | None = None) -> dict:
    """frames: 이 클립에서 뽑은 프레임 파일, frame_times: 각 프레임의 클립 기준 시각(초),
    position: 영상 안의 위치, avoid: 같은 영상에서 이미 쓴 멘트 (겹치지 않게).

    {"comments": [{start, text}], "comment": 첫 멘트, "speech": [{start, end, text}]}
    """
    s = meta.get("song") or {}
    info = {
        "곡": " / ".join(x for x in (s.get("title_ko"), s.get("title_en")) if x),
        "아티스트": " / ".join(x for x in (s.get("artist_ko"), s.get("artist_en")) if x),
        "멤버": s.get("members") or [],
        "영상 유형": meta.get("video_type") or "",
        "영상 제목": meta.get("selected_title") or (meta.get("title_candidates") or [""])[0],
        "클립 길이(초)": round(length, 1),
        **({"클립 위치": position} if position else {}),
    }
    prompt = ""
    if frames:
        times = frame_times or [None] * len(frames)
        listing = "\n".join(
            f"- {i + 1}/{len(frames)}" + (f" ({t:.0f}초)" if t is not None else "") + f": {Path(f).resolve()}"
            for i, (f, t) in enumerate(zip(frames, times)))
        prompt += f"이 클립의 프레임 이미지(시간순)를 Read 도구로 모두 열어 장면을 보라:\n{listing}\n\n"
    prompt += ("영상 정보:\n" + json.dumps(info, ensure_ascii=False, indent=1)
               + "\n\n이미 쓴 멘트 (이것들과 겹치지 않게):\n"
               + json.dumps(avoid or [], ensure_ascii=False)
               + "\n\n음성 인식 구간 (노래와 말이 섞여 있을 수 있음):\n"
               + json.dumps(segments, ensure_ascii=False))
    out = client.run(prompt, system=SYSTEM, schema=SCHEMA, effort="low", timeout=300,
                     tools=["Read"] if frames else None,
                     cwd=Path(frames[0]).resolve().parent if frames else None)
    speech = []
    for x in out.get("speech") or []:
        a, b = max(0.0, float(x["start"])), min(length, float(x["end"]))
        text = _no_emoji(" ".join(x["text"].split()))[:40]
        if text and b > a:
            speech.append({"start": round(a, 2), "end": round(b, 2), "text": text})
    comments = normalize_comments(out.get("comments") or [], length)
    return {"comments": comments, "comment": comments[0]["text"] if comments else "",
            "speech": speech}


TITLE_SYSTEM = """너는 K-pop 숏츠 제목을 짓는 편집자다. 클립 하나에 붙일 유튜브 숏츠 제목 1개를 만든다.

- 이 클립만의 장면을 담아라: 클립 멘트(화면 자막)·말 자막에 나온 장면, 대형, 동작, 연출, 반응에서
  가장 눈에 띄는 한 가지를 골라 훅으로 쓴다. 영상 전체를 설명하는 일반적인 제목은 안 된다.
- 형식: '<훅> | <아티스트> <곡 또는 무대>' 처럼 훅을 앞에 두고, 아티스트·곡은 알 때만 뒤에 붙인다.
  날짜·공연명은 짧게 넣어도 좋다. 전체 45자 이내. '#Shorts'·번호·이모지는 넣지 마라 (따로 붙인다).
- '이미 쓴 제목'과 훅의 소재·표현이 겹치면 안 된다 (같은 영상에서 나온 다른 숏츠다).
- 사실을 지어내지 마라. 주어진 정보에 없는 멤버 이름을 쓰지 마라. 가사를 인용하지 마라.
  과장 낚시(충격, 논란 등)는 쓰지 마라."""

TITLE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["title"],
    "properties": {"title": {"type": "string"}},
}
TITLE_MAX_CHARS = 60


def short_title(meta: dict, cap: dict, position: dict | None = None,
                avoid: list[str] | None = None) -> str:
    """클립 멘트·자막·곡 정보로 숏츠 제목을 짓는다 (#Shorts 없이). 실패하면 빈 문자열."""
    s = meta.get("song") or {}
    info = {
        "곡": " / ".join(x for x in (s.get("title_ko"), s.get("title_en")) if x),
        "아티스트": " / ".join(x for x in (s.get("artist_ko"), s.get("artist_en")) if x),
        "멤버": s.get("members") or [],
        "영상 유형": meta.get("video_type") or "",
        "전체 영상 제목": meta.get("selected_title") or (meta.get("title_candidates") or [""])[0],
        "클립 멘트(시간순)": [c.get("text") for c in cap.get("comments") or []] or
                          ([cap["comment"]] if cap.get("comment") else []),
        "말 자막": [x.get("text") for x in cap.get("speech") or []],
        **({"클립 위치": position} if position else {}),
    }
    prompt = ("숏츠 정보:\n" + json.dumps(info, ensure_ascii=False, indent=1)
              + "\n\n이미 쓴 제목 (겹치지 않게):\n" + json.dumps(avoid or [], ensure_ascii=False))
    out = client.run(prompt, system=TITLE_SYSTEM, schema=TITLE_SCHEMA, effort="low", timeout=180)
    return clean_short_title(out.get("title") or "")


def clean_short_title(title: str) -> str:
    title = _no_emoji(title.replace("#Shorts", "").replace("#shorts", ""))
    title = " ".join(title.replace("<", "").replace(">", "").split())   # <> 는 유튜브 제목에 못 쓴다
    if len(title) > TITLE_MAX_CHARS:
        title = title[: TITLE_MAX_CHARS - 1].rstrip() + "…"
    return title


def normalize_comments(items: list[dict], length: float) -> list[dict]:
    """시간순 정렬, 첫 멘트는 0초, 너무 촘촘하거나 중복된 건 빼고, 글자 수 제한."""
    out: list[dict] = []
    seen: set[str] = set()
    for x in sorted(items, key=lambda c: float(c.get("start") or 0)):
        text = _no_emoji(" ".join(str(x.get("text") or "").split()))[:COMMENT_MAX_CHARS]
        start = min(max(0.0, float(x.get("start") or 0)), max(0.0, length - MIN_GAP))
        if not text or text in seen:
            continue
        if out and start - out[-1]["start"] < MIN_GAP:
            continue
        seen.add(text)
        out.append({"start": round(start, 2), "text": text})
        if len(out) == MAX_COMMENTS:
            break
    if out:
        out[0]["start"] = 0.0
    return out


def _no_emoji(text: str) -> str:
    """영상 글꼴에 없는 이모지·기호는 네모로 찍히므로 뺀다. ♪ 같은 기본 기호는 둔다."""
    return "".join(ch for ch in text if ord(ch) < 0x2190 or 0x3000 <= ord(ch) < 0xFE00
                   or 0xFF00 <= ord(ch) < 0xFFF0 or ch in "♪♥★☆").strip()


def cut_badge(meta: dict, source_title: str, index: int, total: int) -> str:
    """모음집 숏츠 각 컷에 강조해서 띄울 순서·곡 배지 문구."""
    label = song_line(meta)
    if not label:
        clean = _no_emoji(" ".join((source_title or "").split()))
        label = (clean[:24].rstrip() + "…") if len(clean) > 24 else clean
    return f"[{index}/{total}] {label}".strip()


MASHUP_TITLE_SYSTEM = """너는 K-pop 하이라이트 모음집 숏츠 제목을 짓는 편집자다. 여러 영상의 하이라이트 컷을 하나로 합친 유튜브 숏츠 제목 1개를 만든다.

- 여러 무대/구간을 모은 매력을 살린 훅 + 공통 주제(아티스트·공연·재생목록·곡 수 등)를 담아라.
- 형식: '<훅> | <공통 주제 또는 대표 곡>' 처럼 훅을 앞에 두고 전체 45자 이내.
- '#Shorts'·번호·이모지는 넣지 마라 (따로 붙인다).
- '이미 쓴 제목'과 표현이 겹치지 않게 하라.
- 사실을 지어내지 마라. 주어진 정보에 없는 멤버 이름을 쓰지 마라. 과장 낚시는 쓰지 마라."""


def mashup_title(playlist: str, cuts: list[dict], avoid: list[str] | None = None) -> str:
    """모음집 숏츠 전체 제목 (#Shorts 없이). 실패하면 빈 문자열."""
    info = {
        "재생목록": playlist or "",
        "총 컷 수": len(cuts),
        "컷 목록": [
            {
                "순서": i + 1,
                "곡": c.get("song") or "",
                "원본 제목": c.get("title") or "",
                "멘트": c.get("comments") or [],
            }
            for i, c in enumerate(cuts)
        ],
    }
    prompt = ("모음집 정보:\n" + json.dumps(info, ensure_ascii=False, indent=1)
              + "\n\n이미 쓴 제목 (겹치지 않게):\n" + json.dumps(avoid or [], ensure_ascii=False))
    out = client.run(prompt, system=MASHUP_TITLE_SYSTEM, schema=TITLE_SCHEMA, effort="low", timeout=180)
    return clean_short_title(out.get("title") or "")
