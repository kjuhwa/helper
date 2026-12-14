"""보관함 항목으로 숏츠를 자동으로 만들어 유튜브에 비공개로 올린다.

영상 받기(1080p 이하) → 소리가 가장 큰 구간(절정) 고르기 → 세로 9:16 렌더 → 비공개 업로드.
업로드는 내 채널에 영상이 생기므로 버튼을 눌렀을 때만 돈다 (할당량 1개 약 100, 하루 기본 10,000).
"""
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

from . import download, media, store, transcribe, youtube_api
from .llm import captions

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
CLIPS = ROOT / "data" / "clips"
WORK = ROOT / "work"

STEP_LABELS = {
    "queued": "대기 중",
    "download": "원본 영상 받기 (1080p)",
    "pick": "하이라이트 구간 찾기",
    "caption": "자막·멘트 만들기 (음성 인식 + AI)",
    "render": "세로 영상 만들기",
    "upload": "유튜브에 비공개 업로드",
    "done": "완료",
    "error": "오류",
}
FINISHED = {"done", "error"}
UPLOAD_UNITS = 100   # videos.insert (예전 1,600에서 내려감)


def short_seconds() -> float:
    return float(os.getenv("HELPER_SHORT_SECONDS", "45"))


SHORTS_HARD_MAX = 20   # 아주 긴 영상(공연 전체)에서 수십 개가 생기지 않게


def shorts_per_video() -> int:
    """버튼 한 번에 만들 최대 개수. 0(기본) = 쓸 만한 하이라이트를 모두 (최대 20개)."""
    n = int(os.getenv("HELPER_SHORTS_PER_VIDEO", "0") or 0)
    return SHORTS_HARD_MAX if n <= 0 else min(n, SHORTS_HARD_MAX)


def branding_on() -> bool:
    return os.getenv("HELPER_SHORT_BRANDING", "1").strip().lower() not in ("0", "false", "no", "")


def captions_on() -> bool:
    return os.getenv("HELPER_SHORT_CAPTIONS", "1").strip().lower() not in ("0", "false", "no", "")


def outro_on() -> bool:
    return os.getenv("HELPER_SHORT_OUTRO", "1").strip().lower() not in ("0", "false", "no", "")


def outro_seconds() -> float:
    return max(1.0, min(6.0, float(os.getenv("HELPER_SHORT_OUTRO_SECONDS", "2.5") or 2.5)))


def short_style() -> str:
    """화면 스타일. "pencil" = 흑백 연필 그림, "colorpencil" = 색연필로 색칠한 연필 그림, 그 밖(기본)은 원본 영상 그대로."""
    s = os.getenv("HELPER_SHORT_STYLE", "").strip().lower()
    return s if s in ("pencil", "colorpencil") else ""


def clip_position(start: float, length: float, duration: float) -> dict:
    """영상 안에서 이 클립이 어디쯤인지 (멘트 소재용)."""
    mid = (start + length / 2) / duration if duration else 0.5
    where = "초반" if mid < 0.3 else "중반" if mid < 0.7 else "후반" if mid < 0.9 else "엔딩"
    return {"구간": f"{_mmss(start)}–{_mmss(start + length)}", "영상 전체 길이": _mmss(duration),
            "위치": where}


FRAME_AT = (0.08, 0.33, 0.58, 0.83)   # 클립 길이 대비 프레임 위치 (멘트 3~4개 소재)


def make_captions(video: Path, work: Path, start: float, length: float, meta: dict,
                  has_audio: bool, duration: float = 0, avoid: list[str] | None = None) -> dict:
    """아래쪽 문구 {comment, speech, song}. 음성 인식·AI가 실패해도 곡 표시는 남긴다.

    멘트가 클립마다 달라지도록 이 클립의 프레임·위치와 이미 쓴 멘트(avoid)를 함께 넘긴다.
    """
    out = {"comment": "", "comments": [], "speech": [], "song": captions.song_line(meta)}
    if not captions_on():
        return out
    segments = []
    if has_audio:
        wav = media.extract_wav(video, work / f"clip_{start:.0f}.wav", start, length)
        if wav:
            try:
                segments = transcribe.transcribe(wav)
            except Exception as e:
                log.warning("음성 인식 실패: %s", e)
    # 멘트가 장면 따라 바뀌도록 클립 곳곳의 프레임을 시각과 함께 넘긴다
    rel = [round(length * f, 1) for f in FRAME_AT]
    frames = media.extract_frames_at(video, work / f"frames_{start:.0f}", [start + t for t in rel])
    try:
        out.update(captions.generate(meta, segments, length, frames,
                                     clip_position(start, length, duration), avoid,
                                     rel[:len(frames)]))
    except Exception as e:
        log.warning("숏츠 멘트·자막을 만들지 못했습니다: %s", e)
    return out


