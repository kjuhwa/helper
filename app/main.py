"""YouTube 업로드 메타데이터 헬퍼 - FastAPI 진입점.

실행: uvicorn app.main:app --reload  →  http://localhost:8000
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import download, jobs, mashup, media, shorts, store, youtube_api
from .llm import client as llm_client

load_dotenv(Path(__file__).resolve().parent.parent / ".env")
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("helper")

STATIC = Path(__file__).resolve().parent / "static"
app = FastAPI(title="YouTube Upload Helper")
_tasks: set[asyncio.Task] = set()


@app.on_event("startup")
def _startup() -> None:
    try:
        log.info("ffmpeg: %s", media.ffmpeg_exe())
    except RuntimeError as e:
        log.error("%s", e)
    moved = store.import_legacy_cache(jobs.LEGACY_CACHE)
    if moved:
        log.info("예전 캐시 %d건을 보관함으로 옮겼습니다", moved)
    try:
        log.info("claude CLI: %s (model=%s)", llm_client.claude_exe(), llm_client.model())
    except llm_client.LLMError as e:
        log.error("%s", e)


@app.get("/api/health")
def health() -> dict:
    try:
        ff = media.ffmpeg_exe()
    except RuntimeError:
        ff = None
    try:
        cli = llm_client.claude_exe()
    except llm_client.LLMError:
        cli = None
    return {"ffmpeg": ff, "claude_cli": cli, "model": llm_client.model()}


class JobIn(BaseModel):
    url: str
    hint: str = ""
    force: bool = False
    whole_playlist: bool = False  # watch?v=...&list=... 주소일 때 재생목록 전체 분석


def _spawn(job: jobs.Job, force: bool) -> None:
    task = asyncio.create_task(jobs.run(job, force=force))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


@app.post("/api/jobs")
async def create_job(body: JobIn) -> dict:
    """영상 URL이면 작업 1개, 재생목록 URL이면 영상마다 작업을 만든 일괄 작업(batch)."""
    url = body.url.strip()
    if not url.lower().startswith(("http://", "https://")):
        raise HTTPException(400, "http(s):// 로 시작하는 영상 또는 재생목록 URL을 입력하세요")
    try:
        playlist = await asyncio.to_thread(download.expand_playlist, url, body.whole_playlist)
    except download.DownloadError as e:
        raise HTTPException(400, str(e))
    if playlist is None:
        job = jobs.new_job(url, body.hint)
        _spawn(job, body.force)
        return job.public()
    batch = jobs.new_batch(url, body.hint, playlist)
    for jid in batch.job_ids:
        _spawn(jobs.JOBS[jid], body.force)
    return batch.public()


@app.get("/api/batches")
def list_batches() -> list[dict]:
    """서버가 켜진 뒤 만든 재생목록 작업 (최신순)."""
    return [b.public() for b in sorted(jobs.BATCHES.values(), key=lambda b: -b.created)]


@app.get("/api/batches/{bid}")
def get_batch(bid: str) -> dict:
    b = jobs.BATCHES.get(bid)
    if not b:
        raise HTTPException(404, "재생목록 작업을 찾을 수 없습니다")
    return b.public()


@app.post("/api/batches/{bid}/retry")
async def retry_batch(bid: str, include_canceled: bool = False) -> dict:
    b = jobs.BATCHES.get(bid)
    if not b:
        raise HTTPException(404, "재생목록 작업을 찾을 수 없습니다")
    reset = jobs.retry_batch(b, include_canceled)
    for job in reset:
        _spawn(job, force=False)
    return {"retried": len(reset), "batch": b.public()}


@app.post("/api/batches/{bid}/cancel")
def cancel_batch(bid: str) -> dict:
    b = jobs.BATCHES.get(bid)
    if not b:
        raise HTTPException(404, "재생목록 작업을 찾을 수 없습니다")
    return {"canceled": jobs.cancel_batch(b), "batch": b.public()}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    job = jobs.JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "작업을 찾을 수 없습니다")
    return job.public()


class AnalysisPatch(BaseModel):
    meta: dict | None = None
    status: str | None = None
    memo: str | None = None


@app.get("/api/analyses")
def list_analyses(q: str = "", status: str = "", applied: str = "") -> list[dict]:
    return store.list_(q.strip(), status, applied)


@app.get("/api/analyses/{aid}")
def get_analysis(aid: str) -> dict:
    a = store.get(aid)
    if not a:
        raise HTTPException(404, "보관함에 없는 항목입니다")
    return a


@app.patch("/api/analyses/{aid}")
def patch_analysis(aid: str, body: AnalysisPatch) -> dict:
    meta = body.meta
    if meta:
        # 사용자가 고친 값도 유튜브 제한에 맞춰 보정
        from . import youtube_rules
        fixed = youtube_rules.apply({**meta, "warnings": []})
        meta = {k: fixed[k] for k in meta if k in fixed}
    try:
        a = store.update(aid, meta=meta, status=body.status, memo=body.memo)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not a:
        raise HTTPException(404, "보관함에 없는 항목입니다")
    return a


@app.delete("/api/analyses/{aid}")
def delete_analysis(aid: str) -> dict:
    if not store.delete(aid):
        raise HTTPException(404, "보관함에 없는 항목입니다")
    shorts.delete_files(aid)   # 유튜브에 올린 숏츠는 그대로 둔다
    return {"ok": True}


# ---------------- 숏츠 ----------------
@app.get("/api/analyses/{aid}/shorts")
def list_shorts(aid: str) -> dict:
    job = shorts.active_job(aid) or shorts.latest_job(aid)
    return {"clips": store.list_clips(aid), "job": job.public() if job else None,
            "seconds": shorts.short_seconds(), "per_video": shorts.shorts_per_video(),
            "upload_units": shorts.UPLOAD_UNITS, "upload_block": shorts.upload_block()}


@app.post("/api/analyses/{aid}/shorts")
async def make_shorts(aid: str) -> dict:
    """하이라이트를 골라 세로 숏츠를 만들고 유튜브에 비공개로 올린다 (백그라운드)."""
    if not store.get(aid):
        raise HTTPException(404, "보관함에 없는 항목입니다")
    if not youtube_api.status().get("connected"):
        raise HTTPException(400, "유튜브 계정이 연결되어 있지 않습니다. '유튜브 연결'을 먼저 누르세요.")
    job = shorts.active_job(aid)
    if not job:
        job = shorts.new_job(aid)
        task = asyncio.create_task(shorts.run(job))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    return job.public()


@app.get("/api/clips")
def all_clips() -> list[dict]:
    """보관함 '숏츠' 폴더: 만든 숏츠 전부 (최신순)."""
    return store.list_all_clips()


@app.get("/api/shorts/jobs/{jid}")
def get_short_job(jid: str) -> dict:
    job = shorts.JOBS.get(jid)
    if not job:
        raise HTTPException(404, "숏츠 작업을 찾을 수 없습니다")
    return job.public()


class MashupIn(BaseModel):
    playlist: str = ""
    analysis_ids: list[str] | None = None
    cut_seconds: float | None = None


@app.get("/api/mashups")
def list_mashups(playlist: str = "") -> dict:
    """특정 재생목록(또는 전체)의 모음집 숏츠와 진행 중인 작업·설정값."""
    job = mashup.active_job(playlist) or mashup.latest_job(playlist)
    return {
        "clips": store.list_mashups(playlist),
        "job": job.public() if job else None,
        "cut_seconds": mashup.cut_seconds(),
        "cut_count": mashup.cut_count(),
        "upload_units": shorts.UPLOAD_UNITS,
        "upload_block": shorts.upload_block(),
    }


@app.post("/api/mashups")
async def create_mashup(body: MashupIn) -> dict:
    """재생목록(또는 선택한 영상들)에서 하이라이트 1구간씩 뽑아 모음집 숏츠 1편을 만들고 비공개 업로드한다."""
    if not youtube_api.status().get("connected"):
        raise HTTPException(400, "유튜브 계정이 연결되어 있지 않습니다. '유튜브 연결'을 먼저 누르세요.")
    try:
        picked = await asyncio.to_thread(
            mashup.select_analyses, body.playlist, body.analysis_ids,
            len(body.analysis_ids) if body.analysis_ids else None,
        )
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    job = mashup.active_job(body.playlist)
    if not job:
        job = mashup.new_job(body.playlist, [a["id"] for a in picked], body.cut_seconds)
        task = asyncio.create_task(mashup.run(job))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    return job.public()


@app.get("/api/mashups/jobs/{jid}")
def get_mashup_job(jid: str) -> dict:
    job = mashup.JOBS.get(jid)
    if not job:
        raise HTTPException(404, "모음집 숏츠 작업을 찾을 수 없습니다")
    return job.public()


@app.get("/api/clips/{cid}/file")
def clip_file(cid: str) -> FileResponse:
    clip = store.get_clip(cid)
    path = shorts.clip_path(clip) if clip else None
    if not path or not path.is_file():
        raise HTTPException(404, "숏츠 파일이 없습니다")
    return FileResponse(path, media_type="video/mp4", filename=f"short-{cid}.mp4")


@app.get("/api/clips/{cid}/thumb")
async def clip_thumb(cid: str) -> FileResponse:
    """숏츠 한 장면 (보관함 숏츠 폴더용). 원본이 비공개면 유튜브 썸네일이 안 보여서 직접 뽑는다."""
    clip = store.get_clip(cid)
    path = shorts.clip_path(clip) if clip else None
    if not path or not path.is_file():
        raise HTTPException(404, "숏츠 파일이 없습니다")
    jpg = path.with_suffix(".jpg")
    if not jpg.is_file() or jpg.stat().st_mtime < path.stat().st_mtime:   # 다시 만들면 새로
        await asyncio.to_thread(media._run, ["-y", "-ss", "3", "-i", str(path), "-frames:v", "1",
                                             "-vf", "scale=240:-2", "-q:v", "4", str(jpg)])
    if not jpg.is_file():
        raise HTTPException(404, "장면을 뽑지 못했습니다")
    return FileResponse(jpg, media_type="image/jpeg")


@app.post("/api/clips/{cid}/upload")
async def retry_clip_upload(cid: str, force: bool = False) -> dict:
    """업로드에 실패한 숏츠를 다시 올린다. force=1 이면 업로드 제한으로 쉬는 중이어도 시도한다."""
    if not store.get_clip(cid):
        raise HTTPException(404, "숏츠를 찾을 수 없습니다")
    try:
        clip = await asyncio.to_thread(shorts.upload_clip, cid, None, force)
    except youtube_api.YouTubeError as e:
        raise HTTPException(400, str(e))
    return clip


@app.post("/api/clips/refresh-status")
async def refresh_clip_status() -> dict:
    """올린 숏츠의 공개 상태·예약 시각을 유튜브에서 다시 읽는다 (50개에 1단위)."""
    clips = [c for c in store.list_all_clips() if c["youtube_id"]]
    try:
        st = await asyncio.to_thread(youtube_api.video_statuses, [c["youtube_id"] for c in clips])
    except youtube_api.YouTubeError as e:
        raise HTTPException(400, str(e))
    missing = 0
    for c in clips:
        s = st.get(c["youtube_id"])
        if s:
            store.update_clip(c["id"], privacy=s["privacy"], publish_at=s["publish_at"])
        else:
            missing += 1
            store.update_clip(c["id"], privacy="missing", publish_at=0.0)
    return {"checked": len(clips), "missing": missing, "units": -(-len(clips) // 50)}


@app.get("/api/youtube/status")
def youtube_status() -> dict:
    return youtube_api.status()


@app.get("/api/youtube/auth")
def youtube_auth() -> RedirectResponse:
    try:
        return RedirectResponse(youtube_api.auth_url())
    except youtube_api.YouTubeError as e:
        raise HTTPException(400, str(e))


@app.get("/api/youtube/callback")
def youtube_callback(request: Request) -> RedirectResponse:
    try:
        youtube_api.finish_auth(str(request.url))
    except Exception as e:
        log.error("유튜브 인증 실패: %s", e)
        return RedirectResponse("/?youtube=fail")
    return RedirectResponse("/?youtube=ok")


@app.post("/api/youtube/disconnect")
def youtube_disconnect() -> dict:
    youtube_api.disconnect()
    return {"ok": True}


@app.post("/api/analyses/{aid}/apply")
def apply_analysis(aid: str) -> dict:
    """보관함 항목을 실제 유튜브 영상에 반영한다 (되돌리려면 유튜브에서 직접 수정)."""
    a = store.get(aid)
    if not a:
        raise HTTPException(404, "보관함에 없는 항목입니다")
    try:
        res = youtube_api.apply_meta(a["url"], a["result"].get("meta") or {})
    except youtube_api.YouTubeError as e:
        raise HTTPException(400, str(e))
    updated = store.mark_applied(aid, res["applied_at"])
    return {"ok": True, "applied": res, "analysis": updated}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
