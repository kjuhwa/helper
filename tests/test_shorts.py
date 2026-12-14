from app import media, store
from app import youtube_api as ya
from app.youtube_rules import tags_total


def curve(n, loud=(), quiet=-40.0, peak=-15.0):
    return [peak if any(a <= i < b for a, b in loud) else quiet for i in range(n)]


def test_pick_highlights_finds_loudest_section():
    c = curve(200, loud=[(120, 165)])
    assert media.pick_highlights(c, 200, 45, 1) == [(120.0, 45.0)]


def test_pick_highlights_best_first_and_no_overlap():
    c = curve(300, loud=[(40, 85), (200, 245)])
    c[200:245] = [-13.0] * 45                      # 두 번째가 조금(2dB) 더 크다
    picks = media.pick_highlights(c, 300, 45, 2)
    assert picks == [(200.0, 45.0), (40.0, 45.0)]


def test_pick_highlights_skips_quiet_extras():
    c = curve(300, loud=[(100, 145)])
    assert media.pick_highlights(c, 300, 45, 3) == [(100.0, 45.0)]   # 조용한 곳은 억지로 안 고른다


def test_pick_highlights_avoids_edges():
    c = curve(200, loud=[(0, 45), (190, 200)])     # 맨 앞 함성
    start, _ = media.pick_highlights(c, 200, 45, 1)[0]
    assert start >= 10                               # 앞 5% 안에서 시작하지 않는다


def test_pick_highlights_short_video_uses_whole():
    assert media.pick_highlights(curve(30), 30.0, 45, 1) == [(0.0, 30.0)]
    assert media.pick_highlights([], 0, 45, 1) == []


def test_short_meta():
    meta = {"selected_title": "트와이스 THIS IS FOR 직캠", "title_candidates": ["x"],
            "description": "첫 문단입니다.\n\n둘째 문단", "hashtags": ["#TWICE", "#트와이스"],
            "tags": ["TWICE"] * 3 + [f"태그{i}" for i in range(200)], "category": "Music"}
    m = ya.short_meta(meta, "https://www.youtube.com/watch?v=qVuXzCM16_E")
    assert m["title"] == "트와이스 THIS IS FOR 직캠 #Shorts"
    assert m["description"].startswith("첫 문단입니다.\n\n전체 영상: https://www.youtube.com/watch?v=qVuXzCM16_E")
    assert "둘째 문단" not in m["description"]
    assert m["description"].endswith("#Shorts #TWICE #트와이스")
    assert m["tags"][0] == "Shorts" and tags_total(m["tags"]) <= 500
    assert m["categoryId"] == "10"


def test_short_meta_long_title_and_part():
    m = ya.short_meta({"selected_title": "가" * 120}, "https://www.instagram.com/p/x/", part=2)
    assert len(m["title"]) <= 100 and m["title"].startswith("[2] ") and m["title"].endswith(" #Shorts")
    assert "전체 영상" not in m["description"]       # 유튜브가 아니면 링크 없음


def test_clips_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(store, "_conn", None)
    aid = store.save_new(cache_key="k", url="https://youtu.be/aaaaaaaaaaa", hint="",
                         result={"meta": {}, "source": {}})
    c = store.add_clip(aid, 12.0, 45.0)
    store.update_clip(c["id"], youtube_id="abc", uploaded_at=1.0)
    assert store.list_clips(aid)[0]["youtube_id"] == "abc"
    store.delete(aid)
    assert store.list_clips(aid) == []
    store._conn.close()
    monkeypatch.setattr(store, "_conn", None)


def test_short_video_top():
    assert media.short_video_top(1920, 1080) == 656     # 가로 16:9 → 위 여백 656px
    assert media.short_video_top(1080, 1920) == 0       # 세로 → 여백 없음
    assert media.short_video_top(0, 0) == 0


def test_branding_sits_above_video_or_in_safe_top(tmp_path):
    from PIL import Image

    def bbox(top):
        p = media.make_branding(tmp_path / f"b{top}.png", "이유is아", "@iu-ive", None, top)
        img = Image.open(p)
        assert img.size == (media.SHORT_W, media.SHORT_H)
        return img.getchannel("A").getbbox()

    _, y0, _, y1 = bbox(656)
    assert media.SAFE_TOP <= y0 and y1 <= 656            # 위쪽 흐린 영역 안, 영상은 안 가림
    _, y0, _, _ = bbox(0)
    assert y0 == media.SAFE_TOP                          # 세로 영상이면 안전 영역 맨 위


