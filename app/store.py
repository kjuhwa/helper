"""분석 결과 보관함 (SQLite)."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "helper.db"

STATUSES = ("draft", "uploaded", "hold")

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        DB_PATH.parent.mkdir(exist_ok=True)
        _conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("""
            CREATE TABLE IF NOT EXISTS analyses (
                id          TEXT PRIMARY KEY,
                cache_key   TEXT,
                url         TEXT NOT NULL,
                hint        TEXT NOT NULL DEFAULT '',
                title       TEXT NOT NULL DEFAULT '',
                thumbnail   TEXT NOT NULL DEFAULT '',
                song        TEXT NOT NULL DEFAULT '',
                status      TEXT NOT NULL DEFAULT 'draft',
                memo        TEXT NOT NULL DEFAULT '',
                result      TEXT NOT NULL,
                created_at  REAL NOT NULL,
                updated_at  REAL NOT NULL
            )""")
        _conn.execute("CREATE INDEX IF NOT EXISTS ix_cache_key ON analyses(cache_key)")
        # 분석한 영상에서 만든 숏츠 (파일은 data/clips/<analysis_id>/<id>.mp4)
        _conn.execute("""
            CREATE TABLE IF NOT EXISTS clips (
                id           TEXT PRIMARY KEY,
                analysis_id  TEXT NOT NULL,
                start        REAL NOT NULL,
                length       REAL NOT NULL,
                path         TEXT NOT NULL DEFAULT '',
                title        TEXT NOT NULL DEFAULT '',
                youtube_id   TEXT NOT NULL DEFAULT '',
                error        TEXT NOT NULL DEFAULT '',
                created_at   REAL NOT NULL,
                uploaded_at  REAL NOT NULL DEFAULT 0
            )""")
        _conn.execute("CREATE INDEX IF NOT EXISTS ix_clips_analysis ON clips(analysis_id)")
        if "captions" not in {r[1] for r in _conn.execute("PRAGMA table_info(clips)")}:
            # 숏츠에 넣은 멘트·자막 {comment, speech, song} (JSON)
            _conn.execute("ALTER TABLE clips ADD COLUMN captions TEXT NOT NULL DEFAULT ''")
        if "old_youtube_id" not in {r[1] for r in _conn.execute("PRAGMA table_info(clips)")}:
            # 새 스타일로 다시 만들기 전에 올렸던 영상 (Studio에서 지울 수 있게 남겨 둔다)
            _conn.execute("ALTER TABLE clips ADD COLUMN old_youtube_id TEXT NOT NULL DEFAULT ''")
        ccols = {r[1] for r in _conn.execute("PRAGMA table_info(clips)")}
        if "privacy" not in ccols:
            # 유튜브 공개 상태(private/public/unlisted)와 공개 예약 시각(epoch, 0=없음) — 보관함 숏츠 폴더 나누기용
            _conn.execute("ALTER TABLE clips ADD COLUMN privacy TEXT NOT NULL DEFAULT ''")
            _conn.execute("ALTER TABLE clips ADD COLUMN publish_at REAL NOT NULL DEFAULT 0")
        if "kind" not in ccols:
            # '' = 단일 영상 숏츠, 'mashup' = 여러 영상 하이라이트 모음집 숏츠
            _conn.execute("ALTER TABLE clips ADD COLUMN kind TEXT NOT NULL DEFAULT ''")
            _conn.execute("ALTER TABLE clips ADD COLUMN sources TEXT NOT NULL DEFAULT ''")
            _conn.execute("ALTER TABLE clips ADD COLUMN playlist TEXT NOT NULL DEFAULT ''")
        cols = {r[1] for r in _conn.execute("PRAGMA table_info(analyses)")}
        if "playlist" not in cols:  # 이전 버전 DB 마이그레이션
            _conn.execute("ALTER TABLE analyses ADD COLUMN playlist TEXT NOT NULL DEFAULT ''")
        if "applied_at" not in cols:  # 유튜브에 반영한 시각
            _conn.execute("ALTER TABLE analyses ADD COLUMN applied_at REAL NOT NULL DEFAULT 0")
        _conn.commit()
    return _conn


def _song_label(result: dict) -> str:
    s = (result.get("meta") or {}).get("song") or {}
    title = s.get("title_en") or s.get("title_ko") or ""
    artist = s.get("artist_en") or s.get("artist_ko") or ""
    return f"{artist} - {title}" if artist and title else title or artist


_YT_ID = re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/|live/)|youtu\.be/)([\w-]{11})")


def youtube_thumb(url: str) -> str:
    m = _YT_ID.search(url or "")
    return f"https://i.ytimg.com/vi/{m.group(1)}/hqdefault.jpg" if m else ""


def _row(r: sqlite3.Row, full: bool) -> dict:
    d = dict(r)
    d["thumbnail"] = d["thumbnail"] or youtube_thumb(d["url"])
    if full:
        d["result"] = json.loads(d["result"])
    else:
        d.pop("result")
    return d


def save_new(*, cache_key: str, url: str, hint: str, result: dict, playlist: str = "") -> str:
    """분석 결과를 저장한다. 같은 URL이 이미 있으면 새 항목을 만들지 않고 그 항목을 덮어쓴다.

    다시 분석해도 영상 하나에 항목은 하나. 상태·메모·유튜브 반영 기록·재생목록은 그대로 두고,
    AI 결과(와 수정 이력 original_meta)만 새것으로 바꾼다. 유튜브에 반영한 적이 있으면
    updated_at이 applied_at보다 뒤가 되어 자연스럽게 "재적용 필요"로 보인다.
    """
    src = result.get("source") or {}
    now = time.time()
    with _lock:
        old = conn().execute("SELECT id, playlist FROM analyses WHERE url=? ORDER BY created_at DESC"
                             " LIMIT 1", (url,)).fetchone() if url else None
        if old:
            conn().execute(
                "UPDATE analyses SET cache_key=?, hint=?, title=?, thumbnail=?, song=?, playlist=?,"
                " result=?, updated_at=? WHERE id=?",
                (cache_key, hint, src.get("title") or url, src.get("thumbnail") or "",
                 _song_label(result), playlist or old["playlist"],
                 json.dumps(result, ensure_ascii=False), now, old["id"]))
            conn().commit()
            return old["id"]
        aid = uuid.uuid4().hex[:12]
        conn().execute(
            "INSERT INTO analyses (id, cache_key, url, hint, title, thumbnail, song, playlist,"
            " result, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (aid, cache_key, url, hint, src.get("title") or url, src.get("thumbnail") or "",
             _song_label(result), playlist, json.dumps(result, ensure_ascii=False), now, now))
        conn().commit()
    return aid


def find_by_cache_key(key: str) -> dict | None:
    r = conn().execute("SELECT * FROM analyses WHERE cache_key=? ORDER BY created_at DESC LIMIT 1",
                       (key,)).fetchone()
    return _row(r, True) if r else None


def get(aid: str) -> dict | None:
    r = conn().execute("SELECT * FROM analyses WHERE id=?", (aid,)).fetchone()
    return _row(r, True) if r else None


def list_(q: str = "", status: str = "", applied: str = "") -> list[dict]:
    """applied: yes(반영함) / no(아직) / stale(반영 뒤 또 고침) / 빈값(전체)"""
    # 숏츠 개수 / 유튜브에 올린 숏츠 개수 (목록 배지용, 모음집 제외)
    sql = ("SELECT a.*,"
           " (SELECT COUNT(*) FROM clips c WHERE c.analysis_id=a.id AND c.kind='') AS shorts,"
           " (SELECT COUNT(*) FROM clips c WHERE c.analysis_id=a.id AND c.kind='' AND c.youtube_id<>'') AS shorts_uploaded"
           " FROM analyses a WHERE 1=1")
    args = []
    if applied == "yes":
        sql += " AND applied_at > 0"
    elif applied == "no":
        sql += " AND applied_at = 0"
    elif applied == "stale":
        sql += " AND applied_at > 0 AND updated_at - applied_at > 1"
    if status:
        sql += " AND status=?"
        args.append(status)
    if q:
        like = f"%{q}%"
        sql += (" AND (title LIKE ? OR song LIKE ? OR hint LIKE ? OR memo LIKE ? OR url LIKE ?"
                " OR playlist LIKE ?)")
        args += [like] * 6
    sql += " ORDER BY created_at DESC"
    return [_row(r, False) for r in conn().execute(sql, args).fetchall()]


EDITABLE_META = ("title_candidates", "description", "tags", "hashtags", "category")


def update(aid: str, *, meta: dict | None = None, status: str | None = None,
           memo: str | None = None) -> dict | None:
    with _lock:
        cur = get(aid)
        if not cur:
            return None
        result = cur["result"]
        if meta:
            m = result.setdefault("meta", {})
            # AI가 처음 만든 원본은 한 번만 따로 보관
            result.setdefault("original_meta", {k: m.get(k) for k in EDITABLE_META})
            for k in EDITABLE_META:
                if k in meta:
                    m[k] = meta[k]
            if "selected_title" in meta:
                m["selected_title"] = meta["selected_title"]
        fields = {"result": json.dumps(result, ensure_ascii=False), "updated_at": time.time()}
        if status is not None:
            if status not in STATUSES:
                raise ValueError(f"잘못된 상태: {status}")
            fields["status"] = status
        if memo is not None:
            fields["memo"] = memo
        sets = ", ".join(f"{k}=?" for k in fields)
        conn().execute(f"UPDATE analyses SET {sets} WHERE id=?", (*fields.values(), aid))
        conn().commit()
    return get(aid)


def mark_applied(aid: str, when: float | None = None) -> dict | None:
    """유튜브에 반영한 시각을 기록한다."""
    with _lock:
        n = conn().execute("UPDATE analyses SET applied_at=? WHERE id=?",
                           (time.time() if when is None else when, aid)).rowcount
        conn().commit()
    return get(aid) if n else None


def delete(aid: str) -> bool:
    with _lock:
        conn().execute("DELETE FROM clips WHERE analysis_id=? AND kind=''", (aid,))
        n = conn().execute("DELETE FROM analyses WHERE id=?", (aid,)).rowcount
        conn().commit()
    return n > 0


# ---------------- 숏츠 ----------------
CLIP_FIELDS = ("path", "title", "youtube_id", "error", "uploaded_at", "captions", "old_youtube_id",
               "privacy", "publish_at", "kind", "sources", "playlist")


def add_clip(analysis_id: str, start: float, length: float, *,
             kind: str = "", sources: list[dict] | None = None, playlist: str = "") -> dict:
    cid = uuid.uuid4().hex[:12]
    src_json = json.dumps(sources, ensure_ascii=False) if sources else ""
    with _lock:
        conn().execute("INSERT INTO clips (id, analysis_id, start, length, kind, sources, playlist, created_at)"
                       " VALUES (?,?,?,?,?,?,?,?)",
                       (cid, analysis_id, start, length, kind, src_json, playlist, time.time()))
        conn().commit()
    return get_clip(cid)


def get_clip(cid: str) -> dict | None:
    r = conn().execute("SELECT * FROM clips WHERE id=?", (cid,)).fetchone()
    return dict(r) if r else None


def list_clips(analysis_id: str) -> list[dict]:
    rows = conn().execute("SELECT * FROM clips WHERE analysis_id=? AND kind='' ORDER BY created_at",
                          (analysis_id,)).fetchall()
    return [dict(r) for r in rows]


def list_mashups(playlist: str | None = None) -> list[dict]:
    """모음집 숏츠 목록 (최신순). playlist 를 주면 해당 재생목록 것만."""
    if playlist is None:
        rows = conn().execute("SELECT * FROM clips WHERE kind='mashup' ORDER BY created_at DESC").fetchall()
    else:
        rows = conn().execute(
            "SELECT * FROM clips WHERE kind='mashup' AND playlist=? ORDER BY created_at DESC",
            (playlist,),
        ).fetchall()
    return [dict(r) for r in rows]


def _mashup_sources(clip: dict) -> list[dict]:
    try:
        return json.loads(clip.get("sources") or "[]") or []
    except ValueError:
        return []


def list_all_clips() -> list[dict]:
    """보관함 '숏츠' 폴더용: 모든 숏츠를 최신순으로, 원본 영상 제목·썸네일·재생목록과 함께."""
    src = {a["id"]: a for a in list_()}
    rows = conn().execute("SELECT * FROM clips WHERE path<>'' ORDER BY created_at DESC").fetchall()
    out = []
    for r in rows:
        c, a = dict(r), src.get(r["analysis_id"])
        if c.get("kind") == "mashup":
            items = _mashup_sources(c)
            thumb = (a.get("thumbnail", "") if a else "") or (
                youtube_thumb(items[0].get("url", "")) if items else ""
            )
            songs = " · ".join(x.get("song") or x.get("title") or "" for x in items if x.get("song") or x.get("title"))
            c.update(
                source_title=f"모음집 {len(items)}곡" if items else "모음집 숏츠",
                source_song=songs,
                thumbnail=thumb,
                playlist=c.get("playlist") or (a.get("playlist", "") if a else ""),
            )
            out.append(c)
            continue
        if not a:
            continue
        c.update(source_title=a.get("title") or a.get("url", ""), source_song=a.get("song", ""),
                 thumbnail=a.get("thumbnail", ""), playlist=a.get("playlist", ""))
        out.append(c)
    return out


def update_clip(cid: str, **fields) -> dict | None:
    bad = set(fields) - set(CLIP_FIELDS)
    if bad:
        raise ValueError(f"고칠 수 없는 항목: {bad}")
    if fields:
        sets = ", ".join(f"{k}=?" for k in fields)
        with _lock:
            conn().execute(f"UPDATE clips SET {sets} WHERE id=?", (*fields.values(), cid))
            conn().commit()
    return get_clip(cid)


def import_legacy_cache(cache_dir: Path) -> int:
    """예전 cache/*.json 결과를 보관함으로 옮긴다 (한 번만)."""
    if not cache_dir.exists():
        return 0
    n = 0
    for p in cache_dir.glob("*.json"):
        key = p.stem
        if find_by_cache_key(key):
            continue
        try:
            result = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        src = result.get("source") or {}
        save_new(cache_key=key, url=src.get("webpage_url") or "", hint="", result=result)
        n += 1
    return n
