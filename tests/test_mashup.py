import pytest
from fastapi.testclient import TestClient

from app import main, mashup, media, shorts, store
from app import youtube_api as ya
from app.llm import captions
from app.youtube_rules import tags_total


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(store, "_conn", None)
    monkeypatch.setattr(shorts, "CLIPS", tmp_path / "clips")
    monkeypatch.setattr(mashup, "WORK", tmp_path / "work")
    mashup.JOBS.clear()
    yield
    if store._conn:
        store._conn.close()
    monkeypatch.setattr(store, "_conn", None)


def _save(url: str, title: str, song_title: str, artist: str, playlist: str = "투어"):
    return store.save_new(
        cache_key=url,
        url=url,
        hint="",
        playlist=playlist,
        result={
            "meta": {
                "song": {"title_ko": song_title, "artist_ko": artist},
                "title_candidates": [title],
                "hashtags": [f"#{artist}"],
                "tags": [artist],
                "category": "Music",
            },
            "source": {"title": title, "thumbnail": "http://t/x.jpg"},
        },
    )


def test_store_mashup_isolation_and_listing():
    a1 = _save("https://youtu.be/aaaaaaaaaaa", "무대1", "곡1", "가수1")
    a2 = _save("https://youtu.be/bbbbbbbbbbb", "무대2", "곡2", "가수2")
    single = store.add_clip(a1, 10.0, 45.0)
    store.update_clip(single["id"], path="data/clips/s.mp4")

    m = store.add_clip(
        a1, 0.0, 20.0,
        kind="mashup",
        playlist="투어",
        sources=[
            {"analysis_id": a1, "title": "무대1", "song": "가수1 - 곡1", "url": "https://youtu.be/aaaaaaaaaaa", "start": 5, "length": 10},
            {"analysis_id": a2, "title": "무대2", "song": "가수2 - 곡2", "url": "https://youtu.be/bbbbbbbbbbb", "start": 8, "length": 10},
        ],
    )
    store.update_clip(m["id"], path="data/clips/m.mp4", title="모음집")

    assert [c["id"] for c in store.list_clips(a1)] == [single["id"]]
    assert [c["id"] for c in store.list_mashups("투어")] == [m["id"]]
    rows = {r["id"]: r for r in store.list_()}
    assert rows[a1]["shorts"] == 1   # 모음집은 개별 영상 배지에 합산되지 않는다

    all_clips = {c["id"]: c for c in store.list_all_clips()}
    assert m["id"] in all_clips and all_clips[m["id"]]["kind"] == "mashup"
    assert all_clips[m["id"]]["source_title"] == "모음집 2곡"

    store.delete(a1)
    assert store.get_clip(single["id"]) is None
    assert store.get_clip(m["id"]) is not None   # 원본 1개 지워도 모음집 유지


def test_select_analyses_prioritizes_unused():
    a1 = _save("https://youtu.be/11111111111", "V1", "S1", "A")
    a2 = _save("https://youtu.be/22222222222", "V2", "S2", "A")
    a3 = _save("https://youtu.be/33333333333", "V3", "S3", "A")
    a4 = _save("https://youtu.be/44444444444", "V4", "S4", "A")

    first = mashup.select_analyses("투어", count=2)
    assert [x["id"] for x in first] == [a1, a2]

    store.add_clip(
        a1, 0.0, 20.0, kind="mashup", playlist="투어",
        sources=[{"analysis_id": a1}, {"analysis_id": a2}],
    )
    second = mashup.select_analyses("투어", count=2)
    assert [x["id"] for x in second] == [a3, a4]

    explicit = mashup.select_analyses("투어", analysis_ids=[a4, a1])
    assert [x["id"] for x in explicit] == [a4, a1]

    with pytest.raises(RuntimeError, match="최소 2개"):
        mashup.select_analyses("없는목록", count=2)


def test_badge_and_mashup_overlays(tmp_path):
    sp = media.badge_sprite(1, 4, "♪ Hype Boy - 뉴진스")
    assert sp.getbbox() and sp.width > 200
    layers = media.mashup_overlays(
        tmp_path, 656, 1, 4, "♪ Hype Boy - 뉴진스",
        [{"start": 0.0, "text": "도입부터 찢었다"}], [], 10.0, has_branding=True,
    )
    assert len(layers) > 2
    assert media.mashup_badge_y(True) > media.SAFE_TOP + 180


def test_mashup_meta_and_cut_badge():
    assert captions.cut_badge({"song": {"title_ko": "곡", "artist_ko": "가수"}}, "제목", 2, 4) == "[2/4] ♪ 곡 - 가수"
    cuts = [
        {"song": "뉴진스 - 하입 보이", "title": "무대1", "url": "https://youtu.be/aaaaaaaaaaa", "offset": 0, "length": 10},
        {"song": "아이브 - 러브 다이브", "title": "무대2", "url": "https://youtu.be/bbbbbbbbbbb", "offset": 10, "length": 10},
    ]
    metas = [
        {"hashtags": ["#뉴진스"], "tags": ["NewJeans"], "category": "Music"},
        {"hashtags": ["#아이브"], "tags": ["IVE"], "category": "Music"},
    ]
    m = ya.mashup_meta("최애 모음", cuts, "레전드 무대 모음", metas)
    assert m["title"] == "레전드 무대 모음 #Shorts"
    assert "0:00 뉴진스 - 하입 보이 (https://www.youtube.com/watch?v=aaaaaaaaaaa)" in m["description"]
    assert "0:10 아이브 - 러브 다이브 (https://www.youtube.com/watch?v=bbbbbbbbbbb)" in m["description"]
    assert "#Shorts" in m["description"] and "#뉴진스" in m["description"]
    assert m["tags"][0] == "Shorts" and tags_total(m["tags"]) <= 500
    assert m["categoryId"] == "10"