def make_branding(work: Path, info: dict) -> Path | None:
    """내 채널 프로필·이름·@핸들 띠. 채널 정보를 못 가져오면 없이 만든다."""
    if not branding_on():
        return None
    try:
        ch = youtube_api.channel_info()
        if not ch.get("title"):
            return None
        return media.make_branding(work / "branding.png", ch["title"], ch.get("handle", ""),
                                   Path(ch["avatar"]) if ch.get("avatar") else None,
                                   media.short_video_top(info.get("width", 0), info.get("height", 0)))
    except Exception as e:
        log.warning("채널 정보를 숏츠에 넣지 못했습니다: %s", e)
        return None


def make_outro(work: Path) -> Path | None:
    """내 채널 홍보 아웃트로 mp4. 채널 정보를 못 가져오면 없이 만든다."""
    if not outro_on():
        return None
    try:
        ch = youtube_api.channel_info()
        if not ch.get("title"):
            return None
        avatar = Path(ch["avatar"]) if ch.get("avatar") else None
        card = media.make_outro_card(work / "outro.png", ch["title"], ch.get("handle", ""), avatar)
        return media.render_outro_clip(card, work / "outro.mp4", outro_seconds())
    except Exception as e:
        log.warning("채널 아웃트로를 만들지 못했습니다: %s", e)
        return None


def _render_with_outro(video: Path, dst: Path, start: float, length: float, has_audio: bool,
                       layers: list[tuple], style: str, outro: Path | None) -> Path:
    if not outro:
        return media.render_short(video, dst, start, length, has_audio, layers, style)
    main_tmp = dst.with_suffix(".main.mp4")
    try:
        media.render_short(video, main_tmp, start, length, has_audio, layers, style)
        return media.append_outro(main_tmp, outro, dst)
    finally:
        main_tmp.unlink(missing_ok=True)


@dataclass
class ShortJob:
    id: str
    analysis_id: str
    status: str = "queued"
    detail: str = ""
    error: str = ""
    clip_ids: list[str] = field(default_factory=list)
    started: float = field(default_factory=time.time)

    def public(self) -> dict:
        return {"id": self.id, "analysis_id": self.analysis_id, "status": self.status,
                "status_label": STEP_LABELS.get(self.status, self.status), "detail": self.detail,
                "error": self.error, "finished": self.status in FINISHED,
                "clips": [c for c in (store.get_clip(i) for i in self.clip_ids) if c]}


JOBS: dict[str, ShortJob] = {}
_slot: asyncio.Semaphore | None = None   # ffmpeg 렌더·업로드는 무거우니 한 번에 하나


def slot() -> asyncio.Semaphore:
    global _slot
    if _slot is None:
        _slot = asyncio.Semaphore(1)
    return _slot


def active_job(analysis_id: str) -> ShortJob | None:
    for j in JOBS.values():
        if j.analysis_id == analysis_id and j.status not in FINISHED:
            return j
    return None


def latest_job(analysis_id: str) -> ShortJob | None:
    jobs = [j for j in JOBS.values() if j.analysis_id == analysis_id]
    return max(jobs, key=lambda j: j.started) if jobs else None


def new_job(analysis_id: str) -> ShortJob:
    job = ShortJob(id=uuid.uuid4().hex[:12], analysis_id=analysis_id)
    JOBS[job.id] = job
    return job


def clip_path(clip: dict) -> Path:
    return CLIPS / clip["analysis_id"] / f"{clip['id']}.mp4"


def _is_fatal(msg: str) -> bool:
    """할당량·인증 문제는 다음 업로드도 똑같이 실패한다."""
    return any(s in msg for s in ("quota", "uploadLimitExceeded", "연결되어 있지", "인증이 만료",
                                  "연결 설정"))


# ---- 업로드 제한 ----
# 채널 하루 업로드 개수 제한(uploadLimitExceeded)이나 API 할당량(quotaExceeded)에 한 번 걸리면
# 풀릴 때까지 다음 업로드도 똑같이 실패한다. 계속 두드리지 않도록 앱 전체에서 업로드를 쉰다.
BLOCK_FILE = ROOT / "data" / "upload_block.json"
LIMIT_BLOCK_HOURS = 24          # 업로드 개수 제한은 기준이 공개돼 있지 않아 하루 쉰다
PT = 8 * 3600                   # 할당량은 태평양 시간 자정에 초기화 (서머타임은 무시, 최대 1시간 늦게 풀림)


