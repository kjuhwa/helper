"""여러 영상의 하이라이트를 1구간씩 뽑아 모음집 숏츠 1편으로 합친다."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import download, media, shorts, store, transcribe, youtube_api
from .llm import captions

log = logging.getLogger(__name__)

ROOT = shorts.ROOT
WORK = shorts.WORK

STEP_LABELS = {
    "queued": "대기 중",
    "download": "원본 영상 받기 (1080p)",
    "pick": "하이라이트 구간 찾기",
    "caption": "자막·멘트 만들기",
    "render": "모음집 숏츠 만들기",
    "upload": "유튜브에 비공개 업로드",
    "done": "완료",
    "error": "오류",
}
FINISHED = {"done", "error"}
CUT_FRAME_AT = (0.15, 0.65)


def cut_seconds() -> float:
    return max(3.0, float(os.getenv("HELPER_MASHUP_CUT_SECONDS", "10") or 10))


def cut_count() -> int:
    return max(2, min(12, int(os.getenv("HELPER_MASHUP_CUTS", "4") or 4)))


def cut_fade() -> float:
    return max(0.0, float(os.getenv("HELPER_MASHUP_FADE", "0.15") or 0.15))


@dataclass
class MashupJob:
    id: str
    playlist: str
    analysis_ids: list[str] = field(default_factory=list)
    cut_seconds: float = 0.0
    status: str = "queued"
    detail: str = ""
    error: str = ""
    clip_id: str = ""
    started: float = field(default_factory=time.time)

    def public(self) -> dict:
        clip = store.get_clip(self.clip_id) if self.clip_id else None
        return {
            "id": self.id,
            "playlist": self.playlist,
            "status": self.status,
            "status_label": STEP_LABELS.get(self.status, self.status),
            "detail": self.detail,
            "error": self.error,
            "finished": self.status in FINISHED,
            "clip": clip,
        }


JOBS: dict[str, MashupJob] = {}


def active_job(playlist: str) -> MashupJob | None:
    for j in JOBS.values():
        if j.playlist == playlist and j.status not in FINISHED:
            return j
    return None


def latest_job(playlist: str) -> MashupJob | None:
    jobs = [j for j in JOBS.values() if j.playlist == playlist]
    return max(jobs, key=lambda j: j.started) if jobs else None


def new_job(playlist: str, analysis_ids: list[str] | None = None,
            seconds: float | None = None) -> MashupJob:
    job = MashupJob(
        id=uuid.uuid4().hex[:12],
        playlist=playlist,
        analysis_ids=list(analysis_ids or []),
        cut_seconds=seconds or cut_seconds(),
    )
    JOBS[job.id] = job
    return job


def _used_in_mashups(playlist: str) -> set[str]:
    used: set[str] = set()
    for c in store.list_mashups(playlist):
        for s in store._mashup_sources(c):
            if s.get("analysis_id"):
                used.add(s["analysis_id"])
    return used


def select_analyses(playlist: str, analysis_ids: list[str] | None = None,
                    count: int | None = None) -> list[dict]:
    """모음집에 쓸 영상 N개를 고른다. 직접 고른 ID가 없으면 아직 모음집에 안 쓴 영상을 우선 고른다."""
    target = max(2, min(12, count or cut_count()))
    if analysis_ids:
        picked = [a for a in (store.get(aid) for aid in analysis_ids) if a]
    else:
        pool = [a for a in store.list_() if a.get("playlist", "") == playlist]
        pool.sort(key=lambda a: a["created_at"])   # 재생목록 순서
        used = _used_in_mashups(playlist)
        fresh = [a for a in pool if a["id"] not in used]
        reused = [a for a in pool if a["id"] in used]
        picked = (fresh + reused)[:target]
        picked = [store.get(a["id"]) for a in picked]
        picked = [a for a in picked if a]
    if len(picked) < 2:
        raise RuntimeError("모음집 숏츠를 만들려면 영상이 최소 2개 필요합니다.")
    return picked


def _cut_captions(video: Path, work: Path, start: float, length: float, meta: dict,
                  has_audio: bool, avoid: list[str]) -> dict:
    out = {"comments": [], "comment": "", "speech": [], "song": captions.song_line(meta)}
    if not shorts.captions_on():
        return out
    segments = []
    if has_audio:
        wav = media.extract_wav(video, work / "cut.wav", start, length)
        if wav:
            try:
                segments = transcribe.transcribe(wav)
            except Exception as e:
                log.warning("모음집 음성 인식 실패: %s", e)
    rel = [round(length * f, 1) for f in CUT_FRAME_AT]
    frames = media.extract_frames_at(video, work / "frames", [start + t for t in rel])
    try:
        out.update(captions.generate(meta, segments, length, frames, None, avoid, rel[:len(frames)]))
    except Exception as e:
        log.warning("모음집 컷 멘트·자막 생성 실패: %s", e)
    return out


def _badge_label(meta: dict, a: dict) -> str:
    song = captions.song_line(meta)
    if song:
        return song
    title = captions._no_emoji(" ".join((a.get("title") or a.get("url") or "").split()))
    return title[:28].rstrip() + ("…" if len(title) > 28 else "")


async def run(job: MashupJob) -> None:
    async with shorts.slot():
        job.started = time.time()
        await _make(job)


async def _make(job: MashupJob) -> None:
    work = WORK / f"mashup-{job.id}"
    try:
        items = await asyncio.to_thread(
            select_analyses, job.playlist, job.analysis_ids or None,
            len(job.analysis_ids) if job.analysis_ids else None,
        )
        cut_len = job.cut_seconds or cut_seconds()
        fade = cut_fade()
        style = shorts.short_style()
        total = len(items)

        branding = await asyncio.to_thread(shorts.make_branding, work, {"width": 1080, "height": 1920})
        outro = await asyncio.to_thread(shorts.make_outro, work)
        used_comments: list[str] = []
        cut_files: list[Path] = []
        sources: list[dict] = []
        all_comments: list[dict] = []
        offset = 0.0

        for i, a in enumerate(items):
            src_dir = work / f"src_{i}"
            label_title = a.get("title") or a["url"]
            job.status = "download"
            job.detail = f"{i + 1}/{total} · {label_title}"
            video, _ = await asyncio.to_thread(download.download, a["url"], src_dir, 1080, True)

            job.status = "pick"
            info = await asyncio.to_thread(media.probe, video)
            curve = await asyncio.to_thread(media.loudness_curve, video) if info["has_audio"] else []
            if not curve:
                ln = min(cut_len, info["duration"])
                start, length = max(0.0, (info["duration"] - ln) / 2), ln
            else:
                picks = media.pick_highlights(curve, info["duration"], cut_len, 1)
                if not picks:
                    raise RuntimeError(f"영상 길이를 읽지 못했습니다: {label_title}")
                start, length = picks[0]

            meta = a["result"].get("meta") or {}
            job.status = "caption"
            job.detail = f"{i + 1}/{total} · 자막·멘트"
            cap = await asyncio.to_thread(
                _cut_captions, video, src_dir, start, length, meta, info["has_audio"], used_comments,
            )
            cut_comments = cap.get("comments") or []
            used_comments += [c["text"] for c in cut_comments]
            for c in cut_comments:
                all_comments.append({"start": round(offset + float(c["start"]), 2), "text": c["text"]})

            video_top = media.short_video_top(info.get("width", 0), info.get("height", 0))
            layers = [(branding, None)] if branding else []
            layers += await asyncio.to_thread(
                media.mashup_overlays,
                work / f"ov_{i}",
                video_top,
                i + 1,
                total,
                _badge_label(meta, a),
                cut_comments or cap["comment"],
                cap["speech"],
                length,
                bool(branding),
            )

            job.status = "render"
            job.detail = f"{i + 1}/{total} · 컷 렌더"
            cut_mp4 = work / f"cut_{i:02d}.mp4"
            await asyncio.to_thread(
                media.render_mashup_cut, video, cut_mp4, start, length,
                info["has_audio"], layers, style, fade,
            )
            shutil.rmtree(src_dir, ignore_errors=True)

            cut_files.append(cut_mp4)
            sources.append({
                "analysis_id": a["id"],
                "title": a.get("title") or "",
                "song": a.get("song") or captions.song_line(meta).lstrip("♪ ").strip(),
                "url": a["url"],
                "start": start,
                "length": length,
                "offset": round(offset, 2),
                "comments": [c["text"] for c in cut_comments],
            })
            offset += length

        job.status = "render"
        job.detail = "컷 이어 붙이는 중"
        total_len = round(offset + (shorts.outro_seconds() if outro else 0.0), 2)
        clip = store.add_clip(items[0]["id"], 0.0, total_len,
                              kind="mashup", sources=sources, playlist=job.playlist)
        job.clip_id = clip["id"]
        dst = shorts.clip_path(clip)
        await asyncio.to_thread(media.concat_mashup, [*cut_files, outro] if outro else cut_files, dst)

        avoid_titles = [t for c in store.list_mashups(job.playlist)
                        if c["id"] != clip["id"]
                        for t in [shorts._cap(c).get("title")] if t]
        ai_title = ""
        if shorts.captions_on():
            try:
                ai_title = await asyncio.to_thread(
                    captions.mashup_title, job.playlist, sources, avoid_titles,
                )
            except Exception as e:
                log.warning("모음집 제목을 짓지 못했습니다: %s", e)

        cap_data = {
            "title": ai_title,
            "comments": all_comments,
            "comment": all_comments[0]["text"] if all_comments else "",
            "cuts": [{"song": s["song"], "title": s["title"], "offset": s["offset"], "length": s["length"]}
                     for s in sources],
        }
        store.update_clip(
            clip["id"],
            path=str(dst.relative_to(ROOT)),
            title=ai_title or f"{job.playlist or '하이라이트'} 모음집 ({total}곡)",
            captions=json.dumps(cap_data, ensure_ascii=False),
        )
        shutil.rmtree(work, ignore_errors=True)

        b = shorts.upload_block()
        if b:
            job.detail = ""
            job.error = f"모음집 숏츠를 만들었습니다. {shorts.block_message(b)}"
            job.status = "done"
            return

        job.status = "upload"
        job.detail = "0%"

        def progress(p: float) -> None:
            job.detail = f"{int(p * 100)}%"

        try:
            await asyncio.to_thread(shorts.upload_clip, clip["id"], progress)
        except youtube_api.YouTubeError as e:
            job.error = f"모음집은 만들었지만 업로드 실패: {str(e)[:300]}"
        job.detail = ""
        job.status = "done"
    except Exception as e:
        log.exception("모음집 숏츠 작업 %s 실패", job.id)
        job.status, job.error = "error", str(e)[:500]
    finally:
        shutil.rmtree(work, ignore_errors=True)