def test_bottom_layout_stays_above_shorts_ui():
    c, s = media.bottom_layout(656)                      # 가로: 아래 흐린 영역
    assert 1920 - 656 < c < s < media.SAFE_BOTTOM
    c, s = media.bottom_layout(0)                        # 세로: 영상 위, 쇼츠 UI 위
    assert c < s < media.SAFE_BOTTOM


def test_caption_overlays_timing(tmp_path):
    speech = [{"start": 1.0, "end": 3.5, "text": "안녕하세요"}, {"start": 10.0, "end": 12.0, "text": "고마워요"}]
    comments = [{"start": 0.0, "text": "첫 멘트"}, {"start": 15.0, "text": "둘째 멘트"}]
    layers = media.caption_overlays(tmp_path, 656, comments, speech, "♪ 곡 - 가수", 45)
    assert all(len(x) == 4 and __import__('pathlib').Path(x[0]).is_file() for x in layers)
    enables = [x[3] for x in layers]
    # 멘트마다 튀어나오기 + 머무르기, 다음 멘트가 나오면 바뀐다
    assert enables[0].startswith("between(t,0.000,") and any("15.000" in e for e in enables)
    hold = [x for x in layers if __import__('pathlib').Path(x[0]).name == "comment_00.png"][0]
    assert hold[3].endswith(",15.000)") and "sin(" in str(hold[2])          # 머무는 동안 살랑
    assert "between(t,1.00,3.50)" not in enables                            # 자막도 튀어나온다
    assert any(e.startswith("between(t,1.000,") for e in enables)
    assert enables[-1] == "not(between(t,1.00,3.50)+between(t,10.00,12.00))"   # 곡은 말 없을 때만
    only_song = media.caption_overlays(tmp_path / "b", 656, "", [], "♪ 곡", 45)
    assert [x[3] for x in only_song] == [None]


def test_comment_windows_and_pop(tmp_path):
    w = media.comment_windows([{"start": 12, "text": "B"}, {"start": 0, "text": "A"}], 30)
    assert w == [(0.0, 12.0, "A"), (12.0, 30.0, "B")]
    sprite = media.text_sprite("증거는, 사진 뿐?", 72, stroke=9, glow=True)
    layers = media.pop_layers(tmp_path, "c", sprite, 540, 1300, 0.0, 5.0)
    assert len(layers) == len(media.POP_SCALES) + 1
    sizes = [__import__("PIL.Image", fromlist=["Image"]).open(x[0]).width for x in layers]
    assert sizes[2] > sizes[-1] > sizes[0]                                  # 작게 → 크게 → 제자리


def test_wrap_breaks_at_spaces_not_inside_words():
    from PIL import Image, ImageDraw
    d = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    font = media._display_font(90)
    w = media.TEXT_MAX_W
    assert media._wrap(d, "짧은 한마디", font, w) == ["짧은 한마디"]
    for text in ("빛줄기 사이로 등장, 아우라 미쳤다", "표정 연기까지 살벌하다?!"):
        lines = media._wrap(d, text, font, w)
        assert len(lines) == 2 and " ".join(lines) == text                  # 띄어쓰기에서만 나눈다
        assert all(d.textlength(x, font=font) <= w for x in lines)
    assert media._wrap(d, "표정 연기까지 살벌하다?!", font, w) == ["표정 연기까지", "살벌하다?!"]   # 길이가 비슷하게
    long = media._wrap(d, "띄어쓰기없이아주길게이어지는문장은글자단위로잘라서두줄로만든다", font, w)
    assert len(long) == 2 and long[1].endswith("…")                         # 못 나누면 예전처럼 글자 단위


def test_text_sprite_falls_back_for_missing_glyph():
    a = media.text_sprite("♪ 곡", 42, stroke=5)
    assert a.getbbox() and a.width > 60                                     # ♪ 가 빈칸으로 안 빠짐