def upload_block() -> dict | None:
    """{"until": epoch, "reason": ...} — 쉬는 중이 아니면 None."""
    try:
        b = json.loads(BLOCK_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return b if b.get("until", 0) > time.time() else None


def block_uploads(msg: str, at: float | None = None) -> dict | None:
    """업로드 오류가 제한 때문이면 쉬는 시간을 기록한다."""
    at = time.time() if at is None else at
    if "uploadLimitExceeded" in msg or "exceeded the number of videos" in msg:
        until, reason = at + LIMIT_BLOCK_HOURS * 3600, "채널 하루 업로드 개수 제한"
    elif "quota" in msg.lower():
        until, reason = ((at - PT) // 86400 + 1) * 86400 + PT, "YouTube API 하루 할당량"
    else:
        return None
    b = {"until": until, "reason": reason, "at": at}
    BLOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    BLOCK_FILE.write_text(json.dumps(b, ensure_ascii=False), encoding="utf-8")
    log.warning("업로드를 %s까지 쉽니다 (%s)", time.strftime("%m-%d %H:%M", time.localtime(until)), reason)
    return b


def clear_upload_block() -> None:
    BLOCK_FILE.unlink(missing_ok=True)


def block_message(b: dict) -> str:
    return (f"{b['reason']}에 걸려 {time.strftime('%m/%d %H:%M', time.localtime(b['until']))}까지 "
            "업로드를 쉽니다 (uploadLimitExceeded).")


def upload_clip(cid: str, on_progress=None, force: bool = False) -> dict:
    """만들어 둔 숏츠 파일을 올린다. 실패하면 clip.error에 남기고 YouTubeError를 다시 던진다.

    업로드 제한으로 쉬는 중이면 유튜브에 요청하지 않고 바로 실패한다 (force=True면 그래도 시도).
    """
    b = None if force else upload_block()
    if b:
        raise youtube_api.YouTubeError(block_message(b))
    clip = store.get_clip(cid)
    a = store.get(clip["analysis_id"]) if clip else None
    if not clip or not a:
        raise youtube_api.YouTubeError("숏츠 또는 보관함 항목을 찾을 수 없습니다.")
    if clip["youtube_id"]:
        return clip
    path = clip_path(clip)
    if not path.is_file():
        raise youtube_api.YouTubeError("숏츠 파일이 없습니다. 다시 만들어 주세요.")
    if clip.get("kind") == "mashup":
        try:
            sources = json.loads(clip.get("sources") or "[]") or []
        except ValueError:
            sources = []
        metas = [((store.get(s.get("analysis_id", "")) or {}).get("result") or {}).get("meta") or {}
                 for s in sources]
        snippet = youtube_api.mashup_meta(clip.get("playlist") or "", sources,
                                          _cap(clip).get("title", ""), metas)
    else:
        siblings = store.list_clips(a["id"])
        part = siblings.index(next(c for c in siblings if c["id"] == cid)) + 1 if len(siblings) > 1 else 0
        snippet = youtube_api.short_meta(a["result"].get("meta") or {}, a["url"], part, _cap(clip).get("title", ""))
    try:
        res = youtube_api.upload_short(path, snippet, on_progress)
    except youtube_api.YouTubeError as e:
        store.update_clip(cid, error=str(e)[:500])
        block_uploads(str(e))
        raise
    clear_upload_block()   # 올라갔으면 제한이 풀린 것
    return store.update_clip(cid, youtube_id=res["video_id"], uploaded_at=res["uploaded_at"],
                             title=snippet["title"], error="", privacy="private",
                             publish_at=res.get("publish_at", 0.0))


async def run(job: ShortJob) -> None:
    async with slot():
        job.started = time.time()
        await _make(job)


async def _make(job: ShortJob) -> None:
    work = WORK / f"short-{job.id}"
    try:
        a = store.get(job.analysis_id)
        if not a:
            raise RuntimeError("보관함 항목을 찾을 수 없습니다.")

        job.status = "download"
        video, _ = await asyncio.to_thread(download.download, a["url"], work, 1080, True)

        job.status = "pick"
        info = await asyncio.to_thread(media.probe, video)
        curve = await asyncio.to_thread(media.loudness_curve, video) if info["has_audio"] else []
        made = [(c["start"], c["length"]) for c in store.list_clips(job.analysis_id)]
        if not curve:   # 소리가 없으면 가운데 구간 (한 번만)
            if made:
                raise RuntimeError("소리가 없는 영상이라 하이라이트를 더 고를 수 없습니다.")
            length = min(short_seconds(), info["duration"])
            picks = [(max(0.0, (info["duration"] - length) / 2), length)]
        else:
            picks = media.pick_highlights(curve, info["duration"], short_seconds(), shorts_per_video(),
                                          exclude=made)
            if not picks and made:
                raise RuntimeError(f"이미 만든 숏츠 {len(made)}개 말고는 쓸 만한 하이라이트가 없습니다 "
                                   "(남은 구간은 절정보다 많이 조용합니다).")
        if not picks:
            raise RuntimeError("영상 길이를 읽지 못해 구간을 고를 수 없습니다.")

        branding = await asyncio.to_thread(make_branding, work, info)
        outro = await asyncio.to_thread(make_outro, work)
        video_top = media.short_video_top(info.get("width", 0), info.get("height", 0))
        meta = a["result"].get("meta") or {}
        used = [c for x in store.list_clips(job.analysis_id) for c in _comments(x)]
        for i, (start, length) in enumerate(picks):
            job.detail = f"{i + 1}/{len(picks)} · {_mmss(start)}–{_mmss(start + length)}"
            clip = store.add_clip(job.analysis_id, start, length)
            job.clip_ids.append(clip["id"])

            job.status = "caption"
            cap = await asyncio.to_thread(make_captions, video, work, start, length, meta,
                                          info["has_audio"], info["duration"], used)
            used += [c["text"] for c in cap.get("comments") or []]
            cap["title"] = await asyncio.to_thread(make_title, meta, cap, start, length,
                                                   info["duration"], job.analysis_id)
            layers = [(branding, None)] if branding else []
            layers += await asyncio.to_thread(media.caption_overlays, work / f"cap{i}", video_top,
                                              cap.get("comments") or cap["comment"], cap["speech"],
                                              cap["song"], length)

            job.status = "render"
            dst = clip_path(clip)
            await asyncio.to_thread(_render_with_outro, video, dst, start, length,
                                    info["has_audio"], layers, short_style(), outro)
            store.update_clip(clip["id"], path=str(dst.relative_to(ROOT)),
                              captions=json.dumps(cap, ensure_ascii=False))
        shutil.rmtree(work, ignore_errors=True)   # 원본은 더 필요 없음

        b = upload_block()
        if b:   # 만든 숏츠는 남겨 두고 업로드만 건너뛴다
            job.detail = ""
            job.error = f"숏츠 {len(job.clip_ids)}개를 만들었습니다. {block_message(b)} 풀린 뒤 '남은 숏츠 모두 업로드'를 누르세요."
            job.status = "done"
            return
        job.status = "upload"
        failed = []
        for i, cid in enumerate(job.clip_ids):
            prefix = f"{i + 1}/{len(job.clip_ids)}"
            job.detail = prefix

            def progress(p: float, prefix=prefix) -> None:
                job.detail = f"{prefix} · {int(p * 100)}%"

            try:
                await asyncio.to_thread(upload_clip, cid, progress)
            except youtube_api.YouTubeError as e:
                failed.append(str(e))
                if _is_fatal(str(e)):
                    break
        job.detail = ""
        if failed:
            job.error = f"업로드 {len(failed)}개 실패: {failed[0][:300]}"
        job.status = "done"
    except Exception as e:
        log.exception("숏츠 작업 %s 실패", job.id)
        job.status, job.error = "error", str(e)[:500]
    finally:
        shutil.rmtree(work, ignore_errors=True)


def is_old_style(clip: dict) -> bool:
    """시간별 멘트(comments)가 없는 예전 스타일 숏츠."""
    try:
        cap = json.loads(clip.get("captions") or "{}") or {}
    except ValueError:
        return True
    return "comments" not in cap


def remake(analysis_id: str, say=print) -> list[str]:
    """예전 스타일 숏츠를 같은 구간으로 새 스타일(글씨체·바뀌는 멘트·움직임)로 다시 렌더한다.

    올렸던 영상은 유튜브에서 파일을 바꿀 수 없으므로 old_youtube_id로 옮기고
    youtube_id를 비운다 (새로 올리기 전까지 '업로드 안 됨'). 다시 만든 clip id 목록을 돌려준다.
    """
    a = store.get(analysis_id)
    clips = [c for c in store.list_clips(analysis_id) if is_old_style(c)]
    if not a or not clips:
        return []
    work = WORK / f"remake-{analysis_id}"
    done = []
    try:
        video, _ = download.download(a["url"], work, 1080, True)
        info = media.probe(video)
        branding = make_branding(work, info)
        outro = make_outro(work)
        video_top = media.short_video_top(info.get("width", 0), info.get("height", 0))
        meta = a["result"].get("meta") or {}
        used = [c for x in store.list_clips(analysis_id) if not is_old_style(x) for c in _comments(x)]
        for i, clip in enumerate(clips):
            start, length = clip["start"], clip["length"]
            say(f"  {i + 1}/{len(clips)} {_mmss(start)}–{_mmss(start + length)}")
            cap = make_captions(video, work, start, length, meta, info["has_audio"],
                                info["duration"], used)
            used += [c["text"] for c in cap.get("comments") or []]
            cap["title"] = make_title(meta, cap, start, length, info["duration"], analysis_id, clip["id"])
            layers = [(branding, None)] if branding else []
            layers += media.caption_overlays(work / f"cap{i}", video_top,
                                             cap.get("comments") or cap["comment"], cap["speech"],
                                             cap["song"], length)
            dst = clip_path(clip)
            tmp = dst.with_suffix(".new.mp4")
            _render_with_outro(video, tmp, start, length, info["has_audio"], layers, short_style(), outro)
            tmp.replace(dst)
            fields = {"path": str(dst.relative_to(ROOT)), "error": "",
                      "captions": json.dumps(cap, ensure_ascii=False)}
            if clip["youtube_id"]:
                fields.update(old_youtube_id=clip["youtube_id"], youtube_id="", uploaded_at=0)
            store.update_clip(clip["id"], **fields)
            say("    멘트: " + " → ".join(c["text"] for c in cap.get("comments") or []))
            done.append(clip["id"])
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return done


def _cap(clip: dict) -> dict:
    try:
        return json.loads(clip.get("captions") or "{}") or {}
    except ValueError:
        return {}


def make_title(meta: dict, cap: dict, start: float, length: float, duration: float,
               analysis_id: str, skip_id: str = "") -> str:
    """이 숏츠만의 제목 (#Shorts 없이). 같은 영상의 다른 숏츠 제목과 겹치지 않게. 실패하면 빈 값
    → 업로드할 때 원본 제목 + 번호로 대신한다."""
    if not captions_on():
        return ""
    avoid = [t for c in store.list_clips(analysis_id) if c["id"] != skip_id
             for t in [_cap(c).get("title")] if t]
    try:
        return captions.short_title(meta, cap, clip_position(start, length, duration)
                                    if duration else None, avoid)
    except Exception as e:
        log.warning("숏츠 제목을 짓지 못했습니다: %s", e)
        return ""


def retitle(analysis_id: str, say=print) -> int:
    """이미 만든 숏츠의 제목을 클립 장면 기준으로 다시 짓고, 올린 숏츠는 유튜브 제목도 바꾼다."""
    a = store.get(analysis_id)
    if not a:
        return 0
    meta = a["result"].get("meta") or {}
    clips = store.list_clips(analysis_id)
    for c in clips:   # 서로 겹치지 않게 새로 짓기 전에 예전 AI 제목을 비운다
        cap = _cap(c)
        if cap.get("title"):
            cap.pop("title")
            store.update_clip(c["id"], captions=json.dumps(cap, ensure_ascii=False))
    n = 0
    for i, c in enumerate(store.list_clips(analysis_id)):
        cap = _cap(c)
        title = make_title(meta, cap, c["start"], c["length"], 0, analysis_id, c["id"])
        if not title:
            say(f"  {i + 1}/{len(clips)} 제목을 짓지 못해 그대로 둠")
            continue
        cap["title"] = title
        part = i + 1 if len(clips) > 1 else 0
        full = youtube_api.short_meta(meta, a["url"], part, title)["title"]
        if c["youtube_id"]:
            youtube_api.update_title(c["youtube_id"], full)
        store.update_clip(c["id"], captions=json.dumps(cap, ensure_ascii=False),
                          title=full if c["youtube_id"] else c["title"])
        say(f"  {i + 1}/{len(clips)} {full}")
        n += 1
    return n


def _comments(clip: dict) -> list[str]:
    """숏츠에 넣었던 멘트들 (예전 숏츠는 comment 하나)."""
    try:
        cap = json.loads(clip.get("captions") or "{}") or {}
    except ValueError:
        return []
    texts = [c.get("text", "") for c in cap.get("comments") or []] or [cap.get("comment", "")]
    return [t for t in texts if t]


def _mmss(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 60}:{sec % 60:02d}"


def delete_files(analysis_id: str) -> None:
    shutil.rmtree(CLIPS / analysis_id, ignore_errors=True)
