import pytest

from app import store


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(store, "_conn", None)
    yield
    if store._conn:
        store._conn.close()
    monkeypatch.setattr(store, "_conn", None)


def result(desc="원본 설명"):
    return {"meta": {"song": {"title_en": "Hype Boy", "artist_en": "NewJeans"},
                     "title_candidates": ["A", "B"], "description": desc,
                     "tags": ["뉴진스"], "hashtags": ["#NewJeans"], "category": "Music"},
            "source": {"title": "MV", "thumbnail": "http://t/x.jpg"}}


def test_save_list_search():
    aid = store.save_new(cache_key="k1", url="http://u", hint="하니", result=result())
    items = store.list_()
    assert items[0]["id"] == aid and items[0]["song"] == "NewJeans - Hype Boy"
    assert "result" not in items[0]
    assert store.list_(q="Hype")[0]["id"] == aid
    assert store.list_(q="없는말") == []
    assert store.find_by_cache_key("k1")["id"] == aid


def test_update_keeps_original_and_status():
    aid = store.save_new(cache_key="k", url="u", hint="", result=result())
    a = store.update(aid, meta={"description": "고친 설명", "selected_title": "B"},
                     status="uploaded", memo="메모")
    assert a["result"]["meta"]["description"] == "고친 설명"
    assert a["result"]["original_meta"]["description"] == "원본 설명"
    a = store.update(aid, meta={"description": "두번째"})
    assert a["result"]["original_meta"]["description"] == "원본 설명"
    assert a["status"] == "uploaded" and a["memo"] == "메모"
    assert store.list_(status="uploaded")[0]["id"] == aid
    with pytest.raises(ValueError):
        store.update(aid, status="bogus")


def test_reanalyze_same_url_overwrites_one_item():
    url = "https://www.youtube.com/watch?v=aaaaaaaaaaa"
    aid = store.save_new(cache_key="k1", url=url, hint="", result=result(), playlist="투어")
    store.update(aid, meta={"description": "고친 설명"}, status="uploaded", memo="메모")
    store.mark_applied(aid, 1.0)
    again = store.save_new(cache_key="k2", url=url, hint="새 힌트", result=result("새 설명"))
    assert again == aid and len(store.list_()) == 1
    a = store.get(aid)
    assert a["result"]["meta"]["description"] == "새 설명"
    assert "original_meta" not in a["result"]               # 새 AI 결과가 원본이 된다
    assert a["status"] == "uploaded" and a["memo"] == "메모"
    assert a["playlist"] == "투어" and a["hint"] == "새 힌트"
    assert store.list_(applied="stale")[0]["id"] == aid     # 유튜브엔 옛 내용 → 재적용 필요
    assert store.find_by_cache_key("k2")["id"] == aid


def test_delete():
    aid = store.save_new(cache_key="k", url="u", hint="", result=result())
    assert store.delete(aid) and store.get(aid) is None and not store.delete(aid)


def test_youtube_thumb():
    assert store.youtube_thumb("https://www.youtube.com/watch?v=11cta61wi0g&t=3").endswith("/11cta61wi0g/hqdefault.jpg")
    assert store.youtube_thumb("https://youtu.be/11cta61wi0g").endswith("/11cta61wi0g/hqdefault.jpg")
    assert store.youtube_thumb("https://www.youtube.com/shorts/abcdefghijk")
    assert store.youtube_thumb("https://instagram.com/p/x") == ""


def test_mark_applied_can_clear():
    aid = store.save_new(cache_key="k", url="https://youtu.be/aaaaaaaaaaa", hint="", result=result())
    assert store.mark_applied(aid)["applied_at"] > 0
    assert store.mark_applied(aid, 0)["applied_at"] == 0   # 0 이 falsy 라 현재시각으로 덮이면 안 된다


def test_list_filters_by_applied_state():
    a = store.save_new(cache_key="k1", url="https://youtu.be/aaaaaaaaaaa", hint="", result=result())
    b = store.save_new(cache_key="k2", url="https://youtu.be/bbbbbbbbbbb", hint="", result=result())
    c = store.save_new(cache_key="k3", url="https://youtu.be/ccccccccccc", hint="", result=result())
    store.mark_applied(a)
    store.mark_applied(b, 1.0)          # 아주 예전에 반영 → 이후 수정된 상태
    ids = lambda f: {r["id"] for r in store.list_(applied=f)}
    assert ids("yes") == {a, b}
    assert ids("no") == {c}
    assert ids("stale") == {b}          # a 는 반영 직후라 stale 아님
    assert ids("") == {a, b, c}


def test_list_has_shorts_counts():
    a = store.save_new(cache_key="k1", url="https://youtu.be/aaaaaaaaaaa", hint="", result=result())
    b = store.save_new(cache_key="k2", url="https://youtu.be/bbbbbbbbbbb", hint="", result=result())
    c1 = store.add_clip(a, 0, 45)
    store.add_clip(a, 60, 45)
    store.update_clip(c1["id"], youtube_id="yt1")
    rows = {r["id"]: r for r in store.list_()}
    assert (rows[a]["shorts"], rows[a]["shorts_uploaded"]) == (2, 1)
    assert (rows[b]["shorts"], rows[b]["shorts_uploaded"]) == (0, 0)
    assert store.list_(q="MV")                       # 검색·필터는 그대로 동작
    assert store.list_(applied="no")


def test_list_all_clips_for_shorts_folder():
    a = store.save_new(cache_key="k1", url="https://youtu.be/aaaaaaaaaaa", hint="", result=result())
    c1 = store.add_clip(a, 0, 45)
    store.add_clip(a, 60, 45)                        # 아직 렌더 안 된(파일 없는) 숏츠는 빼고
    store.update_clip(c1["id"], path="data/clips/x.mp4", youtube_id="yt1")
    rows = store.list_all_clips()
    assert [r["id"] for r in rows] == [c1["id"]]
    assert rows[0]["source_title"] == store.get(a)["title"] and rows[0]["thumbnail"]
    assert rows[0]["youtube_id"] == "yt1"
