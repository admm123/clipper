"""Captions and on-screen text, rendered by libass in the same ffmpeg pass as the layout.

Everything is written to one .ass subtitle file in a 1080x1920 coordinate space (libass
scales it to the preview size). Captions show 2-4 words at a time with the spoken word
highlighted; text overlays are free-positioned labels with optional start/end times."""

from __future__ import annotations

import re
from pathlib import Path

FONTS_DIR = Path(__file__).parent / "fonts"
PLAY_W, PLAY_H = 1080, 1920

# Caption style presets. Colours are #RRGGBB; size is in pixels at 1080 px width.
CAPTION_STYLES: dict[str, dict] = {
    "bold": {"label": "Bold (Anton, yellow word)", "font": "Anton", "size": 120, "color": "#FFFFFF",
             "highlight": "#FFE14D", "outline": "#000000", "outline_w": 7, "shadow": 2,
             "upper": True, "max_words": 3, "max_chars": 18, "box": False},
    "clean": {"label": "Clean (Poppins, green word)", "font": "Poppins ExtraBold", "size": 86,
              "color": "#FFFFFF", "highlight": "#4ADE80", "outline": "#000000", "outline_w": 6, "shadow": 0,
              "upper": False, "max_words": 4, "max_chars": 22, "box": False},
    "boxed": {"label": "Boxed (white on dark box)", "font": "Poppins ExtraBold", "size": 80,
              "color": "#FFFFFF", "highlight": "#FACC15", "outline": "#000000", "outline_w": 14, "shadow": 0,
              "upper": False, "max_words": 4, "max_chars": 24, "box": True, "box_color": "#000000B0"},
    "tall": {"label": "Tall (Bebas Neue, cyan word)", "font": "Bebas Neue", "size": 146, "color": "#FFFFFF",
             "highlight": "#22D3EE", "outline": "#000000", "outline_w": 6, "shadow": 3,
             "upper": True, "max_words": 3, "max_chars": 16, "box": False},
}
TEXT_FONTS = ["Anton", "Poppins ExtraBold", "Bebas Neue"]


def _ass_color(hex_rgb: str, alpha: int | None = None) -> str:
    """#RRGGBB or #RRGGBBAA (AA = opacity) -> &HAABBGGRR (ASS alpha is transparency)."""
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    if alpha is None:
        alpha = 255 - int(h[6:8], 16) if len(h) >= 8 else 0
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def _ts(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _esc(text: str) -> str:
    return text.replace("\\", "＼").replace("{", "(").replace("}", ")").replace("\n", "\\N")


# ---- words -----------------------------------------------------------------
def words_from_transcript(transcript: dict, start: float, end: float) -> list[dict]:
    """Fast-pass words inside [start, end] (VOD times)."""
    out = []
    for s in transcript.get("segments", []):
        if s["end"] < start or s["start"] > end:
            continue
        for w in s.get("words", []):
            if w["end"] > start and w["start"] < end and w["word"].strip():
                out.append({"start": w["start"], "end": w["end"], "word": w["word"].strip()})
    return out


def group_words(words: list[dict], max_words: int, max_chars: int, max_gap: float = 0.6) -> list[list[dict]]:
    groups: list[list[dict]] = []
    cur: list[dict] = []
    for w in words:
        if cur:
            text_len = sum(len(x["word"]) + 1 for x in cur) + len(w["word"])
            gap = w["start"] - cur[-1]["end"]
            ends_sentence = bool(re.search(r"[.!?…]$", cur[-1]["word"]))
            if len(cur) >= max_words or text_len > max_chars or gap > max_gap or ends_sentence:
                groups.append(cur)
                cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    return groups


# ---- ASS ----------------------------------------------------------------------
def build_ass(words: list[dict], clip_start: float, clip_end: float, *, style: str | None,
              position: float = 0.62, texts: list[dict] | None = None) -> str:
    """ASS document for one clip. `words` use VOD times; output times are clip-relative."""
    dur = clip_end - clip_start
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {PLAY_W}", f"PlayResY: {PLAY_H}",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
    ]
    st = CAPTION_STYLES.get(style or "")
    if st:
        back = _ass_color(st.get("box_color", "#00000080"))
        border_style = 3 if st["box"] else 1
        outline_col = _ass_color(st.get("box_color", "#000000B0")) if st["box"] else _ass_color(st["outline"])
        lines.append(
            f"Style: Caption,{st['font']},{st['size']},{_ass_color(st['color'])},{_ass_color(st['color'])},"
            f"{outline_col},{back},0,0,0,0,100,100,0,0,{border_style},{st['outline_w']},{st['shadow']},"
            f"5,60,60,60,1")
    lines.append(f"Style: Text,Anton,80,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,6,0,5,40,40,40,1")
    lines.append(f"Style: TextBox,Anton,80,&H00FFFFFF,&H00FFFFFF,&HB0000000,&HB0000000,0,0,0,0,100,100,0,0,3,18,0,5,40,40,40,1")
    lines += ["", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]

    if st and words:
        y = int(min(0.92, max(0.08, position)) * PLAY_H)
        hl = _ass_color(st["highlight"])
        base = _ass_color(st["color"])
        for g in group_words(words, st["max_words"], st["max_chars"]):
            g_end = g[-1]["end"] + 0.15
            for i, w in enumerate(g):
                a = (g[0]["start"] if i == 0 else w["start"]) - clip_start
                b = (g[i + 1]["start"] if i + 1 < len(g) else g_end) - clip_start
                if b <= 0 or a >= dur:
                    continue
                parts = []
                for j, x in enumerate(g):
                    word = x["word"].upper() if st["upper"] else x["word"]
                    word = _esc(word)
                    if j == i:
                        parts.append(f"{{\\c{hl}\\fscx108\\fscy108}}{word}{{\\c{base}\\fscx100\\fscy100}}")
                    else:
                        parts.append(word)
                lines.append(f"Dialogue: 1,{_ts(a)},{_ts(min(b, dur))},Caption,,0,0,0,,"
                             f"{{\\an5\\pos({PLAY_W // 2},{y})}}" + " ".join(parts))

    for t in texts or []:
        text = str(t.get("text") or "").strip()
        if not text:
            continue
        a = float(t.get("start") or 0)
        b = float(t["end"]) if t.get("end") not in (None, "") else dur
        if b <= a:
            continue
        x = int(float(t.get("x", 0.5)) * PLAY_W)
        y = int(float(t.get("y", 0.15)) * PLAY_H)
        size = int(t.get("size") or 80)
        font = t.get("font") if t.get("font") in TEXT_FONTS else "Anton"
        color = _ass_color(t.get("color") or "#FFFFFF")
        boxed = t.get("style") == "box"
        tags = f"\\an5\\pos({x},{y})\\fn{font}\\fs{size}\\c{color}"
        if boxed:
            tags += f"\\3c{_ass_color(t.get('box_color') or '#000000B0')}"
        elif t.get("style") == "plain":
            tags += "\\bord0\\shad0"
        lines.append(f"Dialogue: 2,{_ts(a)},{_ts(min(b, dur))},{'TextBox' if boxed else 'Text'},,0,0,0,,"
                     f"{{{tags}}}{_esc(text)}")
    return "\n".join(lines) + "\n"