def test_caption_text_rules():
    from app.llm import captions
    assert captions._no_emoji("무한 반복 확정 🔁🔥") == "무한 반복 확정"
    assert captions._no_emoji("♪ 하입 보이!") == "♪ 하입 보이!"
    assert captions.song_line({"song": {"title_ko": "하입 보이", "artist_ko": "뉴진스"}}) == "♪ 하입 보이 - 뉴진스"
    assert captions.song_line({}) == ""


def test_pick_highlights_skips_already_made():
    c = curve(300, loud=[(40, 85), (200, 245)])
    c[200:245] = [-13.0] * 45
    first = media.pick_highlights(c, 300, 45, 1)
    assert first == [(200.0, 45.0)]
    second = media.pick_highlights(c, 300, 45, 1, exclude=first)
    assert second == [(40.0, 45.0)]                         # 같은 구간을 또 만들지 않는다
    assert media.pick_highlights(c, 300, 45, 1, exclude=first + second) == []   # 남은 건 조용한 곳뿐


def test_pick_highlights_short_video_only_once():
    assert media.pick_highlights(curve(30), 30.0, 45, 1, exclude=[(0.0, 30.0)]) == []


def test_pick_highlights_avoids_partial_overlap_with_made():
    c = curve(300, loud=[(20, 90)])                          # 70초짜리 큰 구간
    made = [(20.0, 45.0)]
    nxt = media.pick_highlights(c, 300, 45, 1, exclude=made)
    assert nxt == [] or nxt[0][0] >= 20 + 45 - media.EXCLUDE_OVERLAP   # 반쯤 겹치는 구간은 안 된다


def test_pick_highlights_all_when_count_zero():
    c = curve(400, loud=[(40, 85), (150, 195), (300, 345)])
    picks = media.pick_highlights(c, 400, 45, 0)
    assert sorted(s for s, _ in picks) == [40.0, 150.0, 300.0]   # 쓸 만한 구간 전부, 서로 안 겹침


def test_shorts_per_video_default_all(monkeypatch):
    from app import shorts
    monkeypatch.delenv("HELPER_SHORTS_PER_VIDEO", raising=False)
    assert shorts.shorts_per_video() == shorts.SHORTS_HARD_MAX
    monkeypatch.setenv("HELPER_SHORTS_PER_VIDEO", "2")
    assert shorts.shorts_per_video() == 2
    monkeypatch.setenv("HELPER_SHORTS_PER_VIDEO", "99")
    assert shorts.shorts_per_video() == shorts.SHORTS_HARD_MAX


def test_short_style_pencil(monkeypatch):
    from app import shorts
    monkeypatch.delenv("HELPER_SHORT_STYLE", raising=False)
    assert shorts.short_style() == ""
    monkeypatch.setenv("HELPER_SHORT_STYLE", " Pencil ")
    assert shorts.short_style() == "pencil"
    monkeypatch.setenv("HELPER_SHORT_STYLE", "oil")   # 모르는 값은 원본 그대로
    assert shorts.short_style() == ""
    assert media.short_fg_size(480, 854) == (1164, 2072)    # 9:16보다 살짝 긴 세로 원본: 높이에 맞춤
    assert media.short_fg_size(1920, 1080) == (1166, 656)   # 가로 원본
    plain = media.short_filter(30)
    pencil = media.short_filter(30, "pencil", (1166, 2074), hatch_in=4)
    assert "dodge" not in plain and "format=gray" not in plain
    assert media.short_filter(30, "pencil") == plain   # 크기를 모르면 원본 그대로
    assert "blend=all_mode=dodge" in pencil and "hue=s=0" in pencil
    assert "scale=1166:2074," in pencil and "[4:v]format=gray" in pencil
    assert pencil.endswith(plain[-40:])   # 마지막 합성 단계는 같다 (자막을 그대로 얹을 수 있게)


def test_short_style_colorpencil(monkeypatch):
    from app import shorts
    monkeypatch.setenv("HELPER_SHORT_STYLE", "ColorPencil")
    assert shorts.short_style() == "colorpencil"
    plain = media.short_filter(30)
    color = media.short_filter(30, "colorpencil", (1166, 2074), hatch_in=4)
    gray = media.short_filter(30, "pencil", (1166, 2074), hatch_in=4)
    assert "blend=all_mode=dodge" in color and "blend=all_mode=screen" in color
    assert "hue=s=0" not in color and "screen" not in gray   # 색연필은 여백도 원래 색
    assert "[4:v]format=gray,split=3" in color
    assert color.endswith(plain[-40:])


