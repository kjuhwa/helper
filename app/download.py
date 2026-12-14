"""URL 영상 다운로드 (yt-dlp: 유튜브, 인스타그램, 틱톡, X, 직접 링크 등)."""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .media import ffmpeg_exe


log = logging.getLogger(__name__)


class DownloadError(RuntimeError):
    pass


# 유튜브가 연속 다운로드 중 가끔 403(Forbidden)/429로 막을 때: 간격을 두고 재시도 (대기초, 추가 옵션)
# 2026-10 기준 yt-dlp 기본 클라이언트(visionos) 외의 player_client는 모두 실패해서
# 클라이언트를 바꾸지 않고 기다렸다가 같은 방식으로 다시 받는다.
SDR = "hdr:SDR"   # HDR 원본도 유튜브가 톤매핑해 둔 SDR 화질로 받는다 (없으면 HDR)
_ATTEMPTS: list[tuple[int, dict]] = [
    (0, {}),
    (8, {}),
    (20, {"format": "bv*+ba/b", "format_sort": [SDR]}),   # 마지막엔 화질 제한 없이
]
_RETRYABLE = ("403", "429", "Forbidden", "Too Many Requests", "unable to download video data",
              "HTTP Error 5", "timed out", "Connection reset")


def format_opts(max_height: int, short_side: bool = False) -> dict:
    """yt-dlp 화질 선택 옵션.

    폰으로 찍은 HDR(HLG·HDR10) 원본을 그대로 받아 8비트로 다시 인코딩하면 색이 뿌옇게 뜨고
    화면 분석 프레임도 흐려진다. 그래서 SDR 화질을 먼저 고른다.
    short_side=True (숏츠용): max_height를 '1080p'의 그 숫자, 곧 짧은 변 기준으로 본다.
    세로 영상(1080x1920)을 height<=1080 으로 고르면 480x854 로 떨어지기 때문.
    """
    if short_side:
        return {"format": "bv*+ba/b", "format_sort": [f"res:{max_height}", SDR]}
    return {"format": f"bv*[height<={max_height}]+ba/b[height<={max_height}]/bv*+ba/b",
            "format_sort": [SDR]}


def _cookie_copy(src: Path) -> str:
    """yt-dlp가 덮어써도 원본이 살아남도록 임시 사본 경로를 돌려준다.

    yt-dlp는 cookiefile에 종료 시 쿠키 jar를 다시 써넣으면서 세션 쿠키(SID, LOGIN_INFO 등)를
    버린다. 그러면 두번째 실행부터 로그인이 풀려 다시 Private video가 된다.
    """
    key = hashlib.sha1(str(src.resolve()).encode()).hexdigest()[:12]
    dst = Path(tempfile.gettempdir()) / f"helper-cookies-{key}.txt"
    tmp = dst.with_suffix(".tmp")
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)  # 동시 실행 중 부분 쓰기를 피한다
    return str(dst)


def auth_opts() -> dict:
    """로그인이 필요한 영상(비공개·멤버십 전용)을 받기 위한 옵션.

    HELPER_COOKIES_FILE: Netscape 형식 cookies.txt 경로
    HELPER_COOKIES_FROM_BROWSER: chrome/firefox 등 (브라우저에서 직접 읽기)
    HELPER_JS_RUNTIMES: 서명 해결용 JS 런타임 (기본 node, "node:C:\path\node.exe" 식 경로 지정 가능)

    쿠키를 붙이면 유튜브가 서명/n 챌린지를 걸어 JS 런타임 없이는 미디어 포맷이 0개로 나온다.
    yt-dlp는 deno만 기본 활성화하므로 node 등을 명시해야 한다(yt-dlp-ejs 패키지 필요).
    """
    opts: dict = {}
    f = os.getenv("HELPER_COOKIES_FILE", "").strip()
    if f and Path(f).is_file():
        opts["cookiefile"] = _cookie_copy(Path(f))
    elif f:
        log.warning("HELPER_COOKIES_FILE 경로를 찾을 수 없습니다: %s", f)
    b = os.getenv("HELPER_COOKIES_FROM_BROWSER", "").strip()
    if b and "cookiefile" not in opts:
        opts["cookiesfrombrowser"] = (b,)
    if opts:
        runtimes = {}
        for item in os.getenv("HELPER_JS_RUNTIMES", "node").split(","):
            name, _, path = item.strip().partition(":")
            if name:
                runtimes[name.lower()] = {"path": path or None}
        if runtimes:
            opts["js_runtimes"] = runtimes
    return opts


def is_retryable(msg: str) -> bool:
    return any(k in msg for k in _RETRYABLE)