def test_render_and_concat_mashup_ffmpeg(tmp_path):
    # 가로(오디오 있음) + 세로(무음) 혼합 입력이 1080x1920 1편으로 합쳐지는지 검증
    v1 = tmp_path / "h.mp4"
    v2 = tmp_path / "v_silent.mp4"
    r1 = media._run([
        "-y", "-f", "lavfi", "-i", "color=c=navy:s=320x180:d=2:r=30",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(v1),
    ])
    r2 = media._run([
        "-y", "-f", "lavfi", "-i", "color=c=crimson:s=180x320:d=2:r=24",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(v2),
    ])
    assert r1.returncode == 0 and r2.returncode == 0

    ov1 = media.mashup_overlays(tmp_path / "ov1", media.short_video_top(320, 180),
                                1, 2, "♪ 첫곡", [{"start": 0.0, "text": "첫컷"}], [], 1.5, True)
    ov2 = media.mashup_overlays(tmp_path / "ov2", media.short_video_top(180, 320),
                                2, 2, "♪ 둘째곡", [{"start": 0.0, "text": "둘째컷"}], [], 1.5, True)

    c1 = media.render_mashup_cut(v1, tmp_path / "c1.mp4", 0.0, 1.5, True, ov1, "", 0.1)
    c2 = media.render_mashup_cut(v2, tmp_path / "c2.mp4", 0.0, 1.5, False, ov2, "", 0.1)
    out = media.concat_mashup([c1, c2], tmp_path / "mashup.mp4")

    info = media.probe(out)
    assert info["width"] == media.SHORT_W and info["height"] == media.SHORT_H
    assert info["has_audio"] is True
    assert 2.6 <= info["duration"] <= 3.4


def test_mashup_api_endpoints(monkeypatch):
    a1 = _save("https://youtu.be/aaaaaaaaaaa", "무대1", "곡1", "가수1")
    a2 = _save("https://youtu.be/bbbbbbbbbbb", "무대2", "곡2", "가수2")
    client = TestClient(main.app)

    monkeypatch.setattr(ya, "status", lambda: {"configured": True, "connected": False, "channel": ""})
    r = client.post("/api/mashups", json={"playlist": "투어"})
    assert r.status_code == 400

    monkeypatch.setattr(ya, "status", lambda: {"configured": True, "connected": True, "channel": "내채널"})
    spawned = []
    async def fake_run(job):
        spawned.append(job.id)
        job.status = "done"

    monkeypatch.setattr(mashup, "run", fake_run)
    r = client.post("/api/mashups", json={"playlist": "투어", "analysis_ids": [a1, a2], "cut_seconds": 12})
    assert r.status_code == 200
    body = r.json()
    assert body["playlist"] == "투어"

    g = client.get(f"/api/mashups?playlist=투어")
    assert g.status_code == 200
    assert g.json()["job"]["id"] == body["id"]


def test_outro_card_render_and_append(tmp_path, monkeypatch):
    from PIL import Image

    av = tmp_path / "avatar.png"
    Image.new("RGB", (200, 200), (200, 80, 120)).save(av)
    card = media.make_outro_card(tmp_path / "outro.png", "이유is아", "@iu-ive", av)
    im = Image.open(card)
    assert im.size == (media.SHORT_W, media.SHORT_H) and im.mode == "RGBA"

    outro = media.render_outro_clip(card, tmp_path / "outro.mp4", seconds=1.5)
    oi = media.probe(outro)
    assert oi["width"] == media.SHORT_W and oi["height"] == media.SHORT_H
    assert oi["has_audio"] is True and 1.2 <= oi["duration"] <= 1.8

    # 무음 본편에도 아웃트로가 오류 없이 붙는지 확인
    silent = tmp_path / "main_silent.mp4"
    r = media._run([
        "-y", "-f", "lavfi", "-i", "color=c=black:s=1080x1920:d=1:r=24",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(silent),
    ])
    assert r.returncode == 0
    merged = media.append_outro(silent, outro, tmp_path / "merged.mp4")
    mi = media.probe(merged)
    assert mi["width"] == media.SHORT_W and mi["height"] == media.SHORT_H
    assert mi["has_audio"] is True and 2.1 <= mi["duration"] <= 2.9

    # HELPER_SHORT_OUTRO=0 이면 생성하지 않는다
    monkeypatch.setenv("HELPER_SHORT_OUTRO", "0")
    assert shorts.make_outro(tmp_path) is None
    monkeypatch.setenv("HELPER_SHORT_OUTRO", "1")
    monkeypatch.setenv("HELPER_SHORT_OUTRO_SECONDS", "2.0")
    monkeypatch.setattr(ya, "channel_info", lambda: {"title": "이유is아", "handle": "@iu-ive", "avatar": str(av)})
    built = shorts.make_outro(tmp_path / "built")
    assert built is not None and built.is_file()