def test_pencil_hatch(tmp_path):
    from PIL import Image
    im = Image.open(media.pencil_hatch(tmp_path / "h.png", 300, 200))
    assert im.size == (300, 200) and im.mode == "L"
    lo, hi = im.getextrema()
    assert lo < 120 and hi == 255   # 흰 종이 위에 진한 획


def test_clip_position():
    from app import shorts
    assert shorts.clip_position(18, 45, 353)["위치"] == "초반"
    assert shorts.clip_position(184, 45, 353)["위치"] == "중반"
    assert shorts.clip_position(247, 45, 353)["위치"] == "후반"
    assert shorts.clip_position(300, 45, 353)["위치"] == "엔딩"
    assert shorts.clip_position(184, 45, 353)["구간"] == "3:04–3:49"


def test_comments_of_clip():
    from app import shorts
    assert shorts._comments({"captions": '{"comments": [{"start": 0, "text": "가"}, {"start": 9, "text": "나"}]}'}) == ["가", "나"]
    assert shorts._comments({"captions": '{"comment": "예전"}'}) == ["예전"]
    assert shorts._comments({"captions": ""}) == [] and shorts._comments({"captions": "깨짐"}) == []


def test_normalize_comments():
    from app.llm import captions
    out = captions.normalize_comments([
        {"start": 20, "text": "셋"}, {"start": 3, "text": "하나🔥"}, {"start": 5, "text": "너무 붙음"},
        {"start": 12, "text": "둘"}, {"start": 30, "text": "둘"}, {"start": 44, "text": "끝" * 40}], 45)
    assert [c["text"] for c in out] == ["하나", "둘", "셋", "끝" * captions.COMMENT_MAX_CHARS]
    assert out[0]["start"] == 0.0 and out[-1]["start"] <= 45 - captions.MIN_GAP


def test_short_title_clean_and_meta():
    from app.llm import captions
    from app import youtube_api
    assert captions.clean_short_title("  센터 칼각 🔥 | 있지 #Shorts <x>") == "센터 칼각 | 있지 x"
    assert len(captions.clean_short_title("가" * 100)) == captions.TITLE_MAX_CHARS
    meta = {"title_candidates": ["원본 제목"]}
    assert youtube_api.short_meta(meta, "", 2, "센터 칼각 | 있지")["title"] == "센터 칼각 | 있지 #Shorts"
    assert youtube_api.short_meta(meta, "", 2)["title"] == "[2] 원본 제목 #Shorts"     # 제목 없으면 예전처럼


def test_upload_block(tmp_path, monkeypatch):
    import pytest
    from app import shorts, youtube_api
    monkeypatch.setattr(shorts, "BLOCK_FILE", tmp_path / "block.json")
    assert shorts.upload_block() is None
    assert shorts.block_uploads("network error") is None              # 다른 오류는 쉬지 않는다
    b = shorts.block_uploads("HttpError 400 ... 'reason': 'uploadLimitExceeded'", at=1000.0)
    assert b["until"] == 1000.0 + 24 * 3600 and shorts.upload_block() is None   # 예전 시각이라 이미 풀림
    shorts.block_uploads("uploadLimitExceeded")
    assert shorts.upload_block()["reason"] == "채널 하루 업로드 개수 제한"
    called = []
    monkeypatch.setattr(shorts.store, "get_clip", lambda cid: called.append(cid))
    with pytest.raises(youtube_api.YouTubeError, match="uploadLimitExceeded"):
        shorts.upload_clip("x")                                         # 유튜브에 요청하지 않고 바로 실패
    assert called == [] and shorts._is_fatal(shorts.block_message(shorts.upload_block()))
    q = shorts.block_uploads("quotaExceeded", at=0.0)                   # 할당량은 태평양 자정까지
    assert q["until"] == 8 * 3600
    shorts.clear_upload_block()
    assert shorts.upload_block() is None