def download(url: str, out_dir: Path, max_height: int = 720,
             short_side: bool = False) -> tuple[Path, dict]:
    """영상을 받아 (파일 경로, 페이지 메타데이터)를 돌려준다.

    분석에는 고화질이 필요 없으므로 720p 이하로 받는다. 숏츠는 short_side=True 로
    짧은 변 기준 1080까지 받는다 (format_opts 참고).
    403 같은 일시적인 거부는 접속 방식을 바꿔 최대 3번까지 시도한다.
    """
    import yt_dlp

    out_dir.mkdir(parents=True, exist_ok=True)
    base = {
        "outtmpl": str(out_dir / "input.%(ext)s"),
        **format_opts(max_height, short_side),
        "merge_output_format": "mp4",
        "ffmpeg_location": ffmpeg_exe(),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "retries": 3,
        "fragment_retries": 3,
        **auth_opts(),
    }
    last, tries = "", 0
    for i, (wait, extra) in enumerate(_ATTEMPTS):
        if i and not is_retryable(last):
            break  # 비공개·삭제·지역 제한 등은 재시도해도 소용없음
        if wait:
            log.info("다운로드 재시도 %d/%d (%ds 후): %s", i + 1, len(_ATTEMPTS), wait, url)
            time.sleep(wait)
        tries += 1
        for f in out_dir.glob("input.*"):  # 이전 시도의 조각 파일 정리
            f.unlink(missing_ok=True)
        try:
            with yt_dlp.YoutubeDL({**base, **extra}) as ydl:
                if i:
                    ydl.cache.remove()  # 오래된 서명 캐시가 403 원인일 때가 있음
                info = ydl.extract_info(url, download=True)
                path = Path(ydl.prepare_filename(info))
        except Exception as e:
            last = str(e)
            continue
        if not path.exists():  # 병합 후 확장자가 바뀐 경우
            found = sorted(out_dir.glob("input.*"))
            if not found:
                last = "다운로드한 파일을 찾을 수 없습니다."
                continue
            path = found[0]
        return path, page_meta(info)
    tried = f" ({tries}번 시도)" if tries > 1 else ""
    if needs_login(last):
        raise DownloadError(f"{LOGIN_HINT} ({last})")
    raise DownloadError(f"영상을 받지 못했습니다{tried}: {last}")


LOGIN_HINT = ("로그인이 필요한 영상입니다(비공개·멤버십). cookies.txt가 없거나 만료됐을 수 있습니다 — "
              "영상 주인 계정으로 로그인한 브라우저에서 cookies.txt를 새로 내보내 "
              ".env의 HELPER_COOKIES_FILE 경로에 덮어쓴 뒤 다시 시도하세요.")


def needs_login(msg: str) -> bool:
    return any(s in msg for s in ("Private video", "Sign in", "members-only"))


PLAYLIST_MAX = int(os.getenv("HELPER_PLAYLIST_MAX", "100"))


_YT_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com")


def normalize_video_url(url: str) -> str:
    """같은 영상이 같은 주소가 되도록 정리 (유튜브: watch?v=ID 만 남김)."""
    u = urlparse(url.strip())
    host = u.netloc.lower()
    vid = ""
    if host in _YT_HOSTS:
        q = parse_qs(u.query)
        if u.path == "/watch" and q.get("v"):
            vid = q["v"][0]
        elif u.path.startswith(("/shorts/", "/live/", "/embed/")):
            vid = u.path.split("/")[2]
    elif host in ("youtu.be", "www.youtu.be"):
        vid = u.path.lstrip("/").split("/")[0]
    if vid:
        return f"https://www.youtube.com/watch?v={vid}"
    return url.strip()


def is_mixed_url(url: str) -> bool:
    """영상 + 재생목록이 함께 든 주소 (예: watch?v=...&list=...)."""
    q = parse_qs(urlparse(url).query)
    return "v" in q and "list" in q


def expand_playlist(url: str, whole_playlist: bool = False) -> dict | None:
    """재생목록이면 {title, count, entries:[{url,title}]}, 단일 영상이면 None.

    watch?v=...&list=... 주소는 whole_playlist=True 일 때만 재생목록으로 본다.
    """
    import yt_dlp

    if is_mixed_url(url) and not whole_playlist:
        return None
    opts = {"extract_flat": "in_playlist", "quiet": True, "no_warnings": True,
            "noplaylist": False, "playlistend": PLAYLIST_MAX,
            **auth_opts()}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:
        if needs_login(str(e)):
            raise DownloadError(f"{LOGIN_HINT} ({e})") from e
        raise DownloadError(f"URL 정보를 읽지 못했습니다: {e}") from e
    if not info or info.get("_type") != "playlist":
        return None
    entries = []
    for e in info.get("entries") or []:
        if not e:
            continue
        vurl = e.get("url") or e.get("webpage_url") or ""
        if not vurl.startswith("http") and e.get("id") and "youtube" in (e.get("ie_key") or "").lower():
            vurl = f"https://www.youtube.com/watch?v={e['id']}"
        if not vurl.startswith("http"):
            continue
        title = e.get("title") or ""
        if title in ("[Private video]", "[Deleted video]"):
            continue  # 비공개/삭제 영상은 분석 불가
        entries.append({"url": vurl, "title": title})
    if not entries:
        raise DownloadError("재생목록에 분석할 수 있는 영상이 없습니다.")
    return {"title": info.get("title") or "재생목록",
            "count": info.get("playlist_count") or len(entries),
            "entries": entries}


def page_meta(info: dict) -> dict:
    """곡 식별에 도움이 되는 원본 페이지 정보만 추린다."""
    return {
        "site": info.get("extractor_key") or "",
        "title": info.get("title") or "",
        "uploader": info.get("uploader") or info.get("channel") or "",
        "description": (info.get("description") or "")[:1500],
        "tags": (info.get("tags") or [])[:30],
        "upload_date": info.get("upload_date") or "",
        "duration": info.get("duration") or 0,
        "webpage_url": info.get("webpage_url") or "",
        "thumbnail": info.get("thumbnail") or "",
        # 유튜브가 자체 인식한 음악 정보가 있으면 포함됨
        "track": info.get("track") or "",
        "artist": info.get("artist") or info.get("creator") or "",
        "album": info.get("album") or "",
    }
