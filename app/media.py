"""ffmpeg 기반 미디어 추출: 길이 조회, 오디오 클립, 프레임."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path


def ffmpeg_exe() -> str:
    """PATH의 ffmpeg 우선, 없으면 imageio-ffmpeg 번들 바이너리."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as e:  # pragma: no cover
        raise RuntimeError(
            "ffmpeg를 찾을 수 없습니다. `pip install imageio-ffmpeg` 또는 "
            "`winget install Gyan.FFmpeg` 로 설치하세요."
        ) from e


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [ffmpeg_exe(), "-hide_banner", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_SIZE_RE = re.compile(r"Video:.*?(\d{2,5})x(\d{2,5})")


def probe(video: Path) -> dict:
    """길이(초)와 오디오 스트림 유무. ffprobe 없이 `ffmpeg -i` 출력 파싱."""
    out = _run(["-i", str(video)]).stderr
    m = _DURATION_RE.search(out)
    duration = 0.0
    if m:
        h, mi, s = m.groups()
        duration = int(h) * 3600 + int(mi) * 60 + float(s)
    size = _SIZE_RE.search(out)
    width, height = (int(size.group(1)), int(size.group(2))) if size else (0, 0)
    return {"duration": duration, "has_audio": "Audio:" in out, "width": width, "height": height}


def clip_offsets(duration: float, count: int = 6, length: float = 20.0) -> list[float]:
    """앞 10%(인트로/MC 멘트)를 건너뛰고 균등 분포한 클립 시작점."""
    if duration <= length:
        return [0.0]
    start = duration * 0.10
    end = max(start, duration - length - 1)
    if count == 1 or end <= start:
        return [round(start, 2)]
    step = (end - start) / (count - 1)
    return [round(start + i * step, 2) for i in range(count)]


def extract_audio_clips(video: Path, out_dir: Path, duration: float,
                        count: int = 6, length: float = 20.0) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    clips = []
    for i, off in enumerate(clip_offsets(duration, count, length)):
        dst = out_dir / f"clip_{i}.wav"
        r = _run(["-y", "-ss", str(off), "-t", str(length), "-i", str(video),
                  "-vn", "-ac", "1", "-ar", "16000", str(dst)])
        if r.returncode == 0 and dst.exists() and dst.stat().st_size > 1000:
            clips.append(dst)
    return clips


# 관중 함성·저음 울림을 줄이고 음량을 고르게: 라이브/직캠 재시도용
DENOISE_FILTER = "highpass=f=150,lowpass=7000,dynaudnorm"


def denoise_clip(clip: Path) -> Path | None:
    dst = clip.with_name(clip.stem + "_dn.wav")
    r = _run(["-y", "-i", str(clip), "-af", DENOISE_FILTER, "-ac", "1", "-ar", "16000", str(dst)])
    return dst if r.returncode == 0 and dst.exists() and dst.stat().st_size > 1000 else None


def extract_frames(video: Path, out_dir: Path, duration: float, count: int = 10,
                   max_side: int = 1024) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    frames = []
    if duration <= 0:
        offsets = [0.0]
    else:
        offsets = [duration * (i + 0.5) / count for i in range(count)]
    scale = f"scale='if(gt(iw,ih),min({max_side},iw),-2)':'if(gt(iw,ih),-2,min({max_side},ih))'"
    for i, off in enumerate(offsets):
        dst = out_dir / f"frame_{i:02d}.jpg"
        r = _run(["-y", "-ss", f"{off:.2f}", "-i", str(video), "-frames:v", "1",
                  "-vf", scale, "-q:v", "4", str(dst)])
        if r.returncode == 0 and dst.exists():
            frames.append(dst)
    return frames


# ---------------- 숏츠 ----------------
_RMS_RE = re.compile(r"lavfi\.astats\.Overall\.RMS_level=(-?inf|-?\d+(?:\.\d+)?)")


def loudness_curve(video: Path) -> list[float]:
    """1초마다의 소리 크기(RMS, dB). 조용하거나 무음이면 -100."""
    r = _run(["-i", str(video), "-vn", "-af",
              "aresample=8000,asetnsamples=n=8000,astats=metadata=1:reset=1,"
              "ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
              "-f", "null", "-"])
    return [-100.0 if "inf" in v else max(-100.0, float(v)) for v in _RMS_RE.findall(r.stdout)]


EXCLUDE_OVERLAP = 5.0   # 이미 만든 숏츠와 겹쳐도 되는 최대 초


def pick_highlights(curve: list[float], duration: float, length: float = 45.0,
                    count: int = 1, edge: float = 0.05,
                    exclude: list[tuple[float, float]] | None = None) -> list[tuple[float, float]]:
    """가장 꾸준히 큰 소리가 나는 구간(후렴·하이라이트)을 골라 [(시작, 길이)]로 돌려준다 (좋은 순).

    순간 함성보다 구간 전체가 큰 곳이 노래의 절정인 경우가 많아 창 평균(선형 파워)으로 본다.
    앞뒤 5%는 인트로·MC 멘트·끝 박수라 피하고, 여러 개를 고를 땐 서로 겹치지 않게 한다.
    exclude: 이미 만든 숏츠 [(시작, 길이)] — 5초 넘게 겹치는 구간은 다시 고르지 않는다
    (반쯤 겹쳐도 보는 사람에겐 같은 숏츠로 보인다).
    더 고를 구간이 없으면 빈 목록.
    """
    exclude = exclude or []

    def taken(s: float, ln: float) -> bool:
        return any(min(s + ln, a + b) - max(s, a) > EXCLUDE_OVERLAP for a, b in exclude)

    if duration <= 0:
        return []
    if duration <= length + 1 or len(curve) <= length:
        whole = (0.0, round(duration, 2))
        return [] if taken(*whole) else [whole]
    win = int(length)
    power = [10 ** (db / 10) for db in curve]
    lo = int(len(curve) * edge)
    hi = max(lo, min(len(curve), int(duration)) - win - int(len(curve) * edge))
    if hi <= lo:
        lo, hi = 0, max(0, min(len(curve), int(duration)) - win)
    acc = [0.0]
    for p in power:
        acc.append(acc[-1] + p)
    scores = sorted(((acc[s + win] - acc[s], s) for s in range(lo, hi + 1)), reverse=True)
    best = scores[0][0]          # 기준은 영상 전체의 절정 (이미 만든 곳 포함)
    picked: list[int] = []
    for score, s in scores:
        if score < best * 0.5:   # 절정의 절반(-3dB)도 안 되는 조용한 곳은 클립으로 쓰지 않는다
            break
        if taken(float(s), float(win)):
            continue
        if all(abs(s - o) >= win for o in picked):
            picked.append(s)
            if 0 < count == len(picked):   # count <= 0 이면 쓸 만한 구간을 모두
                break
    return [(float(s), float(length)) for s in picked]   # 가장 좋은 구간이 먼저


SHORT_W, SHORT_H = 1080, 1920
# 가운데에 원본 전체, 위아래는 같은 장면을 흐리고 어둡게 확대해 채운다.
# 흐림은 작게 줄인 뒤 하고 다시 키워서 빠르게 처리한다. 세로 원본이면 그대로 꽉 찬다.
PAN_ZOOM = 1.08   # 원본을 이만큼 키워 두고 잘라 보이는 창을 천천히 옆으로 옮긴다


PENCIL_STYLES = ("pencil", "colorpencil")
PENCIL_FPS = 12   # 연필 그림은 프레임을 줄여 손으로 그린 애니메이션처럼 (선 떨림도 덜 거슬린다)


def short_fg_size(width: int, height: int) -> tuple[int, int]:
    """세로 화면에 맞춘 뒤 PAN_ZOOM 만큼 키운 원본의 크기 (짝수)."""
    s = min(SHORT_W / width, SHORT_H / height) * PAN_ZOOM
    return int(width * s / 2) * 2, int(height * s / 2) * 2


def pencil_hatch(dst: Path, w: int, h: int, seed: int = 7, gap: int = 6) -> Path:
    """흰 종이에 연필 빗금(대각선 짧은 획)을 채운 그림. 어두운 곳의 명암을 이 획으로 칠한다."""
    import random

    from PIL import Image, ImageDraw, ImageFilter
    rnd = random.Random(seed)
    im = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(im)
    for c in range(-h, w, gap):
        x = c + rnd.randint(-2, 2)
        pos = -rnd.randint(0, 80)
        while pos < h:
            ln = rnd.randint(60, 220)   # 획 하나의 길이. 획마다 진하기·굵기를 조금씩 달리
            d.line([(x + pos, pos), (x + pos + ln, pos + ln)], fill=rnd.randint(0, 70),
                   width=rnd.choice((1, 2, 2)))
            pos += ln + rnd.randint(4, 30)
    im.filter(ImageFilter.GaussianBlur(0.7)).save(dst)
    return dst


def pencil_filter(hatch_in: int, color: bool = False) -> str:
    """연필 그림 필터 (입력·출력 하나짜리 체인, hatch_in = 빗금 그림의 입력 번호).
    color=True 면 흑백 연필 그림 위에 색연필로 색칠한다.

    선: 흑백 → 반전해 흐린 것과 닷지 합성하면 윤곽선만 남는다 → 검게 만들고 erosion으로 굵게.
        선을 뽑기 전에 median으로 작은 점(바닥 종이 조각·조명 반짝임)을 지워 얼룩이 생기지 않게 한다.
    명암: 어두운 곳일수록 빗금이 진하게 보이도록 (밝은 곳은 흰 종이) 빗금 그림과 lighten 합성.
          더 어두운 곳은 반대 방향 빗금(좌우로 뒤집은 것)을 한 번 더 겹쳐 교차 빗금이 된다.
    빗금은 가장 어두운 곳도 반쯤만 진하게 (배경이 윤곽선만큼 진하면 인물이 묻힌다).
    어두운 영상(공연장)도 형태가 살도록 먼저 어두운 쪽을 끌어올린다.
    색연필: 원본 색을 흐리고 채도를 올린 뒤 종이처럼 밝게 → 빗금 획 자리에서만 진하게(screen) →
            흑백 연필 그림과 곱해 선·명암 위에 색이 얹히게 한다.
    """
    head = f"fps={PENCIL_FPS},hqdn3d=6:6:8:8,"
    if color:
        head += "split[pc0][pgr];[pgr]"
    gray = (
        "format=gray,curves=all='0/0 0.15/0.35 0.5/0.75 1/1',"
        "split=3[pg][pg2][ph];"
        "[ph]median=radius=10,split[p1][p2];[p2]negate,gblur=sigma=6[p3];"
        "[p1][p3]blend=all_mode=dodge,curves=all='0/0 0.9/0 0.97/0.35 1/1',erosion,erosion[pl];"
        "[pg]gblur=sigma=2,curves=all='0/0.5 0.6/0.62 0.95/0.95 1/1'[pt];"
        "[pg2]gblur=sigma=2,curves=all='0/0.55 0.5/0.75 0.8/1 1/1'[pt2];"
        f"[{hatch_in}:v]format=gray,split{'=3' if color else ''}[pk][pk2]{'[pk4]' if color else ''};"
        "[pk2]hflip[pk3];"
        "[pt][pk]blend=all_mode=lighten[ps];[pt2][pk3]blend=all_mode=lighten[ps2];"
        "[ps][ps2]blend=all_mode=multiply[pss];[pl][pss]blend=all_mode=multiply"
    )
    if not color:
        return head + gray
    return (
        head + gray + ",format=gbrp[pdraw];"
        "[pc0]gblur=sigma=4,eq=saturation=2.4,curves=all='0/0.12 0.5/0.62 1/1',format=gbrp[pcol];"
        "[pk4]curves=all='0/0 1/0.3',format=gbrp[pkc];"
        "[pcol][pkc]blend=all_mode=screen[pcs];[pcs][pdraw]blend=all_mode=multiply"
    )

def short_filter(length: float, style: str = "", fg_size: tuple[int, int] | None = None,
                 hatch_in: int = 1) -> str:
    """세로 화면 필터. 원본 영상은 살짝 확대해 클립 동안 왼쪽→오른쪽으로 천천히 흐른다(정적이지 않게).

    style="pencil" 이면 원본을 흑백 연필 그림처럼 바꾸고, 위아래 여백도 흑백으로 맞춘다.
    style="colorpencil" 이면 같은 연필 그림에 색연필 색을 입힌다(여백은 원래 색).
    이때 fg_size(short_fg_size)와 같은 크기의 빗금 그림(pencil_hatch)이 hatch_in 번 입력이어야 한다.
    """
    pencil = style in PENCIL_STYLES and fg_size
    if pencil:
        fg = f"[b]scale={fg_size[0]}:{fg_size[1]},{pencil_filter(hatch_in, style == 'colorpencil')},"
    else:
        fg = (f"[b]scale={SHORT_W}:{SHORT_H}:force_original_aspect_ratio=decrease,"
              f"scale='trunc(iw*{PAN_ZOOM}/2)*2':-2,")
    return (
        "[0:v]split=2[a][b];"
        "[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=10:2,"
        f"scale={SHORT_W}:{SHORT_H},eq=brightness=-0.12{',hue=s=0' if pencil and style == 'pencil' else ''}[bg];"
        + fg +
        f"crop='trunc(iw/{PAN_ZOOM}/2)*2':'trunc(ih/{PAN_ZOOM}/2)*2':"
        f"x='(iw-ow)*min(t/{max(length, 1):.2f},1)':y='(ih-oh)/2'[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1"
    )

def short_video_top(width: int, height: int) -> int:
    """세로 화면에서 원본 영상이 시작하는 y (위쪽 흐린 영역의 높이)."""
    if not width or not height:
        return 0
    fg_h = min(SHORT_H, round(SHORT_W * height / width))
    return (SHORT_H - fg_h) // 2


def render_short(video: Path, dst: Path, start: float, length: float, has_audio: bool = True,
                 overlays: list[tuple] | None = None, style: str = "") -> Path:
    """세로 9:16(1080x1920) 숏츠 mp4를 만든다. 소리는 앞뒤를 살짝 페이드한다.

    overlays: 차례로 얹을 투명 PNG 목록.
      (png, enable)          — 1080x1920 전체 크기 PNG를 (0,0)에
      (png, x, y, enable)    — 잘라 둔 PNG를 (x, y)에. x·y는 숫자 또는 ffmpeg 식(t 사용 가능)
    enable 은 보일 시간 조건 (예: "between(t,1.5,3.2)") 또는 None(항상), t는 클립 기준 초.
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    args = ["-y", "-ss", f"{start:.2f}", "-t", f"{length:.2f}", "-i", str(video)]
    overlays = list(overlays or [])
    fg_size, hatch = None, None
    if style in PENCIL_STYLES:
        info = probe(video)
        if info.get("width") and info.get("height"):   # 크기를 모르면 원본 그대로
            fg_size = short_fg_size(info["width"], info["height"])
            hatch = pencil_hatch(dst.with_suffix(".hatch.png"), *fg_size)
    graph = short_filter(length, style, fg_size, len(overlays) + 1)
    for i, ov in enumerate(overlays, start=1):
        png, x, y, enable = (ov[0], 0, 0, ov[1]) if len(ov) == 2 else ov
        args += ["-i", str(png)]
        graph += (f"[o{i}];[o{i}][{i}:v]overlay=x='{x}':y='{y}'"
                  + (f":enable='{enable}'" if enable else ""))
    if hatch:
        args += ["-i", str(hatch)]   # 빗금 그림은 맨 마지막 입력
    args += ["-filter_complex", graph + ",format=yuv420p[v]", "-map", "[v]"]
    if has_audio:
        fade_out = max(0.0, length - 1.0)
        args += ["-map", "0:a:0", "-af", f"afade=t=in:d=0.5,afade=t=out:st={fade_out:.2f}:d=1",
                 "-c:a", "aac", "-b:a", "160k"]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
             "-movflags", "+faststart", str(dst)]
    r = _run(args)
    if hatch:
        hatch.unlink(missing_ok=True)
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size < 10_000:
        raise RuntimeError(f"숏츠 영상을 만들지 못했습니다: {r.stderr.strip()[-300:]}")
    return dst


def extract_frames_at(video: Path, out_dir: Path, times: list[float], max_side: int = 768) -> list[Path]:
    """지정한 시각(초)의 프레임 jpg들."""
    out_dir.mkdir(parents=True, exist_ok=True)
    scale = f"scale='if(gt(iw,ih),min({max_side},iw),-2)':'if(gt(iw,ih),-2,min({max_side},ih))'"
    frames = []
    for i, t in enumerate(times):
        dst = out_dir / f"frame_{i:02d}.jpg"
        r = _run(["-y", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1", "-vf", scale,
                  "-q:v", "4", str(dst)])
        if r.returncode == 0 and dst.exists():
            frames.append(dst)
    return frames


def extract_wav(video: Path, dst: Path, start: float, length: float) -> Path | None:
    """숏츠 구간의 소리 (음성 인식용 16kHz 모노)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    r = _run(["-y", "-ss", f"{start:.2f}", "-t", f"{length:.2f}", "-i", str(video),
              "-vn", "-ac", "1", "-ar", "16000", str(dst)])
    return dst if r.returncode == 0 and dst.exists() and dst.stat().st_size > 1000 else None


# 쇼츠 앱은 맨 위 ~140px(검색·메뉴)와 아래쪽(제목·채널), 오른쪽(좋아요 버튼)을 가린다.
SAFE_TOP = 150
FONT_DIRS = (Path("C:/Windows/Fonts"), Path("/usr/share/fonts"), Path("/System/Library/Fonts"))
FONT_BOLD = ("malgunbd.ttf", "NotoSansCJK-Bold.ttc", "AppleSDGothicNeo.ttc")
FONT_REGULAR = ("malgun.ttf", "NotoSansCJK-Regular.ttc", "AppleSDGothicNeo.ttc")


def _font(names: tuple[str, ...], size: int):
    from PIL import ImageFont

    for d in FONT_DIRS:
        for n in names:
            for f in (d / n, *d.rglob(n)) if d.is_dir() else ():
                if f.is_file():
                    return ImageFont.truetype(str(f), size)
    return ImageFont.load_default(size)


def make_branding(dst: Path, title: str, handle: str = "", avatar: Path | None = None,
                  video_top: int = 656) -> Path:
    """채널 프로필 사진 + 채널 이름 + @핸들 띠를 그린 1080x1920 투명 PNG.

    가로 영상이면 위쪽 흐린 영역에서 영상 바로 위에, 세로 영상처럼 위 여백이 없으면
    안전 영역 맨 위(영상 위)에 반투명 배경과 함께 둔다.
    """
    from PIL import Image, ImageDraw, ImageOps

    img = Image.new("RGBA", (SHORT_W, SHORT_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    f_title, f_handle = _font(FONT_BOLD, 52), _font(FONT_REGULAR, 38)
    av = 120 if avatar else 0
    gap, pad = 28, 28
    lines = [(title, f_title, (255, 255, 255, 255))]
    if handle and handle != title:
        lines.append((handle, f_handle, (255, 255, 255, 200)))
    text_w = max(draw.textlength(t, font=f) for t, f, _ in lines)
    text_h = sum(f.size for _, f, _ in lines) + 10 * (len(lines) - 1)
    box_w = min(SHORT_W - 80, int(pad * 2 + av + (gap if av else 0) + text_w))
    box_h = pad * 2 + max(av, text_h)
    x0 = (SHORT_W - box_w) // 2
    # 영상 위 여백에 들어가면 영상 바로 위, 아니면 안전 영역 맨 위
    y0 = video_top - 40 - box_h if video_top - 40 - box_h >= SAFE_TOP else SAFE_TOP
    draw.rounded_rectangle((x0, y0, x0 + box_w, y0 + box_h), radius=box_h // 2,
                           fill=(0, 0, 0, 110))
    tx = x0 + pad
    if avatar:
        pic = ImageOps.fit(Image.open(avatar).convert("RGB"), (av, av))
        mask = Image.new("L", (av, av), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, av - 1, av - 1), fill=255)
        img.paste(pic, (tx, y0 + (box_h - av) // 2), mask)
        tx += av + gap
    ty = y0 + (box_h - text_h) // 2
    for t, f, color in lines:
        draw.text((tx, ty), t, font=f, fill=color)
        ty += f.size + 10
    dst.parent.mkdir(parents=True, exist_ok=True)
    img.save(dst)
    return dst


SAFE_BOTTOM = 1540          # 이 아래는 쇼츠 앱의 제목·채널 표시가 덮는다
TEXT_MAX_W = 860


def bottom_layout(video_top: int) -> tuple[int, int]:
    """아래쪽 (멘트 y, 자막 y) 중심 좌표. 가로 영상이면 아래 흐린 영역, 세로면 영상 위."""
    video_bottom = SHORT_H - video_top
    if SAFE_BOTTOM - video_bottom >= 200:
        return video_bottom + 100, video_bottom + 245
    return SAFE_BOTTOM - 300, SAFE_BOTTOM - 110


def _wrap(draw, text: str, font, max_w: int, max_lines: int = 2) -> list[str]:
    """줄바꿈. 한 줄에 들어가면 그대로, 넘치면 띄어쓰기에서 두 줄 길이가 비슷해지게 나눈다
    ("등장, 아우 / 라 미쳤다" 처럼 낱말이 쪼개지거나 "?! " 만 다음 줄로 떨어지지 않게).
    두 줄에 다 안 들어가면 줄마다 들어가는 만큼 채우되 낱말 중간이면 앞 띄어쓰기로 물러나고
    (띄어쓰기가 없으면 글자 단위), 마지막 줄은 … 로 줄인다.
    """
    def width(s: str) -> float:
        return draw.textlength(s, font=font)

    if width(text) <= max_w:
        return [text] if text else []
    if max_lines == 2:
        best = None
        for i, ch in enumerate(text):
            if ch != " ":
                continue
            a, b = text[:i].rstrip(), text[i + 1:].lstrip()
            wa, wb = width(a), width(b)
            if a and b and wa <= max_w and wb <= max_w and (best is None or abs(wa - wb) < best[0]):
                best = (abs(wa - wb), [a, b])
        if best:
            return best[1]
    lines, rest = [], text
    while rest:
        if width(rest) <= max_w:
            lines.append(rest)
            break
        last = len(lines) == max_lines - 1
        tail = "…" if last else ""
        n = len(rest)
        while n > 1 and width(rest[:n].rstrip() + tail) > max_w:
            n -= 1
        if not last:
            sp = rest.rfind(" ", 0, n + 1)
            if sp > 0 and sp >= n // 2:      # 너무 앞이면 줄이 휑해지니 그냥 글자에서 자른다
                n = sp
        lines.append(rest[:n].rstrip() + tail)
        if last:
            break
        rest = rest[n:].lstrip()
    return lines


# 예능 자막 느낌의 굵은 글꼴 (Black Han Sans, SIL OFL — app/fonts/OFL.txt)
FONT_DISPLAY = Path(__file__).resolve().parent / "fonts" / "BlackHanSans-Regular.ttf"
GLOW = (255, 214, 40)          # 글자 둘레 노란 빛


def _display_font(size: int):
    from PIL import ImageFont

    if FONT_DISPLAY.is_file():
        return ImageFont.truetype(str(FONT_DISPLAY), size)
    return _font(FONT_BOLD, size)


def _has_glyphs(font, text: str) -> bool:
    """글꼴에 없는 글자는 빈칸으로 그려진다 (getmask 가 비어 있음)."""
    return all(ch.isspace() or font.getmask(ch).getbbox() for ch in set(text))


def text_sprite(text: str, size: int, color: tuple = (255, 255, 255, 255), stroke: int = 0,
                glow: bool = False, box: bool = False, max_w: int = TEXT_MAX_W):
    """글자만큼 잘라 낸 투명 이미지 (가운데 정렬, 최대 2줄).

    stroke: 검은 테두리 두께, glow: 테두리 바깥 노란 빛, box: 반투명 검은 상자.
    """
    from PIL import Image, ImageDraw, ImageFilter

    font = _display_font(size)
    if not _has_glyphs(font, text):   # 예: Black Han Sans 에는 ♪ 가 없다
        font = _font(FONT_BOLD, size)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    lines = _wrap(probe, text, font, max_w) or [""]
    line_h = int(size * 1.18)
    widths = [probe.textlength(line, font=font) for line in lines]
    pad = stroke + (size // 2 if glow else 0) + (26 if box else 6)
    w = int(max(widths)) + pad * 2
    h = line_h * len(lines) + pad * 2
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    if box:
        ImageDraw.Draw(img).rounded_rectangle((pad - 24, pad - 12, w - pad + 24, h - pad + 12),
                                              radius=18, fill=(0, 0, 0, 150))
    if glow:   # 굵게 칠한 글자 모양을 흐려서 노랗게 깐다
        mask = Image.new("L", (w, h), 0)
        md = ImageDraw.Draw(mask)
        for i, line in enumerate(lines):
            md.text(((w - widths[i]) / 2, pad + i * line_h), line, font=font, fill=255,
                    stroke_width=stroke + size // 5, stroke_fill=255)
        mask = mask.filter(ImageFilter.GaussianBlur(size / 5))
        img.paste(Image.new("RGBA", (w, h), GLOW + (255,)), (0, 0), mask)
    d = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        d.text(((w - widths[i]) / 2, pad + i * line_h), line, font=font, fill=color,
               stroke_width=stroke, stroke_fill=(0, 0, 0, 255))
    return img


# 튀어나오기: 작게 나타나 살짝 커졌다가 제자리 (30fps 기준 2프레임씩, 약 0.33초)
POP_SCALES = (0.55, 0.85, 1.12, 1.04, 0.98)
POP_STEP = 2 / 30
BOB_PX, BOB_PERIOD = 6, 1.6     # 떠 있는 동안 위아래로 살랑


def pop_layers(work: Path, name: str, sprite, cx: int, cy: int, start: float, end: float,
               bob: bool = True) -> list[tuple]:
    """sprite 가 start 에 튀어나와 end 까지 (살짝 흔들리며) 보이도록 하는 오버레이들."""
    from PIL import Image

    work.mkdir(parents=True, exist_ok=True)
    out = []
    t = start
    for k, sc in enumerate(POP_SCALES):
        if t >= end:
            break
        im = sprite.resize((max(1, int(sprite.width * sc)), max(1, int(sprite.height * sc))),
                           Image.LANCZOS)
        p = work / f"{name}_pop{k}.png"
        im.save(p)
        out.append((p, cx - im.width // 2, cy - im.height // 2,
                    f"between(t,{t:.3f},{min(end, t + POP_STEP):.3f})"))
        t += POP_STEP
    if t < end:
        p = work / f"{name}.png"
        sprite.save(p)
        y0 = cy - sprite.height // 2
        y = f"{y0}+{BOB_PX}*sin(2*PI*(t-{t:.3f})/{BOB_PERIOD})" if bob else y0
        out.append((p, cx - sprite.width // 2, y, f"between(t,{t:.3f},{end:.3f})"))
    return out


def comment_windows(comments: list[dict], length: float) -> list[tuple[float, float, str]]:
    """[{start, text}] → [(시작, 끝, 글)]. 다음 멘트가 나올 때까지, 마지막은 클립 끝까지."""
    items = sorted((c for c in comments if c.get("text")), key=lambda c: c["start"])
    out = []
    for i, c in enumerate(items):
        end = items[i + 1]["start"] if i + 1 < len(items) else length
        if end > c["start"]:
            out.append((float(c["start"]), float(end), c["text"]))
    return out


def caption_overlays(work: Path, video_top: int, comments, speech: list[dict],
                     song: str = "", length: float = 0) -> list[tuple]:
    """아래쪽 레이어.

    comments: [{start, text}] 시간마다 바뀌는 멘트 (문자열이면 클립 내내 하나) — 바뀔 때마다 튀어나온다.
    speech: 말하는 구간 자막 (그 시간에만), song: 곡 표시 (말이 없을 때만).
    """
    comment_y, caption_y = bottom_layout(video_top)
    length = length or max([s["end"] for s in speech] + [60.0])
    if isinstance(comments, str):
        comments = [{"start": 0.0, "text": comments}] if comments else []
    out: list[tuple] = []
    for i, (a, b, text) in enumerate(comment_windows(comments, length)):
        sprite = text_sprite(text, 90, stroke=11, glow=True)
        out += pop_layers(work, f"comment_{i:02d}", sprite, SHORT_W // 2, comment_y, a, b)
    spans = []
    for i, s in enumerate(speech):
        span = f"between(t,{s['start']:.2f},{s['end']:.2f})"
        spans.append(span)
        sprite = text_sprite(s["text"], 46, stroke=5, box=True)
        out += pop_layers(work, f"speech_{i:02d}", sprite, SHORT_W // 2, caption_y,
                          s["start"], s["end"], bob=False)
    if song:
        sprite = text_sprite(song, 42, color=(255, 255, 255, 235), stroke=5)
        p = work / "song.png"
        work.mkdir(parents=True, exist_ok=True)
        sprite.save(p)
        enable = f"not({'+'.join(spans)})" if spans else None
        out.append((p, SHORT_W // 2 - sprite.width // 2, caption_y - sprite.height // 2, enable))
    return out


def mashup_badge_y(has_branding: bool = True) -> int:
    """모음집 숏츠의 순서·곡 강조 배지 중심 y (상단 채널 브랜딩 아래, 가로·세로 영상 모두 겹치지 않게)."""
    return 400 if has_branding else SAFE_TOP + 45


def badge_sprite(index: int, total: int, label: str, max_w: int = 940):
    """모음집 숏츠 각 컷의 [순서/전체] + 곡명 강조 배지 투명 PNG."""
    from PIL import Image, ImageDraw

    f_num = _font(FONT_BOLD, 38)
    f_lbl = _font(FONT_BOLD, 42)
    clean_lbl = (label or "").strip()
    if not _has_glyphs(f_lbl, clean_lbl):
        f_lbl = _font(FONT_REGULAR, 42)

    num_txt = f"{index}/{total}"
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    num_w = int(probe.textlength(num_txt, font=f_num))
    pill_px, pill_py = 20, 10
    pill_w = num_w + pill_px * 2
    pill_h = f_num.size + pill_py * 2

    pad_x, pad_y, gap = 24, 16, 20
    lbl_max = max(120, max_w - pad_x * 2 - pill_w - gap)
    lines = _wrap(probe, clean_lbl, f_lbl, lbl_max, max_lines=1) if clean_lbl else []
    lbl_txt = lines[0] if lines else ""
    lbl_w = int(probe.textlength(lbl_txt, font=f_lbl)) if lbl_txt else 0

    w = pad_x * 2 + pill_w + (gap + lbl_w if lbl_txt else 0)
    h = pad_y * 2 + max(pill_h, f_lbl.size + 8)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius=h // 2, fill=(14, 16, 22, 210),
                        outline=(255, 214, 40, 230), width=3)
    py0 = (h - pill_h) // 2
    d.rounded_rectangle((pad_x, py0, pad_x + pill_w, py0 + pill_h), radius=pill_h // 2,
                        fill=(255, 214, 40, 255))
    d.text((pad_x + pill_px, py0 + pill_py - 2), num_txt, font=f_num, fill=(17, 19, 23, 255))
    if lbl_txt:
        d.text((pad_x + pill_w + gap, (h - f_lbl.size) // 2 - 2), lbl_txt, font=f_lbl,
               fill=(255, 255, 255, 255))
    return img


def mashup_overlays(work: Path, video_top: int, index: int, total: int, badge_label: str,
                    comments, speech: list[dict], length: float,
                    has_branding: bool = True) -> list[tuple]:
    """모음집 숏츠 1개 컷의 레이어: 상단 강조 [순서/전체] 곡 배지 + 하단 AI 멘트 + 말 자막."""
    out: list[tuple] = []
    sprite = badge_sprite(index, total, badge_label)
    out += pop_layers(work, "badge", sprite, SHORT_W // 2, mashup_badge_y(has_branding),
                      0.0, length, bob=False)
    out += caption_overlays(work, video_top, comments, speech, "", length)
    return out


def render_mashup_cut(video: Path, dst: Path, start: float, length: float,
                      has_audio: bool = True, overlays: list[tuple] | None = None,
                      style: str = "", fade: float = 0.15) -> Path:
    """모음집 숏츠용 1개 컷을 규격화된 9:16 mp4 (1080x1920, 30fps, stereo 48kHz)로 만든다."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    args = ["-y", "-ss", f"{start:.2f}", "-t", f"{length:.2f}", "-i", str(video)]
    overlays = list(overlays or [])
    fg_size, hatch = None, None
    if style in PENCIL_STYLES:
        info = probe(video)
        if info.get("width") and info.get("height"):
            fg_size = short_fg_size(info["width"], info["height"])
            hatch = pencil_hatch(dst.with_suffix(".hatch.png"), *fg_size)
    graph = short_filter(length, style, fg_size, len(overlays) + 1)
    for i, ov in enumerate(overlays, start=1):
        png, x, y, enable = (ov[0], 0, 0, ov[1]) if len(ov) == 2 else ov
        args += ["-i", str(png)]
        graph += (f"[o{i}];[o{i}][{i}:v]overlay=x='{x}':y='{y}'"
                  + (f":enable='{enable}'" if enable else ""))
    if hatch:
        args += ["-i", str(hatch)]
    audio_in = len(overlays) + (2 if hatch else 1)
    if not has_audio:
        args += ["-f", "lavfi", "-t", f"{length:.2f}", "-i",
                 "anullsrc=channel_layout=stereo:sample_rate=48000"]

    args += ["-filter_complex", graph + ",fps=30,format=yuv420p[v]", "-map", "[v]"]
    if has_audio:
        af = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
        if fade > 0 and length > fade * 2:
            af += f",afade=t=in:d={fade:.2f},afade=t=out:st={max(0.0, length - fade):.2f}:d={fade:.2f}"
        args += ["-map", "0:a:0", "-af", af]
    else:
        args += ["-map", f"{audio_in}:a:0"]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
             "-c:a", "aac", "-b:a", "192k", str(dst)]
    r = _run(args)
    if hatch:
        hatch.unlink(missing_ok=True)
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size < 10_000:
        raise RuntimeError(f"모음집 컷 영상을 만들지 못했습니다: {r.stderr.strip()[-300:]}")
    return dst


def concat_mashup(cuts: list[Path], dst: Path) -> Path:
    """규격화된 9:16 컷 mp4 목록을 하드컷으로 이어 붙여 1편의 숏츠 mp4를 만든다."""
    if not cuts:
        raise ValueError("이어 붙일 컷 영상이 없습니다")
    dst.parent.mkdir(parents=True, exist_ok=True)
    args = ["-y"]
    for p in cuts:
        args += ["-i", str(p)]
    streams = "".join(f"[{i}:v][{i}:a]" for i in range(len(cuts)))
    args += [
        "-filter_complex", f"{streams}concat=n={len(cuts)}:v=1:a=1[v][a]",
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(dst),
    ]
    r = _run(args)
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size < 10_000:
        raise RuntimeError(f"모음집 숏츠 병합에 실패했습니다: {r.stderr.strip()[-300:]}")
    return dst


def make_outro_card(dst: Path, title: str, handle: str = "", avatar: Path | None = None) -> Path:
    """숏츠 끝에 붙일 채널 홍보 아웃트로 카드(1080x1920 PNG)를 만든다."""
    from PIL import Image, ImageDraw, ImageFilter, ImageOps

    img = Image.new("RGBA", (SHORT_W, SHORT_H), (14, 16, 23, 255))
    if avatar and avatar.is_file():
        bg = ImageOps.fit(Image.open(avatar).convert("RGB"), (SHORT_W, SHORT_H))
        bg = bg.filter(ImageFilter.GaussianBlur(48))
        dark = Image.new("RGBA", (SHORT_W, SHORT_H), (12, 13, 18, 205))
        img = Image.alpha_composite(bg.convert("RGBA"), dark)

    d = ImageDraw.Draw(img)
    # 은은한 중앙 카드 패널
    card_x0, card_y0, card_x1, card_y1 = 90, 440, SHORT_W - 90, 1480
    d.rounded_rectangle((card_x0, card_y0, card_x1, card_y1), radius=48,
                        fill=(20, 22, 30, 215), outline=(255, 255, 255, 36), width=2)

    cx = SHORT_W // 2
    y = 540
    av = 260
    if avatar and avatar.is_file():
        # 프로필 둘레 강조 링
        d.ellipse((cx - av // 2 - 10, y - 10, cx + av // 2 + 10, y + av + 10),
                  fill=(255, 214, 40, 255))
        pic = ImageOps.fit(Image.open(avatar).convert("RGB"), (av, av))
        mask = Image.new("L", (av, av), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, av - 1, av - 1), fill=255)
        img.paste(pic, (cx - av // 2, y), mask)
        y += av + 58
    else:
        y += 90

    f_title = _display_font(74)
    if not _has_glyphs(f_title, title):
        f_title = _font(FONT_BOLD, 70)
    f_handle = _font(FONT_REGULAR, 44)
    f_cta = _font(FONT_BOLD, 44)
    f_sub = _font(FONT_REGULAR, 34)

    title_lines = _wrap(d, title, f_title, SHORT_W - 240, max_lines=2)
    for line in title_lines:
        tw = d.textlength(line, font=f_title)
        d.text((cx - tw / 2, y), line, font=f_title, fill=(255, 255, 255, 255),
               stroke_width=4, stroke_fill=(0, 0, 0, 255))
        y += int(f_title.size * 1.18)

    if handle and handle != title:
        y += 8
        hw = d.textlength(handle, font=f_handle)
        d.text((cx - hw / 2, y), handle, font=f_handle, fill=(210, 214, 224, 235))
        y += f_handle.size + 44
    else:
        y += 38

    cta = "구독 · 좋아요로 다음 무대도 함께해요 ♥"
    if not _has_glyphs(f_cta, cta):
        cta = "구독 · 좋아요로 다음 무대도 함께해요"
    cta_w = int(d.textlength(cta, font=f_cta))
    btn_w = min(SHORT_W - 200, cta_w + 88)
    btn_h = f_cta.size + 46
    bx0, by0 = cx - btn_w // 2, max(y, 1180)
    d.rounded_rectangle((bx0, by0, bx0 + btn_w, by0 + btn_h), radius=btn_h // 2,
                        fill=(229, 50, 45, 255))
    d.text((cx - cta_w / 2, by0 + (btn_h - f_cta.size) // 2 - 2), cta, font=f_cta,
           fill=(255, 255, 255, 255))

    sub = "채널에서 전체 영상과 더 많은 하이라이트를 확인하세요"
    sw = d.textlength(sub, font=f_sub)
    d.text((cx - sw / 2, by0 + btn_h + 34), sub, font=f_sub, fill=(170, 176, 188, 220))

    dst.parent.mkdir(parents=True, exist_ok=True)
    img.save(dst)
    return dst


def render_outro_clip(card: Path, dst: Path, seconds: float = 2.5) -> Path:
    """아웃트로 카드 PNG를 부드러운 줌인·페이드 모션이 들어간 9:16 mp4(30fps, stereo 48kHz)로 만든다."""
    sec = max(1.0, float(seconds))
    fade_out = max(0.0, sec - 0.25)
    dst.parent.mkdir(parents=True, exist_ok=True)
    # 1.00 -> 1.05 서서히 확대 + 부드러운 페이드 인/아웃
    vf = (
        f"scale='trunc(iw*(1+0.05*min(t/{sec:.2f},1))/2)*2':-2:eval=frame,"
        f"crop={SHORT_W}:{SHORT_H}:(iw-{SHORT_W})/2:(ih-{SHORT_H})/2,"
        f"fade=t=in:st=0:d=0.35,fade=t=out:st={fade_out:.2f}:d=0.25,fps=30,format=yuv420p"
    )
    r = _run([
        "-y", "-loop", "1", "-t", f"{sec:.2f}", "-i", str(card),
        "-f", "lavfi", "-t", f"{sec:.2f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
        "-vf", vf,
        "-map", "0:v", "-map", "1:a",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-c:a", "aac", "-b:a", "160k", str(dst),
    ])
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size < 5_000:
        raise RuntimeError(f"아웃트로 영상을 만들지 못했습니다: {r.stderr.strip()[-300:]}")
    return dst


def append_outro(main_mp4: Path, outro_mp4: Path, dst: Path) -> Path:
    """본편 mp4 뒤에 아웃트로 mp4를 이어 붙여 1편으로 만든다 (본편 무음/다른 FPS도 자동 맞춤)."""
    info = probe(main_mp4)
    dst.parent.mkdir(parents=True, exist_ok=True)
    args = ["-y", "-i", str(main_mp4), "-i", str(outro_mp4)]
    v_norm = "[0:v]fps=30,setsar=1,format=yuv420p[v0];[1:v]fps=30,setsar=1,format=yuv420p[v1];"
    if info.get("has_audio"):
        a_norm = ("[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a0];"
                  "[1:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a1];")
    else:
        dur = max(0.5, float(info.get("duration") or 1.0))
        args += ["-f", "lavfi", "-t", f"{dur:.2f}", "-i",
                 "anullsrc=channel_layout=stereo:sample_rate=48000"]
        a_norm = ("[2:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a0];"
                  "[1:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a1];")
    args += [
        "-filter_complex", f"{v_norm}{a_norm}[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]",
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(dst),
    ]
    r = _run(args)
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size < 10_000:
        raise RuntimeError(f"아웃트로 붙이기에 실패했습니다: {r.stderr.strip()[-300:]}")
    return dst
