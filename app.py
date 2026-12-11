# -*- coding: utf-8 -*-
"""
SLIDORA  -  Developed by Muhammad Sami
Free, light slideshow video maker:  images + text  ->  voice-over + captions + transitions -> MP4

Requirements:  Python 3.9+,  FFmpeg (in PATH),  pip install flask edge-tts
Run:           python app.py     (then the browser opens at http://127.0.0.1:5055)
Admin panel:   /admin
"""
import asyncio
import json
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import uuid
import wave
import webbrowser
from pathlib import Path

try:
    from flask import Flask, Response, jsonify, request, send_file
except ImportError:
    sys.exit("Flask is missing.  Run:  pip install flask edge-tts")
try:
    import edge_tts
except ImportError:
    sys.exit("edge-tts is missing.  Run:  pip install flask edge-tts")

FFMPEG = shutil.which("ffmpeg")
if not FFMPEG:
    sys.exit("FFmpeg was not found in PATH. Install it and open a new terminal.")

PORT = int(os.environ.get("PORT", 5055))
HOST = os.environ.get("HOST", "127.0.0.1")
MAX_JOBS = int(os.environ.get("SLIDORA_MAX_JOBS", 2))
MAX_IMAGES = 100
BASE = Path(tempfile.gettempdir()) / "slideshow_agent"
BASE.mkdir(exist_ok=True)
JOBS = {}

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024 * 1024  # 1 GB uploads

import bgremove
import slidora_web

app.secret_key = slidora_web.secret_key()
app.config.update(SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_HTTPONLY=True)
app.register_blueprint(slidora_web.bp)
slidora_web.init_admin()

# --------------------------------------------------------------------------- #
#  Transitions (read from the installed FFmpeg, so only working ones are shown)
# --------------------------------------------------------------------------- #
FALLBACK_TRANS = [
    "fade", "fadeblack", "fadewhite", "dissolve", "wipeleft", "wiperight", "wipeup", "wipedown",
    "slideleft", "slideright", "slideup", "slidedown", "smoothleft", "smoothright", "smoothup",
    "smoothdown", "circlecrop", "rectcrop", "circleopen", "circleclose", "vertopen", "vertclose",
    "horzopen", "horzclose", "radial", "distance", "pixelize", "diagtl", "diagtr", "diagbl",
    "diagbr", "hlslice", "hrslice", "vuslice", "vdslice", "hblur", "fadegrays", "squeezev",
    "squeezeh", "zoomin",
]


def detect_transitions():
    try:
        r = subprocess.run([FFMPEG, "-hide_banner", "-h", "filter=xfade"],
                           capture_output=True, text=True, timeout=20,
                           encoding="utf-8", errors="replace")
        txt = (r.stdout or "") + (r.stderr or "")
        names = re.findall(r"^\s+(\w+)\s+-?\d+\s+[.A-Z]{6,}", txt, re.M)
        out = []
        for n in names:
            if n != "custom" and n not in out:
                out.append(n)
        if len(out) >= 5:
            return out
    except Exception:
        pass
    return FALLBACK_TRANS


TRANSITIONS = detect_transitions()

# --------------------------------------------------------------------------- #
#  Voices (Microsoft Edge online TTS through edge-tts: free, no API key)
# --------------------------------------------------------------------------- #
FALLBACK_VOICES = [
    {"ShortName": "ja-JP-NanamiNeural", "Gender": "Female", "Locale": "ja-JP"},
    {"ShortName": "ja-JP-KeitaNeural", "Gender": "Male", "Locale": "ja-JP"},
    {"ShortName": "en-US-AriaNeural", "Gender": "Female", "Locale": "en-US"},
    {"ShortName": "en-US-JennyNeural", "Gender": "Female", "Locale": "en-US"},
    {"ShortName": "en-US-GuyNeural", "Gender": "Male", "Locale": "en-US"},
    {"ShortName": "en-GB-SoniaNeural", "Gender": "Female", "Locale": "en-GB"},
    {"ShortName": "en-GB-RyanNeural", "Gender": "Male", "Locale": "en-GB"},
    {"ShortName": "es-ES-ElviraNeural", "Gender": "Female", "Locale": "es-ES"},
    {"ShortName": "es-ES-AlvaroNeural", "Gender": "Male", "Locale": "es-ES"},
    {"ShortName": "es-MX-DaliaNeural", "Gender": "Female", "Locale": "es-MX"},
    {"ShortName": "es-MX-JorgeNeural", "Gender": "Male", "Locale": "es-MX"},
]
_VOICES = None
LANG_PREFIX = {"ja": "ja-", "en": "en-", "es": "es-"}


def all_voices():
    global _VOICES
    if _VOICES:
        return _VOICES
    try:
        _VOICES = asyncio.run(edge_tts.list_voices())
        return _VOICES
    except Exception:
        return FALLBACK_VOICES


def voice_label(v):
    parts = v["ShortName"].split("-", 2)
    name = parts[2] if len(parts) > 2 else v["ShortName"]
    name = name.replace("Neural", "")
    name = re.sub(r"(?<!^)(?=[A-Z])", " ", name)
    return name


def voices_for(lang):
    prefix = LANG_PREFIX.get(lang, "en-")
    voices = all_voices()
    native = [v for v in voices if v["Locale"].startswith(prefix)]
    names = {v["ShortName"] for v in native}
    multi = [v for v in voices if "Multilingual" in v["ShortName"] and v["ShortName"] not in names]
    out = []
    for v, is_multi in [(x, False) for x in native] + [(x, True) for x in multi]:
        tag = " ★ multilingual" if "Multilingual" in v["ShortName"] else ""
        out.append({
            "id": v["ShortName"],
            "label": f"{voice_label(v)} — {v['Locale']} · {v['Gender']}{tag}",
            "gender": v["Gender"],
            "locale": v["Locale"],
            "multi": is_multi,
        })
    out.sort(key=lambda x: (x["multi"], x["locale"], x["gender"], x["label"]))
    return out


# --------------------------------------------------------------------------- #
#  Helpers
# --------------------------------------------------------------------------- #
CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uff66-\uff9f]")


def has_cjk(t):
    return bool(CJK_RE.search(t))


