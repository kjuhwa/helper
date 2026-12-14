import os

import pytest

from app import youtube_api as ya


@pytest.mark.parametrize("url, vid", [
    ("https://www.youtube.com/watch?v=g2cVYl6Po_M", "g2cVYl6Po_M"),
    ("https://youtu.be/g2cVYl6Po_M", "g2cVYl6Po_M"),
    ("https://www.youtube.com/shorts/g2cVYl6Po_M", "g2cVYl6Po_M"),
    ("https://www.youtube.com/watch?list=PL1&v=g2cVYl6Po_M", "g2cVYl6Po_M"),
])
def test_video_id(url, vid):
    assert ya.video_id(url) == vid


def test_video_id_rejects_non_youtube():
    with pytest.raises(ya.YouTubeError):
        ya.video_id("https://www.instagram.com/p/abc/")


def test_merge_description_appends_hashtags():
    out = ya.merge_description("본문", ["#뉴진스", "#직캠"])
    assert out == "본문\n\n#뉴진스 #직캠"


def test_merge_description_keeps_existing_hashtags():
    desc = "본문\n\n#뉴진스 #직캠"
    assert ya.merge_description(desc, ["#뉴진스", "#직캠"]) == desc


def test_merge_description_without_hashtags():
    assert ya.merge_description("본문", []) == "본문"


def test_category_ids_cover_compose_enum():
    # llm/compose.py 의 category enum 과 어긋나면 categoryId 가 빠진 채 반영된다
    from app.llm import compose
    enum = compose.SCHEMA["properties"]["category"]["enum"]
    assert set(enum) == set(ya.CATEGORY_IDS)


def test_not_configured_without_env(monkeypatch):
    monkeypatch.delenv("YOUTUBE_CLIENT_ID", raising=False)
    monkeypatch.delenv("YOUTUBE_CLIENT_SECRET", raising=False)
    assert ya.is_configured() is False
    assert ya.status() == {"configured": False, "connected": False, "channel": ""}


def test_apply_meta_requires_connection(monkeypatch, tmp_path):
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "x")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "y")
    monkeypatch.setattr(ya, "TOKEN_PATH", tmp_path / "none.json")
    with pytest.raises(ya.YouTubeError, match="연결"):
        ya.apply_meta("https://youtu.be/g2cVYl6Po_M", {"selected_title": "t"})


def test_insecure_transport_only_for_localhost(monkeypatch):
    monkeypatch.delenv("OAUTHLIB_INSECURE_TRANSPORT", raising=False)
    monkeypatch.setenv("YOUTUBE_REDIRECT_URI", "http://localhost:8000/api/youtube/callback")
    ya._allow_http_localhost()
    assert os.environ.get("OAUTHLIB_INSECURE_TRANSPORT") == "1"


def test_insecure_transport_not_set_for_remote_host(monkeypatch):
    monkeypatch.delenv("OAUTHLIB_INSECURE_TRANSPORT", raising=False)
    monkeypatch.setenv("YOUTUBE_REDIRECT_URI", "http://example.com/api/youtube/callback")
    ya._allow_http_localhost()
    assert "OAUTHLIB_INSECURE_TRANSPORT" not in os.environ


def test_auth_url_remembers_code_verifier(monkeypatch):
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "cid")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "secret")
    monkeypatch.setenv("YOUTUBE_REDIRECT_URI", "http://localhost:8000/api/youtube/callback")
    ya._pending.clear()
    url = ya.auth_url()
    assert "code_challenge=" in url          # PKCE 가 실제로 걸려 있어야 한다
    assert len(ya._pending) == 1
    state = next(iter(ya._pending))
    assert f"state={state}" in url
    assert ya._pending[state]                # verifier 가 비어 있지 않아야 한다


def test_finish_auth_without_matching_state(monkeypatch):
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "cid")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "secret")
    ya._pending.clear()
    with pytest.raises(ya.YouTubeError, match="다시 눌러"):
        ya.finish_auth("http://localhost:8000/api/youtube/callback?state=nope&code=abc")


class _FakeInsert:
    """videos().insert() 요청 흉내: script 순서대로 예외를 내거나 (진행, 결과)를 돌려준다."""

    def __init__(self, script):
        self.script, self.calls = list(script), 0

    def next_chunk(self):
        self.calls += 1
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def _fake_service(monkeypatch, req):
    svc = type("S", (), {"videos": lambda self: type("V", (), {"insert": lambda self, **kw: req})()})()
    monkeypatch.setattr(ya, "_service", lambda: svc)
    monkeypatch.setattr(ya.time, "sleep", lambda s: None)


def test_upload_resumes_after_connection_reset(monkeypatch, tmp_path):
    # 끊겼다고 포기하면 유튜브에 '처리 중'으로 멈춘 영상이 남는다 → 같은 요청으로 이어서 올린다
    f = tmp_path / "a.mp4"
    f.write_bytes(b"x" * 100)
    req = _FakeInsert([ConnectionResetError(10054, "reset"), (None, {"id": "abc"})])
    _fake_service(monkeypatch, req)
    out = ya.upload_short(f, {"title": "t"})
    assert out["video_id"] == "abc" and req.calls == 2


def test_upload_gives_up_after_retries_and_on_quota(monkeypatch, tmp_path):
    import httplib2
    from googleapiclient.errors import HttpError

    f = tmp_path / "a.mp4"
    f.write_bytes(b"x" * 100)
    req = _FakeInsert([ConnectionResetError(10054, "reset")] * (ya.UPLOAD_RETRIES + 1))
    _fake_service(monkeypatch, req)
    with pytest.raises(ya.YouTubeError):
        ya.upload_short(f, {"title": "t"})
    assert req.calls == ya.UPLOAD_RETRIES + 1
    quota = HttpError(httplib2.Response({"status": 403}), b'{"error": {"message": "quotaExceeded"}}')
    req = _FakeInsert([quota, (None, {"id": "abc"})])
    _fake_service(monkeypatch, req)
    with pytest.raises(ya.YouTubeError, match="quota"):
        ya.upload_short(f, {"title": "t"})
    assert req.calls == 1          # 할당량·권한 오류는 다시 시도하지 않는다
