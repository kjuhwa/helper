"""보관함 메타데이터를 내 유튜브 영상에 직접 반영 (YouTube Data API v3).

OAuth 설정 (한 번만):
1. Google Cloud Console에서 프로젝트를 만들고 YouTube Data API v3를 켠다.
2. "사용자 인증 정보 > OAuth 클라이언트 ID > 웹 애플리케이션"을 만든다.
3. 승인된 리디렉션 URI에 http://localhost:8000/api/youtube/callback 을 넣는다.
4. .env 에 YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET 를 적는다.

videos.update 는 내 채널이 소유한 영상에만 쓸 수 있다.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
TOKEN_PATH = ROOT / "data" / "youtube_token.json"

# videos.update 와 channels.list(mine) 에 필요한 최소 범위
SCOPES = ["https://www.googleapis.com/auth/youtube"]
AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"

# compose 가 내놓는 카테고리 이름 → 유튜브 categoryId
CATEGORY_IDS = {"Music": "10", "Entertainment": "24", "People & Blogs": "22"}

log = logging.getLogger(__name__)
_lock = threading.Lock()
# PKCE: 동의 화면으로 보낼 때 만든 code_verifier 를 콜백까지 들고 있어야 한다 {state: verifier}
_pending: dict[str, str] = {}

_YT_ID = re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/|live/)|youtu\.be/)([\w-]{11})")


class YouTubeError(RuntimeError):
    pass


def video_id(url: str) -> str:
    m = _YT_ID.search(url or "")
    if not m:
        raise YouTubeError("유튜브 영상 주소가 아니라서 적용할 수 없습니다.")
    return m.group(1)


def redirect_uri() -> str:
    return os.getenv("YOUTUBE_REDIRECT_URI", "http://localhost:8000/api/youtube/callback")


def _client() -> tuple[str, str]:
    cid = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    if not cid or not secret:
        raise YouTubeError(
            "유튜브 연결 설정이 없습니다. .env 에 YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET 를 넣으세요.")
    return cid, secret


def is_configured() -> bool:
    try:
        _client()
    except YouTubeError:
        return False
    return True


def _allow_http_localhost() -> None:
    """oauthlib 은 기본적으로 http 콜백을 거부한다.

    이 앱은 http://localhost 에서만 도는 로컬 도구이고, 콜백은 내 PC 안에서만 오간다.
    외부 호스트를 리디렉션으로 쓰는 경우에는 풀어 주지 않는다.
    """
    uri = redirect_uri()
    host = urlparse(uri).hostname or ""
    if uri.startswith("http://") and host in ("localhost", "127.0.0.1", "::1"):
        os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"


def _flow():
    from google_auth_oauthlib.flow import Flow

    _allow_http_localhost()

    cid, secret = _client()
    cfg = {"web": {"client_id": cid, "client_secret": secret,
                   "auth_uri": AUTH_URI, "token_uri": TOKEN_URI,
                   "redirect_uris": [redirect_uri()]}}
    return Flow.from_client_config(cfg, scopes=SCOPES, redirect_uri=redirect_uri())


def auth_url() -> str:
    """구글 동의 화면 주소. refresh token을 받으려면 offline + consent 가 필요하다."""
    flow = _flow()
    url, state = flow.authorization_url(access_type="offline", prompt="consent",
                                        include_granted_scopes="true")
    with _lock:
        if len(_pending) > 10:   # 중간에 그만둔 시도가 쌓이지 않게
            _pending.clear()
        _pending[state] = flow.code_verifier
    return url


def finish_auth(full_url: str) -> dict:
    """콜백 주소로 토큰을 받아 저장한다.

    auth_url() 과 콜백은 서로 다른 요청이라 Flow 객체가 새로 만들어진다.
    PKCE code_verifier 를 state 로 찾아 넘겨주지 않으면 invalid_grant 가 난다.
    """
    state = (parse_qs(urlparse(full_url).query).get("state") or [""])[0]
    with _lock:
        verifier = _pending.pop(state, None)
    if verifier is None:
        raise YouTubeError("인증 요청을 찾을 수 없습니다. '유튜브 연결'을 다시 눌러 주세요(서버를 재시작했거나 오래된 링크입니다).")
    flow = _flow()
    flow.code_verifier = verifier
    flow.fetch_token(authorization_response=full_url)
    _save(flow.credentials)
    return status()


def _save(creds) -> None:
    TOKEN_PATH.parent.mkdir(exist_ok=True)
    with _lock:
        TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")
    os.chmod(TOKEN_PATH, 0o600)


def _load():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not TOKEN_PATH.is_file():
        raise YouTubeError("유튜브 계정이 연결되어 있지 않습니다. '유튜브 연결'을 먼저 누르세요.")
    creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)
    if not creds.valid:
        if not (creds.expired and creds.refresh_token):
            raise YouTubeError("유튜브 인증이 만료되었습니다. 다시 연결해 주세요.")
        creds.refresh(Request())
        _save(creds)
    return creds


def disconnect() -> None:
    with _lock:
        TOKEN_PATH.unlink(missing_ok=True)


def _service():
    from googleapiclient.discovery import build

    return build("youtube", "v3", credentials=_load(), cache_discovery=False)


def status() -> dict:
    """UI가 버튼 상태를 정하는 데 쓰는 연결 상태."""
    if not is_configured():
        return {"configured": False, "connected": False, "channel": ""}
    if not TOKEN_PATH.is_file():
        return {"configured": True, "connected": False, "channel": ""}
    try:
        res = _service().channels().list(part="snippet", mine=True).execute()
    except Exception as e:
        log.warning("유튜브 연결 확인 실패: %s", e)
        return {"configured": True, "connected": False, "channel": "", "error": str(e)[:200]}
    items = res.get("items") or []
    name = (items[0]["snippet"]["title"] if items else "")
    return {"configured": True, "connected": True, "channel": name}


def merge_description(description: str, hashtags: list[str]) -> str:
    """유튜브는 해시태그를 설명란에서 읽으므로, 설명에 없으면 끝에 붙인다."""
    desc = (description or "").rstrip()
    tags = [h for h in (hashtags or []) if h.strip()]
    if not tags:
        return desc
    if any(h in desc for h in tags):
        return desc
    return f"{desc}\n\n{' '.join(tags)}".strip()


def apply_meta(url: str, meta: dict) -> dict:
    """보관함 항목의 제목·설명·태그·카테고리를 실제 유튜브 영상에 반영한다."""
    vid = video_id(url)
    svc = _service()

    cur = svc.videos().list(part="snippet,status", id=vid).execute()
    items = cur.get("items") or []
    if not items:
        raise YouTubeError(
            "내 채널에서 이 영상을 찾을 수 없습니다. 영상을 소유한 계정으로 연결했는지 확인하세요.")
    snippet = dict(items[0]["snippet"])

    titles = meta.get("title_candidates") or []
    title = (meta.get("selected_title") or (titles[0] if titles else "")).strip()
    if not title:
        raise YouTubeError("적용할 제목이 없습니다.")

    snippet["title"] = title
    snippet["description"] = merge_description(meta.get("description", ""), meta.get("hashtags"))
    snippet["tags"] = meta.get("tags") or []
    cid = CATEGORY_IDS.get(meta.get("category") or "")
    if cid:
        snippet["categoryId"] = cid

    try:
        svc.videos().update(part="snippet", body={"id": vid, "snippet": snippet}).execute()
    except Exception as e:
        raise YouTubeError(f"유튜브 반영에 실패했습니다: {e}") from e

    log.info("유튜브 반영 완료: %s (%s)", vid, title)
    return {"video_id": vid, "title": title, "applied_at": time.time(),
            "url": f"https://www.youtube.com/watch?v={vid}"}


def update_title(vid: str, title: str) -> str:
    """올린 영상의 제목만 바꾼다 (설명·태그 등 나머지는 그대로). 할당량 약 51."""
    svc = _service()
    items = svc.videos().list(part="snippet", id=vid).execute().get("items") or []
    if not items:
        raise YouTubeError(f"내 채널에서 영상 {vid}을(를) 찾을 수 없습니다.")
    snippet = dict(items[0]["snippet"])
    snippet["title"] = title
    try:
        svc.videos().update(part="snippet", body={"id": vid, "snippet": snippet}).execute()
    except Exception as e:
        raise YouTubeError(f"유튜브 제목 변경에 실패했습니다: {e}") from e
    return title


def delete_video(vid: str) -> bool:
    """내 채널의 영상을 영구 삭제한다 (할당량 50). 이미 없으면 False.

    사용자가 직접 요청했을 때만 부른다 — 되돌릴 수 없다.
    """
    from googleapiclient.errors import HttpError
    try:
        _service().videos().delete(id=vid).execute()
    except HttpError as e:
        if e.resp.status == 404:
            return False
        raise YouTubeError(f"유튜브 영상 삭제에 실패했습니다: {e}") from e
    log.info("유튜브 영상 삭제: %s", vid)
    return True


# ---------------- 숏츠 업로드 ----------------
SHORTS_TAG = "#Shorts"


def short_meta(meta: dict, source_url: str = "", part: int = 0, title: str = "") -> dict:
    """보관함 메타데이터로 숏츠용 제목·설명·태그를 만든다.

    title: 이 숏츠만의 제목(AI가 클립 장면으로 지은 것). 없으면 원본 영상 제목에
    번호를 붙여 구분한다. 제목 끝에 #Shorts, 설명은 본문 첫 문단 + 전체 영상 링크 + 해시태그.
    """
    from . import youtube_rules as yr

    titles = meta.get("title_candidates") or []
    base = title.strip() or (meta.get("selected_title") or (titles[0] if titles else "")).strip() or "Shorts"
    if part and not title.strip():
        base = f"[{part}] {base}"
    room = yr.TITLE_MAX - len(SHORTS_TAG) - 1
    if len(base) > room:
        base = base[: room - 1].rstrip() + "…"
    title, _ = yr.clean_title(f"{base} {SHORTS_TAG}")

    first = re.split(r"\n\s*\n", (meta.get("description") or "").strip())[0][:300].strip()
    hashtags, _ = yr.clean_hashtags([SHORTS_TAG, *(meta.get("hashtags") or [])])
    blocks = [first]
    if _YT_ID.search(source_url or ""):
        blocks.append(f"전체 영상: https://www.youtube.com/watch?v={video_id(source_url)}")
    blocks.append(" ".join(hashtags[:6]))
    description, _ = yr.clean_description("\n\n".join(b for b in blocks if b))

    tags, _ = yr.clean_tags(["Shorts", *(meta.get("tags") or [])])
    out = {"title": title, "description": description, "tags": tags}
    cid = CATEGORY_IDS.get(meta.get("category") or "")
    if cid:
        out["categoryId"] = cid
    return out


def _fmt_mmss(sec: float) -> str:
    s = max(0, int(round(sec)))
    return f"{s // 60}:{s % 60:02d}"


def mashup_meta(playlist: str, cuts: list[dict], title: str = "",
                metas: list[dict] | None = None) -> dict:
    """모음집 숏츠용 제목·타임라인 설명·태그를 만든다.

    cuts: [{song, title, url, offset, ...}]
    """
    from . import youtube_rules as yr

    base = title.strip() or (f"{playlist} 하이라이트 모음" if playlist else f"하이라이트 모음 {len(cuts)}곡")
    room = yr.TITLE_MAX - len(SHORTS_TAG) - 1
    if len(base) > room:
        base = base[: room - 1].rstrip() + "…"
    full_title, _ = yr.clean_title(f"{base} {SHORTS_TAG}")

    timeline = []
    offset = 0.0
    for i, c in enumerate(cuts):
        ts = _fmt_mmss(c.get("offset", offset))
        label = (c.get("song") or c.get("title") or f"클립 {i + 1}").strip()
        url = c.get("url") or ""
        link = f" (https://www.youtube.com/watch?v={video_id(url)})" if _YT_ID.search(url) else ""
        timeline.append(f"{ts} {label}{link}")
        offset += float(c.get("length") or 0)

    raw_hashtags = [SHORTS_TAG]
    raw_tags = ["Shorts"]
    cat_id = ""
    for m in metas or []:
        raw_hashtags.extend(m.get("hashtags") or [])
        raw_tags.extend(m.get("tags") or [])
        if not cat_id:
            cat_id = CATEGORY_IDS.get(m.get("category") or "", "")

    hashtags, _ = yr.clean_hashtags(raw_hashtags)
    blocks = []
    if playlist:
        blocks.append(f"{playlist} 하이라이트 모음 ({len(cuts)}컷)")
    if timeline:
        blocks.append("\n".join(timeline))
    blocks.append(" ".join(hashtags[:8]))
    description, _ = yr.clean_description("\n\n".join(b for b in blocks if b))
    tags, _ = yr.clean_tags(raw_tags)

    out = {"title": full_title, "description": description, "tags": tags}
    if cat_id:
        out["categoryId"] = cat_id
    return out


UPLOAD_RETRIES = 5


def _transient(e: Exception) -> bool:
    """잠깐의 연결 문제·서버 오류 (다시 하면 될 수 있는 것). 할당량·권한 오류는 아니다."""
    import httplib2
    from googleapiclient.errors import HttpError

    if isinstance(e, HttpError):
        return e.resp.status in (500, 502, 503, 504)
    return isinstance(e, (ConnectionError, TimeoutError, httplib2.HttpLib2Error, OSError))


def upload_short(path: Path, snippet: dict, on_progress=None) -> dict:
    """mp4를 내 채널에 '비공개' 숏츠로 올린다 (할당량 약 100). 공개는 YouTube Studio에서 직접."""
    from googleapiclient.http import MediaFileUpload

    svc = _service()
    body = {"snippet": snippet,
            "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False}}
    media = MediaFileUpload(str(path), mimetype="video/mp4", resumable=True,
                            chunksize=8 * 1024 * 1024)
    try:
        req = svc.videos().insert(part="snippet,status", body=body, media_body=media)
        res, tries = None, 0
        while res is None:
            try:
                st, res = req.next_chunk()
            except Exception as e:
                # 연결이 끊긴 채 포기하면 유튜브에는 영상이 생겼는데 '처리 중'으로 멈춘다.
                # next_chunk()를 다시 부르면 서버에 어디까지 받았는지 물어보고 이어서 올린다.
                tries += 1
                if tries > UPLOAD_RETRIES or not _transient(e):
                    raise
                log.warning("업로드 연결이 끊겨 이어서 올립니다 (%d/%d): %s", tries, UPLOAD_RETRIES, e)
                time.sleep(min(30, 2 ** tries))
                continue
            if st and on_progress:
                on_progress(st.progress())
    except Exception as e:
        raise YouTubeError(f"유튜브 업로드에 실패했습니다: {e}") from e
    vid = res["id"]
    log.info("숏츠 업로드 완료: %s (%s)", vid, snippet.get("title"))
    return {"video_id": vid, "url": f"https://www.youtube.com/shorts/{vid}",
            "studio_url": f"https://studio.youtube.com/video/{vid}/edit", "uploaded_at": time.time()}


def video_statuses(ids: list[str]) -> dict[str, dict]:
    """영상들의 공개 상태. {id: {"privacy", "publish_at"(epoch, 0=예약 없음)}}. 50개씩 묶어 1단위.

    목록에 없는 ID는 유튜브에서 지워졌거나 볼 수 없는 영상이다.
    """
    import datetime as dt
    out: dict[str, dict] = {}
    svc = _service()
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        try:
            res = svc.videos().list(part="status", id=",".join(chunk), maxResults=50).execute()
        except Exception as e:
            raise YouTubeError(f"유튜브 공개 상태를 가져오지 못했습니다: {e}") from e
        for v in res.get("items") or []:
            st = v.get("status") or {}
            at = st.get("publishAt") or ""
            ts = dt.datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp() if at else 0.0
            out[v["id"]] = {"privacy": st.get("privacyStatus", ""), "publish_at": ts}
    return out


CHANNEL_CACHE = ROOT / "data" / "channel.json"
AVATAR_PATH = ROOT / "data" / "channel_avatar.jpg"


def channel_info(max_age: float = 86400) -> dict:
    """연결된 내 채널의 이름·@핸들·프로필 사진. 숏츠에 얹을 때 쓰며 하루 동안 캐시한다.

    {"title", "handle", "avatar"(로컬 파일 경로 또는 "")}
    """
    try:
        cached = json.loads(CHANNEL_CACHE.read_text(encoding="utf-8"))
        if time.time() - cached.get("fetched", 0) < max_age and \
                (not cached.get("avatar") or Path(cached["avatar"]).is_file()):
            return cached
    except (OSError, ValueError):
        pass
    res = _service().channels().list(part="snippet", mine=True).execute()
    items = res.get("items") or []
    if not items:
        raise YouTubeError("연결된 계정에 유튜브 채널이 없습니다.")
    sn = items[0]["snippet"]
    handle = (sn.get("customUrl") or "").strip()
    if handle and not handle.startswith("@"):
        handle = "@" + handle
    thumbs = sn.get("thumbnails") or {}
    url = next((thumbs[k]["url"] for k in ("high", "medium", "default") if k in thumbs), "")
    avatar = ""
    if url:
        import urllib.request
        try:
            AVATAR_PATH.parent.mkdir(exist_ok=True)
            with urllib.request.urlopen(url, timeout=15) as r:
                AVATAR_PATH.write_bytes(r.read())
            avatar = str(AVATAR_PATH)
        except OSError as e:
            log.warning("채널 프로필 사진을 받지 못했습니다: %s", e)
    info = {"title": sn.get("title") or "", "handle": handle, "avatar": avatar, "fetched": time.time()}
    CHANNEL_CACHE.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    return info