def clean_hex(v, default):
    return v if isinstance(v, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", v) else default


def num(v, lo, hi, default):
    try:
        x = float(v)
    except Exception:
        return default
    return max(lo, min(hi, x))


def run(cmd, cwd):
    r = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        tail = "\n".join((r.stderr or "").strip().splitlines()[-8:])
        raise RuntimeError("FFmpeg error:\n" + tail)


def hard_split(p, maxc, cjk):
    if cjk:
        return [p[i:i + maxc] for i in range(0, len(p), maxc)]
    out, cur = [], ""
    for w in p.split():
        cand = (cur + " " + w) if cur else w
        if len(cand) <= maxc:
            cur = cand
        else:
            if cur:
                out.append(cur)
            cur = w
    if cur:
        out.append(cur)
    return out


def pack(pieces, maxc, cjk):
    out, cur = [], ""
    for p in pieces:
        p = p.strip()
        if not p:
            continue
        if len(p) > maxc:
            if cur:
                out.append(cur)
                cur = ""
            out.extend(hard_split(p, maxc, cjk))
            continue
        cand = (cur + ("" if cjk else " ") + p) if cur else p
        if len(cand) <= maxc:
            cur = cand
        else:
            out.append(cur)
            cur = p
    if cur:
        out.append(cur)
    return out


def split_text(text, cjk):
    """Split the script into sentence-sized chunks (each = one voice clip + one caption)."""
    maxc = 34 if cjk else 80
    text = text.replace("\r", "")
    sentences = re.split(r"(?<=[。！？])|(?<=[.!?…])\s+|\n+", text)
    out = []
    for s in sentences:
        s = (s or "").strip()
        if not s or not re.search(r"\w", s):
            continue
        if len(s) <= maxc:
            out.append(s)
        else:
            pieces = re.split(r"(?<=[、，,;；:：])\s*", s)
            out.extend(pack(pieces, maxc, cjk))
    return [c for c in out if re.search(r"\w", c)]


def ass_color(hexcol, opacity=1.0):
    r, g, b = int(hexcol[1:3], 16), int(hexcol[3:5], 16), int(hexcol[5:7], 16)
    a = int(round((1 - max(0.0, min(1.0, opacity))) * 255))
    return f"&H{a:02X}{b:02X}{g:02X}{r:02X}"


def ass_time(t):
    cs = int(round(t * 100))
    h = cs // 360000
    cs %= 360000
    m = cs // 6000
    cs %= 6000
    s = cs // 100
    cs %= 100
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def pick_font(choice, cjk):
    if choice and choice != "auto":
        return choice
    sysname = platform.system()
    if cjk:
        return {"Windows": "Yu Gothic", "Darwin": "Hiragino Sans"}.get(sysname, "Noto Sans CJK JP")
    return {"Windows": "Segoe UI", "Darwin": "Helvetica Neue"}.get(sysname, "DejaVu Sans")


def build_ass(chunks, starts, durs, W, H, cap, cjk):
    base = min(W, H)
    fs = max(14, int(round(base * cap["size"] / 100.0)))
    pos = cap["pos"]
    align = {"bottom": 2, "middle": 5, "top": 8}[pos]
    margin_v = int(H * 0.07)
    margin_h = int(W * 0.05)
    font = pick_font(cap["font"], cjk)
    bold = -1 if cap["bold"] else 0
    primary = ass_color(cap["text"])
    if cap["box"]:
        border_style = 3
        box = ass_color(cap["boxColor"], cap["boxOpacity"])
        outline_c, back_c = box, box
        outline_w = max(4, int(fs * 0.28))
        shadow = 0
    else:
        border_style = 1
        outline_c = ass_color(cap["outline"])
        back_c = ass_color("#000000", 0.5)
        outline_w = round(cap["outW"] * max(1.0, base / 720.0), 1)
        shadow = 1 if cap["outW"] > 0 else 0

    head = (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {W}\nPlayResY: {H}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{font},{fs},{primary},&H000000FF,{outline_c},{back_c},{bold},0,0,0,100,100,0,0,"
        f"{border_style},{outline_w},{shadow},{align},{margin_h},{margin_h},{margin_v},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = []
    usable = W * 0.88
    for text, st, du in zip(chunks, starts, durs):
        if cjk:
            per_line = max(6, int(usable / fs))
            wrapped = [text[i:i + per_line] for i in range(0, len(text), per_line)]
        else:
            per_line = max(10, int(usable / (fs * 0.52)))
            wrapped = textwrap.wrap(text, width=per_line) or [text]
        body = "\\N".join(w.replace("{", "(").replace("}", ")") for w in wrapped)
        lines.append(
            f"Dialogue: 0,{ass_time(st)},{ass_time(st + du)},Default,,0,0,0,,{{\\fad(120,120)}}{body}"
        )
    return head + "\n".join(lines) + "\n"


def frame_filter(frame, W, H):
    mode = frame["mode"]
    if mode == "video":
        sz = frame["video"]["size"]
        return (f"scale={int(W * sz) // 2 * 2}:{int(H * sz) // 2 * 2}:"
                f"force_original_aspect_ratio=decrease,setsar=1")
    if mode == "stretch":
        return f"scale={W}:{H},setsar=1"
    if mode == "fill":
        return f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1"
    if mode == "blur":
        return (
            f"split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
            f"boxblur=28:4[bg];[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
    col = "0x" + frame["color"][1:]
    return (
        f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
        f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color={col},setsar=1"
    )


def video_size(aspect, q):
    def even(x):
        return int(round(x / 2.0)) * 2
    if aspect == "9:16":
        return q, even(q * 16 / 9)
    if aspect == "1:1":
        return q, q
    if aspect == "4:5":
        return q, even(q * 1.25)
    return even(q * 16 / 9), q


# --------------------------------------------------------------------------- #
#  Video backgrounds: built-in animated templates (made by FFmpeg, no downloads)
#  + your own videos (upload, or drop files in the "backgrounds" folder)
# --------------------------------------------------------------------------- #
TAU = "6.2832"
UU = "(T*0.62832)"          # loop phase: every template repeats seamlessly every 10 s
HYP = "hypot(X-W/2,Y-H/2)"


def m_flow():
    a = f"(0.5+0.5*sin(X/W*{TAU}*1.2+{UU}+1.3*sin(Y/H*{TAU}+{UU})))"
    b = f"(0.5+0.5*sin(Y/H*{TAU}*1.1-{UU}+1.1*sin(X/W*{TAU}*1.5+2*{UU})))"
    return f"(({a}+{b})/2-0.5)*1.7+0.5"


def m_ripple():
    return (f"0.7*(0.5+0.5*sin({HYP}/H*{TAU}*2.2-2*{UU}))+0.3*(0.5+0.5*sin(X/W*{TAU}+{UU}))")


def m_waves():
    return (f"0.5+0.35*sin(Y/H*{TAU}*2.2+1.1*sin(X/W*{TAU}*1.3+{UU})-{UU})"
            f"+0.15*sin(Y/H*{TAU}*4+2*{UU}+X/W*3)")


def m_diag():
    return (f"0.5+0.3*sin((X/W+Y/H)*{TAU}*1.4-{UU})+0.2*sin((X/W-Y/H)*{TAU}*1.1+{UU})")


def m_blobs(variant=0):
    sets = [[(1, 2, 0.0, 1.0, 0.07), (2, 1, 2.0, 0.5, 0.05), (1, 1, 4.0, 3.0, 0.09), (3, 2, 1.0, 5.0, 0.04), (2, 3, 3.5, 2.0, 0.06)],
            [(1, 1, 1.0, 2.0, 0.08), (2, 2, 3.0, 0.2, 0.04), (3, 1, 5.0, 4.0, 0.06), (1, 3, 0.5, 1.5, 0.05), (2, 1, 2.5, 3.5, 0.09)]][variant % 2]
    terms = []
    for a, b, p, q, s in sets:
        terms.append(f"exp(-(pow(X-W*(0.5+0.38*sin({a}*{UU}+{p})),2)+pow(Y-H*(0.5+0.38*sin({b}*{UU}+{q})),2))/(H*H*{s}))")
    return "0.1+0.95*(" + "+".join(terms) + ")"


def m_aurora():
    return (f"(0.5+0.5*sin(X/W*{TAU}*2+1.5*sin(Y/H*{TAU}+{UU})+{UU}))*(0.25+0.75*sin(Y/H*3.1416))*1.1")


def m_rays():
    return (f"(0.5+0.5*sin(atan2(Y-H/2,X-W/2)*10+{UU}))*(1.05-{HYP}/hypot(W/2,H/2)*0.7)")


def m_spot():
    return (f"0.12+0.88*exp(-(pow(X-W*(0.5+0.3*sin({UU})),2)+pow(Y-H*(0.5+0.2*sin(2*{UU})),2))/(H*H*0.22))")


def m_stripes():
    return f"0.22+0.2*Y/H+0.6*pow(0.5+0.5*sin((X/W+Y/H*0.6)*{TAU}*3-{UU}),5)"


def m_grid(step=14, lw=0.9):
    return (f"0.2+0.15*sin(Y/H*3+{UU})+0.65*max(lt(mod(X,{step}),{lw}),lt(mod(Y+T*{step}/10,{step}),{lw}))"
            f"*(1.1-{HYP}/hypot(W/2,H/2)*0.6)")


# id, name, category, motion, base width (internal resolution), 4 colours (dark -> light)
_T = [
    ("news_blue_stripes", "News · Blue Stripes", "News", m_stripes(), 320, "#020b24", "#0a2a6b", "#1e66f5", "#9fd8ff"),
    ("news_red_alert", "News · Red Alert", "News", m_stripes(), 320, "#120000", "#6b0a0a", "#e11d1d", "#ffb199"),
    ("news_world_grid", "News · Cyber Grid", "News", m_grid(14), 320, "#020817", "#0b2a5c", "#1d6fe0", "#8be9ff"),
    ("news_studio_spot", "News · Studio Spotlight", "News", m_spot(), 160, "#02040a", "#0a1b3d", "#2a64c8", "#d7ecff"),
    ("news_blue_waves", "News · Blue Waves", "News", m_waves(), 192, "#030b22", "#0b3a8c", "#2f7bff", "#b8dcff"),
    ("news_breaking_waves", "News · Breaking Waves", "News", m_waves(), 192, "#100000", "#5a0b0b", "#d11a2a", "#ff9a7a"),
    ("news_gold_diag", "News · Broadcast Gold", "News", m_diag(), 192, "#0a0703", "#3a2a08", "#b8860b", "#ffe08a"),
    ("news_sports_rays", "Sports · Burst Rays", "News", m_rays(), 240, "#020a24", "#0b3a9c", "#2f80ff", "#ffe14d"),
    ("news_green_stripes", "News · Green Stripes", "News", m_stripes(), 320, "#02140c", "#0a4a2c", "#16a34a", "#b9f6ca"),
    ("col_sunset", "Sunset Flow", "Colorful", m_flow(), 160, "#2a0a5e", "#8b2fc9", "#ff3d81", "#ffc27a"),
    ("col_ocean", "Ocean Flow", "Colorful", m_flow(), 160, "#001a33", "#005f99", "#1fa2d6", "#b3f0ff"),
    ("col_candy", "Candy Flow", "Colorful", m_flow(), 160, "#3b0a6e", "#c026d3", "#ff6fb5", "#7ff3e8"),
    ("col_emerald", "Emerald Flow", "Colorful", m_flow(), 160, "#022c22", "#067a5a", "#10b981", "#b6f5d8"),
    ("col_fire", "Fire Flow", "Colorful", m_flow(), 160, "#1a0000", "#a30f2d", "#ff4d2e", "#ffe27a"),
    ("col_rainbow", "Rainbow Diagonal", "Colorful", m_diag(), 160, "#6d28d9", "#ec4899", "#f59e0b", "#22d3ee"),
    ("col_lavender", "Lavender Waves", "Colorful", m_waves(), 160, "#2b1a5c", "#6a4fc9", "#a78bfa", "#f3e8ff"),
    ("col_mint", "Mint Waves", "Colorful", m_waves(), 160, "#06302f", "#0f8f84", "#43d9b8", "#e0fff6"),
    ("col_golden", "Golden Ripples", "Colorful", m_ripple(), 192, "#1a1203", "#7a5208", "#e0a82e", "#fff1b8"),
    ("cin_teal_orange", "Teal & Orange", "Cinematic", m_flow(), 160, "#031a22", "#0f5160", "#d9822b", "#ffe0b0"),
    ("cin_bokeh_gold", "Golden Bokeh", "Cinematic", m_blobs(0), 160, "#050403", "#4a2c08", "#c98a1c", "#ffe3a0"),
    ("cin_bokeh_blue", "Blue Bokeh", "Cinematic", m_blobs(1), 160, "#02050d", "#0a2a5c", "#2f7bff", "#bfe0ff"),
    ("cin_smoke", "Moody Smoke", "Cinematic", m_flow(), 160, "#050607", "#1b232b", "#46586b", "#a9bdd1"),
    ("cin_noir_spot", "Noir Spotlight", "Cinematic", m_spot(), 160, "#020202", "#15171a", "#6b7078", "#f2f2f2"),
    ("cin_purple_haze", "Purple Haze", "Cinematic", m_blobs(1), 160, "#06020f", "#3a0f6e", "#a23cd8", "#ffc8f2"),
    ("neo_pink_grid", "Neon Pink Grid", "Neon", m_grid(16), 320, "#12002b", "#5a0b8c", "#ff2bd6", "#9ff6ff"),
    ("neo_blue_rays", "Cyber Blue Rays", "Neon", m_rays(), 240, "#020618", "#0a2c8f", "#00a2ff", "#c9f6ff"),
    ("neo_cyan_ripple", "Neon Ripples", "Neon", m_ripple(), 192, "#02121a", "#06596b", "#00e5ff", "#e6ffff"),
    ("neo_aurora_green", "Aurora Green", "Neon", m_aurora(), 192, "#01080d", "#06553f", "#16c784", "#b8ffe0"),
    ("neo_aurora_purple", "Aurora Purple", "Neon", m_aurora(), 192, "#05010f", "#3b0b86", "#a24bff", "#ffc2f0"),
    ("neo_waves", "Neon Waves", "Neon", m_waves(), 192, "#0a0020", "#4b0fa8", "#ff3d9a", "#ffe45e"),
    ("min_midnight", "Midnight Flow", "Minimal", m_flow(), 160, "#03040a", "#0d1330", "#1f2d66", "#4a63b8"),
    ("min_silk", "Black Silk", "Minimal", m_waves(), 160, "#030303", "#111214", "#2b2d31", "#6a6e76"),
    ("min_ink", "Ink Ripples", "Minimal", m_ripple(), 192, "#020409", "#0a1a33", "#16345f", "#4f7fb8"),
]
TPLS = [dict(id=t[0], name=t[1], cat=t[2], expr=t[3], base=t[4], pal=t[5:9]) for t in _T]
TPL_BY_ID = {t["id"]: t for t in TPLS}
CACHE = BASE / "bgcache"
PREVD = BASE / "bgprev"
USER_BG = Path(__file__).resolve().parent / "backgrounds"
for _d in (CACHE, PREVD, USER_BG):
    try:
        _d.mkdir(exist_ok=True)
    except Exception:
        pass
VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"}
_PREV_SEM = threading.Semaphore(3)


def user_videos():
    out = {}
    try:
        for p in sorted(USER_BG.iterdir()):
            if p.is_file() and p.suffix.lower() in VIDEO_EXT:
                vid = "my_" + re.sub(r"[^A-Za-z0-9]+", "_", p.stem)[:50]
                out[vid] = p
    except Exception:
        pass
    return out


def _hex(c):
    return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)


def pal_expr(pal):
    cols = [_hex(c) for c in pal]
    parts = []
    for ch in range(3):
        a, b, c, d = (x[ch] for x in cols)
        parts.append(f"if(lt(val,85),{a}+({b}-{a})*val/85,if(lt(val,170),{b}+({c}-{b})*(val-85)/85,"
                     f"{c}+({d}-{c})*(val-170)/85))")
    return f"r='{parts[0]}':g='{parts[1]}':b='{parts[2]}'"


def tpl_graph(t, ow, oh, fps, dur):
    bw = max(64, min(t["base"], ow) // 2 * 2)
    bh = max(36, int(round(bw * oh / ow)) // 2 * 2)
    return (f"nullsrc=s={bw}x{bh}:r={fps}:d={dur},format=gray,geq=lum='255*clip({t['expr']},0,1)',"
            f"format=gbrp,lutrgb={pal_expr(t['pal'])},scale={ow}:{oh}:flags=bicubic,format=yuv420p,setsar=1")


def tpl_loop(tid, W, H, fps):
    """10-second seamless loop of a template, cached on disk."""
    t = TPL_BY_ID[tid]
    ow = min(W, 960) // 2 * 2
    oh = int(round(ow * H / W)) // 2 * 2
    path = CACHE / f"{tid}_{ow}x{oh}_{fps}.mp4"
    if not path.exists():
        tmp = CACHE / f"tmp_{uuid.uuid4().hex}.mp4"
        run([FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i", tpl_graph(t, ow, oh, fps, 10),
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p", "-an", str(tmp)], CACHE)
        os.replace(tmp, path)
    return path


def prepare_bg(vopt, jobdir, W, H, fps, upload):
    kind = vopt["kind"]
    if kind == "template":
        return str(tpl_loop(vopt["id"], W, H, fps))
    if kind == "file":
        p = user_videos().get(vopt["id"])
        if not p:
            raise RuntimeError("That video was not found in the 'backgrounds' folder any more.")
        return str(p)
    if not upload:
        raise RuntimeError("Please choose a background video file.")
    return str(upload)


def make_preview(name):
    """name = '<id>.jpg' or '<id>.mp4' -> cached small preview file (or None)."""
    bid, _, ext = name.rpartition(".")
    if ext not in ("jpg", "mp4") or not re.fullmatch(r"[\w]{1,80}", bid):
        return None
    out = PREVD / name
    if out.exists():
        return out
    tmp = PREVD / f"tmp_{uuid.uuid4().hex}.{ext}"
    with _PREV_SEM:
        if out.exists():
            return out
        try:
            if bid in TPL_BY_ID:
                g = tpl_graph(TPL_BY_ID[bid], 320, 180, 12, 10)
                if ext == "jpg":
                    cmd = [FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i", g, "-ss", "2.5", "-frames:v", "1", str(tmp)]
                else:
                    cmd = [FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i", g, "-c:v", "libx264",
                           "-preset", "veryfast", "-crf", "30", "-pix_fmt", "yuv420p", "-an", str(tmp)]
            else:
                src = user_videos().get(bid)
                if not src:
                    return None
                vf = "scale=320:180:force_original_aspect_ratio=increase,crop=320:180,setsar=1"
                if ext == "jpg":
                    cmd = [FFMPEG, "-y", "-v", "error", "-ss", "1", "-i", str(src), "-frames:v", "1", "-vf", vf, str(tmp)]
                else:
                    cmd = [FFMPEG, "-y", "-v", "error", "-t", "5", "-i", str(src), "-an", "-vf", vf + ",fps=12",
                           "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-pix_fmt", "yuv420p", str(tmp)]
            run(cmd, PREVD)
            if not tmp.exists() and ext == "jpg":      # very short clip: retry from the first frame
                run([c for c in cmd if c not in ("-ss", "1")], PREVD)
            os.replace(tmp, out)
            return out
        except Exception:
            try:
                tmp.unlink()
            except Exception:
                pass
            return None


def sanitize(s):
    lang = s.get("lang") if s.get("lang") in LANG_PREFIX else "en"
    voice = str(s.get("voice") or "")
    if not re.fullmatch(r"[\w-]{5,80}", voice):
        voice = {"ja": "ja-JP-NanamiNeural", "en": "en-US-AriaNeural", "es": "es-ES-ElviraNeural"}[lang]
    rate = int(num(s.get("rate", 0), -50, 100, 0))
    pitch = int(num(s.get("pitch", 0), -50, 50, 0))
    fr = s.get("frame") or {}
    mode = fr.get("mode") if fr.get("mode") in ("fill", "stretch", "blur", "color", "video") else "blur"
    frame = {"mode": mode, "color": clean_hex(fr.get("color"), "#000000")}
    v = fr.get("video") if isinstance(fr.get("video"), dict) else {}
    kind = v.get("kind") if v.get("kind") in ("template", "file", "upload") else "template"
    vid = str(v.get("id") or "")
    if kind == "template" and vid not in TPL_BY_ID:
        vid = TPLS[0]["id"]
    if kind == "file" and not re.fullmatch(r"\w{1,80}", vid):
        vid = ""
    frame["video"] = {"kind": kind, "id": vid, "size": num(v.get("size", 0.9), 0.4, 1.0, 0.9),
                      "dim": num(v.get("dim", 0.15), 0.0, 0.85, 0.15), "blur": num(v.get("blur", 0), 0, 25, 0)}
    tr = s.get("transition", "fade")
    if tr not in TRANSITIONS and tr not in ("random", "none"):
        tr = "fade"
    c = s.get("captions") or {}
    cap = {
        "on": bool(c.get("on", True)),
        "text": clean_hex(c.get("text"), "#ffffff"),
        "outline": clean_hex(c.get("outline"), "#000000"),
        "outW": num(c.get("outW", 3), 0, 8, 3),
        "box": bool(c.get("box", False)),
        "boxColor": clean_hex(c.get("boxColor"), "#000000"),
        "boxOpacity": num(c.get("boxOpacity", 0.7), 0, 1, 0.7),
        "size": num(c.get("size", 6.5), 3, 12, 6.5),
        "pos": c.get("pos") if c.get("pos") in ("bottom", "middle", "top") else "bottom",
        "bold": bool(c.get("bold", True)),
        "font": str(c.get("font") or "auto")[:40],
    }
    cap["font"] = re.sub(r"[^\w \-]", "", cap["font"]) or "auto"
    return {
        "lang": lang, "voice": voice,
        "rate": f"{rate:+d}%", "pitch": f"{pitch:+d}Hz",
        "text": str(s.get("text") or "").strip(),
        "aspect": s.get("aspect") if s.get("aspect") in ("16:9", "9:16", "1:1", "4:5") else "16:9",
        "quality": int(s.get("quality")) if str(s.get("quality")) in ("480", "720", "1080") else 720,
        "fps": int(s.get("fps")) if str(s.get("fps")) in ("24", "25", "30") else 30,
        "frame": frame, "transition": tr,
        "tdur": num(s.get("tdur", 1.0), 0.3, 2.5, 1.0),
        "fadeio": bool(s.get("fadeio", True)),
        "removebg": bool(s.get("removebg", False)),
        "captions": cap,
    }


# --------------------------------------------------------------------------- #
#  The pipeline
# --------------------------------------------------------------------------- #
def run_job(job_id, jobdir, img_paths, cfg, bg_upload=None):
    job = JOBS[job_id]

    def upd(p, msg):
        job["progress"] = int(p)
        job["message"] = msg

    try:
        cjk = has_cjk(cfg["text"])
        chunks = split_text(cfg["text"], cjk)
        if not chunks:
            raise RuntimeError("The text has nothing that can be spoken.")

        # 1) voice-over, one clip per sentence (exact caption timing)
        upd(2, "Creating voice-over…")

        async def synth_all():
            sem = asyncio.Semaphore(4)
            done = 0

            async def one(i, t):
                nonlocal done
                async with sem:
                    for attempt in range(3):
                        try:
                            await edge_tts.Communicate(
                                t, cfg["voice"], rate=cfg["rate"], pitch=cfg["pitch"]
                            ).save(str(jobdir / f"a{i}.mp3"))
                            break
                        except Exception:
                            if attempt == 2:
                                raise
                            await asyncio.sleep(1.5)
                done += 1
                upd(2 + 33 * done / len(chunks), f"Voice-over {done}/{len(chunks)}")

            await asyncio.gather(*(one(i, t) for i, t in enumerate(chunks)))

        try:
            asyncio.run(synth_all())
        except Exception as e:
            raise RuntimeError(
                "Voice generation failed. Check your internet connection (the free voices are online). "
                f"Details: {e}"
            )

        # 2) merge into one WAV, remember each sentence's time
        rate_hz, lead, gap, tail = 44100, 0.25, 0.10, 0.7
        starts, durs = [], []
        with wave.open(str(jobdir / "audio.wav"), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(rate_hz)
            written = 0
            sil = lambda sec: b"\x00\x00" * int(rate_hz * sec)
            out.writeframes(sil(lead))
            written += int(rate_hz * lead)
            for i in range(len(chunks)):
                run([FFMPEG, "-y", "-v", "error", "-i", f"a{i}.mp3", "-ar", str(rate_hz), "-ac", "1",
                     "-c:a", "pcm_s16le", f"a{i}.wav"], jobdir)
                with wave.open(str(jobdir / f"a{i}.wav")) as w:
                    n = w.getnframes()
                    data = w.readframes(n)
                starts.append(written / rate_hz)
                durs.append(n / rate_hz)
                out.writeframes(data)
                written += n
                extra = tail if i == len(chunks) - 1 else gap
                out.writeframes(sil(extra))
                written += int(rate_hz * extra)
        T = written / rate_hz
        upd(36, "Preparing images…")

        # 3) normalize every image to the chosen frame
        W, H = video_size(cfg["aspect"], cfg["quality"])
        vf = frame_filter(cfg["frame"], W, H)
        N = len(img_paths)
        cut = cfg["removebg"]
        ext = "jpg"
        if cut and cfg["frame"]["mode"] == "video":
            ext = "png"                       # keeps transparency, so the video shows behind
        for i, p in enumerate(img_paths):
            if cut:
                msg = f"Removing background {i + 1}/{N}"
                upd(36 + 10 * i / N, msg)
                bgremove.remove_background(p, jobdir / f"cut{i}.png", lambda m: upd(36, m))
                if ext == "png":
                    args = ["-i", f"cut{i}.png", "-vf", vf + ",format=rgba"]
                else:                         # cut-out on a plain colour
                    col = "0x" + cfg["frame"]["color"][1:]
                    args = ["-f", "lavfi", "-i", f"color=c={col}:s={W}x{H}", "-i", f"cut{i}.png",
                            "-filter_complex",
                            f"[1:v]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];"
                            f"[0:v]format=rgb24[bg];[bg][fg]overlay=(W-w)/2:(H-h)/2:format=rgb,setsar=1"]
            else:
                args = ["-i", p.name, "-vf", vf]
            run([FFMPEG, "-y", "-v", "error", *args, "-frames:v", "1",
                 "-q:v", "2", f"f{i}.{ext}"], jobdir)
            upd(36 + 10 * (i + 1) / N, f"Preparing images {i + 1}/{N}")

        # 4) captions
        cap = cfg["captions"]
        if cap["on"]:
            (jobdir / "subs.ass").write_text(
                build_ass(chunks, starts, durs, W, H, cap, cjk), encoding="utf-8")

        # 5) timing: whole slideshow length == audio length
        fps = cfg["fps"]
        vid = cfg["frame"]["mode"] == "video"
        vopt = cfg["frame"]["video"]
        if N <= 1:
            td, d = 0.0, T
        else:
            td = 0.04 if cfg["transition"] == "none" else cfg["tdur"]
            td = min(td, 0.45 * T / N)
            d = (T + (N - 1) * td) / N

        bg_path = None
        if vid:
            upd(46, "Preparing video background…")
            bg_path = prepare_bg(vopt, jobdir, W, H, fps, bg_upload)

        cmd = [FFMPEG, "-y", "-hide_banner", "-v", "error", "-progress", "pipe:1", "-nostats"]
        for i in range(N):
            cmd += ["-framerate", str(fps), "-loop", "1", "-t", f"{d:.4f}", "-i", f"f{i}.{ext}"]
        vi = N
        bg_idx = None
        if vid:
            cmd += ["-stream_loop", "-1", "-i", bg_path]     # loops (or is cut) to the voice-over length
            bg_idx = vi
            vi += 1
        cmd += ["-i", "audio.wav"]
        a_idx = vi

        parts = []
        if vid:
            bgf = [f"fps={fps}", f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=bicubic",
                   f"crop={W}:{H}", "setsar=1"]
            if vopt["blur"] > 0:
                bgf.append(f"gblur=sigma={vopt['blur']:.1f}")
            if vopt["dim"] > 0:
                bgf.append(f"lutyuv=y=val*{1 - vopt['dim']:.3f}")
            bgf.append("format=yuv420p")
            if N == 0:
                parts.append(f"[{bg_idx}:v]{','.join(bgf)}[bgs]")
                labels = ["[bgs]"]
            elif N == 1:
                parts.append(f"[{bg_idx}:v]{','.join(bgf)}[bgs]")
                parts.append(f"[bgs][0:v]overlay=(W-w)/2:(H-h)/2:shortest=1,fps={fps},format=yuv420p,setsar=1[sg0]")
                labels = ["[sg0]"]
            else:
                parts.append(f"[{bg_idx}:v]{','.join(bgf)},split={N}" + "".join(f"[bg{k}]" for k in range(N)))
                labels = []
                for k in range(N):
                    parts.append(f"[bg{k}]trim=start={k * (d - td):.4f}:duration={d:.4f},setpts=PTS-STARTPTS[bs{k}]")
                    parts.append(f"[bs{k}][{k}:v]overlay=(W-w)/2:(H-h)/2:shortest=1,fps={fps},"
                                 f"format=yuv420p,setsar=1[sg{k}]")
                    labels.append(f"[sg{k}]")
        else:
            labels = [f"[{k}:v]" for k in range(N)]

        if N <= 1:
            last = labels[0]
        else:
            prev = labels[0]
            pool = [t for t in TRANSITIONS]
            for k in range(1, N):
                if cfg["transition"] == "random":
                    tr = random.choice(pool)
                elif cfg["transition"] == "none":
                    tr = "fade"
                else:
                    tr = cfg["transition"]
                o = f"[x{k}]"
                parts.append(f"{prev}{labels[k]}xfade=transition={tr}:duration={td:.4f}:"
                             f"offset={k * (d - td):.4f}{o}")
                prev = o
            last = prev
        post = ["format=yuv420p"]
        if cfg["fadeio"] and T > 2.5:
            post += ["fade=t=in:st=0:d=0.5", f"fade=t=out:st={T - 0.6:.3f}:d=0.5"]
        if cap["on"]:
            post.append("ass=subs.ass")
        parts.append(f"{last}{','.join(post)}[v]")

        cmd += ["-filter_complex", ";".join(parts), "-map", "[v]", "-map", f"{a_idx}:a",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
                "-r", str(fps), "-c:a", "aac", "-b:a", "192k", "-t", f"{T:.3f}",
                "-movflags", "+faststart", "out.mp4"]

        upd(46, "Rendering video…")
        proc = subprocess.Popen(cmd, cwd=str(jobdir), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace")
        tail_lines = []
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    sec = int(line.split("=")[1]) / 1_000_000.0
                    upd(46 + 53 * min(1.0, sec / T), f"Rendering video… {int(100 * min(1.0, sec / T))}%")
                except ValueError:
                    pass
            elif "=" not in line or line.startswith(("[", "Error", "Invalid")):
                tail_lines = (tail_lines + [line])[-12:]
        proc.wait()
        if proc.returncode != 0 or not (jobdir / "out.mp4").exists():
            raise RuntimeError("FFmpeg failed:\n" + "\n".join(tail_lines))

        job["output"] = str(jobdir / "out.mp4")
        job["duration"] = round(T, 1)
        upd(100, "Done!")
        job["status"] = "done"
    except Exception as e:
        job["status"] = "error"
        job["error"] = str(e)


def cleanup_old():
    now = time.time()
    for p in BASE.iterdir():
        if p.name in ("bgcache", "bgprev"):
            continue
        try:
            if now - p.stat().st_mtime > 3 * 3600:
                shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
#  Routes
# --------------------------------------------------------------------------- #
@app.get("/")
def index():
    return Response(INDEX_HTML, mimetype="text/html")


@app.get("/api/config")
def api_config():
    return jsonify(transitions=[{"id": t, "label": t.replace("_", " ").title()} for t in TRANSITIONS])


@app.get("/api/voices")
def api_voices():
    lang = request.args.get("lang", "en")
    return jsonify(voices_for(lang if lang in LANG_PREFIX else "en"))


@app.post("/api/preview")
def api_preview():
    try:
        d = request.get_json(force=True)
        s = sanitize({"lang": d.get("lang"), "voice": d.get("voice"),
                      "rate": d.get("rate"), "pitch": d.get("pitch")})
        text = str(d.get("text") or "Hello")[:200]
        p = BASE / f"prev_{uuid.uuid4().hex}.mp3"
        asyncio.run(edge_tts.Communicate(text, s["voice"], rate=s["rate"], pitch=s["pitch"]).save(str(p)))
        data = p.read_bytes()
        p.unlink(missing_ok=True)
        return Response(data, mimetype="audio/mpeg")
    except Exception as e:
        return jsonify(error=f"Preview failed (internet needed): {e}"), 500


@app.post("/api/generate")
def api_generate():
    files = request.files.getlist("images")
    if len(files) > MAX_IMAGES:
        return jsonify(error=f"Maximum {MAX_IMAGES} images."), 400
    try:
        cfg = sanitize(json.loads(request.form.get("settings", "{}")))
    except Exception:
        return jsonify(error="Bad settings."), 400
    if not cfg["text"]:
        return jsonify(error="Please write the voice-over text."), 400
    if not files and cfg["frame"]["mode"] != "video":
        return jsonify(error="Please add at least one image (or choose a video background)."), 400
    bgup = request.files.get("bgvideo")
    if cfg["frame"]["mode"] == "video" and cfg["frame"]["video"]["kind"] == "upload" and not bgup:
        return jsonify(error="Please choose a background video file."), 400
    if cfg["frame"]["mode"] == "video" and cfg["frame"]["video"]["kind"] == "file" \
            and cfg["frame"]["video"]["id"] not in user_videos():
        return jsonify(error="That video is not in the 'backgrounds' folder any more."), 400

    if sum(j["status"] == "running" for j in JOBS.values()) >= MAX_JOBS:
        return jsonify(error="Server is busy making other videos. Please try again in a few minutes."), 429
    cleanup_old()
    job_id = uuid.uuid4().hex[:12]
    jobdir = BASE / job_id
    jobdir.mkdir()
    paths = []
    allowed = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
    for i, f in enumerate(files):
        ext = Path(f.filename or "").suffix.lower()
        if ext not in allowed:
            ext = ".jpg"
        p = jobdir / f"src{i}{ext}"
        f.save(str(p))
        paths.append(p)
    JOBS[job_id] = {"status": "running", "progress": 0, "message": "Starting…", "error": None,
                    "output": None, "duration": 0}
    bgpath = None
    if bgup and cfg["frame"]["mode"] == "video" and cfg["frame"]["video"]["kind"] == "upload":
        ext = Path(bgup.filename or "").suffix.lower()
        bgpath = jobdir / ("bgsrc" + (ext if ext in VIDEO_EXT else ".mp4"))
        bgup.save(str(bgpath))
    threading.Thread(target=run_job, args=(job_id, jobdir, paths, cfg, bgpath), daemon=True).start()
    return jsonify(job=job_id)


@app.get("/api/bgtemplates")
def api_bgtemplates():
    items = [{"id": t["id"], "name": t["name"], "cat": t["cat"], "kind": "template"} for t in TPLS]
    for vid, p in user_videos().items():
        items.append({"id": vid, "name": p.stem[:40], "cat": "My videos", "kind": "file"})
    return jsonify(items=items, folder=str(USER_BG))


@app.get("/api/bgprev/<name>")
def api_bgprev(name):
    p = make_preview(name)
    if not p:
        return "Not found", 404
    r = send_file(str(p), mimetype="video/mp4" if name.endswith(".mp4") else "image/jpeg", conditional=True)
    r.headers["Cache-Control"] = "public, max-age=3600"
    return r


@app.get("/api/status/<job_id>")
def api_status(job_id):
    j = JOBS.get(job_id)
    if not j:
        return jsonify(error="Unknown job"), 404
    return jsonify(status=j["status"], progress=j["progress"], message=j["message"],
                   error=j["error"], duration=j["duration"])


@app.get("/api/video/<job_id>")
def api_video(job_id):
    j = JOBS.get(job_id)
    if not j or not j.get("output"):
        return "Not found", 404
    return send_file(j["output"], mimetype="video/mp4", conditional=True)


@app.get("/api/download/<job_id>")
def api_download(job_id):
    j = JOBS.get(job_id)
    if not j or not j.get("output"):
        return "Not found", 404
    return send_file(j["output"], mimetype="video/mp4", as_attachment=True,
                     download_name="slideshow.mp4")


# --------------------------------------------------------------------------- #
#  Front-end (single page, dark professional theme)
# --------------------------------------------------------------------------- #
INDEX_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SLIDORA</title>
<style>
:root{--bg:#0a0d14;--panel:#111622;--panel2:#161c2b;--line:#222b3d;--txt:#e7ecf5;--mut:#8b97ad;--a1:#7c5cff;--a2:#22d3ee;--ok:#22c55e;--err:#ef4444}
*{box-sizing:border-box}
html,body{margin:0;background:var(--bg);color:var(--txt);font:14px/1.45 "Segoe UI",system-ui,-apple-system,Roboto,Arial,sans-serif}
body{min-height:100vh}
/* splash */
#splash{position:fixed;inset:0;z-index:99;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:10px;background:radial-gradient(1200px 600px at 50% 40%,#16123a 0%,#0a0d14 65%);transition:opacity .6s,visibility .6s}
#splash.hide{opacity:0;visibility:hidden}
#splash h1{margin:0;font-size:clamp(28px,5vw,52px);letter-spacing:.5px;background:linear-gradient(90deg,var(--a1),var(--a2));-webkit-background-clip:text;background-clip:text;color:transparent}
#splash p{margin:0 0 26px;color:var(--mut);font-size:clamp(14px,2vw,18px)}
.loadwrap{width:min(340px,80vw)}
.loadbar{height:6px;background:#1a2133;border-radius:99px;overflow:hidden}
#bar{height:100%;width:0;background:linear-gradient(90deg,var(--a1),var(--a2));border-radius:99px}
#pct{margin-top:8px;text-align:center;color:var(--mut);font-size:13px;font-variant-numeric:tabular-nums}
/* layout */
header{display:flex;align-items:center;justify-content:space-between;padding:16px 26px;border-bottom:1px solid var(--line);background:rgba(17,22,34,.7);backdrop-filter:blur(8px);position:sticky;top:0;z-index:5}
.brand{display:flex;align-items:center;gap:12px}
.logo{width:36px;height:36px;border-radius:10px;background:linear-gradient(135deg,var(--a1),var(--a2));display:grid;place-items:center;font-size:18px}
.brand b{font-size:17px}.brand small{display:block;color:var(--mut);font-size:12px}
.pill{font-size:12px;color:var(--mut);border:1px solid var(--line);padding:4px 10px;border-radius:99px}
main{display:grid;grid-template-columns:1.05fr 1fr;gap:18px;padding:20px 26px;max-width:1400px;margin:0 auto}
@media(max-width:1000px){main{grid-template-columns:1fr;padding:14px}}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:16px;margin-bottom:18px}
.card h3{margin:0 0 12px;font-size:12px;letter-spacing:1.2px;text-transform:uppercase;color:var(--a2);display:flex;justify-content:space-between;align-items:center}
.card h3 span{color:var(--mut);text-transform:none;letter-spacing:0;font-weight:400}
label{display:block;color:var(--mut);font-size:12px;margin:10px 0 4px}
select,textarea,input[type=text]{width:100%;background:#0d121c;color:var(--txt);border:1px solid var(--line);border-radius:9px;padding:9px 10px;font:inherit;outline:none}
select:focus,textarea:focus{border-color:var(--a1)}
textarea{min-height:170px;resize:vertical}
input[type=range]{width:100%;accent-color:var(--a1)}
input[type=color]{width:42px;height:32px;border:1px solid var(--line);border-radius:8px;background:#0d121c;padding:2px;cursor:pointer}
.row{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.row3{display:grid;grid-template-columns:1fr 1fr 1fr;gap:12px}
.inline{display:flex;align-items:center;gap:8px}
.btn{border:1px solid var(--line);background:var(--panel2);color:var(--txt);padding:9px 14px;border-radius:9px;cursor:pointer;font:inherit}
.btn:hover{border-color:var(--a1)}
.btn.primary{background:linear-gradient(90deg,var(--a1),#5b8cff 60%,var(--a2));border:0;font-weight:600;padding:13px 18px;width:100%;font-size:15px}
.btn.primary:disabled{opacity:.5;cursor:wait}
.drop{border:2px dashed #2b3650;border-radius:12px;padding:22px;text-align:center;color:var(--mut);cursor:pointer;transition:.2s}
.drop.over,.drop:hover{border-color:var(--a1);background:#141a2a;color:var(--txt)}
.thumbs{display:grid;grid-template-columns:repeat(auto-fill,minmax(104px,1fr));gap:10px;margin-top:12px}
.th{position:relative;aspect-ratio:1;border-radius:10px;overflow:hidden;border:1px solid var(--line);background:#0d121c}
.th img{width:100%;height:100%;object-fit:cover}
.th .num{position:absolute;left:6px;top:6px;background:rgba(0,0,0,.65);padding:1px 7px;border-radius:99px;font-size:11px}
.th .ctl{position:absolute;left:0;right:0;bottom:0;display:flex;justify-content:space-around;background:rgba(0,0,0,.65);padding:3px;opacity:0;transition:.15s}
.th:hover .ctl{opacity:1}
.th .ctl button{background:none;border:0;color:#fff;cursor:pointer;font-size:12px;padding:2px 6px}
.chips{display:flex;flex-wrap:wrap;gap:8px}
.chip{display:flex;align-items:center;gap:7px;background:#0d121c;border:1px solid var(--line);padding:7px 11px;border-radius:99px;cursor:pointer;font-size:13px;user-select:none}
.chip:hover{border-color:#3a4766}
.chip.sel{border-color:var(--a1);background:#1a1740;box-shadow:0 0 0 1px var(--a1) inset}
.dot{width:14px;height:14px;border-radius:50%;border:1px solid #ffffff33}
.cprev{position:relative;aspect-ratio:16/7;border-radius:10px;overflow:hidden;background:linear-gradient(135deg,#243b6b,#5b2a6e 55%,#17323a);display:flex;padding:14px}
.cprev div{max-width:88%;text-align:center;padding:4px 12px;border-radius:6px;line-height:1.3}
.bar{height:10px;background:#1a2133;border-radius:99px;overflow:hidden;margin:10px 0 6px}
.bar i{display:block;height:100%;width:0;background:linear-gradient(90deg,var(--a1),var(--a2));transition:width .3s}
.msg{color:var(--mut);font-size:13px}
.err{color:var(--err);white-space:pre-wrap;margin-top:8px;font-size:13px}
video{width:100%;border-radius:12px;background:#000;margin-top:12px}
.hint{color:var(--mut);font-size:12px;margin-top:6px}
.check{display:flex;align-items:center;gap:8px;color:var(--txt);margin-top:10px;font-size:13px;cursor:pointer}
.check input{accent-color:var(--a1);width:16px;height:16px}
footer{text-align:center;color:#56627a;font-size:12px;padding:10px 0 28px}
/* click animation */
.fx{position:fixed;pointer-events:none;z-index:1000;border-radius:50%}
.fx.ring{border:2px solid var(--a2);box-shadow:0 0 14px var(--a2),inset 0 0 10px rgba(124,92,255,.5);animation:fxring .7s ease-out forwards}
.fx.ring2{border:2px solid var(--a1);animation:fxring .9s .08s ease-out forwards;opacity:0}
.fx.bub{background:radial-gradient(circle at 30% 28%,rgba(255,255,255,.95),rgba(34,211,238,.55) 35%,rgba(124,92,255,.35) 70%,rgba(124,92,255,.1));border:1px solid rgba(255,255,255,.45);box-shadow:0 0 10px rgba(34,211,238,.45);animation:fxbub var(--d) cubic-bezier(.2,.7,.3,1) forwards}
.fx.spark{width:5px;height:5px;background:#fff;box-shadow:0 0 8px 2px var(--a2);animation:fxspark .6s ease-out forwards}
@keyframes fxring{0%{transform:translate(-50%,-50%) scale(.1);opacity:.95}100%{transform:translate(-50%,-50%) scale(1);opacity:0}}
@keyframes fxbub{0%{transform:translate(-50%,-50%) scale(.2);opacity:0}15%{opacity:1}100%{transform:translate(calc(-50% + var(--dx)),calc(-50% + var(--dy))) scale(1);opacity:0}}
@keyframes fxspark{0%{transform:translate(-50%,-50%) scale(1);opacity:1}100%{transform:translate(calc(-50% + var(--dx)),calc(-50% + var(--dy))) scale(0);opacity:0}}
@media(prefers-reduced-motion:reduce){.fx{display:none}}
/* ---- dashboard ---- */
.hero{text-align:center;padding:48px 16px 6px}
.hero h2{margin:0;font-size:clamp(24px,4vw,40px);background:linear-gradient(90deg,var(--a1),var(--a2));-webkit-background-clip:text;background-clip:text;color:transparent}
.hero p{color:var(--mut);margin:10px 0 0}
.homegrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(290px,1fr));gap:22px;max-width:920px;margin:32px auto;padding:0 20px}
.hcard{background:var(--panel);border:1px solid var(--line);border-radius:18px;padding:30px 26px;cursor:pointer;transition:.2s}
.hcard:hover{transform:translateY(-4px);border-color:var(--a1);box-shadow:0 14px 40px rgba(124,92,255,.25)}
.hico{width:64px;height:64px;border-radius:16px;display:grid;place-items:center;font-size:32px;background:linear-gradient(135deg,var(--a1),var(--a2));margin-bottom:16px}
.hcard h3{margin:0 0 8px;font-size:22px}.hcard p{color:var(--mut);margin:0 0 18px}
.hbtn{display:inline-block;padding:9px 16px;border-radius:99px;background:#1a1740;border:1px solid var(--a1);font-size:13px}
/* ---- thumbnail maker ---- */
.tv{max-width:1400px;margin:0 auto;padding:20px 26px}
.tabs{display:flex;gap:10px;margin-bottom:16px;flex-wrap:wrap}
.tab{border:1px solid var(--line);background:var(--panel);color:var(--txt);padding:11px 18px;border-radius:99px;cursor:pointer;font:inherit;font-weight:600}
.tab.sel{background:linear-gradient(90deg,var(--a1),#5b8cff);border-color:transparent}
.agrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:14px;margin-top:16px}
.atile{background:var(--panel2);border:1px solid var(--line);border-radius:12px;overflow:hidden}
.atile img{width:100%;display:block;max-height:420px;object-fit:contain;background:#000}
.atile .ab{display:flex;gap:8px;padding:8px}
.atile .ld{padding:46px 10px;text-align:center;color:var(--mut)}
.tgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:14px}
.tgrid.vert{grid-template-columns:repeat(auto-fill,minmax(150px,1fr))}
.ttile{background:var(--panel);border:1px solid var(--line);border-radius:12px;overflow:hidden;cursor:pointer;transition:.15s}
.ttile:hover{border-color:var(--a1);transform:translateY(-2px)}
.ttile canvas{width:100%;height:auto;display:block}
.ttile .tl{padding:6px 10px;font-size:12px;color:var(--mut);display:flex;justify-content:space-between}
/* ---- editor ---- */
#ed{position:fixed;inset:0;z-index:60;background:#070a11;display:none;flex-direction:column}
.edTop{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 16px;border-bottom:1px solid var(--line);background:var(--panel);flex-wrap:wrap}
.edTop .grp{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.edTop select{width:auto}
.edBody{flex:1;display:flex;min-height:0}
.edStage{flex:1;display:flex;align-items:center;justify-content:center;padding:16px;min-width:0;overflow:auto;background:repeating-conic-gradient(#0d121c 0 25%,#0a0e17 0 50%) 0 0/24px 24px}
#cv{max-width:100%;max-height:calc(100vh - 110px);width:auto;height:auto;box-shadow:0 10px 50px rgba(0,0,0,.6);touch-action:none;cursor:move;background:#000}
.edSide{width:350px;max-width:100%;overflow-y:auto;border-left:1px solid var(--line);background:var(--panel);padding:12px}
@media(max-width:900px){.edBody{flex-direction:column}.edSide{width:100%;max-height:46vh;border-left:0;border-top:1px solid var(--line)}}
.edcard{background:var(--panel2);border:1px solid var(--line);border-radius:12px;padding:12px;margin-bottom:12px}
.edcard h4{margin:0 0 8px;font-size:11px;letter-spacing:1.1px;text-transform:uppercase;color:var(--a2)}
.edcard label{margin:8px 0 3px}
.mini{padding:6px 10px;font-size:12px}
.layer{display:flex;align-items:center;gap:6px;padding:7px 9px;border:1px solid var(--line);border-radius:8px;margin-bottom:6px;cursor:pointer;font-size:12px;background:#0d121c}
.layer.sel{border-color:var(--a1);background:#1a1740}
.btns{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.emo{display:flex;flex-wrap:wrap;gap:4px;margin-top:8px}
.emo button{background:#0d121c;border:1px solid var(--line);border-radius:8px;font-size:19px;cursor:pointer;padding:2px 6px}
.sws{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.sw{width:22px;height:22px;border-radius:6px;border:1px solid #fff3;cursor:pointer}
[hidden]{display:none!important}
.two{display:grid;grid-template-columns:1fr 1fr;gap:18px}
@media(max-width:900px){.two{grid-template-columns:1fr}}
.stabs{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin-bottom:12px;position:sticky;top:-12px;background:var(--panel);padding:6px 0;z-index:3}
.stabs button{border:1px solid var(--line);background:var(--panel2);color:var(--txt);padding:8px 2px;border-radius:9px;cursor:pointer;font:inherit;font-size:12px}
.stabs button.sel{background:linear-gradient(90deg,var(--a1),#5b8cff);border-color:transparent;font-weight:600}
.edSide details{margin:0 0 8px;border:1px solid var(--line);border-radius:10px;padding:6px 10px;background:#0d121c}
.edSide summary{cursor:pointer;font-size:12px;color:var(--a2);font-weight:600;padding:3px 0}
.edSide .f{margin-bottom:2px}
.fontpick{max-height:240px;overflow-y:auto;display:grid;gap:5px;margin-top:8px}
.fitem{display:flex;justify-content:space-between;align-items:center;gap:8px;background:#0a0e17;border:1px solid var(--line);border-radius:8px;padding:5px 10px;cursor:pointer}
.fitem:hover{border-color:#3a4766}.fitem.sel{border-color:var(--a1);background:#1a1740}
.fitem .fs{font-size:21px;line-height:1.5;color:var(--txt)}
.fitem small{color:var(--mut);font-size:10px;text-align:right}
.kit{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.kit button{background:#0d121c;border:1px solid var(--line);color:var(--txt);border-radius:10px;padding:10px 6px;cursor:pointer;font:inherit;font-size:12px;text-align:center}
.kit button:hover{border-color:var(--a1)}
.owndrop{min-height:150px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px}
.owndrop img{max-width:100%;max-height:190px;border-radius:8px}
.chips.tight .chip{padding:4px 10px;font-size:12px}

/* ---- video background ---- */
.vbg{margin-top:14px;border-top:1px dashed var(--line);padding-top:12px}
.vbg .vh{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.vbg .vh b{font-size:13px}
.vbgbtns{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.vbgprev{display:flex;gap:12px;align-items:center;margin-top:12px}
.vbgprev video{width:170px;margin:0;border-radius:10px;flex:none}
#vmodal{position:fixed;inset:0;z-index:90;background:rgba(5,8,14,.88);display:none;align-items:center;justify-content:center;padding:18px}
#vmodal .vbox{width:min(1100px,100%);max-height:92vh;background:var(--panel);border:1px solid var(--line);border-radius:16px;display:flex;flex-direction:column;overflow:hidden}
.vtop{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:14px 18px;border-bottom:1px solid var(--line)}
.vtop h3{margin:0;font-size:16px;color:var(--txt);text-transform:none;letter-spacing:0}
.vcats{padding:12px 18px 0}
.vgrid{padding:14px 18px 18px;overflow-y:auto;display:grid;align-content:start;grid-auto-rows:min-content;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px}
.vtile{background:var(--panel2);border:1px solid var(--line);border-radius:12px;overflow:hidden;cursor:pointer;transition:.15s}
.vtile:hover{border-color:var(--a1);transform:translateY(-2px)}
.vtile.sel{border-color:var(--a2);box-shadow:0 0 0 1px var(--a2) inset}
.vth{position:relative;aspect-ratio:16/9;background:#05070c;overflow:hidden}
.vth img,.vth video{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;margin:0;border-radius:0}
.vn{padding:7px 10px;font-size:12px;color:var(--mut);display:flex;justify-content:space-between;gap:6px}
.vup{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;aspect-ratio:16/9;color:var(--mut);text-align:center;font-size:13px;border:2px dashed #2b3650;border-radius:12px;cursor:pointer;background:transparent}
.vup:hover{border-color:var(--a1);color:var(--txt)}
.vfoot{padding:10px 18px;border-top:1px solid var(--line);color:var(--mut);font-size:12px}
</style>
<link rel="stylesheet" href="/static/announce.css"></head><body>

<div id="splash">
  <h1>SLIDORA</h1>
  <p>Developed by Muhammad Sami</p>
  <div class="loadwrap"><div class="loadbar"><div id="bar"></div></div><div id="pct">0%</div></div>
</div>

<header>
  <div class="brand" id="brandHome" style="cursor:pointer" title="Dashboard"><div class="logo">🎬</div><div><b>SLIDORA</b><small>Developed by Muhammad Sami</small></div></div>
  <div style="display:flex;gap:10px;align-items:center"><span class="pill" id="modePill">Dashboard</span><button class="btn" id="homeBtn" style="display:none">⌂ Dashboard</button></div>
</header>

<div id="home">
  <div class="hero"><h2>What do you want to create today?</h2><p>Free tools for YouTube, Shorts, TikTok &amp; more — pick one to start.</p></div>
  <div class="homegrid">
    <div class="hcard" data-go="video"><div class="hico">🎬</div><h3>Video Maker</h3><p>Images + script → voice-over, captions &amp; transitions → ready MP4 video.</p><span class="hbtn">Open Video Maker →</span></div>
    <div class="hcard" data-go="thumb"><div class="hico">🖼️</div><h3>Thumbnail Maker</h3><p>Create a thumbnail from a prompt, or edit 480+ ready templates (News, Dramas, Movies, Sports…).</p><span class="hbtn">Open Thumbnail Maker →</span></div>
  </div>
</div>
<div id="videoView" style="display:none"><main>
  <section>
    <div class="card">
      <h3>1 · Images <span id="imgCount">0 images</span></h3>
      <div class="drop" id="drop">Drop images here or click to browse<br><small>JPG · PNG · WEBP · order = slide order (use ◀ ▶ on a thumbnail to reorder)</small></div>
      <input type="file" id="file" accept="image/*" multiple hidden>
      <div class="thumbs" id="thumbs"></div>
      <div style="margin-top:10px"><button class="btn" id="clear">Clear all</button></div>
      <label class="check"><input type="checkbox" id="removebg"> ✂️ Auto Background Remove (images only)</label>
      <div class="hint">ON: the background of every image is removed in the video. The cut-out sits on your video background, or on the "Custom colour" (black by default). OFF: video is made as usual.</div>
    </div>

    <div class="card">
      <h3>2 · Voice-over text <span id="est"></span></h3>
      <textarea id="script" placeholder="Type or paste your script here (Japanese, English or Spanish)…"></textarea>
      <label class="check"><input type="checkbox" id="auto" checked> Auto-detect language from the text <span id="det" class="pill" style="margin-left:auto"></span></label>
    </div>

    <div class="card">
      <h3>Result</h3>
      <button class="btn primary" id="go">⚡ Generate Video</button>
      <div class="bar"><i id="pbar"></i></div>
      <div class="msg" id="pmsg">Ready.</div>
      <div class="err" id="perr"></div>
      <div id="result"></div>
    </div>
  </section>

  <section>
    <div class="card">
      <h3>Voice</h3>
      <div class="row">
        <div><label>Language</label>
          <select id="lang"><option value="en">English</option><option value="ja">日本語 · Japanese</option><option value="es">Español · Spanish</option></select></div>
        <div><label>Gender</label>
          <select id="gender"><option value="all">All voices</option><option value="Female">Female</option><option value="Male">Male</option></select></div>
      </div>
      <label>Voice <span id="vcount" style="float:right"></span></label>
      <select id="voice"></select>
      <div class="row">
        <div><label>Speed: <b id="rv">0</b>%</label><input type="range" id="rate" min="-50" max="100" value="0"></div>
        <div><label>Pitch: <b id="pv">0</b> Hz</label><input type="range" id="pitch" min="-50" max="50" value="0"></div>
      </div>
      <div style="margin-top:10px"><button class="btn" id="prev">▶ Preview voice</button> <audio id="aud" hidden></audio></div>
      <div class="hint">★ multilingual voices can read all three languages. Changing speed/pitch gives you extra voice variations.</div>
    </div>

    <div class="card">
      <h3>Video</h3>
      <div class="row3">
        <div><label>Aspect</label><select id="aspect"><option>16:9</option><option>9:16</option><option>1:1</option><option>4:5</option></select></div>
        <div><label>Quality</label><select id="quality"><option value="480">480p (fastest)</option><option value="720" selected>720p</option><option value="1080">1080p</option></select></div>
        <div><label>FPS</label><select id="fps"><option>24</option><option selected>30</option></select></div>
      </div>
      <label class="check"><input type="checkbox" id="fadeio" checked> Fade in / fade out at start &amp; end</label>
    </div>

    <div class="card">
      <h3>Image frame &amp; background</h3>
      <div class="chips" id="frames"></div>
      <div class="inline" style="margin-top:12px"><span class="msg">Custom colour:</span><input type="color" id="customFrame" value="#1e293b"></div>
      <div class="vbg">
        <div class="vh"><b>🎞 Video background <span style="color:var(--mut);font-weight:400">(Canva style)</span></b><span class="pill" id="vbgName">Off</span></div>
        <div class="vbgbtns">
          <button class="btn" id="vbgBrowse">🎬 Browse video templates</button>
          <button class="btn" id="vbgUp">⬆ Upload my video</button>
          <button class="btn" id="vbgOff" hidden>✕ Remove video</button>
        </div>
        <input type="file" id="vbgFile" accept="video/*" hidden>
        <div id="vbgOpts" hidden>
          <div class="vbgprev"><video id="vbgPrev" muted loop autoplay playsinline></video>
            <div style="flex:1;min-width:0">
              <label>Image size on the video: <b id="vsv">90</b>%</label><input type="range" id="vbgSize" min="40" max="100" value="90">
              <label>Darken video: <b id="vdv">15</b>%</label><input type="range" id="vbgDim" min="0" max="85" value="15">
              <label>Blur video: <b id="vbv">0</b></label><input type="range" id="vbgBlur" min="0" max="25" value="0">
            </div></div>
        </div>
        <div class="hint">Your images sit on top of a moving video. With no images added, the video plays alone with the voice-over and captions. The video loops automatically to match the voice-over length.</div>
      </div>
    </div>

    <div class="card">
      <h3>Transition</h3>
      <div class="row">
        <div><label>Effect</label><select id="trans"></select></div>
        <div><label>Duration: <b id="tv">1.0</b> s</label><input type="range" id="tdur" min="0.3" max="2.5" step="0.1" value="1.0"></div>
      </div>
    </div>

    <div class="card">
      <h3>Captions</h3>
      <label class="check" style="margin-top:0"><input type="checkbox" id="capOn" checked> Burn captions into the video</label>
      <div class="cprev" id="capWrap"><div id="capSample">This is how your captions will look</div></div>
      <label>Style presets</label>
      <div class="chips" id="presets"></div>
      <div class="row3">
        <div><label>Text colour</label><input type="color" id="capText" value="#ffffff"></div>
        <div><label>Outline colour</label><input type="color" id="capOutline" value="#000000"></div>
        <div><label>Outline: <b id="owv">3</b></label><input type="range" id="capOutW" min="0" max="8" step="1" value="3"></div>
      </div>
      <label class="check"><input type="checkbox" id="capBox"> Background box behind text</label>
      <div class="row">
        <div><label>Box colour</label><input type="color" id="capBoxColor" value="#000000"></div>
        <div><label>Box opacity: <b id="bov">70</b>%</label><input type="range" id="capBoxOp" min="0" max="100" value="70"></div>
      </div>
      <div class="row3">
        <div><label>Size: <b id="szv">6.5</b></label><input type="range" id="capSize" min="3" max="12" step="0.5" value="6.5"></div>
        <div><label>Position</label><select id="capPos"><option value="bottom">Bottom</option><option value="middle">Middle</option><option value="top">Top</option></select></div>
        <div><label>Font</label><select id="capFont"><option value="auto">Auto</option><option>Arial</option><option>Segoe UI</option><option>Verdana</option><option>Tahoma</option><option>Trebuchet MS</option><option>Georgia</option><option>Impact</option></select></div>
      </div>
      <label class="check"><input type="checkbox" id="capBold" checked> Bold</label>
    </div>
  </section>
</main></div>

<div id="thumbView" style="display:none"><div class="tv">
  <div class="tabs"><button class="tab sel" data-tab="own">✏️ Make Your Own Thumbnail</button><button class="tab" data-tab="tpl">🖼 Templates</button></div>

  <div id="tab_own">
    <div class="two">
      <div class="card">
        <h3>1 · Your image <span>optional</span></h3>
        <div class="drop owndrop" id="ownDrop">
          <div id="ownDropTxt">Click or drop your photo here<br><small>JPG · PNG · WEBP</small></div>
          <img id="ownPrev" hidden alt="">
        </div>
        <input type="file" id="ownFile" accept="image/*" hidden>
        <div class="btns"><button class="btn mini" id="ownRemove" hidden>✕ Remove photo</button></div>
        <div class="hint">No photo? You can still start — a colour background is used and you can change it inside the editor.</div>
      </div>
      <div class="card">
        <h3>2 · Title &amp; language</h3>
        <div class="row">
          <div><label>Text language (fonts follow this)</label><select id="ownLang"><option value="en">English</option><option value="es">Español · Spanish</option><option value="ja">日本語 · Japanese</option><option value="ur">اردو · Urdu</option></select></div>
          <div><label>Format</label><select class="fmtSel" id="ownFmt"></select></div>
        </div>
        <label>Title text</label><input type="text" id="ownTitle" placeholder="Your headline goes here" dir="auto">
        <label>Sub-title (optional)</label><input type="text" id="ownSub" placeholder="Full story inside" dir="auto">
        <div class="hint">Everything can be changed later in the editor: fonts, colours, shadow, glow, filters, shapes, News kit…</div>
      </div>
    </div>
    <div class="card">
      <h3>3 · Pick a starting layout <span>click one to open the editor</span></h3>
      <div class="tgrid" id="ownGrid"></div>
    </div>
  </div>

  <div id="tab_tpl" style="display:none">
    <div class="card">
      <h3>Template library <span id="tplCount"></span></h3>
      <div class="row"><div><label>Format</label><select class="fmtSel" id="tplFmt"></select></div><div></div></div>
      <label>Category</label><div class="chips" id="secChips"></div>
    </div>
    <div class="tgrid" id="tplGrid"></div>
  </div>
</div></div>

<div id="ed">
  <div class="edTop">
    <div class="grp"><b>🖼 Thumbnail Editor</b><select class="fmtSel" id="edFmt"></select>
      <button class="btn mini" id="edUndo">↶ Undo</button><button class="btn mini" id="edRedo">↷ Redo</button></div>
    <div class="grp"><button class="btn" id="edPng">⬇ Download PNG</button><button class="btn" id="edJpg">⬇ Download JPG</button><button class="btn" id="edClose">✕ Close</button></div>
  </div>
  <div class="edBody">
    <div class="edStage"><canvas id="cv"></canvas></div>
    <div class="edSide">
      <div class="stabs"><button data-st="add" class="sel">➕ Add</button><button data-st="edit">✏️ Edit</button><button data-st="photo">🖼 Photo</button><button data-st="news">📰 News</button></div>

      <div class="spanel" id="sp_add">
        <div class="edcard"><h4>Text &amp; images</h4>
          <div class="btns"><button class="btn mini" id="addText">＋ Text</button><button class="btn mini" id="addHead">＋ Big headline</button><button class="btn mini" id="addImg">＋ Overlay image</button></div>
          <input type="file" id="imgFile" accept="image/*" multiple hidden>
        </div>
        <div class="edcard"><h4>Shapes</h4><div class="btns" id="shapeBtns"></div></div>
        <div class="edcard"><h4>Stickers</h4><div class="emo" id="emo"></div></div>
      </div>

      <div class="spanel" id="sp_edit" hidden>
        <div class="edcard"><h4>Layers</h4><div id="layerList"></div></div>
        <div class="edcard"><h4>Selected layer</h4><div id="propBox"></div></div>
      </div>

      <div class="spanel" id="sp_photo" hidden><div class="edcard" id="photoBox"></div></div>

      <div class="spanel" id="sp_news" hidden>
        <div class="edcard"><h4>News kit — one click</h4><div class="kit" id="kitBtns"></div>
          <div class="hint">Each item is added in your selected language and stays fully editable (text, colours, size, position).</div></div>
      </div>
      <input type="file" id="bgFile" accept="image/*" hidden>
      <input type="file" id="fontFile" accept=".ttf,.otf,.woff,.woff2" hidden>
    </div>
  </div>
</div>

<footer>SLIDORA · Developed by Muhammad Sami</footer>
<div id="vmodal"><div class="vbox">
  <div class="vtop"><h3>🎞 Choose a video background</h3><button class="btn" id="vclose">✕ Close</button></div>
  <div class="vcats"><div class="chips" id="vcats"></div></div>
  <div class="vgrid" id="vgrid"></div>
  <div class="vfoot" id="vfoot">Hover a tile to preview it moving. Click to use it.</div>
</div></div>

<script src="/static/announce.js"></script>
<script>
Slidora.start(3700);
const $=s=>document.querySelector(s);
const state={images:[],frame:{mode:'blur',color:'#000000'},voices:[]};

/* ---------- splash ---------- */
(function(){let p=0;const t=setInterval(()=>{p++;$('#bar').style.width=p+'%';$('#pct').textContent=p+'%';
 if(p>=100){clearInterval(t);setTimeout(()=>$('#splash').classList.add('hide'),350);}},32);})();

/* ---------- images ---------- */
const drop=$('#drop'),fileIn=$('#file');
drop.onclick=()=>fileIn.click();
fileIn.onchange=()=>{addFiles(fileIn.files);fileIn.value='';};
['dragenter','dragover'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.add('over');}));
['dragleave','drop'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.remove('over');}));
drop.addEventListener('drop',ev=>addFiles(ev.dataTransfer.files));
$('#clear').onclick=()=>{state.images=[];renderImages();};
function addFiles(list){
  const arr=[...list].filter(f=>/^image\//.test(f.type)).sort((a,b)=>a.name.localeCompare(b.name,undefined,{numeric:true}));
  arr.forEach(f=>state.images.push({f,url:URL.createObjectURL(f)}));renderImages();
}
function renderImages(){
  const box=$('#thumbs');box.innerHTML='';
  state.images.forEach((im,i)=>{
    const d=document.createElement('div');d.className='th';
    d.innerHTML=`<img src="${im.url}"><span class="num">${i+1}</span><div class="ctl"><button data-a="l">◀</button><button data-a="x">✕</button><button data-a="r">▶</button></div>`;
    d.querySelectorAll('button').forEach(b=>b.onclick=()=>{
      const a=b.dataset.a,L=state.images;
      if(a==='x')L.splice(i,1);
      else if(a==='l'&&i>0)[L[i-1],L[i]]=[L[i],L[i-1]];
      else if(a==='r'&&i<L.length-1)[L[i+1],L[i]]=[L[i],L[i+1]];
      renderImages();});
    box.appendChild(d);
  });
  $('#imgCount').textContent=state.images.length+(state.images.length==1?' image':' images');
}

/* ---------- voices ---------- */
async function loadVoices(keep){
  $('#voice').innerHTML='<option>Loading voices…</option>';
  try{const r=await fetch('/api/voices?lang='+$('#lang').value);state.voices=await r.json();}catch(e){state.voices=[];}
  renderVoices(keep);
}
function renderVoices(keep){
  const g=$('#gender').value,sel=$('#voice'),prev=keep||sel.value;
  const list=state.voices.filter(v=>g==='all'||v.gender===g);
  sel.innerHTML=list.map(v=>`<option value="${v.id}">${v.label}</option>`).join('')||'<option value="">No voices</option>';
  if(list.some(v=>v.id===prev))sel.value=prev;
  $('#vcount').textContent=list.length+' voices';
}
$('#lang').onchange=()=>loadVoices();
$('#gender').onchange=()=>renderVoices();
$('#rate').oninput=e=>$('#rv').textContent=e.target.value;
$('#pitch').oninput=e=>$('#pv').textContent=e.target.value;
const SAMPLE={ja:'こんにちは。スライドショーエージェントへようこそ。',en:'Hello! Welcome to your slideshow agent.',es:'¡Hola! Bienvenido a tu agente de presentaciones.'};
$('#prev').onclick=async()=>{
  const b=$('#prev');b.disabled=true;b.textContent='…';
  try{
    const r=await fetch('/api/preview',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({lang:$('#lang').value,voice:$('#voice').value,rate:$('#rate').value,pitch:$('#pitch').value,text:SAMPLE[$('#lang').value]})});
    if(!r.ok){const j=await r.json();throw new Error(j.error||'failed');}
    const url=URL.createObjectURL(await r.blob());const a=$('#aud');a.src=url;a.play();
  }catch(e){alert(e.message);}
  b.disabled=false;b.textContent='▶ Preview voice';
};

/* ---------- auto language ---------- */
function detect(t){
  if(/[\u3040-\u30ff\u3400-\u9fff]/.test(t))return 'ja';
  const es=(t.toLowerCase().match(/\b(el|la|los|las|de|que|y|en|un|una|es|por|con|para|no|se|su|al|del|como|más|pero)\b/g)||[]).length;
  if(/[¿¡ñ]/i.test(t)||es>=3)return 'es';
  return t.trim().length>=4?'en':null;
}
const NAMES={ja:'Japanese',en:'English',es:'Spanish'};
let dT;
$('#script').addEventListener('input',()=>{
  clearTimeout(dT);dT=setTimeout(()=>{
    const t=$('#script').value;const l=detect(t);
    $('#det').textContent=l?('Detected: '+NAMES[l]):'';
    if(l&&$('#auto').checked&&$('#lang').value!==l){$('#lang').value=l;loadVoices();}
    const words=t.trim()?t.trim().split(/\s+/).length:0;
    const sec=l==='ja'?t.replace(/\s/g,'').length/7:words/2.5;
    $('#est').textContent=t.trim()?('≈ '+Math.floor(sec/60)+':'+String(Math.round(sec%60)).padStart(2,'0')+' video'):'';
  },300);
});

/* ---------- frames ---------- */
const FRAMES=[
 {mode:'blur',label:'Blurred background'},{mode:'fill',label:'Fill the frame (crop)'},{mode:'stretch',label:'Stretch'},
 {mode:'color',color:'#000000',label:'Black'},{mode:'color',color:'#ffffff',label:'White'},{mode:'color',color:'#0a1f44',label:'Navy'},
 {mode:'color',color:'#1e5bff',label:'Blue'},{mode:'color',color:'#d62828',label:'Red'},{mode:'color',color:'#1b9e4b',label:'Green'},
 {mode:'color',color:'#6d28d9',label:'Purple'},{mode:'color',color:'#f77f00',label:'Orange'},{mode:'color',color:'#ec4899',label:'Pink'},
 {mode:'color',color:'#0d9488',label:'Teal'},{mode:'color',color:'#374151',label:'Gray'},{mode:'color',color:'#c9a227',label:'Gold'}];
function renderFrames(){
  const box=$('#frames');box.innerHTML='';
  FRAMES.forEach(f=>{
    const c=document.createElement('div');
    const on=state.frame.mode===f.mode&&(f.mode!=='color'||state.frame.color.toLowerCase()===f.color);
    c.className='chip'+(on?' sel':'');
    c.innerHTML=(f.color?`<span class="dot" style="background:${f.color}"></span>`:'')+f.label;
    c.onclick=()=>{state.frame={mode:f.mode,color:f.color||state.frame.color};state.vbg=null;updVbgUI();renderFrames();};
    box.appendChild(c);
  });
}
$('#customFrame').oninput=e=>{state.frame={mode:'color',color:e.target.value};state.vbg=null;updVbgUI();renderFrames();};
renderFrames();

/* ---------- transitions ---------- */
fetch('/api/config').then(r=>r.json()).then(c=>{
  const s=$('#trans');
  s.innerHTML='<option value="random">🎲 Random mix</option><option value="none">None (hard cut)</option>'+c.transitions.map(t=>`<option value="${t.id}">${t.label}</option>`).join('');
  s.value='fade';
});
$('#tdur').oninput=e=>$('#tv').textContent=(+e.target.value).toFixed(1);

/* ---------- captions ---------- */
const PRESETS=[
 {n:'Classic Box',text:'#ffffff',outline:'#000000',outW:0,box:true,boxColor:'#000000',op:70,bold:true},
 {n:'Yellow Pop',text:'#ffe600',outline:'#000000',outW:4,box:false,boxColor:'#000000',op:70,bold:true},
 {n:'Neon Cyan',text:'#22f0ff',outline:'#0a2a66',outW:4,box:false,boxColor:'#000000',op:70,bold:true},
 {n:'Minimal',text:'#ffffff',outline:'#000000',outW:2,box:false,boxColor:'#000000',op:70,bold:false},
 {n:'Cinema',text:'#f5f5f5',outline:'#000000',outW:0,box:true,boxColor:'#0b0b0b',op:55,bold:false},
 {n:'Purple Box',text:'#ffffff',outline:'#000000',outW:0,box:true,boxColor:'#6d28d9',op:90,bold:true},
 {n:'Red Alert',text:'#ffffff',outline:'#000000',outW:0,box:true,boxColor:'#d62828',op:90,bold:true},
 {n:'Lime',text:'#b6ff3b',outline:'#102000',outW:4,box:false,boxColor:'#000000',op:70,bold:true},
 {n:'Gold on Black',text:'#ffd24a',outline:'#000000',outW:0,box:true,boxColor:'#000000',op:80,bold:true},
 {n:'Sky Box',text:'#06223a',outline:'#000000',outW:0,box:true,boxColor:'#7dd3fc',op:92,bold:true},
 {n:'White Box',text:'#111111',outline:'#000000',outW:0,box:true,boxColor:'#ffffff',op:90,bold:true},
 {n:'Pink Glow',text:'#ffffff',outline:'#d6246e',outW:5,box:false,boxColor:'#000000',op:70,bold:true}];
PRESETS.forEach((p,i)=>{
  const c=document.createElement('div');c.className='chip';c.textContent=p.n;
  c.onclick=()=>{
    $('#capText').value=p.text;$('#capOutline').value=p.outline;$('#capOutW').value=p.outW;
    $('#capBox').checked=p.box;$('#capBoxColor').value=p.boxColor;$('#capBoxOp').value=p.op;$('#capBold').checked=p.bold;
    capPrev();
    [...$('#presets').children].forEach(x=>x.classList.remove('sel'));c.classList.add('sel');};
  $('#presets').appendChild(c);
});
function hexA(h,o){const r=parseInt(h.slice(1,3),16),g=parseInt(h.slice(3,5),16),b=parseInt(h.slice(5,7),16);return `rgba(${r},${g},${b},${o})`;}
function getCap(){return{on:$('#capOn').checked,text:$('#capText').value,outline:$('#capOutline').value,outW:+$('#capOutW').value,
  box:$('#capBox').checked,boxColor:$('#capBoxColor').value,boxOpacity:$('#capBoxOp').value/100,size:+$('#capSize').value,
  pos:$('#capPos').value,bold:$('#capBold').checked,font:$('#capFont').value};}
function capPrev(){
  const c=getCap(),el=$('#capSample');
  $('#owv').textContent=c.outW;$('#bov').textContent=Math.round(c.boxOpacity*100);$('#szv').textContent=c.size;
  el.style.color=c.text;el.style.fontWeight=c.bold?'700':'400';el.style.fontSize=(9+c.size*1.5)+'px';
  el.style.fontFamily=c.font==='auto'?'inherit':`"${c.font}",sans-serif`;
  const o=c.outW/2;
  el.style.textShadow=(!c.box&&o>0)?[[-o,-o],[o,-o],[-o,o],[o,o],[0,-o],[0,o],[-o,0],[o,0]].map(([x,y])=>`${x}px ${y}px 0 ${c.outline}`).join(','):'none';
  el.style.background=c.box?hexA(c.boxColor,c.boxOpacity):'transparent';
  $('#capWrap').style.alignItems=c.pos==='bottom'?'flex-end':c.pos==='top'?'flex-start':'center';
  $('#capWrap').style.justifyContent='center';
}
['capOn','capText','capOutline','capOutW','capBox','capBoxColor','capBoxOp','capSize','capPos','capBold','capFont'].forEach(id=>{$('#'+id).addEventListener('input',capPrev);$('#'+id).addEventListener('change',capPrev);});
$('#presets').children[0].click();

/* ---------- generate ---------- */
function collect(){return{lang:$('#lang').value,voice:$('#voice').value,rate:$('#rate').value,pitch:$('#pitch').value,
  text:$('#script').value,aspect:$('#aspect').value,quality:$('#quality').value,fps:$('#fps').value,
  frame:Object.assign({},state.frame,{video:vbgOpts()}),transition:$('#trans').value,tdur:$('#tdur').value,fadeio:$('#fadeio').checked,removebg:$('#removebg').checked,captions:getCap()};}
function setProg(p,m){$('#pbar').style.width=p+'%';$('#pmsg').textContent=m;}
$('#go').onclick=async()=>{
  $('#perr').textContent='';$('#result').innerHTML='';
  if(!state.images.length&&state.frame.mode!=='video'){$('#perr').textContent='Please add at least one image (or choose a video background).';return;}
  if(!$('#script').value.trim()){$('#perr').textContent='Please write the voice-over text.';return;}
  const fd=new FormData();state.images.forEach(im=>fd.append('images',im.f,im.f.name));
  fd.append('settings',JSON.stringify(collect()));
  if(state.vbg&&state.vbg.kind==='upload'&&state.vbg.file)fd.append('bgvideo',state.vbg.file,state.vbg.file.name);
  $('#go').disabled=true;setProg(1,'Uploading images…');
  try{
    const r=await fetch('/api/generate',{method:'POST',body:fd});const j=await r.json();
    if(!r.ok)throw new Error(j.error||'Request failed');
    poll(j.job);
  }catch(e){$('#perr').textContent=e.message;$('#go').disabled=false;setProg(0,'Ready.');}
};
function poll(id){
  const t=setInterval(async()=>{
    try{
      const s=await (await fetch('/api/status/'+id)).json();
      setProg(s.progress,s.message);
      if(s.status==='done'){
        clearInterval(t);$('#go').disabled=false;
        $('#result').innerHTML=`<video controls src="/api/video/${id}"></video><div style="margin-top:10px"><a class="btn" style="text-decoration:none;display:inline-block" href="/api/download/${id}">⬇ Download MP4 (${s.duration}s)</a></div>`;
      }else if(s.status==='error'){
        clearInterval(t);$('#go').disabled=false;setProg(0,'Failed.');$('#perr').textContent=s.error;
      }
    }catch(e){}
  },700);
}
loadVoices();

/* ---------- click animation: ripple rings + floating bubbles + sparkles ---------- */
(function(){
  const rnd=(a,b)=>a+Math.random()*(b-a);
  function mk(cls,x,y,w,h,vars,life){
    const e=document.createElement('div');e.className='fx '+cls;
    e.style.left=x+'px';e.style.top=y+'px';
    if(w){e.style.width=w+'px';e.style.height=(h||w)+'px';}
    for(const k in vars)e.style.setProperty(k,vars[k]);
    document.body.appendChild(e);setTimeout(()=>e.remove(),life);
  }
  document.addEventListener('pointerdown',ev=>{
    if(ev.button>0)return;
    const x=ev.clientX,y=ev.clientY;
    mk('ring',x,y,90,90,{},800);
    mk('ring2',x,y,140,140,{},1100);
    const nb=Math.round(rnd(7,11));
    for(let i=0;i<nb;i++){
      const s=rnd(8,26),ang=rnd(0,Math.PI*2),dist=rnd(25,70);
      const dx=Math.cos(ang)*dist,dy=Math.sin(ang)*dist-rnd(40,110);
      mk('bub',x,y,s,s,{'--dx':dx+'px','--dy':dy+'px','--d':rnd(.7,1.3)+'s'},1400);
    }
    for(let i=0;i<8;i++){
      const ang=(i/8)*Math.PI*2+rnd(-.2,.2),dist=rnd(30,60);
      mk('spark',x,y,0,0,{'--dx':Math.cos(ang)*dist+'px','--dy':Math.sin(ang)*dist+'px'},700);
    }
  },true);
})();

/* ================= DASHBOARD ================= */
const VIEWS={home:'#home',video:'#videoView',thumb:'#thumbView'};
function showView(v){
  for(const k in VIEWS)$(VIEWS[k]).style.display=(k===v)?'':'none';
  $('#homeBtn').style.display=v==='home'?'none':'';
  $('#modePill').textContent={home:'Dashboard',video:'Video Maker',thumb:'Thumbnail Maker'}[v];
  window.scrollTo(0,0);
  if(v==='thumb')initThumb();
}
document.querySelectorAll('[data-go]').forEach(b=>b.onclick=()=>showView(b.dataset.go));
$('#homeBtn').onclick=()=>showView('home');
$('#brandHome').onclick=()=>showView('home');

/* ================= THUMBNAIL MAKER ================= */
const FORMATS={
 yt:{n:'YouTube Thumbnail · 1280×720 (16:9)',w:1280,h:720},
 short:{n:'YouTube Shorts · 1080×1920 (9:16)',w:1080,h:1920},
 tt:{n:'TikTok · 1080×1920 (9:16)',w:1080,h:1920},
 ig:{n:'Instagram Post · 1080×1080 (1:1)',w:1080,h:1080},
 igp:{n:'Instagram Portrait · 1080×1350 (4:5)',w:1080,h:1350},
 fb:{n:'Facebook · 1200×630',w:1200,h:630},
 x:{n:'X / Twitter · 1600×900',w:1600,h:900}};
const TWO=Math.PI*2;

/* ---------- fonts (loaded from Google Fonts, in small chunks so one bad name can't break the rest) ---------- */
const FONTS={
 en:[['Anton',''],['Bebas Neue',''],['Bangers',''],['Oswald','400;700'],['Russo One',''],['Archivo Black',''],['Poppins','400;700;900'],['Montserrat','400;800'],['Rubik','400;800'],['Inter','400;800'],
  ['Roboto Condensed','400;700'],['Barlow Condensed','400;700'],['Saira Condensed','400;700'],['League Gothic',''],['Staatliches',''],['Teko','400;700'],['Fjalla One',''],['Passion One',''],['Black Ops One',''],['Bungee',''],
  ['Luckiest Guy',''],['Righteous',''],['Paytone One',''],['Titan One',''],['Chango',''],['Sigmar One',''],['Alfa Slab One',''],['Big Shoulders Display','700;900'],['Racing Sans One',''],['Orbitron','400;800'],
  ['Press Start 2P',''],['Permanent Marker',''],['Pacifico',''],['Lobster',''],['Satisfy',''],['Dancing Script','400;700'],['Caveat','400;700'],['Playfair Display','400;900'],['Fredoka','400;700'],['Impact',null],['Arial',null]],
 ja:[['Noto Sans JP','400;700;900'],['Noto Serif JP','400;700;900'],['Zen Kaku Gothic New','400;700;900'],['Zen Maru Gothic','400;700;900'],['M PLUS Rounded 1c','400;800'],['M PLUS 1p','400;800'],['Kosugi Maru',''],['Sawarabi Gothic',''],
  ['BIZ UDPGothic','400;700'],['Shippori Mincho','400;700'],['Zen Old Mincho','400;700;900'],['Zen Antique',''],['Kaisei Decol','400;700'],['Dela Gothic One',''],['Reggae One',''],['RocknRoll One',''],['Rampart One',''],
  ['Potta One',''],['Hachi Maru Pop',''],['Mochiy Pop One',''],['Train One',''],['Stick',''],['DotGothic16',''],['Yusei Magic',''],['Kiwi Maru','400;500'],['Yomogi',''],['Zen Kurenaido',''],['Klee One','400;600'],['Murecho','400;800'],['Hina Mincho','']],
 ur:[['Noto Nastaliq Urdu','400;700'],['Gulzar',''],['Noto Naskh Arabic','400;700'],['Amiri','400;700'],['Lateef','400;700'],['Scheherazade New','400;700'],['Aref Ruqaa','400;700'],['Cairo','400;900'],['Tajawal','400;800;900'],
  ['Changa','400;800'],['Lalezar',''],['Reem Kufi','400;700'],['El Messiri','400;700'],['Mada','400;900'],['Almarai','400;800'],['Rakkas',''],['Markazi Text','400;700'],['Harmattan','400;700'],['Mirza','400;700'],['Katibeh',''],
  ['Jomhuria',''],['Vibes',''],['Noto Kufi Arabic','400;700'],['Noto Sans Arabic','400;700;900'],['IBM Plex Sans Arabic','400;700'],['Readex Pro','400;700'],['Baloo Bhaijaan 2','400;800'],['Vazirmatn','400;800'],['Alexandria','400;800']]};
const GLAB={en:'English · Español',ja:'日本語 · Japanese',ur:'اردو · Urdu / Arabic',my:'My fonts'};
const GSAMPLE={en:'Aa Headline 123',ja:'日本語 ニュース',ur:'اردو خبریں',my:'Aa あ ا'};
const FONT2GROUP={};Object.keys(FONTS).forEach(g=>FONTS[g].forEach(f=>FONT2GROUP[f[0]]=g));
const CUSTOM=[];
const GL={};
function loadGroup(g){
  if(g==='my'||!FONTS[g])return Promise.resolve();
  if(GL[g])return GL[g];
  const list=FONTS[g].filter(f=>f[1]!==null),chunks=[];
  for(let i=0;i<list.length;i+=6)chunks.push(list.slice(i,i+6));
  GL[g]=Promise.all(chunks.map(ch=>new Promise(res=>{
    const l=document.createElement('link');l.rel='stylesheet';
    l.href='https://fonts.googleapis.com/css2?'+ch.map(f=>'family='+f[0].replace(/ /g,'+')+(f[1]?':wght@'+f[1]:'')).join('&')+'&display=swap';
    l.onload=res;l.onerror=res;document.head.appendChild(l);
    setTimeout(res,8000);
  })));
  return GL[g];
}
function ensureFont(name,text){
  const g=FONT2GROUP[name],t=text||'Aa';
  return (g?loadGroup(g):Promise.resolve()).then(()=>Promise.all([
    document.fonts.load('400 40px "'+name+'"',t),document.fonts.load('700 40px "'+name+'"',t)]).catch(()=>0));
}
function defLH(f){
  if(/Nastaliq|Gulzar/.test(f))return 1.9;
  const g=FONT2GROUP[f];return g==='ur'?1.4:g==='ja'?1.2:1.12;
}

const FXDEF={br:100,co:100,sa:100,hue:0,bl:0,gr:0,se:0,vig:0,grad:0,gradT:0,tint:'#ff7a00',tintOp:0};
const ED={open:false,W:1280,H:720,fmt:'yt',bg:{type:'solid',c:'#111827'},fx:Object.assign({},FXDEF),layers:[],sel:-1,tplBg:null,drag:null,lang:'en',fg:'en',tab:'add',gx:false,gy:false,addMode:null};
const cv=$('#cv'),MC=document.createElement('canvas').getContext('2d');
function clamp(v,a,b){return Math.max(a,Math.min(b,v));}

/* ---------- drawing helpers ---------- */
function esc(s){return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');}
function rr(c,x,y,w,h,r){r=Math.max(0,Math.min(r,w/2,h/2));c.beginPath();c.moveTo(x+r,y);c.arcTo(x+w,y,x+w,y+h,r);c.arcTo(x+w,y+h,x,y+h,r);c.arcTo(x,y+h,x,y,r);c.arcTo(x,y,x+w,y,r);c.closePath();}
function lg(c,W,H,c1,c2,deg){
  const a=deg*Math.PI/180,dx=Math.cos(a),dy=Math.sin(a),L=Math.abs(W*dx)+Math.abs(H*dy),cx=W/2,cy=H/2;
  const g=c.createLinearGradient(cx-dx*L/2,cy-dy*L/2,cx+dx*L/2,cy+dy*L/2);
  g.addColorStop(0,c1);g.addColorStop(1,c2);c.fillStyle=g;c.fillRect(0,0,W,H);
}
function mkPal(h,k){
  const dark=k%2===0;
  return{a:dark?`hsl(${h},75%,14%)`:`hsl(${h},85%,50%)`,b:dark?`hsl(${(h+35)%360},85%,38%)`:`hsl(${(h+40)%360},90%,28%)`,
    acc:['#ffd400','#ff2e4d','#00e5ff','#7CFF4D'][(k+Math.floor(h/90))%4]};
}
function orb(c,x,y,r,col,al){const g=c.createRadialGradient(x,y,0,x,y,r);g.addColorStop(0,col);g.addColorStop(1,'rgba(0,0,0,0)');c.globalAlpha=al;c.fillStyle=g;c.fillRect(0,0,c.canvas.width,c.canvas.height);c.globalAlpha=1;}

/* ---------- 10 template background layouts ---------- */
const LAY=[
 (c,W,H,p)=>{lg(c,W,H,p.a,p.b,30);c.fillStyle=p.acc;c.beginPath();c.moveTo(W*.68,0);c.lineTo(W*.80,0);c.lineTo(W*.52,H);c.lineTo(W*.40,H);c.closePath();c.fill();c.fillStyle='rgba(0,0,0,.28)';c.beginPath();c.moveTo(W*.80,0);c.lineTo(W,0);c.lineTo(W,H);c.lineTo(W*.52,H);c.closePath();c.fill();},
 (c,W,H,p)=>{const B=Math.min(W,H);const g=c.createRadialGradient(W*.7,H*.45,0,W*.7,H*.45,Math.max(W,H)*.7);g.addColorStop(0,p.b);g.addColorStop(1,p.a);c.fillStyle=g;c.fillRect(0,0,W,H);const v=c.createRadialGradient(W/2,H/2,B*.4,W/2,H/2,Math.max(W,H)*.8);v.addColorStop(0,'rgba(0,0,0,0)');v.addColorStop(1,'rgba(0,0,0,.55)');c.fillStyle=v;c.fillRect(0,0,W,H);c.strokeStyle=p.acc;c.lineWidth=B*.012;c.globalAlpha=.8;c.beginPath();c.arc(W*.7,H*.45,B*.33,0,TWO);c.stroke();c.globalAlpha=1;},
 (c,W,H,p)=>{lg(c,W,H,p.a,p.b,120);c.fillStyle=p.acc;c.globalAlpha=.2;c.beginPath();c.moveTo(W*.55,0);c.lineTo(W,0);c.lineTo(W,H);c.lineTo(W*.42,H);c.closePath();c.fill();c.globalAlpha=1;c.fillStyle='rgba(255,255,255,.08)';c.beginPath();c.arc(W*.85,H*.2,H*.35,0,TWO);c.fill();c.beginPath();c.arc(W*.75,H*.95,H*.25,0,TWO);c.fill();c.fillStyle=p.acc;c.fillRect(0,H*.92,W*.5,H*.04);},
 (c,W,H,p)=>{lg(c,W,H,p.a,p.b,160);c.fillStyle='rgba(255,255,255,.07)';c.beginPath();c.arc(W*.8,H*.25,H*.4,0,TWO);c.fill();c.fillStyle='rgba(0,0,0,.72)';c.fillRect(0,H*.64,W,H*.28);c.fillStyle=p.acc;c.fillRect(0,H*.64,W,H*.012);c.fillRect(0,H*.64,W*.03,H*.28);},
 (c,W,H,p)=>{lg(c,W,H,p.a,p.b,90);const M=Math.max(W,H),s=M/14;c.save();c.globalAlpha=.12;c.fillStyle='#fff';c.translate(W/2,H/2);c.rotate(-.5);for(let x=-M;x<M;x+=s*2)c.fillRect(x,-M,s,M*2);c.restore();c.fillStyle=p.acc;c.fillRect(0,0,W,H*.03);c.fillRect(0,H*.97,W,H*.03);},
 (c,W,H,p)=>{lg(c,W,H,p.a,p.b,90);c.save();c.translate(W/2,H*.5);const n=18,R=Math.max(W,H);for(let i=0;i<n;i++){c.fillStyle='rgba(255,255,255,.10)';c.beginPath();c.moveTo(0,0);c.arc(0,0,R,i*TWO/n,(i+.5)*TWO/n);c.closePath();c.fill();}c.restore();orb(c,W/2,H*.45,Math.min(W,H)*.6,p.acc,.35);},
 (c,W,H,p)=>{const B=Math.min(W,H),m=B*.04;lg(c,W,H,p.a,p.b,45);c.strokeStyle=p.acc;c.lineWidth=B*.014;c.strokeRect(m,m,W-2*m,H-2*m);c.lineWidth=B*.004;c.strokeRect(m*1.9,m*1.9,W-3.8*m,H-3.8*m);},
 (c,W,H,p)=>{lg(c,W,H,p.a,p.b,0);const s=Math.min(W,H)/18;c.fillStyle='rgba(255,255,255,.15)';for(let y=0,j=0;y<H+s;y+=s,j++)for(let x=0;x<W+s;x+=s){const r=s*.42*(x/W);c.beginPath();c.arc(x+(j%2?s/2:0),y,r,0,TWO);c.fill();}c.fillStyle=p.acc;c.fillRect(0,0,W*.025,H);},
 (c,W,H,p)=>{c.fillStyle=p.a;c.fillRect(0,0,W/2,H);c.fillStyle=p.b;c.fillRect(W/2,0,W/2,H);c.fillStyle=p.acc;c.beginPath();c.moveTo(W*.47,0);c.lineTo(W*.55,0);c.lineTo(W*.53,H);c.lineTo(W*.45,H);c.closePath();c.fill();const v=c.createRadialGradient(W/2,H/2,Math.min(W,H)*.4,W/2,H/2,Math.max(W,H)*.8);v.addColorStop(0,'rgba(0,0,0,0)');v.addColorStop(1,'rgba(0,0,0,.5)');c.fillStyle=v;c.fillRect(0,0,W,H);},
 (c,W,H,p)=>{const B=Math.min(W,H);c.fillStyle='#05060c';c.fillRect(0,0,W,H);orb(c,W*.2,H*.3,B*.8,p.b,.9);orb(c,W*.85,H*.75,B*.7,p.acc,.55);c.strokeStyle='rgba(255,255,255,.06)';c.lineWidth=1;const s=B/12;for(let x=0;x<W;x+=s){c.beginPath();c.moveTo(x,0);c.lineTo(x,H);c.stroke();}for(let y=0;y<H;y+=s){c.beginPath();c.moveTo(0,y);c.lineTo(W,y);c.stroke();}}
];
const LSLOT=[
 {t:[.30,.50,.52],s:[.30,.82,.5],b:[.16,.10],e:[.82,.52,.42]},
 {t:[.30,.50,.52],s:[.30,.82,.5],b:[.16,.10],e:[.74,.47,.42]},
 {t:[.29,.50,.50],s:[.29,.82,.5],b:[.16,.10],e:[.77,.50,.42]},
 {t:[.50,.77,.90],s:[.50,.88,.8],b:[.16,.10],e:[.50,.32,.42],ts:.11},
 {t:[.50,.48,.86],s:[.50,.82,.7],b:[.50,.14],e:[.84,.84,.2]},
 {t:[.50,.76,.88],s:[.50,.91,.7],b:[.50,.09],e:[.50,.34,.40],ts:.14},
 {t:[.50,.50,.80],s:[.50,.80,.7],b:[.50,.17],e:[.84,.82,.2]},
 {t:[.31,.50,.54],s:[.31,.82,.5],b:[.18,.10],e:[.80,.52,.42]},
 {t:[.50,.80,.90],s:[.50,.92,.8],b:[.50,.09],e:[.50,.36,.42],ts:.14},
 {t:[.50,.50,.85],s:[.50,.82,.7],b:[.50,.14],e:[.86,.24,.2]}
];
const TITLEFONTS=['Anton','Bebas Neue','Bangers','Oswald','Russo One','Archivo Black'];

/* ---------- 12 template sections ---------- */
const SECS=[
 {n:'📰 News',h:215,badge:'BREAKING NEWS',e:['📰','🎙️','🌍','🚨','📡'],t:['BREAKING NEWS','BIG ANNOUNCEMENT','LIVE UPDATE','WHAT HAPPENED?','SHOCKING REPORT','TODAY HEADLINES','EXCLUSIVE','LATEST NEWS'],s:['Full details inside','Watch till the end','Latest updates','What you need to know'],kw:/news|breaking|report|politic|election|khabar|خبر/i},
 {n:'🎭 Dramas',h:335,badge:'NEW EPISODE',e:['🎭','💔','😢','👑','🔥'],t:['LAST EPISODE','BIG TWIST','EPISODE 1','SHOCKING END','LOVE STORY','FULL DRAMA','REVENGE','TRUE EMOTIONS'],s:['Watch now','Full episode','Don\'t miss it','Superhit drama'],kw:/drama|episode|serial|romance|ڈرامہ/i},
 {n:'🎬 Movies',h:20,badge:'FULL MOVIE',e:['🎬','🍿','🎥','⭐','💥'],t:['FULL MOVIE','OFFICIAL TRAILER','MOVIE REVIEW','BLOCKBUSTER','BOX OFFICE','MUST WATCH','NEW RELEASE','ACTION HIT'],s:['In cinemas now','HD quality','Watch free','Top rated'],kw:/movie|film|trailer|cinema|فلم/i},
 {n:'🏏 Sports',h:130,badge:'MATCH DAY',e:['🏏','⚽','🏆','🏀','🔥'],t:['MATCH DAY','FINAL SHOWDOWN','WHAT A WIN!','LIVE SCORE','TOP MOMENTS','HIGHLIGHTS','CHAMPIONS','BIG RIVALRY'],s:['Full highlights','Live now','Unbelievable finish','Who wins?'],kw:/cricket|football|match|sport|psl|fifa|goal|team|کرکٹ/i},
 {n:'🎮 Gaming',h:270,badge:'GAMEPLAY',e:['🎮','👾','🕹️','💀','⚡'],t:['EPIC WIN','NO WAY!','INSANE CLUTCH','BOSS FIGHT','NEW UPDATE','PRO TIPS','RAGE MODE','WORLD RECORD'],s:['Episode 1','Best moments','Live stream','Must watch'],kw:/game|gaming|pubg|minecraft|gta|fortnite|stream/i},
 {n:'💻 Tech',h:195,badge:'REVIEW',e:['💻','📱','🤖','⚙️','🔋'],t:['FULL REVIEW','WORTH IT?','NEW LAUNCH','AI TOOLS','TOP 5 PHONES','HIDDEN TRICKS','UNBOXING','BEST VS WORST'],s:['Honest opinion','Latest 2026','Tips & tricks','Before you buy'],kw:/tech|phone|mobile|laptop|\bai\b|review|gadget|software/i},
 {n:'🕌 Islamic',h:155,badge:'JUMMA MUBARAK',e:['🕌','📖','🌙','🤲','⭐'],t:['JUMMA MUBARAK','RAMADAN KAREEM','BEAUTIFUL BAYAN','QURAN RECITATION','ISLAMIC STORY','DUA FOR YOU','EID MUBARAK','SUBHANALLAH'],s:['Must listen','Heart touching','Full bayan','Share with all'],kw:/islam|quran|naat|dua|ramad|eid|allah|مسجد|قرآن/i},
 {n:'📚 Education',h:45,badge:'LEARN',e:['📚','🎓','✏️','🧠','💡'],t:['LEARN FAST','COMPLETE COURSE','EXAM TIPS','STUDY HACKS','FULL LECTURE','BEGINNER GUIDE','TOP 10 TIPS','MASTER IT'],s:['Step by step','Free course','Easy method','Start now'],kw:/learn|study|course|lecture|exam|tutorial|education|school/i},
 {n:'🍔 Food',h:8,badge:'RECIPE',e:['🍔','🍕','🍗','🍰','🔥'],t:['EASY RECIPE','SO DELICIOUS','STREET FOOD','10 MIN MEAL','SECRET RECIPE','BEST BIRYANI','MUST TRY','YUMMY!'],s:['Step by step','Restaurant style','Quick & easy','Full recipe'],kw:/food|recipe|cook|biryani|restaurant|chef|khana|کھانا/i},
 {n:'✈️ Vlog & Travel',h:175,badge:'VLOG',e:['✈️','🏔️','📸','🌴','🚗'],t:['DAILY VLOG','TRAVEL GUIDE','HIDDEN PLACE','TRIP TO...','BEST VIEWS','ADVENTURE','WEEKEND TRIP','MUST VISIT'],s:['Full tour','Budget trip','Day 1','Join me'],kw:/vlog|travel|trip|tour|hunza|village|journey/i},
 {n:'🎵 Music',h:300,badge:'OFFICIAL',e:['🎵','🎤','🎧','🎸','🎶'],t:['NEW SONG','OFFICIAL VIDEO','LIVE CONCERT','TOP HITS','LYRIC VIDEO','SUPERHIT','COVER SONG','FULL ALBUM'],s:['Out now','Full audio','Listen now','Official audio'],kw:/song|music|singer|lyrics|concert|album|گانا/i},
 {n:'💰 Business',h:50,badge:'MAKE MONEY',e:['💰','📈','💼','💎','🚀'],t:['MAKE MONEY','BIG PROFIT','START NOW','SECRET METHOD','PASSIVE INCOME','FREE LANCING','EARN ONLINE','SUCCESS STORY'],s:['Step by step','Real results','Beginner friendly','No investment'],kw:/money|business|earn|crypto|bitcoin|income|freelanc|invest|پیسے/i}
];

/* ---------- layers ---------- */
function newText(o){return Object.assign({type:'text',text:'Your Text',x:.5,y:.5,size:.14,mw:.85,font:'Anton',lh:1.12,ls:0,up:false,color:'#ffffff',c2on:false,color2:'#ffd400',stroke:'#000000',sw:.07,
  shadow:true,shc:'#000000',shop:.7,shb:.14,shx:0,shy:.05,glow:0,glowc:'#22d3ee',depth:0,depthc:'#000000',box:false,boxColor:'#000000',boxOp:.7,bold:false,italic:false,align:'center',rot:0,op:1},o);}
function newImg(img,o){return Object.assign({type:'img',img,x:.5,y:.5,w:.35,rot:0,op:1,rad:0,bw:0,bc:'#ffffff',shadow:true,flip:false,br:100,co:100,sa:100,bl:0,gr:0},o);}
function newShape(o){return Object.assign({type:'shape',kind:'rect',x:.5,y:.5,w:.3,h:.2,fillOn:true,fill:'#e11d48',grad:false,fill2:'#7c3aed',ang:90,sc:'#ffffff',sw:0,rad:0,rot:0,op:1,shadow:false},o);}

function tplScene(si,idx){
  const sec=SECS[si],L=idx%10,k=Math.floor(idx/10)%4,S=LSLOT[L],pal=mkPal((sec.h+k*70)%360,k);
  const font=TITLEFONTS[(idx*3+si)%TITLEFONTS.length],layers=[];
  layers.push(newText({text:sec.e[(idx+k)%sec.e.length],x:S.e[0],y:S.e[1],size:S.e[2],mw:.6,font:'Poppins',sw:0}));
  const sty=[{color:'#ffffff',stroke:'#000000',sw:.07},{color:pal.acc,stroke:'#000000',sw:.08},
    {color:'#111111',sw:0,box:true,boxColor:pal.acc,boxOp:.96,shadow:false},{c2on:true,color:'#ffffff',color2:pal.acc,stroke:'#000000',sw:.07}][k];
  layers.push(newText(Object.assign({text:sec.t[(idx+si)%sec.t.length],x:S.t[0],y:S.t[1],size:S.ts||.17,mw:S.t[2],font},sty)));
  layers.push(newText({text:sec.s[(idx+2)%sec.s.length],x:S.s[0],y:S.s[1],size:.055,mw:S.s[2],font:'Poppins',bold:true,sw:0,box:true,boxColor:'#000000',boxOp:.55,shadow:false}));
  layers.push(newText({text:sec.badge,x:S.b[0],y:S.b[1],size:.05,mw:.45,font:'Archivo Black',color:k%2?'#ffffff':'#111111',sw:0,box:true,boxColor:k%2?'#e11d48':pal.acc,boxOp:1,shadow:false}));
  return{bg:{type:'tpl',layout:L,pal},layers};
}

/* ---------- text drawing ---------- */
const CJKR=/[぀-ヿ㐀-鿿＀-￯]/;
function wrapLine(c,par,maxw){
  const lines=[],cj=CJKR.test(par),toks=cj?[...par]:par.split(' '),j=cj?'':' ';
  let cur='';
  toks.forEach(w=>{const t=cur?cur+j+w:w;if(!cur||c.measureText(t).width<=maxw)cur=t;else{lines.push(cur);cur=w;}});
  lines.push(cur);return lines;
}
function textMetrics(c,L,W,H){
  const fs=Math.max(4,L.size*Math.min(W,H)),maxw=L.mw*W;
  c.font=`${L.italic?'italic ':''}${L.bold?'700':'400'} ${fs}px "${L.font}",sans-serif`;
  if('letterSpacing' in c)c.letterSpacing=(L.ls*fs)+'px';
  let txt=String(L.text);if(L.up)txt=txt.toUpperCase();
  const lines=[];txt.split('\n').forEach(par=>wrapLine(c,par,maxw).forEach(x=>lines.push(x)));
  const lh=fs*L.lh;let wm=0;lines.forEach(l=>wm=Math.max(wm,c.measureText(l).width));
  return{fs,lines,lh,w:wm,h:lines.length*lh};
}
function drawText(c,L,W,H){
  c.save();
  const m=textMetrics(c,L,W,H),fs=m.fs;
  c.translate(L.x*W,L.y*H);c.rotate(L.rot*Math.PI/180);c.globalAlpha=L.op;
  c.textBaseline='middle';c.textAlign=L.align;c.lineJoin='round';c.miterLimit=2;
  const ax=L.align==='left'?-m.w/2:L.align==='right'?m.w/2:0;
  if(L.box){const pad=fs*.25;c.fillStyle=hexA(L.boxColor,L.boxOp);rr(c,-m.w/2-pad,-m.h/2-pad*.6,m.w+pad*2,m.h+pad*1.2,fs*.14);c.fill();}
  const setSh=()=>{c.shadowColor=hexA(L.shc,L.shop);c.shadowBlur=L.shb*fs;c.shadowOffsetX=L.shx*fs;c.shadowOffsetY=L.shy*fs;};
  const noSh=()=>{c.shadowColor='transparent';c.shadowBlur=0;c.shadowOffsetX=0;c.shadowOffsetY=0;};
  m.lines.forEach((ln,i)=>{
    const y=-m.h/2+m.lh*(i+.5);
    if(L.depth>0){
      const n=Math.min(70,Math.round(L.depth*fs*.9));c.fillStyle=L.depthc;c.strokeStyle=L.depthc;c.lineWidth=Math.max(1,L.sw*fs);
      for(let d=n;d>=1;d--){if(L.sw>0)c.strokeText(ln,ax+d*.7,y+d*.7);else c.fillText(ln,ax+d*.7,y+d*.7);}
    }
    let fill=L.color;
    if(L.c2on){const g=c.createLinearGradient(0,y-m.lh/2,0,y+m.lh/2);g.addColorStop(0,L.color);g.addColorStop(1,L.color2);fill=g;}
    if(L.glow>0){c.shadowColor=L.glowc;c.shadowBlur=L.glow*fs;c.fillStyle=L.glowc;c.fillText(ln,ax,y);c.fillText(ln,ax,y);noSh();}
    if(L.sw>0){if(L.shadow)setSh();c.lineWidth=L.sw*fs;c.strokeStyle=L.stroke;c.strokeText(ln,ax,y);noSh();c.fillStyle=fill;c.fillText(ln,ax,y);}
    else{if(L.shadow&&!L.box)setSh();c.fillStyle=fill;c.fillText(ln,ax,y);noSh();}
  });
  c.restore();
}
function imgBox(L,W,H){const pw=L.w*W;return{pw,ph:pw*L.img.naturalHeight/L.img.naturalWidth};}
function imgFilter(L){
  const p=[];
  if(L.br!==100)p.push(`brightness(${L.br}%)`);if(L.co!==100)p.push(`contrast(${L.co}%)`);if(L.sa!==100)p.push(`saturate(${L.sa}%)`);
  if(L.gr>0)p.push(`grayscale(${L.gr}%)`);if(L.bl>0)p.push(`blur(${L.bl}px)`);
  return p.length?p.join(' '):'none';
}
function drawImg(c,L,W,H){
  const{pw,ph}=imgBox(L,W,H),mn=Math.min(pw,ph),r=L.rad*mn;
  c.save();c.translate(L.x*W,L.y*H);c.rotate(L.rot*Math.PI/180);if(L.flip)c.scale(-1,1);c.globalAlpha=L.op;
  if(r>0&&L.shadow){rr(c,-pw/2,-ph/2,pw,ph,r);c.shadowColor='rgba(0,0,0,.6)';c.shadowBlur=mn*.06;c.shadowOffsetY=mn*.025;c.fillStyle='#000';c.fill();c.shadowColor='transparent';c.shadowBlur=0;c.shadowOffsetY=0;}
  else if(L.shadow){c.shadowColor='rgba(0,0,0,.6)';c.shadowBlur=mn*.06;c.shadowOffsetY=mn*.025;}
  if(r>0){rr(c,-pw/2,-ph/2,pw,ph,r);c.save();c.clip();}
  if('filter' in c)c.filter=imgFilter(L);
  c.drawImage(L.img,-pw/2,-ph/2,pw,ph);
  if('filter' in c)c.filter='none';
  if(r>0)c.restore();
  c.shadowColor='transparent';
  if(L.bw>0){rr(c,-pw/2,-ph/2,pw,ph,r);c.lineWidth=L.bw*mn;c.strokeStyle=L.bc;c.stroke();}
  c.restore();
}
function shapePath(c,k,w,h,rad){
  if(k==='rect'){rr(c,-w/2,-h/2,w,h,rad*Math.min(w,h));return;}
  c.beginPath();
  if(k==='circle'){c.ellipse(0,0,w/2,h/2,0,0,TWO);}
  else if(k==='triangle'){c.moveTo(0,-h/2);c.lineTo(w/2,h/2);c.lineTo(-w/2,h/2);c.closePath();}
  else if(k==='arrow'){c.moveTo(-w/2,-h*.2);c.lineTo(w*.05,-h*.2);c.lineTo(w*.05,-h/2);c.lineTo(w/2,0);c.lineTo(w*.05,h/2);c.lineTo(w*.05,h*.2);c.lineTo(-w/2,h*.2);c.closePath();}
  else if(k==='star'){for(let i=0;i<10;i++){const a=-Math.PI/2+i*Math.PI/5,r=i%2?.45:1,x=Math.cos(a)*r*w/2,y=Math.sin(a)*r*h/2;i?c.lineTo(x,y):c.moveTo(x,y);}c.closePath();}
}
function drawShape(c,L,W,H){
  const w=L.w*W,h=L.h*H,m=Math.min(W,H);
  c.save();c.translate(L.x*W,L.y*H);c.rotate(L.rot*Math.PI/180);c.globalAlpha=L.op;
  shapePath(c,L.kind,w,h,L.rad);
  if(L.shadow){c.shadowColor='rgba(0,0,0,.55)';c.shadowBlur=m*.03;c.shadowOffsetY=m*.012;}
  if(L.fillOn){
    if(L.grad){const a=L.ang*Math.PI/180,dx=Math.cos(a),dy=Math.sin(a),Lg=Math.abs(w*dx)+Math.abs(h*dy),g=c.createLinearGradient(-dx*Lg/2,-dy*Lg/2,dx*Lg/2,dy*Lg/2);g.addColorStop(0,L.fill);g.addColorStop(1,L.fill2);c.fillStyle=g;}
    else c.fillStyle=L.fill;
    c.fill();c.shadowColor='transparent';c.shadowBlur=0;c.shadowOffsetY=0;
  }
  if(L.sw>0){c.lineWidth=L.sw*m;c.strokeStyle=L.sc;c.lineJoin='round';c.stroke();}
  c.restore();
}
/* ---------- background, filters, overlays ---------- */
function fxFilter(fx,W){
  const p=[];
  if(fx.br!==100)p.push(`brightness(${fx.br}%)`);if(fx.co!==100)p.push(`contrast(${fx.co}%)`);if(fx.sa!==100)p.push(`saturate(${fx.sa}%)`);
  if(fx.hue)p.push(`hue-rotate(${fx.hue}deg)`);if(fx.gr>0)p.push(`grayscale(${fx.gr}%)`);if(fx.se>0)p.push(`sepia(${fx.se}%)`);
  if(fx.bl>0)p.push(`blur(${fx.bl*W/1280}px)`);
  return p.length?p.join(' '):'none';
}
function bgDims(bg,W,H){const im=bg.img,s=Math.max(W/im.naturalWidth,H/im.naturalHeight)*(bg.zoom||1);return{w:im.naturalWidth*s,h:im.naturalHeight*s};}
function drawBg(c,W,H,bg,fx){
  if(bg.type==='tpl')LAY[bg.layout](c,W,H,bg.pal);
  else if(bg.type==='img'){
    const d=bgDims(bg,W,H),dx=(W-d.w)*(bg.tx==null?.5:bg.tx),dy=(H-d.h)*(bg.ty==null?.5:bg.ty);
    c.fillStyle='#000';c.fillRect(0,0,W,H);c.save();
    const f=fx?fxFilter(fx,W):'none';
    if('filter' in c&&f!=='none'){c.filter=f;
      /* blur pulls in transparent edges: draw slightly larger so edges stay clean */
      if(fx.bl>0){const z=1+fx.bl*.012;c.drawImage(bg.img,dx-(d.w*z-d.w)/2,dy-(d.h*z-d.h)/2,d.w*z,d.h*z);}
      else c.drawImage(bg.img,dx,dy,d.w,d.h);
    }else c.drawImage(bg.img,dx,dy,d.w,d.h);
    c.restore();
  }
  else if(bg.type==='grad')lg(c,W,H,bg.c1,bg.c2,bg.ang||45);
  else{c.fillStyle=bg.c;c.fillRect(0,0,W,H);}
}
function drawOverlays(c,W,H,fx){
  if(!fx)return;
  if(fx.tintOp>0){c.globalAlpha=fx.tintOp/100;c.fillStyle=fx.tint;c.fillRect(0,0,W,H);c.globalAlpha=1;}
  if(fx.vig>0){const g=c.createRadialGradient(W/2,H/2,Math.min(W,H)*.35,W/2,H/2,Math.hypot(W,H)*.55);g.addColorStop(0,'rgba(0,0,0,0)');g.addColorStop(1,`rgba(0,0,0,${fx.vig/100*.9})`);c.fillStyle=g;c.fillRect(0,0,W,H);}
  if(fx.grad>0){const g=c.createLinearGradient(0,H*.4,0,H);g.addColorStop(0,'rgba(0,0,0,0)');g.addColorStop(1,`rgba(0,0,0,${fx.grad/100})`);c.fillStyle=g;c.fillRect(0,H*.4,W,H*.6);}
  if(fx.gradT>0){const g=c.createLinearGradient(0,0,0,H*.6);g.addColorStop(0,`rgba(0,0,0,${fx.gradT/100})`);g.addColorStop(1,'rgba(0,0,0,0)');c.fillStyle=g;c.fillRect(0,0,W,H*.6);}
}
function renderScene(c,W,H,sc){
  drawBg(c,W,H,sc.bg,sc.fx);drawOverlays(c,W,H,sc.fx);
  sc.layers.forEach(L=>{if(L.type==='text')drawText(c,L,W,H);else if(L.type==='shape')drawShape(c,L,W,H);else drawImg(c,L,W,H);});
}
function getB(L){
  if(L.type==='img'){const b=imgBox(L,ED.W,ED.H);return{w:b.pw,h:b.ph};}
  if(L.type==='shape')return{w:Math.max(8,L.w*ED.W),h:Math.max(8,L.h*ED.H)};
  const m=textMetrics(MC,L,ED.W,ED.H),pad=m.fs*.25;return{w:Math.max(m.w,m.fs*.6)+pad*2,h:m.h+pad*1.2};
}
function drawSel(c){
  const sf=ED.W/(cv.getBoundingClientRect().width||ED.W);
  if(ED.drag&&ED.drag.mode==='move'){c.save();c.strokeStyle='rgba(34,211,238,.9)';c.lineWidth=1.5*sf;
    if(ED.gx){c.beginPath();c.moveTo(ED.W/2,0);c.lineTo(ED.W/2,ED.H);c.stroke();}
    if(ED.gy){c.beginPath();c.moveTo(0,ED.H/2);c.lineTo(ED.W,ED.H/2);c.stroke();}c.restore();}
  const L=ED.layers[ED.sel];if(!L)return;
  const b=getB(L);
  c.save();c.translate(L.x*ED.W,L.y*ED.H);c.rotate(L.rot*Math.PI/180);
  c.setLineDash([8*sf,6*sf]);c.lineWidth=2*sf;c.strokeStyle='#22d3ee';c.strokeRect(-b.w/2,-b.h/2,b.w,b.h);c.setLineDash([]);
  c.beginPath();c.moveTo(0,-b.h/2);c.lineTo(0,-b.h/2-34*sf);c.stroke();
  c.fillStyle='#22d3ee';c.strokeStyle='#fff';c.beginPath();c.arc(0,-b.h/2-34*sf,9*sf,0,TWO);c.fill();c.stroke();
  c.fillStyle='#7c5cff';c.beginPath();c.arc(b.w/2,b.h/2,9*sf,0,TWO);c.fill();c.stroke();c.restore();
}
function render(ui=true){
  const c=cv.getContext('2d');renderScene(c,ED.W,ED.H,ED);
  if(ui)drawSel(c);
}

/* ---------- undo / redo ---------- */
const HIS={st:[],i:-1};
function snap(){return{bg:Object.assign({},ED.bg),fx:Object.assign({},ED.fx),layers:ED.layers.map(l=>Object.assign({},l)),sel:ED.sel};}
function updUndo(){$('#edUndo').disabled=HIS.i<=0;$('#edRedo').disabled=HIS.i>=HIS.st.length-1;}
function commit(){HIS.st=HIS.st.slice(0,HIS.i+1);HIS.st.push(snap());if(HIS.st.length>80)HIS.st.shift();HIS.i=HIS.st.length-1;updUndo();}
function restore(s){ED.bg=Object.assign({},s.bg);ED.fx=Object.assign({},s.fx);ED.layers=s.layers.map(l=>Object.assign({},l));ED.sel=Math.min(s.sel,ED.layers.length-1);syncPhotoUI();refresh();ensureLayerFonts();updUndo();}
function undo(){if(HIS.i>0){HIS.i--;restore(HIS.st[HIS.i]);}}
function redo(){if(HIS.i<HIS.st.length-1){HIS.i++;restore(HIS.st[HIS.i]);}}
$('#edUndo').onclick=undo;$('#edRedo').onclick=redo;

/* ---------- editor: open / close / format ---------- */
function fillFmtSelects(){document.querySelectorAll('.fmtSel').forEach(s=>{s.innerHTML=Object.keys(FORMATS).map(k=>`<option value="${k}">${FORMATS[k].n}</option>`).join('');});}
function setFmt(k){ED.fmt=k;ED.W=FORMATS[k].w;ED.H=FORMATS[k].h;cv.width=ED.W;cv.height=ED.H;}
function ensureLayerFonts(){ED.layers.forEach(l=>{if(l.type==='text')ensureFont(l.font,l.text).then(()=>{if(ED.open)render(true);});});}
function setTab(t){
  ED.tab=t;
  document.querySelectorAll('.stabs button').forEach(b=>b.classList.toggle('sel',b.dataset.st===t));
  ['add','edit','photo','news'].forEach(x=>$('#sp_'+x).hidden=(x!==t));
}
document.querySelectorAll('.stabs button').forEach(b=>b.onclick=()=>setTab(b.dataset.st));
function openEditor(scene,fmt,lang){
  ED.open=true;ED.bg=scene.bg;ED.layers=scene.layers;ED.sel=-1;
  {let bs=0;scene.layers.forEach((l,i)=>{if(l.type==='text'&&l.size>bs&&/[A-Za-z0-9\u0600-\u06FF\u3040-\u9fff]/.test(l.text)){bs=l.size;ED.sel=i;}});}
  ED.fx=Object.assign({},FXDEF,scene.fx||{});
  ED.tplBg=scene.bg.type==='tpl'?scene.bg:null;
  ED.lang=lang||'en';ED.fg=ED.lang==='ja'?'ja':ED.lang==='ur'?'ur':'en';
  $('#ed').style.display='flex';$('#edFmt').value=fmt;setFmt(fmt);
  HIS.st=[];HIS.i=-1;commit();
  setTab(scene.layers.length?'edit':'add');
  syncPhotoUI();refresh();ensureLayerFonts();setTimeout(()=>render(true),60);
}
$('#edClose').onclick=()=>{ED.open=false;$('#ed').style.display='none';};
$('#edFmt').onchange=e=>{setFmt(e.target.value);render(true);};
function dl(type){
  render(false);
  cv.toBlob(b=>{const a=document.createElement('a');a.href=URL.createObjectURL(b);a.download='thumbnail.'+(type==='png'?'png':'jpg');a.click();render(true);},
    type==='png'?'image/png':'image/jpeg',.95);
}
$('#edPng').onclick=()=>dl('png');$('#edJpg').onclick=()=>dl('jpg');

/* ---------- editor: layers & properties ---------- */
function refresh(){buildList();buildProps();render(true);}
function buildList(){
  const b=$('#layerList');b.innerHTML='';
  if(!ED.layers.length){b.innerHTML='<div class="hint">No layers yet — use the Add tab.</div>';return;}
  const SH={rect:'▭ Rectangle',circle:'● Circle',triangle:'▲ Triangle',arrow:'➤ Arrow',star:'★ Star'};
  for(let i=ED.layers.length-1;i>=0;i--){
    const L=ED.layers[i],d=document.createElement('div');d.className='layer'+(i===ED.sel?' sel':'');
    d.textContent=L.type==='text'?'🔤 '+String(L.text).replace(/\n/g,' ').slice(0,26):L.type==='shape'?SH[L.kind]||'Shape':'🖼 Overlay image';
    d.onclick=()=>{ED.sel=i;setTab('edit');refresh();};b.appendChild(d);
  }
}
const TSTYLES=[
 {n:'Classic',color:'#ffffff',stroke:'#000000',sw:.07},{n:'Yellow',color:'#ffe600',stroke:'#000000',sw:.08},
 {n:'Red Box',color:'#ffffff',sw:0,box:true,boxColor:'#e11d48',boxOp:1,shadow:false},{n:'Neon Cyan',color:'#22f0ff',stroke:'#0a2a66',sw:.09},
 {n:'Gold',c2on:true,color:'#fff3a0',color2:'#f59e0b',stroke:'#4a2a00',sw:.07},{n:'Fire',c2on:true,color:'#ffe600',color2:'#ff2e00',stroke:'#000000',sw:.07},
 {n:'Ice',c2on:true,color:'#ffffff',color2:'#38bdf8',stroke:'#06223a',sw:.07},{n:'Purple Pop',color:'#ffffff',stroke:'#6d28d9',sw:.1},
 {n:'Lime',color:'#b6ff3b',stroke:'#102000',sw:.08},{n:'White Box',color:'#111111',sw:0,box:true,boxColor:'#ffffff',boxOp:.95,shadow:false},
 {n:'Black Box',color:'#ffffff',sw:0,box:true,boxColor:'#000000',boxOp:.75,shadow:false},{n:'Pink Glow',color:'#ffffff',stroke:'#d6246e',sw:.1},
 {n:'Green Box',color:'#ffffff',sw:0,box:true,boxColor:'#16a34a',boxOp:1,shadow:false},{n:'Sunset',c2on:true,color:'#ffd400',color2:'#ff3d81',stroke:'#2a0a2a',sw:.07},
 {n:'Neon Glow',color:'#ffffff',stroke:'#22d3ee',sw:.03,glow:.35,glowc:'#22d3ee',shadow:false},{n:'3D Yellow',color:'#ffe600',stroke:'#000000',sw:.05,depth:.12,depthc:'#b45309',shadow:false},
 {n:'3D Red',color:'#ffffff',stroke:'#7f1d1d',sw:.04,depth:.12,depthc:'#b91c1c',shadow:false},{n:'News Blue',color:'#ffffff',sw:0,box:true,boxColor:'#0b3b8c',boxOp:1,shadow:false}];
const TSTYLE_RESET={c2on:false,box:false,sw:.07,shadow:true,glow:0,depth:0};
function rng(l,p,min,max,step,d,v){return `<div class="f"><label>${l}</label><input type="range" data-p="${p}" data-d="${d}" min="${min}" max="${max}" step="${step}" value="${+(v*d).toFixed(3)}"></div>`;}
function col(l,p,v){return `<div class="f"><label>${l}</label><input type="color" data-p="${p}" value="${v}"></div>`;}
function chk(l,p,v){return `<div class="f"><label class="check" style="margin-top:6px"><input type="checkbox" data-p="${p}" ${v?'checked':''}> ${l}</label></div>`;}
function det(t,body,open){return `<details ${open?'open':''}><summary>${t}</summary>${body}</details>`;}
function buildProps(){
  const L=ED.layers[ED.sel],b=$('#propBox');
  if(!L){b.innerHTML='<div class="hint">Click an item on the canvas (or in Layers) to edit it.<br>• Drag = move · purple handle = resize · cyan handle = rotate<br>• Drag on the photo itself = reposition the photo</div>';return;}
  let h='';
  if(L.type==='text'){
    h+=det('Text',`<textarea data-p="text" dir="auto" style="min-height:64px">${esc(L.text)}</textarea>`+
      `<div class="row">${rng('Size','size',2,60,.5,100,L.size)}${rng('Max width','mw',10,100,1,100,L.mw)}</div>`+
      `<div class="row">${rng('Line spacing','lh',80,260,5,100,L.lh)}${rng('Letter spacing','ls',-5,40,1,100,L.ls)}</div>`+
      `<div class="row">${chk('UPPERCASE','up',L.up)}${chk('Bold','bold',L.bold)}</div>`+
      `<div class="row">${chk('Italic','italic',L.italic)}<div class="f"><label>Align</label><select data-p="align">${['left','center','right'].map(a=>`<option ${a===L.align?'selected':''}>${a}</option>`).join('')}</select></div></div>`,true);
    h+=det('Font (by language)',`<div class="chips tight" id="langRow"></div><div class="fontpick" id="fontPick"></div>`,true);
    h+=det('Colour &amp; outline',`<div class="row">${col('Text colour','color',L.color)}${col('Outline colour','stroke',L.stroke)}</div>`+
      rng('Outline thickness','sw',0,25,1,100,L.sw)+
      chk('Gradient fill','c2on',L.c2on)+`<div class="row">${col('Gradient 2nd colour','color2',L.color2)}<div></div></div>`+
      `<label>Style presets</label><div class="chips tight">${TSTYLES.map((s,i)=>`<div class="chip" data-style="${i}">${s.n}</div>`).join('')}</div>`,true);
    h+=det('Shadow · Glow · 3D',chk('Drop shadow','shadow',L.shadow)+
      `<div class="row">${col('Shadow colour','shc',L.shc)}${rng('Shadow opacity','shop',0,100,1,100,L.shop)}</div>`+
      `<div class="row">${rng('Shadow blur','shb',0,60,1,100,L.shb)}${rng('Shadow X','shx',-30,30,1,100,L.shx)}</div>`+rng('Shadow Y','shy',-30,30,1,100,L.shy)+
      `<div class="row">${rng('Glow','glow',0,100,1,100,L.glow)}${col('Glow colour','glowc',L.glowc)}</div>`+
      `<div class="row">${rng('3D depth','depth',0,40,1,100,L.depth)}${col('3D colour','depthc',L.depthc)}</div>`,false);
    h+=det('Background box',chk('Show box behind text','box',L.box)+`<div class="row">${col('Box colour','boxColor',L.boxColor)}${rng('Box opacity','boxOp',5,100,1,100,L.boxOp)}</div>`,false);
    h+=det('Transform',rng('Rotation','rot',-180,180,1,1,L.rot)+rng('Opacity','op',10,100,1,100,L.op),false);
  }else if(L.type==='shape'){
    h+=det('Shape',`<div class="f"><label>Type</label><select data-p="kind">${[['rect','Rectangle'],['circle','Circle / ring'],['triangle','Triangle'],['arrow','Arrow'],['star','Star']].map(k=>`<option value="${k[0]}" ${k[0]===L.kind?'selected':''}>${k[1]}</option>`).join('')}</select></div>`+
      `<div class="row">${rng('Width','w',1,150,1,100,L.w)}${rng('Height','h',1,150,1,100,L.h)}</div>`+rng('Rounded corners (rectangle)','rad',0,50,1,100,L.rad),true);
    h+=det('Fill &amp; border',chk('Fill','fillOn',L.fillOn)+`<div class="row">${col('Fill colour','fill',L.fill)}${chk('Gradient','grad',L.grad)}</div>`+
      `<div class="row">${col('2nd colour','fill2',L.fill2)}${rng('Gradient angle','ang',0,360,5,1,L.ang)}</div>`+
      `<div class="row">${col('Border colour','sc',L.sc)}${rng('Border','sw',0,12,.5,100,L.sw)}</div>`+chk('Shadow','shadow',L.shadow),true);
    h+=det('Transform',rng('Rotation','rot',-180,180,1,1,L.rot)+rng('Opacity','op',5,100,1,100,L.op),false);
  }else{
    h+=det('Image',rng('Size','w',3,150,1,100,L.w)+rng('Rounded corners (50 = circle)','rad',0,50,1,100,L.rad)+
      `<div class="row">${col('Border colour','bc',L.bc)}${rng('Border','bw',0,10,.5,100,L.bw)}</div>`+chk('Shadow','shadow',L.shadow)+chk('Flip horizontally','flip',L.flip),true);
    h+=det('Image filters',rng('Brightness','br',40,160,1,1,L.br)+rng('Contrast','co',40,180,1,1,L.co)+rng('Saturation','sa',0,220,1,1,L.sa)+rng('Grayscale','gr',0,100,1,1,L.gr)+rng('Blur','bl',0,20,1,1,L.bl),false);
    h+=det('Transform',rng('Rotation','rot',-180,180,1,1,L.rot)+rng('Opacity','op',10,100,1,100,L.op),false);
  }
  h+=`<div class="btns"><button class="btn mini" data-act="cx">↔ Center X</button><button class="btn mini" data-act="cy">↕ Center Y</button><button class="btn mini" data-act="dup">⧉ Duplicate</button><button class="btn mini" data-act="front">⬆ Front</button><button class="btn mini" data-act="back">⬇ Back</button><button class="btn mini" data-act="del" style="border-color:var(--err)">🗑 Delete</button></div>`;
  b.innerHTML=h;
  if(L.type==='text')renderFontPicker();
}
function renderFontPicker(){
  const box=document.getElementById('fontPick'),row=document.getElementById('langRow'),L=ED.layers[ED.sel];
  if(!box||!row||!L)return;
  row.innerHTML=Object.keys(GLAB).map(g=>`<div class="chip gchip${g===ED.fg?' sel':''}" data-g="${g}">${GLAB[g]}</div>`).join('');
  const names=ED.fg==='my'?CUSTOM.map(n=>[n]):FONTS[ED.fg];
  let h=ED.fg==='my'?'<button class="btn mini" id="fontUp">⬆ Upload your own font (.ttf .otf .woff)</button>'+(CUSTOM.length?'':'<div class="hint">No custom fonts yet.</div>'):'';
  h+=names.map(f=>`<div class="fitem${L.font===f[0]?' sel':''}" data-font="${esc(f[0])}"><span class="fs" dir="auto" style="font-family:'${f[0]}',sans-serif">${GSAMPLE[ED.fg]}</span><small>${esc(f[0])}</small></div>`).join('');
  box.innerHTML=h;
  loadGroup(ED.fg);
}
$('#propBox').addEventListener('input',e=>{
  const t=e.target,p=t.dataset.p,L=ED.layers[ED.sel];if(!p||!L)return;
  L[p]=t.type==='checkbox'?t.checked:t.type==='range'?(+t.value)/(+t.dataset.d||1):t.value;
  if(p==='text'){ensureFont(L.font,L.text).then(()=>render(true));buildList();}
  render(true);
});
$('#propBox').addEventListener('change',e=>{if(e.target.dataset.p){if(e.target.dataset.p==='kind')buildProps();commit();}});
$('#propBox').addEventListener('click',e=>{
  const L=ED.layers[ED.sel];if(!L)return;
  const g=e.target.closest('.gchip');
  if(g){ED.fg=g.dataset.g;if(ED.fg==='ja'||ED.fg==='ur')ED.lang=ED.fg;else if(ED.fg==='en'&&(ED.lang==='ja'||ED.lang==='ur'))ED.lang='en';renderFontPicker();return;}
  if(e.target.id==='fontUp'){$('#fontFile').click();return;}
  const fi=e.target.closest('.fitem');
  if(fi){
    L.font=fi.dataset.font;L.lh=defLH(L.font);
    box_sel(fi);const lh=$('#propBox').querySelector('[data-p="lh"]');if(lh)lh.value=Math.round(L.lh*100);
    ensureFont(L.font,L.text).then(()=>render(true));render(true);commit();return;}
  const st=e.target.closest('[data-style]');
  if(st){Object.assign(L,TSTYLE_RESET,TSTYLES[+st.dataset.style]);delete L.n;buildProps();render(true);commit();return;}
  const a=e.target.closest('[data-act]');if(!a)return;
  const act=a.dataset.act,i=ED.sel,A=ED.layers;
  if(act==='del'){A.splice(i,1);ED.sel=-1;}
  else if(act==='dup'){const c=Object.assign({},L,{x:Math.min(.95,L.x+.03),y:Math.min(.95,L.y+.04)});A.push(c);ED.sel=A.length-1;}
  else if(act==='front'){A.push(A.splice(i,1)[0]);ED.sel=A.length-1;}
  else if(act==='back'){A.unshift(A.splice(i,1)[0]);ED.sel=0;}
  else if(act==='cx')L.x=.5;
  else if(act==='cy')L.y=.5;
  refresh();commit();
});
function box_sel(el){el.parentNode.querySelectorAll('.fitem').forEach(x=>x.classList.toggle('sel',x===el));}
$('#fontFile').onchange=async e=>{
  const f=e.target.files[0];e.target.value='';if(!f)return;
  try{
    const name=f.name.replace(/\.[^.]+$/,'').replace(/[^\w \-]/g,'').slice(0,30)||'MyFont'+CUSTOM.length;
    const ff=new FontFace(name,await f.arrayBuffer());await ff.load();document.fonts.add(ff);
    if(!CUSTOM.includes(name))CUSTOM.push(name);
    ED.fg='my';const L=ED.layers[ED.sel];if(L&&L.type==='text'){L.font=name;L.lh=1.15;render(true);commit();}
    renderFontPicker();
  }catch(x){alert('Could not load this font file.');}
};
document.addEventListener('keydown',e=>{
  if(!ED.open)return;
  const typing=/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName);
  if((e.ctrlKey||e.metaKey)&&!typing&&(e.key==='z'||e.key==='Z')){e.preventDefault();e.shiftKey?redo():undo();return;}
  if((e.ctrlKey||e.metaKey)&&!typing&&(e.key==='y'||e.key==='Y')){e.preventDefault();redo();return;}
  if(typing||ED.sel<0)return;
  const L=ED.layers[ED.sel];
  if(e.key==='Delete'||e.key==='Backspace'){ED.layers.splice(ED.sel,1);ED.sel=-1;refresh();commit();}
  else if(e.key.startsWith('Arrow')){e.preventDefault();const s=e.shiftKey?.02:.004;
    if(e.key==='ArrowLeft')L.x-=s;if(e.key==='ArrowRight')L.x+=s;if(e.key==='ArrowUp')L.y-=s;if(e.key==='ArrowDown')L.y+=s;render(true);}
});
document.addEventListener('keyup',e=>{if(ED.open&&ED.sel>=0&&e.key.startsWith('Arrow')&&!/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName))commit();});

/* ---------- editor: add things ---------- */
const SAMPLE_TXT={en:'Your Text',es:'Tu texto',ja:'テキスト',ur:'آپ کا متن'};
const HEAD_FONT={en:'Anton',es:'Anton',ja:'Dela Gothic One',ur:'Noto Naskh Arabic'};
function addLayers(arr,stay){
  arr.forEach(l=>ED.layers.push(l));ED.sel=ED.layers.length-1;if(!stay)setTab('edit');refresh();ensureLayerFonts();commit();
}
$('#addText').onclick=()=>{const f=HEAD_FONT[ED.lang]||'Anton';addLayers([newText({text:SAMPLE_TXT[ED.lang]||'Your Text',size:.12,font:f,lh:defLH(f),up:false,bold:ED.lang==='ur'})]);};
$('#addHead').onclick=()=>{const f=HEAD_FONT[ED.lang]||'Anton',lat=ED.lang==='en'||ED.lang==='es';
  addLayers([newText({text:(WORDS[ED.lang]||WORDS.en).head,y:.5,size:.16,mw:.9,font:f,lh:defLH(f),up:lat,bold:ED.lang==='ur',color:'#ffe600',stroke:'#000000',sw:.09})]);};
$('#addImg').onclick=()=>{ED.addMode=null;$('#imgFile').click();};
function loadImg(url){return new Promise((ok,no)=>{const i=new Image();i.onload=()=>ok(i);i.onerror=()=>no(new Error('Image load failed'));i.src=url;});}
$('#imgFile').onchange=async e=>{
  const logo=ED.addMode==='logo',arr=[];
  for(const f of e.target.files){
    try{const im=await loadImg(URL.createObjectURL(f));
      arr.push(logo?newImg(im,{w:.14,x:.11,y:.13,shadow:false}):newImg(im,{w:im.naturalWidth>=im.naturalHeight?.4:.28}));}catch(x){}
  }
  ED.addMode=null;e.target.value='';if(arr.length)addLayers(arr);
};
const SHAPE_BTNS=[['rect','▭ Rectangle'],['circle','● Circle'],['ring','◯ Ring'],['triangle','▲ Triangle'],['arrow','➤ Arrow'],['star','★ Star']];
$('#shapeBtns').innerHTML=SHAPE_BTNS.map(s=>`<button class="btn mini" data-shape="${s[0]}">${s[1]}</button>`).join('');
$('#shapeBtns').onclick=e=>{
  const k=e.target.dataset.shape;if(!k)return;
  const ar=ED.W/ED.H;
  const o={rect:{kind:'rect',w:.3,h:.18,rad:.1},circle:{kind:'circle',w:.2,h:.2*ar,fill:'#facc15'},ring:{kind:'circle',w:.22,h:.22*ar,fillOn:false,sc:'#ef4444',sw:.02},
    triangle:{kind:'triangle',w:.14,h:.14*ar,fill:'#facc15'},arrow:{kind:'arrow',w:.24,h:.24*ar*.6,fill:'#ef4444',sc:'#ffffff',sw:.006,shadow:true},star:{kind:'star',w:.16,h:.16*ar,fill:'#facc15'}}[k];
  addLayers([newShape(o)],true);
};
$('#emo').innerHTML=['🔥','💥','⚡','⭐','👑','❤️','😱','😂','👀','💰','🏆','✅','❌','❓','❗','➡️','🚨','🎯','💎','🚀','👍','🤯','🎁','📌','🔴','📺','🎙️','🌍'].map(x=>`<button>${x}</button>`).join('');
$('#emo').onclick=e=>{
  if(e.target.tagName!=='BUTTON')return;
  addLayers([newText({text:e.target.textContent,size:.22,font:'Poppins',sw:0,x:.5,y:.5,mw:.5})],true);
};

/* ---------- photo, filters, overlays ---------- */
const FXP=[['Original',{}],['Vivid',{co:112,sa:140,br:103}],['Cinematic',{co:118,sa:88,br:96,vig:38,tint:'#0e7490',tintOp:14}],['B&W',{gr:100,co:118}],
 ['Warm',{sa:115,br:104,se:18,tint:'#ff7a00',tintOp:12}],['Cool',{sa:105,hue:-8,tint:'#2563eb',tintOp:14}],['Dramatic',{co:135,br:90,sa:110,vig:55}],
 ['Faded',{co:85,br:110,sa:80}],['News Pro',{co:112,sa:108,br:100,grad:55,vig:20}],['Dark Mood',{br:70,co:125,sa:90,vig:45}]];
const BGSW=['#000000','#ffffff','#e11d48','#f97316','#facc15','#22c55e','#06b6d4','#2563eb','#7c3aed','#ec4899','#0f172a','#374151'];
function buildPhoto(){
  const sl=(l,k,mn,mx)=>`<div class="f"><label>${l}</label><input type="range" data-fx="${k}" min="${mn}" max="${mx}" value="${FXDEF[k]}"></div>`;
  $('#photoBox').innerHTML=
   `<h4>Photo</h4><div class="btns"><button class="btn mini" id="bgUp">⬆ Upload / replace photo</button><button class="btn mini" id="bgTpl">Template background</button></div>`+
   `<div class="hint">Tip: drag on the photo (empty area of the canvas) to reposition it.</div>`+
   `<div class="row"><div class="f"><label>Zoom</label><input type="range" data-bg="zoom" data-d="100" min="100" max="300" value="100"></div><div></div></div>`+
   `<div class="row"><div class="f"><label>Move left ↔ right</label><input type="range" data-bg="tx" data-d="100" min="0" max="100" value="50"></div><div class="f"><label>Move up ↕ down</label><input type="range" data-bg="ty" data-d="100" min="0" max="100" value="50"></div></div>`+
   `<label>Or plain colour</label><div class="sws" id="bgSw">${BGSW.map(c=>`<div class="sw" data-c="${c}" style="background:${c}"></div>`).join('')}</div>`+
   `<div class="row"><div class="f"><label>Gradient colour 1</label><input type="color" id="bgG1" value="#1e3a8a"></div><div class="f"><label>Gradient colour 2</label><input type="color" id="bgG2" value="#7c3aed"></div></div>`+
   `<h4 style="margin-top:14px">Filter presets</h4><div class="chips tight">${FXP.map((p,i)=>`<div class="chip" data-fxp="${i}">${p[0]}</div>`).join('')}</div>`+
   `<h4 style="margin-top:14px">Adjust photo</h4>`+sl('Brightness','br',40,160)+sl('Contrast','co',40,180)+sl('Saturation','sa',0,220)+sl('Hue','hue',-180,180)+sl('Blur','bl',0,20)+sl('Grayscale','gr',0,100)+sl('Sepia','se',0,100)+
   `<h4 style="margin-top:14px">Overlays (for readable text)</h4>`+sl('Vignette (dark edges)','vig',0,100)+sl('Dark gradient — bottom','grad',0,100)+sl('Dark gradient — top','gradT',0,100)+
   `<div class="row"><div class="f"><label>Colour tint</label><input type="color" data-fx="tint" value="${FXDEF.tint}"></div>${sl('Tint amount','tintOp',0,80)}</div>`+
   `<div class="btns"><button class="btn mini" id="fxReset">↺ Reset filters</button></div><div class="hint">Colour filters need a modern browser (Chrome / Edge / Firefox). Overlays always work.</div>`;
}
function syncPhotoUI(){
  const pb=$('#photoBox');if(!pb)return;
  pb.querySelectorAll('[data-fx]').forEach(i=>{i.value=ED.fx[i.dataset.fx];});
  const img=ED.bg.type==='img';
  pb.querySelectorAll('[data-bg]').forEach(i=>{const k=i.dataset.bg;i.disabled=!img;i.value=img?(ED.bg[k]==null?(k==='zoom'?1:.5):ED.bg[k])*100:(k==='zoom'?100:50);});
  $('#bgTpl').hidden=!ED.tplBg;
}
buildPhoto();
$('#photoBox').addEventListener('click',e=>{
  const t=e.target;
  if(t.id==='bgUp'){$('#bgFile').click();return;}
  if(t.id==='bgTpl'){if(ED.tplBg){ED.bg=ED.tplBg;syncPhotoUI();render(true);commit();}return;}
  if(t.dataset.c){ED.bg={type:'solid',c:t.dataset.c};syncPhotoUI();render(true);commit();return;}
  const fp=t.closest('[data-fxp]');if(fp){ED.fx=Object.assign({},FXDEF,FXP[+fp.dataset.fxp][1]);syncPhotoUI();render(true);commit();return;}
  if(t.id==='fxReset'){ED.fx=Object.assign({},FXDEF);syncPhotoUI();render(true);commit();}
});
$('#photoBox').addEventListener('input',e=>{
  const t=e.target;
  if(t.dataset.fx){ED.fx[t.dataset.fx]=t.type==='color'?t.value:+t.value;render(true);}
  else if(t.dataset.bg){if(ED.bg.type==='img'){ED.bg[t.dataset.bg]=(+t.value)/(+t.dataset.d||1);render(true);}}
  else if(t.id==='bgG1'||t.id==='bgG2'){ED.bg={type:'grad',c1:$('#bgG1').value,c2:$('#bgG2').value,ang:45};syncPhotoUI();render(true);}
});
$('#photoBox').addEventListener('change',e=>{const t=e.target;if(t.dataset.fx||t.dataset.bg||t.id==='bgG1'||t.id==='bgG2')commit();});
$('#bgFile').onchange=async e=>{
  const f=e.target.files[0];e.target.value='';if(!f)return;
  try{const im=await loadImg(URL.createObjectURL(f));ED.bg={type:'img',img:im,zoom:1,tx:.5,ty:.5};syncPhotoUI();render(true);commit();}catch(x){alert('Could not open this image.');}
};

/* ---------- starter layouts + News kit ---------- */
const WORDS={
 en:{brk:'BREAKING NEWS',live:'LIVE',head:'YOUR HEADLINE GOES HERE',sub:'Full story inside',tag:'EXCLUSIVE',latest:'LATEST'},
 es:{brk:'ÚLTIMA HORA',live:'EN VIVO',head:'TU TITULAR VA AQUÍ',sub:'Historia completa',tag:'EXCLUSIVA',latest:'ÚLTIMO'},
 ja:{brk:'速報',live:'ライブ',head:'ここに見出しを入力',sub:'詳細はこちら',tag:'独占',latest:'最新'},
 ur:{brk:'بریکنگ نیوز',live:'لائیو',head:'یہاں اپنی سرخی لکھیں',sub:'مکمل تفصیل ویڈیو میں',tag:'خصوصی',latest:'تازہ ترین'}};
const TF={en:'Anton',es:'Anton',ja:'Dela Gothic One',ur:'Noto Naskh Arabic'};
const SF={en:'Poppins',es:'Poppins',ja:'Noto Sans JP',ur:'Noto Naskh Arabic'};
function mkCtx(W,H,lang){
  lang=WORDS[lang]?lang:'en';
  const m=Math.min(W,H),lat=lang==='en'||lang==='es',w=WORDS[lang],tf=TF[lang],sf=SF[lang],bf=lat?'Archivo Black':sf;
  return{W,H,m,lang,lat,w,tf,sf,vert:H>W,px:v=>v*m/W,py:v=>v*m/H,
    tx:o=>newText(Object.assign({font:tf,lh:defLH(tf),up:lat,bold:lang==='ur'},o)),
    st:o=>newText(Object.assign({font:sf,lh:defLH(sf),bold:true,sw:0,shadow:false},o)),
    bd:o=>newText(Object.assign({font:bf,lh:defLH(bf),bold:!lat,sw:0,shadow:false,color:'#ffffff'},o)),
    sh:o=>newShape(o)};
}
const KIT={
 brk:(c,o)=>{const w=c.px(.46),h=c.py(.085),x=c.px(.04)+w/2,y=c.py(.05)+h/2;
   return[c.sh({x,y,w,h,fill:'#e11d48',rad:.12}),c.bd({text:c.w.brk,x,y,size:.04,mw:w*.96})];},
 live:(c,o)=>{const w=c.px(.27),h=c.py(.075),x=1-c.px(.04)-w/2,y=c.py(.05)+h/2;
   return[c.sh({x,y,w,h,fill:'#e11d48',rad:.2}),c.bd({text:'● '+c.w.live,x,y,size:.034,mw:w*.96})];},
 bar:(c,o)=>{const bh=c.py(.30);
   return[c.sh({x:.5,y:1-bh/2,w:1,h:bh,fill:'#000000',op:.8}),c.sh({x:c.px(.012),y:1-bh/2,w:c.px(.024),h:bh,fill:'#e11d48'}),
     c.tx({text:o.t||c.w.head,x:.5,y:1-c.py(.185),size:.09,mw:.92,color:'#ffffff',sw:0,shadow:true}),
     c.st({text:o.s||c.w.sub,x:.5,y:1-c.py(.048),size:.042,mw:.9,color:'#ffd400'})];},
 tv:(c,o)=>{const bh=c.py(.22),lh=c.py(.085),lw=c.px(.56);
   return[c.sh({x:.5,y:1-bh/2,w:1,h:bh,fill:'#0b1b3a',op:.94}),c.sh({x:.5,y:1-bh,w:1,h:c.py(.008),fill:'#ffd400'}),
     c.sh({x:c.px(.04)+lw/2,y:1-bh-lh/2,w:lw,h:lh,fill:'#e11d48'}),c.bd({text:c.w.brk,x:c.px(.04)+lw/2,y:1-bh-lh/2,size:.04,mw:lw*.96}),
     c.tx({text:o.t||c.w.head,x:.5,y:1-bh/2,size:.075,mw:.92,color:'#ffffff',sw:0,shadow:false})];},
 third:(c,o)=>{const bw=1-2*c.px(.04),bh=c.py(.12),by=1-c.py(.07)-bh/2,lw=c.px(.34),lh=c.py(.075);
   return[c.sh({x:.5,y:by,w:bw,h:bh,fill:'#ffffff'}),c.sh({x:c.px(.04)+lw/2,y:by-bh/2-lh/2,w:lw,h:lh,fill:'#e11d48'}),
     c.bd({text:c.w.brk,x:c.px(.04)+lw/2,y:by-bh/2-lh/2,size:.036,mw:lw*.96}),
     c.tx({text:o.t||c.w.head,x:.5,y:by,size:.06,mw:bw*.94,color:'#111111',sw:0,shadow:false})];},
 ticker:(c,o)=>{const h=c.py(.07),lw=c.px(.3);
   return[c.sh({x:.5,y:1-h/2,w:1,h,fill:'#0f172a',op:.96}),c.sh({x:lw/2,y:1-h/2,w:lw,h,fill:'#facc15'}),
     c.bd({text:c.w.latest,x:lw/2,y:1-h/2,size:.032,mw:lw*.94,color:'#111111'}),
     c.st({text:c.w.brk+'  •  '+c.w.sub,x:lw+(1-lw)/2,y:1-h/2,size:.03,mw:(1-lw)*.94,color:'#ffffff'})];},
 date:(c,o)=>{const loc={en:'en-GB',es:'es-ES',ja:'ja-JP',ur:'ur-PK'}[c.lang];let d='';
   try{d=new Date().toLocaleDateString(loc,{day:'numeric',month:'long',year:'numeric'});}catch(e){d=new Date().toDateString();}
   const w=c.px(.62),h=c.py(.07),x=1-c.px(.04)-w/2,y=c.py(.05)+h/2+c.py(.095);
   return[c.sh({x,y,w,h,fill:'#0f172a',op:.85,rad:.2}),c.st({text:d,x,y,size:.032,mw:w*.94,color:'#ffffff'})];},
 tag:(c,o)=>{const w=c.px(.4),h=c.py(.08),x=c.px(.04)+w/2,y=.5;
   return[c.sh({x,y,w,h,fill:'#facc15',rad:.15}),c.bd({text:c.w.tag,x,y,size:.036,mw:w*.96,color:'#111111'})];},
 ring:(c)=>[c.sh({kind:'circle',x:.5,y:.5,w:c.px(.4),h:c.py(.4),fillOn:false,sc:'#ef4444',sw:.018})],
 arrow:(c)=>[c.sh({kind:'arrow',x:.5,y:.5,w:c.px(.45),h:c.py(.27),fill:'#ef4444',sc:'#ffffff',sw:.006,shadow:true,rot:-30})],
 head:(c,o)=>[c.tx({text:o.t||c.w.head,x:.5,y:.5,size:.12,mw:.9,color:'#ffffff',stroke:'#e11d48',sw:.1,shadow:true})]
};
const KITBTN=[['brk','🔴 Breaking tag'],['live','📡 LIVE badge'],['bar','📰 Headline bar'],['tv','📺 TV banner'],['third','⬜ Lower third'],['ticker','🗞 Ticker strip'],['date','📅 Date tag'],['tag','🟡 Exclusive tag'],['ring','⭕ Highlight circle'],['arrow','➡️ Red arrow'],['head','🅰 Big headline'],['logo','🏷 Channel logo']];
$('#kitBtns').innerHTML=KITBTN.map(k=>`<button data-k="${k[0]}">${k[1]}</button>`).join('');
$('#kitBtns').onclick=e=>{
  const k=e.target.dataset.k;if(!k)return;
  if(k==='logo'){ED.addMode='logo';$('#imgFile').click();return;}
  addLayers(KIT[k](mkCtx(ED.W,ED.H,ED.lang),{}),true);
};
const STARTERS=[
 {n:'Photo only',fn:()=>({layers:[],fx:{}})},
 {n:'News · Headline bar',fn:(c,o)=>({layers:[...KIT.bar(c,o),...KIT.brk(c,o)],fx:{grad:35}})},
 {n:'News · TV banner',fn:(c,o)=>({layers:[...KIT.tv(c,o),...KIT.live(c,o)],fx:{grad:25}})},
 {n:'Big yellow title',fn:(c,o)=>({layers:[
   c.tx({text:o.t||c.w.head,x:.5,y:.46,size:c.vert?.15:.17,mw:.9,color:'#ffe600',stroke:'#000000',sw:.1,shadow:true}),
   c.st({text:o.s||c.w.sub,x:.5,y:.78,size:.05,mw:.8,color:'#ffffff',box:true,boxColor:'#e11d48',boxOp:1})],fx:{vig:35,grad:30}})},
 {n:'Split panel',fn:(c,o)=>{
   if(!c.vert)return{layers:[c.sh({x:.23,y:.5,w:.46,h:1,fill:'#0a1f44',op:.95}),c.sh({x:.46,y:.5,w:.012,h:1,fill:'#ffd400'}),
     c.tx({text:o.t||c.w.head,x:.23,y:.5,size:.085,mw:.40,color:'#ffffff',sw:0,shadow:false}),
     c.st({text:o.s||c.w.sub,x:.23,y:1-c.py(.1),size:.04,mw:.40,color:'#ffd400'}),
     c.sh({x:.23,y:c.py(.1),w:.34,h:c.py(.08),fill:'#e11d48',rad:.12}),c.bd({text:c.w.brk,x:.23,y:c.py(.1),size:.036,mw:.32})],fx:{}};
   return{layers:[c.sh({x:.5,y:.75,w:1,h:.5,fill:'#0a1f44',op:.95}),c.sh({x:.5,y:.5,w:1,h:c.py(.012),fill:'#ffd400'}),
     c.tx({text:o.t||c.w.head,x:.5,y:.68,size:.085,mw:.9,color:'#ffffff',sw:0,shadow:false}),
     c.st({text:o.s||c.w.sub,x:.5,y:.88,size:.042,mw:.88,color:'#ffd400'})],fx:{}};}},
 {n:'Top title + banner',fn:(c,o)=>({layers:[
   c.tx({text:o.t||c.w.head,x:.5,y:c.py(.17),size:.12,mw:.92,color:'#ffffff',c2on:true,color2:'#ffd400',stroke:'#000000',sw:.09,shadow:true}),
   c.sh({x:.5,y:1-c.py(.09),w:.9,h:c.py(.12),fill:'#e11d48',rad:.15}),
   c.st({text:o.s||c.w.sub,x:.5,y:1-c.py(.09),size:.05,mw:.86,color:'#ffffff'})],fx:{grad:20,gradT:35}})},
 {n:'Cinematic',fn:(c,o)=>({layers:[
   c.sh({x:.5,y:c.py(.055),w:1,h:c.py(.11),fill:'#000000'}),c.sh({x:.5,y:1-c.py(.12),w:1,h:c.py(.24),fill:'#000000'}),
   c.tx({text:o.t||c.w.head,x:.5,y:1-c.py(.135),size:.075,mw:.92,color:'#ffffff',sw:0,shadow:false,ls:c.lat?.05:0,font:c.lat?'Bebas Neue':c.tf,lh:defLH(c.lat?'Bebas Neue':c.tf)}),
   c.st({text:o.s||c.w.sub,x:.5,y:1-c.py(.045),size:.034,mw:.9,color:'#e5c07b'})],fx:{co:118,sa:90,vig:30}})},
 {n:'Neon glow',fn:(c,o)=>({layers:[
   c.tx({text:o.t||c.w.head,x:.5,y:.5,size:.15,mw:.88,color:'#ffffff',stroke:'#22d3ee',sw:.03,glow:.35,glowc:'#22d3ee',shadow:false}),
   c.st({text:o.s||c.w.sub,x:.5,y:.8,size:.045,mw:.8,color:'#f5d0fe',glow:.3,glowc:'#d946ef'})],fx:{br:62,co:120,vig:50,tint:'#6d28d9',tintOp:22}})}
];

/* ---------- canvas interaction ---------- */
function pt(e){const r=cv.getBoundingClientRect();return{x:(e.clientX-r.left)*ED.W/r.width,y:(e.clientY-r.top)*ED.H/r.height};}
function local(L,p){const dx=p.x-L.x*ED.W,dy=p.y-L.y*ED.H,a=-L.rot*Math.PI/180;return{x:dx*Math.cos(a)-dy*Math.sin(a),y:dx*Math.sin(a)+dy*Math.cos(a)};}
cv.addEventListener('pointerdown',e=>{
  const p=pt(e),sf=ED.W/cv.getBoundingClientRect().width;
  const S=ED.layers[ED.sel];
  if(S){const b=getB(S),l=local(S,p);
    if(Math.hypot(l.x-b.w/2,l.y-b.h/2)<=16*sf){
      ED.drag={mode:'scale',moved:false,d0:Math.max(10,Math.hypot(p.x-S.x*ED.W,p.y-S.y*ED.H)),v0:S.type==='text'?S.size:S.w,h0:S.h};cv.setPointerCapture(e.pointerId);return;}
    if(Math.hypot(l.x,l.y+b.h/2+34*sf)<=16*sf){ED.drag={mode:'rot',moved:false};cv.setPointerCapture(e.pointerId);return;}}
  let hit=-1;
  for(let i=ED.layers.length-1;i>=0;i--){const L=ED.layers[i],b=getB(L),l=local(L,p);if(Math.abs(l.x)<=b.w/2+4*sf&&Math.abs(l.y)<=b.h/2+4*sf){hit=i;break;}}
  ED.sel=hit;
  if(hit>=0){const L=ED.layers[hit];ED.drag={mode:'move',moved:false,ox:p.x-L.x*ED.W,oy:p.y-L.y*ED.H};cv.setPointerCapture(e.pointerId);setTab('edit');}
  else if(ED.bg.type==='img'){ED.drag={mode:'bg',moved:false,x0:p.x,y0:p.y,tx:ED.bg.tx==null?.5:ED.bg.tx,ty:ED.bg.ty==null?.5:ED.bg.ty};cv.setPointerCapture(e.pointerId);}
  buildList();buildProps();render(true);
});
cv.addEventListener('pointermove',e=>{
  const d=ED.drag;if(!d)return;
  const p=pt(e),L=ED.layers[ED.sel];d.moved=true;
  if(d.mode==='bg'){
    const dm=bgDims(ED.bg,ED.W,ED.H);
    if(dm.w-ED.W>1)ED.bg.tx=clamp(d.tx+(p.x-d.x0)/(ED.W-dm.w),0,1);
    if(dm.h-ED.H>1)ED.bg.ty=clamp(d.ty+(p.y-d.y0)/(ED.H-dm.h),0,1);
    render(true);return;}
  if(!L)return;
  if(d.mode==='move'){
    let nx=(p.x-d.ox)/ED.W,ny=(p.y-d.oy)/ED.H;
    ED.gx=Math.abs(nx-.5)<.01;ED.gy=Math.abs(ny-.5)<.01;if(ED.gx)nx=.5;if(ED.gy)ny=.5;
    L.x=clamp(nx,-.2,1.2);L.y=clamp(ny,-.2,1.2);}
  else if(d.mode==='rot'){
    const a=Math.atan2(p.y-L.y*ED.H,p.x-L.x*ED.W)*180/Math.PI+90;let r=((a+540)%360)-180;if(Math.abs(r)<4)r=0;L.rot=Math.round(r);}
  else{const r=Math.hypot(p.x-L.x*ED.W,p.y-L.y*ED.H)/d.d0;
    if(L.type==='text')L.size=clamp(d.v0*r,.02,.6);
    else if(L.type==='shape'){L.w=clamp(d.v0*r,.01,1.5);L.h=clamp(d.h0*r,.01,1.5);}
    else L.w=clamp(d.v0*r,.03,1.5);}
  render(true);
});
const endDrag=()=>{const d=ED.drag;if(!d)return;ED.drag=null;ED.gx=ED.gy=false;
  if(d.moved){commit();if(d.mode==='bg')syncPhotoUI();else buildProps();}render(true);};
cv.addEventListener('pointerup',endDrag);cv.addEventListener('pointercancel',endDrag);

/* ---------- Thumbnail Maker page: tabs, my design, templates ---------- */
let thumbInit=false,curSec=0;
const OWN={img:null,url:null,tok:0};
function initThumb(){
  if(thumbInit)return;thumbInit=true;fillFmtSelects();
  loadGroup('en').then(()=>{try{renderTiles();renderOwn();}catch(e){}});
  document.querySelectorAll('.tab').forEach(t=>t.onclick=()=>{
    document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('sel',x===t));
    $('#tab_own').style.display=t.dataset.tab==='own'?'':'none';
    $('#tab_tpl').style.display=t.dataset.tab==='tpl'?'':'none';
    if(t.dataset.tab==='tpl')renderGrid();else renderOwn();
  });
  const sc=$('#secChips');
  SECS.forEach((s,i)=>{const c=document.createElement('div');c.className='chip'+(i===0?' sel':'');c.textContent=s.n;
    c.onclick=()=>{curSec=i;[...sc.children].forEach((x,j)=>x.classList.toggle('sel',j===i));renderGrid();};sc.appendChild(c);});
  $('#tplFmt').onchange=renderGrid;
  $('#tplCount').textContent=(SECS.length*40)+' templates · 40 per category';
  initOwn();renderOwn();
}
/* -- Make Your Own -- */
function initOwn(){
  const drop=$('#ownDrop'),fi=$('#ownFile');
  drop.onclick=()=>fi.click();
  fi.onchange=()=>{if(fi.files[0])setOwn(fi.files[0]);fi.value='';};
  ['dragenter','dragover'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.add('over');}));
  ['dragleave','drop'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.remove('over');}));
  drop.addEventListener('drop',ev=>{const f=ev.dataTransfer.files[0];if(f&&/^image\//.test(f.type))setOwn(f);});
  $('#ownRemove').onclick=()=>{OWN.img=null;$('#ownPrev').hidden=true;$('#ownDropTxt').hidden=false;$('#ownRemove').hidden=true;renderOwn();};
  const PH={en:['Your headline goes here','Full story inside'],es:['Tu titular va aquí','Historia completa'],ja:['ここに見出しを入力','詳細はこちら'],ur:['یہاں اپنی سرخی لکھیں','مکمل تفصیل ویڈیو میں']};
  $('#ownLang').onchange=()=>{const p=PH[$('#ownLang').value];$('#ownTitle').placeholder=p[0];$('#ownSub').placeholder=p[1];renderOwn();};
  $('#ownFmt').onchange=renderOwn;
  let t;['ownTitle','ownSub'].forEach(id=>$('#'+id).addEventListener('input',()=>{clearTimeout(t);t=setTimeout(renderOwn,250);}));
}
async function setOwn(f){
  try{const url=URL.createObjectURL(f);OWN.img=await loadImg(url);OWN.url=url;
    $('#ownPrev').src=url;$('#ownPrev').hidden=false;$('#ownDropTxt').hidden=true;$('#ownRemove').hidden=false;renderOwn();}
  catch(e){alert('Could not open this image.');}
}
function ownScene(i){
  const fk=$('#ownFmt').value,f=FORMATS[fk],lang=$('#ownLang').value,c=mkCtx(f.w,f.h,lang);
  const r=STARTERS[i].fn(c,{t:$('#ownTitle').value.trim(),s:$('#ownSub').value.trim()});
  const bg=OWN.img?{type:'img',img:OWN.img,zoom:1,tx:.5,ty:.5}:{type:'grad',c1:'#1e3a8a',c2:'#0f172a',ang:45};
  return{bg,layers:r.layers,fx:Object.assign({},FXDEF,r.fx)};
}
function renderOwn(){
  const g=$('#ownGrid');if(!g)return;
  const fk=$('#ownFmt').value,f=FORMATS[fk],lang=$('#ownLang').value,tok=++OWN.tok;
  g.classList.toggle('vert',f.h>f.w);g.innerHTML='';
  const cs=[];
  STARTERS.forEach((s,i)=>{
    const d=document.createElement('div');d.className='ttile';
    const cn=document.createElement('canvas');cn.width=300;cn.height=Math.round(300*f.h/f.w);cs.push(cn);
    const lb=document.createElement('div');lb.className='tl';lb.innerHTML=`<span>${esc(s.n)}</span><span>✏ Edit</span>`;
    d.appendChild(cn);d.appendChild(lb);d.onclick=()=>openEditor(ownScene(i),fk,lang);g.appendChild(d);
  });
  const draw=()=>{if(tok!==OWN.tok)return;cs.forEach((cn,i)=>{const sc=ownScene(i);renderScene(cn.getContext('2d'),cn.width,cn.height,sc);});};
  draw();
  const c=mkCtx(f.w,f.h,lang),T=$('#ownTitle').value+$('#ownSub').value+c.w.head+c.w.sub+c.w.brk;
  Promise.all([ensureFont(c.tf,T),ensureFont(c.sf,T),ensureFont('Archivo Black','A'),ensureFont('Bebas Neue','A')]).then(draw);
}
/* -- Templates -- */
function renderGrid(){
  const g=$('#tplGrid'),fk=$('#tplFmt').value,f=FORMATS[fk];g.innerHTML='';
  g.classList.toggle('vert',f.h>f.w);
  for(let i=0;i<40;i++){
    const d=document.createElement('div');d.className='ttile';
    const cn=document.createElement('canvas');cn.width=300;cn.height=Math.round(300*f.h/f.w);cn.dataset.i=i;
    const lb=document.createElement('div');lb.className='tl';lb.innerHTML=`<span>Template ${i+1}</span><span>✏ Edit</span>`;
    d.appendChild(cn);d.appendChild(lb);d.onclick=()=>openEditor(tplScene(curSec,i),fk,'en');g.appendChild(d);
  }
  renderTiles();
}
function renderTiles(){
  const cs=[...document.querySelectorAll('#tplGrid canvas')];let k=0;
  (function step(){const end=Math.min(cs.length,k+8);
    for(;k<end;k++){const cn=cs[k];renderScene(cn.getContext('2d'),cn.width,cn.height,tplScene(curSec,+cn.dataset.i));}
    if(k<cs.length)requestAnimationFrame(step);})();
}

/* ================= VIDEO BACKGROUND ================= */
state.vbg=null;let vbgList=null,vbgCat='All',vbgFolder='';
function vbgOpts(){
  if(!state.vbg)return null;
  const v=state.vbg;return{kind:v.kind,id:v.id,size:v.size/100,dim:v.dim/100,blur:v.blur};
}
function updVbgUI(){
  const v=state.vbg,on=!!v;
  $('#vbgName').textContent=on?v.name:'Off';
  $('#vbgOff').hidden=!on;$('#vbgOpts').hidden=!on;
  const pv=$('#vbgPrev');
  if(on){
    $('#vsv').textContent=v.size;$('#vdv').textContent=v.dim;$('#vbv').textContent=v.blur;
    $('#vbgSize').value=v.size;$('#vbgDim').value=v.dim;$('#vbgBlur').value=v.blur;
    const src=v.kind==='upload'?v.url:'/api/bgprev/'+v.id+'.mp4';
    if(pv.dataset.src!==src){pv.dataset.src=src;pv.src=src;pv.play().catch(()=>{});}
  }else{pv.removeAttribute('src');pv.dataset.src='';}
}
function setVbg(o){
  state.vbg=Object.assign({size:90,dim:15,blur:0},o);
  state.frame={mode:'video',color:state.frame.color||'#000000'};
  renderFrames();updVbgUI();
}
$('#vbgOff').onclick=()=>{state.vbg=null;state.frame={mode:'blur',color:state.frame.color||'#000000'};renderFrames();updVbgUI();};
$('#vbgSize').oninput=e=>{if(state.vbg){state.vbg.size=+e.target.value;$('#vsv').textContent=e.target.value;}};
$('#vbgDim').oninput=e=>{if(state.vbg){state.vbg.dim=+e.target.value;$('#vdv').textContent=e.target.value;}};
$('#vbgBlur').oninput=e=>{if(state.vbg){state.vbg.blur=+e.target.value;$('#vbv').textContent=e.target.value;}};
$('#vbgUp').onclick=()=>$('#vbgFile').click();
$('#vbgFile').onchange=e=>{
  const f=e.target.files[0];e.target.value='';if(!f)return;
  if(state.vbg&&state.vbg.url)URL.revokeObjectURL(state.vbg.url);
  setVbg({kind:'upload',id:'upload',name:f.name.length>26?f.name.slice(0,24)+'…':f.name,file:f,url:URL.createObjectURL(f)});
  $('#vmodal').style.display='none';
};
async function openVbg(){
  $('#vmodal').style.display='flex';
  if(!vbgList){
    $('#vgrid').innerHTML='<div class="msg" style="padding:20px">Loading…</div>';
    try{const r=await (await fetch('/api/bgtemplates')).json();vbgList=r.items;vbgFolder=r.folder;}catch(e){vbgList=[];}
    $('#vfoot').innerHTML='Hover a tile to preview it moving, click to use it. Want real footage? Put your own .mp4 / .mov files in this folder and reopen this window — they appear under <b>My videos</b>:<br><code>'+esc(vbgFolder)+'</code>';
  }
  renderVbg();
}
function renderVbg(){
  const cats=['All',...new Set(vbgList.map(x=>x.cat))];
  const cb=$('#vcats');cb.innerHTML='';
  cats.forEach(c=>{const d=document.createElement('div');d.className='chip'+(c===vbgCat?' sel':'');d.textContent=c;d.onclick=()=>{vbgCat=c;renderVbg();};cb.appendChild(d);});
  const g=$('#vgrid');g.innerHTML='';
  const up=document.createElement('div');up.className='vup';up.innerHTML='<div style="font-size:26px">⬆</div>Upload my own video<small>MP4 · MOV · WEBM</small>';
  up.onclick=()=>$('#vbgFile').click();g.appendChild(up);
  vbgList.filter(x=>vbgCat==='All'||x.cat===vbgCat).forEach(x=>{
    const t=document.createElement('div');t.className='vtile'+(state.vbg&&state.vbg.id===x.id?' sel':'');
    t.innerHTML=`<div class="vth"><img loading="lazy" alt="" src="/api/bgprev/${x.id}.jpg"></div><div class="vn"><span>${esc(x.name)}</span><span>${esc(x.cat)}</span></div>`;
    const th=t.querySelector('.vth');let vid=null;
    t.onmouseenter=()=>{if(vid)return;vid=document.createElement('video');vid.muted=true;vid.loop=true;vid.autoplay=true;vid.playsInline=true;vid.src='/api/bgprev/'+x.id+'.mp4';th.appendChild(vid);vid.play().catch(()=>{});};
    t.onmouseleave=()=>{if(vid){vid.remove();vid=null;}};
    t.onclick=()=>{setVbg({kind:x.kind,id:x.id,name:x.name});$('#vmodal').style.display='none';};
    g.appendChild(t);
  });
}
$('#vbgBrowse').onclick=openVbg;
$('#vclose').onclick=()=>{$('#vmodal').style.display='none';};
$('#vmodal').addEventListener('pointerdown',e=>{if(e.target.id==='vmodal')$('#vmodal').style.display='none';});
document.addEventListener('keydown',e=>{if(e.key==='Escape')$('#vmodal').style.display='none';});

showView('home');
</script></body></html>
"""

if __name__ == "__main__":
    url = f"http://127.0.0.1:{PORT}"
    print(f"\n  SLIDORA  -  Developed by Muhammad Sami\n  Open:  {url}\n  Admin: {url}/admin\n", flush=True)
    if HOST == "127.0.0.1" and not os.environ.get("SLIDORA_NO_BROWSER"):
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    try:
        from waitress import serve
    except ImportError:
        app.run(host=HOST, port=PORT, threaded=True, debug=False)
    else:
        serve(app, host=HOST, port=PORT, threads=8, max_request_body_size=1024 * 1024 * 1024)
