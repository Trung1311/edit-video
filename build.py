#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build.py - Dựng khung video thuyết trình nhóm từ config.json.

    python build.py              # render out.mp4
    python build.py --preview    # chỉ xuất ảnh tĩnh từng cảnh vào preview/ (để duyệt bố cục)

Cần: Python 3.9+, Pillow, ffmpeg + ffprobe trong PATH.
Tuỳ chọn: opencv-python-headless (tự tìm mặt để crop clip quay dọc / ảnh chân dung).

Script này KHÔNG viết, dịch hay sửa chữ: mọi chữ trên màn hình lấy nguyên văn từ config.json.
Không nhận dạng giọng nói, không phụ đề tự động, không TTS.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import wave
from dataclasses import dataclass, field
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps
except ImportError:
    sys.exit("Thiếu thư viện Pillow. Cài bằng:  pip install pillow")

try:  # tuỳ chọn: tìm mặt (OpenCV 4.x có sẵn bộ Haar cascade)
    import cv2  # type: ignore
    import numpy as np  # type: ignore
    if not hasattr(cv2, "CascadeClassifier"):
        cv2 = None
except Exception:
    cv2 = None
    np = None

ROOT = Path(__file__).resolve().parent
BUILD = ROOT / "build"
FONTS = ROOT / "fonts"
CODE_VERSION = hashlib.sha1(Path(__file__).read_bytes()).hexdigest()[:10]  # đổi code -> vẽ lại
SS = 2  # vẽ ở 2x rồi thu nhỏ cho mịn

FONT_FILES = {400: "NotoSansJP-Regular.ttf", 700: "NotoSansJP-Bold.ttf", 900: "NotoSansJP-Black.ttf"}

# Màu nền / chữ (không phải chữ hiển thị nên để trong code)
BG1 = (12, 20, 34)
BG2 = (24, 38, 62)
INK = (22, 30, 46)
MUTED = (104, 116, 134)
CARD = (255, 255, 255)
SOFT = (238, 242, 247)
GRAY_BAR = (203, 211, 222)
PH_ON_LIGHT = (214, 110, 0)
PH_ON_DARK = (255, 196, 64)
WHITE = (255, 255, 255)


class BuildError(Exception):
    pass


# =============================================================================
# Tiện ích chung
# =============================================================================

def log(msg: str = "") -> None:
    print(msg, flush=True)


def clamp(v, lo=0.0, hi=1.0):
    return max(lo, min(hi, v))


def ease_out_cubic(p):
    p = clamp(p)
    return 1 - (1 - p) ** 3


def ease_in_out(p):
    p = clamp(p)
    return 3 * p * p - 2 * p * p * p


def hex2rgb(h, default=(80, 80, 80)):
    try:
        h = str(h).lstrip("#")
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return default


def mix(c1, c2, t):
    return tuple(int(round(a + (b - a) * t)) for a, b in zip(c1, c2))


def with_alpha(c, a):
    return (c[0], c[1], c[2], int(clamp(a) * 255))


def sha(*parts) -> str:
    h = hashlib.sha1()
    for p in parts:
        if isinstance(p, (bytes, bytearray)):
            h.update(p)
        else:
            h.update(json.dumps(p, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8"))
    return h.hexdigest()[:16]


def file_sig(p: Path):
    try:
        st = p.stat()
        return [str(p), st.st_size, int(st.st_mtime)]
    except FileNotFoundError:
        return [str(p), None]


def fmt_time(sec: float) -> str:
    sec = max(0.0, sec)
    m = int(sec // 60)
    return f"{m}:{sec - m * 60:04.1f}"


def run(cmd, what="ffmpeg"):
    cmd = [str(c) for c in cmd]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=ROOT)
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace")[-4000:]
        raise BuildError(f"{what} lỗi (mã {p.returncode}).\nLệnh: {' '.join(cmd)[:1500]}\n---\n{err}")
    return p


def check_tools():
    for t in ("ffmpeg", "ffprobe"):
        if shutil.which(t) is None:
            raise BuildError(f"Không tìm thấy '{t}'. Hãy cài ffmpeg và thêm vào PATH (xem README.md).")


def resolve_media(rel: str, exts) -> Path | None:
    """Tìm file; nếu không có đúng đuôi thì thử các đuôi khác cùng tên (vd .mov của iPhone)."""
    if not rel:
        return None
    p = (ROOT / rel)
    if p.exists():
        return p
    for e in exts:
        q = p.with_suffix(e)
        if q.exists():
            return q
    return None


VIDEO_EXTS = [".mp4", ".MP4", ".mov", ".MOV", ".m4v", ".mkv", ".webm", ".avi"]
PHOTO_EXTS = [".jpg", ".jpeg", ".JPG", ".JPEG", ".png", ".PNG", ".webp", ".heic"]


class Cache:
    def __init__(self, path: Path):
        self.path = path
        try:
            self.data = json.loads(path.read_text("utf-8"))
        except Exception:
            self.data = {}

    def get(self, k):
        return self.data.get(k)

    def set(self, k, v):
        self.data[k] = v
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), "utf-8")


# =============================================================================
# Hình học + báo cáo kiểm tra
# =============================================================================

@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def r(self):
        return self.x + self.w

    @property
    def b(self):
        return self.y + self.h

    def offset(self, dx, dy):
        return Rect(self.x + dx, self.y + dy, self.w, self.h)

    def inset(self, dx, dy=None):
        dy = dx if dy is None else dy
        return Rect(self.x + dx, self.y + dy, self.w - 2 * dx, self.h - 2 * dy)

    def intersects(self, o: "Rect") -> bool:
        return self.x < o.r and o.x < self.r and self.y < o.b and o.y < self.b

    def contains(self, o: "Rect", tol=0.5) -> bool:
        return (o.x >= self.x - tol and o.y >= self.y - tol and o.r <= self.r + tol and o.b <= self.b + tol)

    def t(self):
        return [round(self.x), round(self.y), round(self.w), round(self.h)]


class Report:
    def __init__(self):
        self.elements = []   # (seg, name, rect)
        self.texts = []      # dict
        self.empty = []      # đường dẫn trường trống
        self._empty_set = set()
        self.warnings = []
        self.charts = []     # kiểm tra tỉ lệ biểu đồ

    def warn(self, msg):
        if msg not in self.warnings:
            self.warnings.append(msg)

    def mark_empty(self, path):
        if path and path not in self._empty_set:
            self._empty_set.add(path)
            self.empty.append(path)


REPORT = Report()
CFG: dict = {}
PH = "【điền】"


def req(value, path, record=True):
    """Trả về chữ nguyên văn từ config, hoặc placeholder nếu trống."""
    s = "" if value is None else str(value)
    if s.strip() == "":
        if record:
            REPORT.mark_empty(path)
        return PH
    return s


def opt(value):
    s = "" if value is None else str(value)
    return s if s.strip() else ""


# =============================================================================
# Font + xuống dòng (hỗ trợ tiếng Nhật + tiếng Việt)
# =============================================================================

def ensure_fonts():
    FONTS.mkdir(exist_ok=True)
    missing = {w: f for w, f in FONT_FILES.items() if not (FONTS / f).exists()}
    if not missing:
        return
    log("• Tải font Noto Sans JP về thư mục fonts/ ...")
    url = "https://fonts.googleapis.com/css2?family=Noto+Sans+JP:wght@" + ";".join(str(w) for w in sorted(FONT_FILES))
    req_ = urllib.request.Request(url, headers={"User-Agent": "curl/8.0"})
    css = urllib.request.urlopen(req_, timeout=60).read().decode("utf-8")
    blocks = re.findall(r"font-weight:\s*(\d+);\s*src:\s*url\((https://[^)]+)\)", css)
    got = {int(w): u for w, u in blocks}
    for w, fname in missing.items():
        if w not in got:
            raise BuildError(f"Không tải được font weight {w}. Tải thủ công Noto Sans JP và đặt vào fonts/{fname}")
        data = urllib.request.urlopen(got[w], timeout=120).read()
        (FONTS / fname).write_bytes(data)
        log(f"  ✓ fonts/{fname}")


_font_cache = {}


def get_font(weight: int, px: float):
    w = 900 if weight >= 800 else (700 if weight >= 600 else 400)
    size = max(4, int(round(px * SS)))
    key = (w, size)
    f = _font_cache.get(key)
    if f is None:
        f = ImageFont.truetype(str(FONTS / FONT_FILES[w]), size)
        _font_cache[key] = f
    return f


CJK_RE = re.compile(r"[⺀-鿿豈-﫿＀-￯　-〿]")
NO_START = set("、。，．・：；？！ー」』）］｝〕〉》】ゝゞ々ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ,.;:!?)]}%")
NO_END = set("「『（［｛〔〈《【([{")


def tokenize(s: str):
    toks, buf = [], ""
    for ch in s:
        if CJK_RE.match(ch):
            if buf:
                toks.append(buf)
                buf = ""
            toks.append(ch)
        elif ch == " ":
            buf += ch
            toks.append(buf)
            buf = ""
        else:
            buf += ch
    if buf:
        toks.append(buf)
    return toks


def wrap_lines(s: str, f, max_w: float):
    lines = []
    for para in s.split("\n"):
        cur = ""
        for tok in tokenize(para):
            cand = cur + tok
            if f.getlength(cand.rstrip()) <= max_w:
                cur = cand
                continue
            if not cur.strip():
                # token dài hơn cả dòng: cắt theo ký tự
                for ch in tok:
                    if f.getlength((cur + ch).rstrip()) <= max_w or not cur:
                        cur += ch
                    else:
                        lines.append(cur.rstrip())
                        cur = ch
                continue
            c = cur.rstrip()
            if tok[0] in NO_START and len(c) > 1:      # kinsoku: không mở dòng bằng dấu đóng
                lines.append(c[:-1].rstrip())
                cur = c[-1] + tok
            elif c and c[-1] in NO_END and len(c) > 1:  # không kết dòng bằng dấu mở
                lines.append(c[:-1].rstrip())
                cur = c[-1] + tok
            else:
                lines.append(c)
                cur = tok.lstrip()
        lines.append(cur.rstrip())
    return lines


_fit_cache = {}


def fit_text(s, box_w, box_h, size, min_size, weight, max_lines, line_h):
    key = (s, round(box_w, 1), round(box_h, 1), size, min_size, weight, max_lines, line_h)
    if key in _fit_cache:
        return _fit_cache[key]

    def ok(sz):
        f = get_font(weight, sz)
        lines = wrap_lines(s, f, box_w * SS)
        if max_lines and len(lines) > max_lines:
            return False, lines
        if len(lines) * sz * line_h > box_h + 0.5:
            return False, lines
        if lines and max(f.getlength(ln) for ln in lines) > box_w * SS + 1:
            return False, lines
        return True, lines

    size, min_size = int(size), int(min(min_size, size))
    good, lines = ok(size)
    if good:
        res = (size, lines, True)
    else:
        g_min, l_min = ok(min_size)
        if not g_min:
            res = (min_size, l_min, False)
        else:
            lo, hi = min_size, size
            while hi - lo > 1:
                mid = (lo + hi) // 2
                if ok(mid)[0]:
                    lo = mid
                else:
                    hi = mid
            res = (lo, ok(lo)[1], True)
    _fit_cache[key] = res
    return res


@dataclass
class TextResult:
    size: int
    lines: list
    rect: Rect
    width: float


# =============================================================================
# Canvas vẽ (Pillow, 2x supersampling)
# =============================================================================

def draw_person(d: ImageDraw.ImageDraw, r: Rect, color):
    w = r.w
    d.ellipse([(r.x + w * 0.25) * SS, r.y * SS, (r.x + w * 0.75) * SS - 1, (r.y + w * 0.5) * SS - 1], fill=color)
    d.rounded_rectangle([r.x * SS, (r.y + w * 0.58) * SS, r.r * SS - 1, r.b * SS - 1], radius=w * 0.5 * SS,
                        fill=color, corners=(True, True, False, False))


class Canvas:
    def __init__(self, w, h, bg=CARD, origin=(0, 0), seg="", record=True, parent: Rect | None = None):
        self.w, self.h = int(w), int(h)
        self.img = Image.new("RGB", (self.w * SS, self.h * SS), bg)
        self.d = ImageDraw.Draw(self.img, "RGBA")
        self.ox, self.oy = origin
        self.seg = seg
        self.record = record
        self.bounds = Rect(0, 0, self.w, self.h)

    # --- toạ độ
    def _b(self, r: Rect):
        return [r.x * SS, r.y * SS, r.r * SS - 1, r.b * SS - 1]

    def abs(self, r: Rect) -> Rect:
        return r.offset(self.ox, self.oy)

    def register(self, name, r: Rect):
        if self.record:
            REPORT.elements.append((self.seg, name, self.abs(r)))

    # --- hình
    def rect(self, r: Rect, fill):
        self.d.rectangle(self._b(r), fill=fill)

    def rrect(self, r: Rect, radius, fill=None, outline=None, width=0, corners=None):
        radius = max(0, min(radius, r.w / 2, r.h / 2))
        kw = {}
        if corners is not None:
            kw["corners"] = corners
        self.d.rounded_rectangle(self._b(r), radius=radius * SS, fill=fill, outline=outline,
                                 width=int(round(width * SS)), **kw)

    def ellipse(self, r: Rect, fill=None, outline=None, width=0):
        self.d.ellipse(self._b(r), fill=fill, outline=outline, width=int(round(width * SS)))

    def shadow(self, r: Rect, radius, blur=22, alpha=120, dy=10):
        pad = int(blur * 3)
        reg = Rect(r.x - pad, r.y - pad + dy, r.w + 2 * pad, r.h + 2 * pad)
        m = Image.new("L", (int(reg.w * SS), int(reg.h * SS)), 0)
        ImageDraw.Draw(m).rounded_rectangle([pad * SS, pad * SS, (pad + r.w) * SS, (pad + r.h) * SS],
                                            radius=radius * SS, fill=alpha)
        m = m.filter(ImageFilter.GaussianBlur(blur * SS / 2))
        self.img.paste((0, 0, 0), (int(reg.x * SS), int(reg.y * SS)), m)

    def person(self, r: Rect, color):
        """Hình người đơn giản (đầu + thân) trong khung r."""
        draw_person(self.d, r, color)

    def bust(self, r: Rect, color):
        """Bóng người (đầu + vai) cho ô giữ chỗ."""
        cx = r.x + r.w / 2
        hr = min(r.w, r.h) * 0.17
        self.ellipse(Rect(cx - hr, r.y + r.h * 0.18, 2 * hr, 2 * hr * 1.12), fill=color)
        sw = min(r.w * 0.78, hr * 5.2)
        top = r.y + r.h * 0.18 + 2 * hr * 1.12 + hr * 0.25
        self.rrect(Rect(cx - sw / 2, top, sw, r.b - top + sw * 0.3), sw * 0.42, fill=color,
                   corners=(True, True, False, False))

    # --- chữ
    def text(self, s, box: Rect, size, weight=700, color=INK, min_size=None, align="left",
             valign="top", max_lines=None, line_h=1.3, name="chữ", fit_with=None, on_dark=False,
             parent: Rect | None = None) -> TextResult:
        s = "" if s is None else str(s)
        min_size = min_size or max(12, int(size * 0.5))
        sz, lines, good = fit_text(fit_with if fit_with is not None else s, box.w, box.h, size, min_size,
                                   weight, max_lines, line_h)
        f = get_font(weight, sz)
        if fit_with is not None:
            lines = wrap_lines(s, f, box.w * SS)
        if PH in s:
            color = PH_ON_DARK if on_dark else PH_ON_LIGHT
        lh = sz * line_h
        block_h = len(lines) * lh
        if valign == "middle":
            top = box.y + (box.h - block_h) / 2
        elif valign == "bottom":
            top = box.b - block_h
        else:
            top = box.y
        maxw = 0.0
        ink = None
        for i, line in enumerate(lines):
            lw = f.getlength(line) / SS
            maxw = max(maxw, lw)
            if align == "center":
                x = box.x + (box.w - lw) / 2
            elif align == "right":
                x = box.r - lw
            else:
                x = box.x
            y = top + i * lh + lh / 2 + 0.38 * sz
            if len(color) == 4 and color[3] < 255:
                # Pillow không trộn alpha cho chữ trên ảnh RGB -> vẽ qua mặt nạ
                m = Image.new("L", self.img.size, 0)
                ImageDraw.Draw(m).text((x * SS, y * SS), line, font=f, fill=color[3], anchor="ls")
                self.img.paste(color[:3], (0, 0), m)
            else:
                self.d.text((x * SS, y * SS), line, font=f, fill=color[:3], anchor="ls")
            if line.strip():
                l, t, r_, b = f.getbbox(line, anchor="ls")
                ir = Rect(x + l / SS, y + t / SS, (r_ - l) / SS, (b - t) / SS)
                ink = ir if ink is None else Rect(min(ink.x, ir.x), min(ink.y, ir.y),
                                                  max(ink.r, ir.r) - min(ink.x, ir.x),
                                                  max(ink.b, ir.b) - min(ink.y, ir.y))
        if self.record:
            par = parent or self.bounds
            tol_v = 0.16 * sz  # dấu tiếng Việt chồng cao
            in_box = ink is None or Rect(box.x - 2, box.y - tol_v, box.w + 4, box.h + 2 * tol_v).contains(ink)
            in_parent = ink is None or par.contains(ink, tol=0.5)
            REPORT.texts.append(dict(seg=self.seg, name=name, text=s, box=self.abs(box),
                                     ink=self.abs(ink) if ink else None, fits=bool(good and in_box and in_parent),
                                     size=sz, reason=("" if good else "chữ quá dài so với khung") or
                                     ("" if in_box else "chữ lòi ra ngoài khung") or
                                     ("" if in_parent else "chữ tràn ra ngoài thẻ")))
        return TextResult(sz, lines, Rect(box.x, top, box.w, block_h), maxw)

    def measure(self, s, w, h, size, weight=700, min_size=None, max_lines=None, line_h=1.3):
        """Chiều cao khối chữ sau khi tự co/xuống dòng (không vẽ)."""
        min_size = min_size or max(12, int(size * 0.5))
        sz, lines, _ = fit_text(str(s), w, h, size, min_size, weight, max_lines, line_h)
        return len(lines) * sz * line_h

    # --- ảnh
    def paste_image(self, im: Image.Image, r: Rect, radius=0, fit="cover", focus=(0.5, 0.42), bg=SOFT):
        W, H = int(round(r.w * SS)), int(round(r.h * SS))
        if fit == "contain":
            im2 = ImageOps.contain(im, (W, H), Image.LANCZOS)
            tile = Image.new("RGB", (W, H), bg)
            tile.paste(im2, ((W - im2.width) // 2, (H - im2.height) // 2))
        else:
            tile = cover_crop(im, W, H, focus)
        m = Image.new("L", (W, H), 0)
        ImageDraw.Draw(m).rounded_rectangle([0, 0, W - 1, H - 1], radius=radius * SS, fill=255)
        self.img.paste(tile.convert("RGB"), (int(round(r.x * SS)), int(round(r.y * SS))), m)

    def photo_placeholder(self, r: Rect, label: str, radius=18, name="ô ảnh"):
        self.rrect(r, radius, fill=(226, 231, 238), outline=(168, 178, 192), width=3)
        self.bust(Rect(r.x + r.w * 0.2, r.y + r.h * 0.06, r.w * 0.6, r.h * 0.62), (196, 204, 216))
        self.text(label, Rect(r.x + 16, r.y + r.h * 0.70, r.w - 32, r.h * 0.26), 24, weight=700,
                  color=(92, 104, 122), min_size=12, align="center", valign="middle", max_lines=3,
                  name=name)

    # --- xuất
    def finish(self, round_rect: Rect | None = None, radius=0, hole: Rect | None = None, hole_radius=0,
               opacity=1.0) -> Image.Image:
        size = self.img.size
        if round_rect is not None:
            a = Image.new("L", size, 0)
            ImageDraw.Draw(a).rounded_rectangle(self._b(round_rect), radius=radius * SS, fill=255)
        else:
            a = Image.new("L", size, 255)
        if hole is not None:
            ImageDraw.Draw(a).rounded_rectangle(self._b(hole), radius=hole_radius * SS, fill=0)
        if opacity < 0.999:
            a = a.point(lambda v: int(v * clamp(opacity)))
        im = self.img.convert("RGBA")
        im.putalpha(a)
        im = im.convert("RGBa").resize((self.w, self.h), Image.LANCZOS).convert("RGBA")
        return im


def cover_crop(im: Image.Image, W, H, focus=(0.5, 0.42)):
    iw, ih = im.size
    s = max(W / iw, H / ih)
    nw, nh = max(W, int(math.ceil(iw * s))), max(H, int(math.ceil(ih * s)))
    im2 = im.resize((nw, nh), Image.LANCZOS)
    fx, fy = focus
    x0 = int(clamp(fx * nw - W / 2, 0, nw - W))
    y0 = int(clamp(fy * nh - H * 0.40, 0, nh - H))
    return im2.crop((x0, y0, x0 + W, y0 + H))


def gradient_bg(w, h, c1=BG1, c2=BG2, glow=None):
    g = Image.linear_gradient("L").resize((w, h))
    im = Image.composite(Image.new("RGB", (w, h), c2), Image.new("RGB", (w, h), c1), g)
    if glow is not None:
        m = Image.new("L", (w, h), 0)
        ImageDraw.Draw(m).ellipse([int(w * 0.55), int(-h * 0.55), int(w * 1.25), int(h * 0.45)], fill=46)
        m = m.filter(ImageFilter.GaussianBlur(w // 12))
        im.paste(glow, (0, 0), m)
    return im


# =============================================================================
# Ảnh + tìm mặt
# =============================================================================

FACE_CACHE: Cache | None = None


def load_photo(rel: str):
    p = resolve_media(rel, PHOTO_EXTS)
    if p is None:
        return None, None
    try:
        im = Image.open(p)
        im = ImageOps.exif_transpose(im).convert("RGB")
        return im, p
    except Exception as e:
        REPORT.warn(f"Không mở được ảnh {rel}: {e}")
        return None, None


def detect_faces_np(arr_rgb, group=False):
    if cv2 is None:
        return None
    gray = cv2.cvtColor(arr_rgb, cv2.COLOR_RGB2GRAY)
    casc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    h, w = gray.shape
    faces = casc.detectMultiScale(gray, 1.1, 6, minSize=(max(24, w // 20), max(24, w // 20)))
    if len(faces) == 0:
        return None
    if group:
        x0 = min(f[0] for f in faces)
        y0 = min(f[1] for f in faces)
        x1 = max(f[0] + f[2] for f in faces)
        y1 = max(f[1] + f[3] for f in faces)
        return ((x0 + x1) / 2 / w, (y0 + y1) / 2 / h)
    x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
    return ((x + fw / 2) / w, (y + fh / 2) / h)


def photo_focus(im: Image.Image, key: str):
    k = "photo|" + key
    c = FACE_CACHE.get(k) if FACE_CACHE else None
    if c is not None:
        return tuple(c)
    foc = (0.5, 0.38)
    if cv2 is not None:
        small = ImageOps.contain(im, (640, 640))
        r = detect_faces_np(np.array(small))
        if r:
            foc = r
    if FACE_CACHE:
        FACE_CACHE.set(k, list(foc))
    return foc


def video_focus(path: Path, dur: float, group: bool):
    sig = file_sig(path)
    k = "video|" + json.dumps(sig) + ("|g" if group else "")
    c = FACE_CACHE.get(k) if FACE_CACHE else None
    if c is not None:
        return tuple(c) if c else None
    res = None
    if cv2 is not None:
        pts = []
        with tempfile.TemporaryDirectory() as td:
            for i in range(8):
                t = dur * (i + 0.5) / 8
                out = Path(td) / f"f{i}.png"
                try:
                    run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
                         "-vf", "scale=640:-2", out])
                    arr = np.array(Image.open(out).convert("RGB"))
                    r = detect_faces_np(arr, group=group)
                    if r:
                        pts.append(r)
                except BuildError:
                    pass
        if pts:
            xs = sorted(p[0] for p in pts)
            ys = sorted(p[1] for p in pts)
            res = (xs[len(xs) // 2], ys[len(ys) // 2])
    if FACE_CACHE:
        FACE_CACHE.set(k, list(res) if res else [])
    return res


# =============================================================================
# Video: probe, giữ chỗ, crop
# =============================================================================

def probe(path: Path):
    p = run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path], "ffprobe")
    j = json.loads(p.stdout.decode("utf-8", "replace"))
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in j.get("streams", []) if s.get("codec_type") == "audio"), None)
    if v is None:
        raise BuildError(f"{path}: file không có hình.")
    w, h = int(v["width"]), int(v["height"])
    sar = v.get("sample_aspect_ratio") or "1:1"
    try:
        sn, sd = (int(x) for x in sar.split(":"))
        sarf = sn / sd if sn > 0 and sd > 0 else 1.0
    except Exception:
        sarf = 1.0
    rot = 0
    for sdl in v.get("side_data_list") or []:
        if "rotation" in sdl:
            try:
                rot = int(float(sdl["rotation"]))
            except Exception:
                pass
    if "rotate" in (v.get("tags") or {}):
        try:
            rot = int(v["tags"]["rotate"])
        except Exception:
            pass
    dw, dh = w * sarf, h
    if abs(rot) % 180 == 90:
        dw, dh = dh, dw
    dur = 0.0
    for cand in (j.get("format", {}).get("duration"), v.get("duration")):
        try:
            dur = float(cand)
            if dur > 0:
                break
        except Exception:
            pass
    if dur <= 0:
        raise BuildError(f"{path}: không đọc được độ dài clip.")
    return dict(w=dw, h=dh, dur=dur, has_audio=a is not None)


def make_placeholder(name: str, seconds: float) -> Path:
    W, H, fps = CFG["video"]["width"], CFG["video"]["height"], CFG["video"]["fps"]
    label = f'{CFG["labels"].get("missing_video", "CHÈN VIDEO:")} {name}'
    key = sha(label, seconds, W, H, fps, "ph1")
    out = BUILD / "placeholders" / f"{Path(name).stem}_{key}.mp4"
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    c = Canvas(W, H, bg=(128, 128, 128), record=False)
    c.bust(Rect(W * 0.32, H * 0.20, W * 0.36, H * 0.80), (104, 104, 104))
    c.text(label, Rect(W * 0.2, H * 0.06, W * 0.6, 90), 64, weight=900, color=WHITE, min_size=30,
           align="center", valign="middle", max_lines=1)
    png = out.with_suffix(".png")
    c.finish().convert("RGB").save(png)
    base = ["ffmpeg", "-v", "error", "-y", "-loop", "1", "-framerate", fps, "-i", png,
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{seconds:.3f}"]
    tail = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-tune", "stillimage",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "64k", "-shortest", out]
    timer = ("drawtext=fontfile=fonts/NotoSansJP-Bold.ttf:text='%{pts\\:hms}':fontsize=60:"
             "fontcolor=white:box=1:boxcolor=black@0.35:boxborderw=14:x=(w-tw)/2:y=h*0.80")
    try:
        run(base + ["-vf", timer + ",format=yuv420p"] + tail)
    except BuildError:
        run(base + ["-vf", "format=yuv420p"] + tail)
    png.unlink(missing_ok=True)
    return out


def crop_params(info, box: Rect, focus, zoom=1.0, group=False):
    W, H = int(box.w), int(box.h)
    s = max(W / info["w"], H / info["h"]) * max(1.0, float(zoom or 1.0))
    sw = int(math.ceil(info["w"] * s / 2) * 2)
    sh = int(math.ceil(info["h"] * s / 2) * 2)
    sw, sh = max(sw, W), max(sh, H)
    fx, fy = focus
    x = int(clamp(round(fx * sw - W / 2), 0, sw - W))
    face_pos = 0.45 if group else 0.38  # vị trí mặt trong khung (tính từ trên xuống)
    y = int(clamp(round(fy * sh - H * face_pos), 0, sh - H))
    return dict(sw=sw, sh=sh, x=x, y=y, w=W, h=H)


def crop_filter(cp):
    return f"scale={cp['sw']}:{cp['sh']}:flags=lanczos,setsar=1,crop={cp['w']}:{cp['h']}:{cp['x']}:{cp['y']}"


# =============================================================================
# Bố cục
# =============================================================================

@dataclass
class Layout:
    W: int
    H: int
    top: Rect
    speaker: Rect
    lower: Rect
    panel: Rect
    group_video: Rect
    group_lower: Rect
    subs: Rect | None
    radius: int


def even(v):
    return int(round(v / 2.0)) * 2


def compute_layout(has_subs: bool) -> Layout:
    W, H = CFG["video"]["width"], CFG["video"]["height"]
    lay = CFG.get("layout", {})
    M = 56
    bottom = H - 32
    subs = None
    area_b = bottom
    if has_subs:
        subs = Rect(M, bottom - 88, W - 2 * M, 88)
        area_b = subs.y - 16
    lower_h = 112
    top = Rect(M, 24, W - 2 * M, 72)
    sw = even(W * float(lay.get("speaker_width_ratio", 0.5625)))
    sh = even(area_b - 16 - lower_h - 112)
    speaker = Rect(M, 112, sw, sh)
    lower = Rect(M, speaker.b + 16, sw, lower_h)
    px = speaker.r + 24
    panel = Rect(px, 112, W - M - px, area_b - 112)
    gh = sh
    gw = min(even(gh * 16 / 9), W - 2 * M)
    gx = even((W - gw) / 2)
    group_video = Rect(gx, 112, gw, gh)
    group_lower = Rect(gx, group_video.b + 16, min(sw, gw), lower_h)
    return Layout(W, H, top, speaker, lower, panel, group_video, group_lower, subs,
                  int(lay.get("corner_radius", 28)))


# =============================================================================
# Thẻ nội dung ở ô bên phải
# =============================================================================

PAD = 44


@dataclass
class Ctx:
    seg: str
    accent: tuple
    member: dict
    scene: dict
    index: int
    n: int
    path: str  # đường dẫn trong config, để báo trường trống


def content_area(c: Canvas, with_source=True):
    bottom = c.h - PAD - (66 if with_source else 0)
    return Rect(PAD, PAD + 12, c.w - 2 * PAD, bottom - PAD - 12)


def draw_accent_strip(c: Canvas, accent):
    c.rect(Rect(0, 0, c.w, 10), accent)


def draw_source(c: Canvas, it: dict, ctx: Ctx, required=True):
    s = opt(it.get("source"))
    if not s and not required:
        return
    if not s:
        s = req("", f"{ctx.path}.source", c.record)
    prefix = CFG["labels"].get("source_prefix", "")
    line = f"{prefix} {s}".strip()
    box = Rect(PAD, c.h - 36 - 56, c.w - 2 * PAD, 56)
    c.text(line, box, 21, weight=400, color=MUTED, min_size=16, max_lines=2, valign="bottom",
           line_h=1.3, name="nguồn")


def fmt_num(v, sep=".", decimals=0):
    dec_mark = "," if sep == "." else "."
    s = f"{abs(v):,.{int(decimals)}f}"
    ip, _, dp = s.partition(".")
    ip = ip.replace(",", sep)
    out = ip + (dec_mark + dp if dp else "")
    return ("-" if v < 0 else "") + out


def r_number(c: Canvas, it, ctx: Ctx, t):
    d = it.get("data") or {}
    value = float(d.get("value") or 0)
    sep = d.get("thousands_sep", ".")
    dec = int(d.get("decimals", 0) or 0)
    cs = float(d.get("count_seconds", 1.5) or 0)
    p = ease_out_cubic((t - 0.1) / cs) if cs > 0 else 1.0
    pre, suf = opt(d.get("prefix")), opt(d.get("suffix"))
    final = pre + fmt_num(value, sep, dec) + suf
    cur = pre + fmt_num(value * p if p < 1 else value, sep, dec) + suf
    draw_accent_strip(c, ctx.accent)
    a = content_area(c)
    cap = req(d.get("caption"), f"{ctx.path}.data.caption", c.record)
    num_h, gap = 200, 30
    cap_max_h = a.h - 38 - num_h - gap
    cap_h = c.measure(cap, a.w, cap_max_h, 46, 700, 22, None, 1.35)
    top = a.y + max(0.0, (a.h - (38 + num_h + gap + cap_h)) / 2 - 24)
    c.rrect(Rect(c.w / 2 - 40, top, 80, 8), 4, fill=ctx.accent)
    nb = Rect(PAD - 8, top + 38, a.w + 16, num_h)
    c.text(cur, nb, 150, weight=900, color=ctx.accent, min_size=50, align="center", valign="middle",
           max_lines=1, fit_with=final, name="số lớn")
    cb = Rect(PAD, nb.b + gap, a.w, a.b - nb.b - gap)
    c.text(cap, cb, 46, weight=700, color=INK, min_size=22, align="center", valign="top", line_h=1.35,
           name="chú thích số")
    draw_source(c, it, ctx)


def r_bar(c: Canvas, it, ctx: Ctx, t):
    d = it.get("data") or {}
    bars = d.get("bars") or []
    draw_accent_strip(c, ctx.accent)
    a = content_area(c)
    title = req(d.get("title"), f"{ctx.path}.data.title", c.record)
    tr = c.text(title, Rect(PAD, a.y, a.w, 132), 42, weight=900, color=INK, min_size=24, max_lines=3,
                line_h=1.28, name="tiêu đề biểu đồ")
    y = tr.rect.b + 22
    hl = opt(d.get("highlight"))
    if hl:
        f = get_font(900, 46)
        bw = f.getlength(hl) / SS + 56
        badge = Rect(PAD, y, min(bw, a.w), 76)
        c.rrect(badge, 38, fill=ctx.accent)
        c.text(hl, badge.inset(20, 4), 46, weight=900, color=WHITE, min_size=24, align="center",
               valign="middle", max_lines=1, name="nhãn nổi bật")
        y = badge.b + 26
    note = opt(d.get("note"))
    bottom = a.b
    if note:
        nbox = Rect(PAD, a.b - 34, a.w, 34)
        c.text(note, nbox, 22, weight=400, color=MUTED, min_size=14, max_lines=1, align="center",
               valign="middle", name="ghi chú biểu đồ")
        bottom = nbox.y - 10
    xl_h = 54
    chart = Rect(PAD, y, a.w, bottom - xl_h - y)
    if not bars:
        c.text(PH, chart, 40, align="center", valign="middle", name="cột")
        REPORT.mark_empty(f"{ctx.path}.data.bars") if c.record else None
        draw_source(c, it, ctx)
        return
    vals = [max(0.0, float(b.get("value") or 0)) for b in bars]
    vmax = max(vals) or 1.0
    n = len(bars)
    slot = chart.w / n
    bw = min(slot * 0.56, 190)
    val_h = 54
    maxh = chart.h - val_h
    base_y = chart.b
    c.rect(Rect(PAD, base_y, a.w, 3), (190, 198, 210))
    has_hl = any(b.get("highlight") for b in bars)
    dec = int(d.get("value_decimals", 0) or 0)
    suf = opt(d.get("value_suffix"))
    full_heights = []
    for i, (b, v) in enumerate(zip(bars, vals)):
        pi = ease_out_cubic((t - 0.15 - 0.15 * i) / 0.8)
        hfull = v / vmax * maxh
        full_heights.append(hfull)
        hcur = hfull * pi
        x = PAD + slot * i + (slot - bw) / 2
        col = ctx.accent if (b.get("highlight") if has_hl else i == n - 1) else GRAY_BAR
        if hcur > 0.5:
            r = Rect(x, base_y - hcur, bw, hcur)
            c.rrect(r, min(12, hcur / 2), fill=col, corners=(True, True, False, False))
        vtxt = fmt_num(v * pi if pi < 1 else v, d.get("thousands_sep", "."), dec) + suf
        vfinal = fmt_num(v, d.get("thousands_sep", "."), dec) + suf
        c.text(vtxt, Rect(x - 30, base_y - hcur - val_h, bw + 60, val_h - 6), 36, weight=900, color=INK,
               min_size=18, align="center", valign="bottom", max_lines=1, fit_with=vfinal,
               name=f"giá trị cột {i + 1}")
        lab = req(b.get("label"), f"{ctx.path}.data.bars[{i}].label", c.record)
        c.text(lab, Rect(PAD + slot * i, base_y + 8, slot, xl_h - 8), 30, weight=700, color=INK,
               min_size=16, align="center", valign="middle", max_lines=1, name=f"nhãn cột {i + 1}")
    if c.record:
        REPORT.charts.append(check_proportional(ctx.seg, "cột", vals, full_heights))
    draw_source(c, it, ctx)


def check_proportional(seg, kind, values, drawn):
    """So sánh tỉ lệ vẽ với tỉ lệ số liệu (chuẩn hoá theo phần tử lớn nhất)."""
    vmax, dmax = max(values) or 1, max(drawn) or 1
    err = max(abs(v / vmax - d_ / dmax) for v, d_ in zip(values, drawn))
    return dict(seg=seg, kind=kind, ok=err < 0.005, err=err, values=values)


def r_people(c: Canvas, it, ctx: Ctx, t):
    d = it.get("data") or {}
    total = max(1, int(d.get("total") or 1))
    filled = clamp(float(d.get("filled") or 0), 0, total)
    draw_accent_strip(c, ctx.accent)
    a = content_area(c)
    big = opt(d.get("big_text")) or f"{fmt_num(filled, '.', 0 if filled == int(filled) else 1)}/{total}"
    title = req(d.get("title"), f"{ctx.path}.data.title", c.record)
    cols_ = total if total <= 6 else math.ceil(total / math.ceil(total / 6))
    rows_ = math.ceil(total / cols_)
    iw_ = min(124, (a.w - 26 * (cols_ - 1)) / cols_)
    est_icons = rows_ * iw_ * 2.05 + (rows_ - 1) * 26
    est_title = c.measure(title, a.w, max(60, a.h - 200 - est_icons - 62), 42, 700, 22, None, 1.32)
    top = a.y + max(0.0, (a.h - (170 + 30 + est_icons + 32 + est_title)) / 2 - 20)
    bb = Rect(PAD, top, a.w, 170)
    c.text(big, bb, 150, weight=900, color=ctx.accent, min_size=60, align="center", valign="middle",
           max_lines=1, name="tỉ lệ")
    cols = total if total <= 6 else math.ceil(total / math.ceil(total / 6))
    rows = math.ceil(total / cols)
    gap = 26
    iw = min(124, (a.w - gap * (cols - 1)) / cols)
    ih = iw * 2.05
    avail = a.b - (bb.b + 30) - 150
    if rows * ih + (rows - 1) * gap > avail:
        ih = (avail - (rows - 1) * gap) / rows
        iw = ih / 2.05
    grid_w = cols * iw + (cols - 1) * gap
    gx0 = (c.w - grid_w) / 2
    gy0 = bb.b + 30
    appear_end = 0.1 + 0.12 * total + 0.25
    fill_p = ease_in_out((t - appear_end) / 0.5)
    icon_rects = []
    for k in range(total):
        rr, cc = divmod(k, cols)
        r = Rect(gx0 + cc * (iw + gap), gy0 + rr * (ih + gap), iw, ih)
        icon_rects.append(r)
        ap = ease_out_cubic((t - 0.1 - 0.12 * k) / 0.25)
        if ap <= 0:
            continue
        c.person(r, mix(CARD, GRAY_BAR, ap))
        frac = clamp(filled - k, 0, 1)
        if frac > 0 and fill_p > 0:
            # tô màu từ dưới lên; icon lẻ (vd 1.5) tô theo chiều ngang đúng tỉ lệ
            lay = Image.new("L", c.img.size, 0)
            draw_person(ImageDraw.Draw(lay), r, 255)
            clip = Image.new("L", c.img.size, 0)
            cy = r.b - r.h * fill_p
            ImageDraw.Draw(clip).rectangle([r.x * SS, cy * SS, (r.x + r.w * frac) * SS, r.b * SS], fill=255)
            m = ImageChops.multiply(lay, clip)
            c.img.paste(ctx.accent, (0, 0), m)
    if c.record:
        drawn = [clamp(filled - k, 0, 1) for k in range(total)]
        REPORT.charts.append(dict(seg=ctx.seg, kind="hình người", ok=abs(sum(drawn) - filled) < 1e-6,
                                  err=0, values=[filled, total]))
    tb = Rect(PAD, gy0 + rows * ih + (rows - 1) * gap + 32, a.w, 0)
    tb = Rect(tb.x, tb.y, tb.w, a.b - tb.y)
    c.text(title, tb, 42, weight=700, color=INK, min_size=22, align="center", valign="top", line_h=1.32,
           name="chú thích hình người")
    draw_source(c, it, ctx)


def r_survey(c: Canvas, it, ctx: Ctx, t):
    d = it.get("data") or {}
    draw_accent_strip(c, ctx.accent)
    a = content_area(c)
    before = req(d.get("text_before"), f"{ctx.path}.data.text_before", c.record)
    after = req(d.get("text_after"), f"{ctx.path}.data.text_after", c.record)
    num = float(d.get("number") or 0)
    p = ease_out_cubic((t - 0.1) / 1.2)
    final = fmt_num(num, d.get("thousands_sep", "."))
    cur = fmt_num(num * p if p < 1 else num, d.get("thousands_sep", "."))
    r1 = c.text(before, Rect(PAD, a.y, a.w, 58), 40, weight=700, color=INK, min_size=20, max_lines=1,
                align="center", valign="middle", name="khảo sát (trước)")
    r2 = c.text(cur, Rect(PAD, r1.rect.b, a.w, 150), 136, weight=900, color=ctx.accent, min_size=50,
                max_lines=1, align="center", valign="middle", fit_with=final, name="số khảo sát")
    r3 = c.text(after, Rect(PAD, r2.rect.b, a.w, 58), 40, weight=700, color=INK, min_size=20, max_lines=1,
                align="center", valign="middle", name="khảo sát (sau)")
    cap = opt(d.get("caption"))
    cap_h = 46 if cap else 0
    slot = Rect(PAD, r3.rect.b + 22, a.w, a.b - r3.rect.b - 22 - cap_h)
    draw_image_slot(c, d.get("image"), slot, ctx, fit=d.get("fit", "contain"), name="ảnh screen time")
    if cap:
        c.text(cap, Rect(PAD, slot.b + 6, a.w, cap_h - 6), 24, weight=400, color=MUTED, min_size=14,
               max_lines=1, align="center", valign="middle", name="chú thích ảnh")
    draw_source(c, it, ctx)


def draw_image_slot(c: Canvas, rel, slot: Rect, ctx: Ctx, fit="cover", radius=18, name="ảnh"):
    im, p = load_photo(rel or "")
    if im is None:
        label = f'{CFG["labels"].get("missing_photo", "CHÈN ẢNH:")}\n{rel or PH}'
        c.photo_placeholder(slot, label, radius=radius, name=name)
        if c.record and rel:
            REPORT.warn(f"[{ctx.seg}] chưa có ảnh: {rel}")
        return
    focus = photo_focus(im, json.dumps(file_sig(p))) if fit == "cover" else (0.5, 0.5)
    c.paste_image(im, slot, radius=radius, fit=fit, focus=focus)


PIE_COLORS = ["#3D5A80", "#EE6C4D", "#2A9D8F", "#E9B949", "#9AA5B1", "#8E6CC0", "#4C9BE8", "#C44569"]


def r_pie(c: Canvas, it, ctx: Ctx, t):
    d = it.get("data") or {}
    slices = d.get("slices") or []
    draw_accent_strip(c, ctx.accent)
    a = content_area(c)
    title = req(d.get("title"), f"{ctx.path}.data.title", c.record)
    tr = c.text(title, Rect(PAD, a.y, a.w, 110), 44, weight=900, color=INK, min_size=24, max_lines=2,
                align="center", name="tiêu đề biểu đồ tròn")
    vals = [max(0.0, float(s.get("value") or 0)) for s in slices]
    total = float(d.get("total") or sum(vals) or 1)
    if c.record and abs(sum(vals) - total) > 1e-6:
        REPORT.warn(f"[{ctx.seg}] biểu đồ tròn: tổng các phần = {sum(vals):g} ≠ total = {total:g}")
    unit = opt(d.get("unit"))
    row_h = 50
    legend_h = len(slices) * row_h
    y0 = tr.rect.b + 18
    D = min(a.w * 0.80, a.b - y0 - legend_h - 26)
    pie = Rect((c.w - D) / 2, y0, D, D)
    sweep = 360 * ease_in_out((t - 0.1) / 1.0)
    ang = -90.0
    angles = []
    pb = [pie.x * SS, pie.y * SS, pie.r * SS, pie.b * SS]
    for i, (s, v) in enumerate(zip(slices, vals)):
        span = v / total * 360
        angles.append(span)
        col = hex2rgb(s.get("color") or PIE_COLORS[i % len(PIE_COLORS)])
        a0 = ang
        a1 = min(ang + span, -90 + sweep)
        if a1 > a0 + 0.05:
            c.d.pieslice(pb, a0, a1, fill=col)
        ang += span
    # đường phân cách trắng giữa các phần
    cx, cy, R = pie.x + D / 2, pie.y + D / 2, D / 2
    ang = -90.0
    for span in angles:
        if ang - (-90) <= sweep + 0.01:
            rad = math.radians(ang)
            c.d.line([cx * SS, cy * SS, (cx + R * math.cos(rad)) * SS, (cy + R * math.sin(rad)) * SS],
                     fill=CARD, width=int(4 * SS))
        ang += span
    hole = D * 0.56
    c.ellipse(Rect(cx - hole / 2, cy - hole / 2, hole, hole), fill=CARD)
    center = opt(d.get("center_text")) or (fmt_num(total, ".", 0) + unit)
    c.text(center, Rect(cx - hole * 0.42, cy - hole * 0.25, hole * 0.84, hole * 0.5), int(D * 0.15),
           weight=900, color=INK, min_size=18, align="center", valign="middle", max_lines=1, name="giữa biểu đồ tròn")
    ly = pie.b + 26
    for i, (s, v) in enumerate(zip(slices, vals)):
        col = hex2rgb(s.get("color") or PIE_COLORS[i % len(PIE_COLORS)])
        row = Rect(PAD + 10, ly + i * row_h, a.w - 20, row_h)
        c.rrect(Rect(row.x, row.y + (row_h - 26) / 2, 26, 26), 7, fill=col)
        lab = req(s.get("label"), f"{ctx.path}.data.slices[{i}].label", c.record)
        c.text(lab, Rect(row.x + 42, row.y, row.w - 42 - 130, row_h), 30, weight=700, color=INK,
               min_size=16, max_lines=1, valign="middle", name=f"nhãn phần {i + 1}")
        c.text(fmt_num(v, ".", 0 if v == int(v) else 1) + unit, Rect(row.r - 130, row.y, 130, row_h), 30,
               weight=900, color=INK, min_size=16, max_lines=1, align="right", valign="middle",
               name=f"giá trị phần {i + 1}")
    if c.record:
        REPORT.charts.append(check_proportional(ctx.seg, "tròn", vals, [s_ / 360 * total for s_ in angles]))
    draw_source(c, it, ctx)


def r_image(c: Canvas, it, ctx: Ctx, t):
    d = it.get("data") or {}
    cap = opt(d.get("caption"))
    src = opt(it.get("source"))
    band = 0
    if cap or src:
        band = 92 if (cap and src) else 64
    slot = Rect(0, 0, c.w, c.h - band)
    draw_image_slot(c, d.get("file"), slot, ctx, fit=d.get("fit", "cover"), radius=0, name="ảnh minh hoạ")
    y = slot.b
    if cap:
        c.text(cap, Rect(PAD - 12, y + 8, c.w - 2 * PAD + 24, 48), 28, weight=700, color=INK, min_size=16,
               max_lines=1, valign="middle", name="chú thích ảnh")
        y += 52
    if src:
        prefix = CFG["labels"].get("source_prefix", "")
        c.text(f"{prefix} {src}".strip(), Rect(PAD - 12, y + 4, c.w - 2 * PAD + 24, 34), 20, weight=400,
               color=MUTED, min_size=13, max_lines=1, valign="middle", name="nguồn ảnh")


def r_text(c: Canvas, it, ctx: Ctx, t):
    d = it.get("data") or {}
    draw_accent_strip(c, ctx.accent)
    a = content_area(c, with_source=bool(opt(it.get("source"))))
    title = req(d.get("title"), f"{ctx.path}.data.title", c.record)
    tr = c.text(title, Rect(PAD, a.y, a.w, 130), 44, weight=900, color=INK, min_size=24, max_lines=2,
                name="tiêu đề thẻ chữ")
    lines = d.get("lines") or [""]
    y = tr.rect.b + 26
    each = (a.b - y) / max(1, len(lines))
    for i, ln in enumerate(lines):
        s = req(ln, f"{ctx.path}.data.lines[{i}]", c.record)
        r = Rect(PAD + 34, y + i * each, a.w - 34, each - 10)
        c.ellipse(Rect(PAD + 4, r.y + 16, 14, 14), fill=ctx.accent)
        c.text(s, r, 34, weight=700, color=INK, min_size=18, line_h=1.32, name=f"dòng {i + 1}")
    draw_source(c, it, ctx, required=False)


def r_conclusion(c: Canvas, it, ctx: Ctx, t):
    d = it.get("data") or {}
    a = content_area(c, with_source=False)
    c.text("“", Rect(c.w - PAD - 170, 6, 170, 210), 260, weight=900, color=(255, 255, 255, 46),
           min_size=100, align="right", max_lines=1, name="trang trí")
    head = req(d.get("heading"), f"{ctx.path}.data.heading", c.record)
    hr = c.text(head, Rect(PAD, a.y + 16, a.w - 120, 64), 34, weight=900, color=(255, 255, 255, 225),
                min_size=18, max_lines=1, valign="middle", on_dark=True, name="tiêu đề kết luận")
    c.rect(Rect(PAD, hr.rect.b + 18, 90, 8), WHITE)
    body = req(d.get("text"), f"{ctx.path}.data.text", c.record)
    gname = req(CFG["group"].get("name"), "group.name", c.record)
    gb = Rect(PAD, a.b - 44, a.w, 44)
    tb = Rect(PAD, hr.rect.b + 56, a.w, gb.y - 24 - (hr.rect.b + 56))
    c.text(body, tb, 56, weight=900, color=WHITE, min_size=24, line_h=1.45, valign="middle", on_dark=True,
           name="nội dung kết luận")
    c.text(gname, gb, 28, weight=700, color=(255, 255, 255, 200), min_size=16, max_lines=1, valign="middle",
           on_dark=True, name="tên nhóm (kết luận)")
    if opt(it.get("source")):
        draw_source(c, it, ctx, required=False)


RENDERERS = {
    "number": (r_number, 1.0),
    "bar": (r_bar, 1.3),
    "people": (r_people, None),
    "survey": (r_survey, 1.4),
    "pie": (r_pie, 1.2),
    "image": (r_image, 0.4),
    "text": (r_text, 0.4),
    "conclusion": (r_conclusion, 0.5),
}


def anim_len(it):
    typ = it.get("type")
    d = it.get("data") or {}
    T = float(CFG["video"].get("transition_seconds", 0.4))
    if typ == "number":
        return max(T, 0.1 + float(d.get("count_seconds", 1.5) or 0))
    if typ == "people":
        total = max(1, int(d.get("total") or 1))
        return 0.1 + 0.12 * total + 0.25 + 0.5
    return max(T, RENDERERS.get(typ, (None, 0.4))[1] or 0.4)


def render_item_frame(it, ctx: Ctx, panel: Rect, t, record):
    typ = it.get("type")
    fn = RENDERERS[typ][0]
    bg = ctx.accent if typ == "conclusion" else CARD
    c = Canvas(panel.w, panel.h, bg=bg, origin=(panel.x, panel.y), seg=ctx.seg, record=record)
    fn(c, it, ctx, t)
    T = float(CFG["video"].get("transition_seconds", 0.4))
    op = clamp(t / T) if T > 0 else 1.0
    return c.finish(round_rect=c.bounds, radius=CFG_RADIUS(), opacity=op)


def CFG_RADIUS():
    return int(CFG.get("layout", {}).get("corner_radius", 28))


# =============================================================================
# Thẻ tiêu đề phần (ô phải lúc không có biểu đồ), thanh trên, bảng tên, phụ đề
# =============================================================================

def draw_title_card(c: Canvas, ctx: Ctx, part_title: str):
    accent = ctx.accent
    draw_accent_strip(c, accent)
    big = f"{ctx.index:02d}"
    c.text(big, Rect(c.w - 40 - 420, c.h - 40 - 330, 420, 330), 300, weight=900,
           color=with_alpha(accent, 0.12), min_size=120, align="right", valign="bottom", max_lines=1,
           name="số phần (trang trí)")
    prog = CFG["labels"].get("progress_format", "{i} / {n}").format(i=ctx.index, n=ctx.n)
    f = get_font(900, 30)
    pw = f.getlength(prog) / SS + 44
    pill = Rect(PAD, PAD + 18, pw, 52)
    c.rrect(pill, 26, fill=accent)
    c.text(prog, pill.inset(16, 2), 30, weight=900, color=WHITE, min_size=16, align="center",
           valign="middle", max_lines=1, name="tiến trình (thẻ)")
    c.text(part_title, Rect(PAD, pill.b + 40, c.w - 2 * PAD, c.h * 0.42), 64, weight=900, color=INK,
           min_size=30, max_lines=5, line_h=1.3, valign="top", name="tên phần (thẻ)")
    m = ctx.member
    fn = req(m.get("full_name"), f"members.{ctx.scene.get('member')}.full_name", c.record)
    y = c.h - PAD - 150
    c.rect(Rect(PAD, y, 70, 8), accent)
    r = c.text(fn, Rect(PAD, y + 24, c.w - 2 * PAD - 60, 60), 38, weight=700, color=INK, min_size=24,
               max_lines=1, valign="middle", name="họ tên (thẻ)")
    jp = opt(m.get("name_jp"))
    if jp:
        c.text(jp, Rect(PAD, r.rect.b + 4, c.w - 2 * PAD - 60, 46), 28, weight=400, color=MUTED, min_size=16,
               max_lines=1, valign="middle", name="tên tiếng Nhật (thẻ)")


def draw_top_bar(c: Canvas, L: Layout, label: str, accent, index=None, n=None, accents=None, right_text=None):
    top = L.top
    chip = Rect(top.x, top.y + 10, 52, 52)
    if index is not None:
        c.rrect(chip, 14, fill=accent)
        c.text(str(index), chip, 30, weight=900, color=WHITE, min_size=16, align="center", valign="middle",
               max_lines=1, name="số phần (thanh trên)", parent=chip)
        lx = chip.r + 18
    else:
        c.rrect(Rect(top.x, top.y + 22, 10, 28), 5, fill=accent)
        lx = top.x + 26
    right_w = 520
    lbox = Rect(lx, top.y, top.r - right_w - 24 - lx, top.h)
    c.text(label, lbox, 32, weight=700, color=WHITE, min_size=22, max_lines=1, valign="middle",
           on_dark=True, name="nhãn phần (thanh trên)", parent=top)
    c.register("thanh trên", top)
    if index is not None and n:
        prog = CFG["labels"].get("progress_format", "{i} / {n}").format(i=index, n=n)
        tb = Rect(top.r - 120, top.y, 120, top.h)
        c.text(prog, tb, 30, weight=900, color=WHITE, min_size=16, align="right", valign="middle",
               max_lines=1, name="tiến trình (thanh trên)", parent=top)
        pw, gap = 46, 8
        x = tb.x - 18 - (n * pw + (n - 1) * gap)
        for j in range(1, n + 1):
            col = accents[j - 1] if accents else accent
            a = 1.0 if j == index else (0.55 if j < index else 0.22)
            hh = 12 if j == index else 8
            c.rrect(Rect(x + (j - 1) * (pw + gap), top.y + (top.h - hh) / 2, pw, hh), hh / 2,
                    fill=with_alpha(col, a))
    elif right_text:
        c.text(right_text, Rect(top.r - right_w, top.y, right_w, top.h), 26, weight=700,
               color=(255, 255, 255, 170), min_size=14, align="right", valign="middle", max_lines=1,
               on_dark=True, name="tiêu đề chủ đề (thanh trên)", parent=top)


def draw_lower_third(c: Canvas, r: Rect, name: str, sub: str, accent, jp: str = ""):
    c.shadow(r, 20, blur=18, alpha=110, dy=8)
    c.rrect(r, 20, fill=accent)
    c.rrect(Rect(r.x + 14, r.y, r.w - 14, r.h), 20, fill=CARD, corners=(False, True, True, False))
    inner_x = r.x + 38
    nb = Rect(inner_x, r.y + 12, r.w - 38 - 24, 56)
    res = c.text(name, nb, 40, weight=900, color=INK, min_size=26, max_lines=1, valign="middle",
                 name="họ tên (bảng tên)", parent=r)
    if jp:
        jx = inner_x + res.width + 18
        if r.r - 24 - jx > 60:
            c.text(jp, Rect(jx, r.y + 12, r.r - 24 - jx, 56), 28, weight=400, color=MUTED, min_size=18,
                   max_lines=1, valign="middle", name="tên tiếng Nhật (bảng tên)", parent=r)
    c.text(sub, Rect(inner_x, r.y + 66, r.w - 38 - 24, 36), 26, weight=700, color=mix(accent, INK, 0.25),
           min_size=19, max_lines=1, valign="middle", name="tên phần (bảng tên)", parent=r)
    c.register("bảng tên", r)


def render_subtitle(L: Layout, text: str, accent, seg: str, record=True) -> Image.Image:
    r = L.subs
    c = Canvas(r.w, r.h, bg=(9, 15, 28), origin=(r.x, r.y), seg=seg, record=record)
    c.rect(Rect(0, 0, 10, r.h), accent)
    c.text(text, Rect(40, 6, r.w - 80, r.h - 12), 36, weight=700, color=WHITE, min_size=24, max_lines=2,
           line_h=1.25, align="center", valign="middle", on_dark=True, name="phụ đề")
    if record:
        REPORT.elements.append((seg, "phụ đề", r))
    return c.finish(round_rect=c.bounds, radius=18)


# =============================================================================
# Slide toàn màn hình: tiêu đề, thành viên, cảm ơn
# =============================================================================

def member_list():
    return list(CFG["members"].items())


def speaker_scenes():
    return [s for s in CFG["scenes"] if s.get("type") == "speaker"]


def member_part(mid):
    sp = speaker_scenes()
    for i, s in enumerate(sp, 1):
        if s.get("member") == mid:
            return i, len(sp), s
    return None, len(sp), None


def accent_stripe(c: Canvas, cx, y, seg_w=84, h=10, gap=10):
    cols = [hex2rgb(m.get("color")) for _, m in member_list()]
    tw = len(cols) * seg_w + (len(cols) - 1) * gap
    x = cx - tw / 2
    for col in cols:
        c.rrect(Rect(x, y, seg_w, h), h / 2, fill=col)
        x += seg_w + gap


def slide_canvas(seg):
    W, H = CFG["video"]["width"], CFG["video"]["height"]
    c = Canvas(W, H, seg=seg)
    c.img.paste(gradient_bg(W * SS, H * SS, glow=(60, 90, 140)), (0, 0))
    return c


def render_title_slide(seg) -> Image.Image:
    c = slide_canvas(seg)
    W, H = c.w, c.h
    g = CFG["group"]
    course = opt(g.get("course"))
    if course:
        c.text(course, Rect(160, 230, W - 320, 56), 32, weight=700, color=(255, 255, 255, 170), min_size=16,
               max_lines=1, align="center", valign="middle", on_dark=True, name="môn học")
    title = req(g.get("topic_title"), "group.topic_title")
    c.text(title, Rect(140, 300, W - 280, 300), 130, weight=900, color=WHITE, min_size=56, max_lines=2,
           align="center", valign="middle", line_h=1.2, on_dark=True, name="tiêu đề chủ đề")
    accent_stripe(c, W / 2, 640)
    name = req(g.get("name"), "group.name")
    c.text(name, Rect(160, 690, W - 320, 90), 56, weight=700, color=WHITE, min_size=26, max_lines=1,
           align="center", valign="middle", on_dark=True, name="tên nhóm")
    return c.finish()


def render_members_slide(seg) -> Image.Image:
    c = slide_canvas(seg)
    W, H = c.w, c.h
    g = CFG["group"]
    title = req(g.get("topic_title"), "group.topic_title")
    c.text(title, Rect(90, 56, W - 180, 92), 64, weight=900, color=WHITE, min_size=30, max_lines=1,
           align="center", valign="middle", on_dark=True, name="tiêu đề (slide thành viên)")
    name = req(g.get("name"), "group.name")
    c.text(name, Rect(90, 150, W - 180, 56), 36, weight=700, color=(255, 255, 255, 190), min_size=18,
           max_lines=1, align="center", valign="middle", on_dark=True, name="tên nhóm (slide thành viên)")
    ms = member_list()
    n = len(ms)
    gap = 22
    cw = min(330, (W - 180 - gap * (n - 1)) / max(1, n))
    x0 = (W - (n * cw + (n - 1) * gap)) / 2
    top, ch = 236, 800
    for k, (mid, m) in enumerate(ms):
        accent = hex2rgb(m.get("color"))
        card = Rect(x0 + k * (cw + gap), top, cw, ch)
        c.shadow(card, 24, blur=20, alpha=120)
        c.rrect(card, 24, fill=CARD)
        ph = Rect(card.x + 16, card.y + 16, cw - 32, 470)
        im, p = load_photo(m.get("photo") or "")
        if im is None:
            c.photo_placeholder(ph, f'{CFG["labels"].get("missing_photo", "CHÈN ẢNH:")}\n{m.get("photo") or PH}',
                                name=f"ảnh {mid}")
            REPORT.warn(f"[ảnh chân dung] chưa có: {m.get('photo')}")
        else:
            c.paste_image(im, ph, radius=16, fit="cover", focus=photo_focus(im, json.dumps(file_sig(p))))
        c.rrect(Rect(card.x + 18, ph.b + 20, 64, 8), 4, fill=accent)
        idx, nn, sc = member_part(mid)
        y = ph.b + 40
        if idx:
            prog = CFG["labels"].get("progress_format", "{i} / {n}").format(i=idx, n=nn)
            c.text(prog, Rect(card.x + 18, y, cw - 36, 34), 24, weight=900, color=accent, min_size=14,
                   max_lines=1, valign="middle", name=f"thứ tự {mid}", parent=card)
        y += 38
        fn = req(m.get("full_name"), f"members.{mid}.full_name")
        r = c.text(fn, Rect(card.x + 18, y, cw - 36, 96), 36, weight=900, color=INK, min_size=22,
                   max_lines=2, line_h=1.25, valign="top", name=f"họ tên {mid}", parent=card)
        y = r.rect.b + 6
        jp = opt(m.get("name_jp"))
        if jp:
            r = c.text(jp, Rect(card.x + 18, y, cw - 36, 40), 26, weight=400, color=MUTED, min_size=14,
                       max_lines=1, valign="middle", name=f"tên tiếng Nhật {mid}", parent=card)
            y = r.rect.b + 6
        if sc is not None:
            pt = req(sc.get("part_title"), f"scenes[{sc.get('id')}].part_title")
            c.text(pt, Rect(card.x + 18, y + 6, cw - 36, card.b - 20 - y - 6), 24, weight=700,
                   color=mix(accent, INK, 0.3), min_size=17, max_lines=3, line_h=1.3, name=f"phần {mid}",
                   parent=card)
    return c.finish()


def render_thanks_slide(seg, scene) -> Image.Image:
    c = slide_canvas(seg)
    W, H = c.w, c.h
    t = req(scene.get("thanks_text"), f"scenes[{scene.get('id')}].thanks_text")
    c.text(t, Rect(140, 250, W - 280, 330), 120, weight=900, color=WHITE, min_size=48, max_lines=3,
           line_h=1.2, align="center", valign="middle", on_dark=True, name="lời cảm ơn")
    accent_stripe(c, W / 2, 620)
    name = req(CFG["group"].get("name"), "group.name")
    c.text(name, Rect(160, 664, W - 320, 76), 48, weight=700, color=WHITE, min_size=24, max_lines=1,
           align="center", valign="middle", on_dark=True, name="tên nhóm (cảm ơn)")
    ms = member_list()
    n = len(ms)
    colw = (W - 240) / max(1, n)
    for k, (mid, m) in enumerate(ms):
        accent = hex2rgb(m.get("color"))
        cx = 120 + k * colw
        c.ellipse(Rect(cx + colw / 2 - 9, 790, 18, 18), fill=accent)
        fn = req(m.get("full_name"), f"members.{mid}.full_name")
        c.text(fn, Rect(cx + 10, 822, colw - 20, 90), 30, weight=700, color=(255, 255, 255, 220), min_size=19,
               max_lines=2, line_h=1.25, align="center", valign="top", on_dark=True, name=f"họ tên {mid} (cảm ơn)")
    return c.finish()


# =============================================================================
# Lớp nền (chrome) cho cảnh có clip: nền + thanh trên + bảng tên + thẻ tiêu đề, khoét lỗ chỗ video
# =============================================================================

def render_chrome(seg_id, L: Layout, kind, scene, ctx: Ctx | None) -> Image.Image:
    W, H = L.W, L.H
    accent = ctx.accent if ctx else (120, 160, 220)
    c = Canvas(W, H, seg=seg_id)
    c.img.paste(gradient_bg(W * SS, H * SS, glow=accent), (0, 0))
    accents = [hex2rgb(m.get("color")) for _, m in member_list()]
    sid = scene.get("id")
    if kind == "speaker":
        vr = L.speaker
        part = req(scene.get("part_title"), f"scenes[{sid}].part_title")
        m = ctx.member
        # tiến trình dùng màu của từng người theo thứ tự cảnh
        sp_cols = [hex2rgb(CFG["members"].get(s.get("member"), {}).get("color")) for s in speaker_scenes()]
        draw_top_bar(c, L, part, accent, index=ctx.index, n=ctx.n, accents=sp_cols)
        c.shadow(vr, L.radius, blur=26, alpha=150, dy=12)
        c.rrect(Rect(vr.x - 4, vr.y - 4, vr.w + 8, vr.h + 8), L.radius + 4, fill=accent)
        fn = req(m.get("full_name"), f"members.{scene.get('member')}.full_name")
        draw_lower_third(c, L.lower, fn, part, accent, jp=opt(m.get("name_jp")))
        # thẻ tiêu đề phần trong ô phải
        c.shadow(L.panel, L.radius, blur=26, alpha=140, dy=12)
        tc = Canvas(L.panel.w, L.panel.h, origin=(L.panel.x, L.panel.y), seg=seg_id)
        draw_title_card(tc, ctx, part)
        card = tc.finish(round_rect=tc.bounds, radius=L.radius)
        REPORT.elements.append((seg_id, "thẻ tiêu đề phần", L.panel))
    else:
        vr = L.group_video
        label = req(scene.get("label"), f"scenes[{sid}].label")
        title = opt(CFG["group"].get("topic_title"))
        draw_top_bar(c, L, label, accent, right_text=title)
        c.shadow(vr, L.radius, blur=26, alpha=150, dy=12)
        c.rrect(Rect(vr.x - 4, vr.y - 4, vr.w + 8, vr.h + 8), L.radius + 4, fill=(255, 255, 255, 60))
        gname = req(CFG["group"].get("name"), "group.name")
        draw_lower_third(c, L.group_lower, gname, label, accent)
        card = None
    img = c.finish(hole=vr, hole_radius=L.radius)
    if card is not None:
        img.alpha_composite(card, (int(L.panel.x), int(L.panel.y)))
    return img


# =============================================================================
# Dòng thời gian
# =============================================================================

@dataclass
class Item:
    spec: dict
    start: float
    end: float
    frames_dir: Path | None = None
    n_frames: int = 0
    final: Image.Image | None = None
    path: str = ""


@dataclass
class Sub:
    start: float
    end: float
    png: Path


@dataclass
class Segment:
    id: str
    scene_id: str
    scene_idx: int
    kind: str          # slide | group | speaker
    label: str
    frames: int
    clip: Path | None = None
    placeholder: bool = False
    info: dict | None = None
    image: Path | None = None
    chrome: Path | None = None
    video_rect: Rect | None = None
    crop: dict | None = None
    items: list = field(default_factory=list)
    subs: list = field(default_factory=list)
    ctx: Ctx | None = None
    preview_name: str = ""

    @property
    def dur(self):
        return self.frames / CFG["video"]["fps"]


def resolve_clip(scene) -> tuple[Path, bool]:
    rel = scene.get("clip") or ""
    p = resolve_media(rel, VIDEO_EXTS)
    if p is not None:
        return p, False
    name = Path(rel).name if rel else f"{scene.get('id')}.mp4"
    return make_placeholder(name, float(CFG["video"].get("placeholder_seconds", 50))), True


def resolve_t(v, D, default):
    if v is None or v == "":
        return default
    try:
        v = float(v)
    except Exception:
        return default
    return D + v if v < 0 else v


def build_timeline(L: Layout):
    fps = CFG["video"]["fps"]
    segs: list[Segment] = []
    sp = speaker_scenes()
    n_sp = len(sp)
    seen = set()
    for si, sc in enumerate(CFG["scenes"]):
        typ = sc.get("type")
        sid = sc.get("id") or f"scene{si}"
        if sid in seen:
            raise BuildError(f"Trùng id cảnh: {sid}")
        seen.add(sid)
        if typ not in ("opening", "speaker", "ending", "group", "slide"):
            raise BuildError(f"Cảnh '{sid}': type '{typ}' không hợp lệ (opening/speaker/ending/group).")
        if typ == "opening":
            ts = float(sc.get("title_seconds", 5) or 0)
            if ts > 0:
                segs.append(Segment(f"{sid}.title", sid, si, "slide", "slide tiêu đề", round(ts * fps),
                                    preview_name="1_tieu_de"))
            ms = float(sc.get("members_seconds", 7) or 0)
            if ms > 0:
                segs.append(Segment(f"{sid}.members", sid, si, "slide", "slide thành viên", round(ms * fps),
                                    preview_name="2_thanh_vien"))
        if typ in ("opening", "ending", "group", "speaker"):
            clip, ph = resolve_clip(sc)
            info = probe(clip)
            frames = max(1, round(info["dur"] * fps))
            kind = "speaker" if typ == "speaker" else "group"
            seg = Segment(sid if typ == "speaker" else f"{sid}.clip", sid, si, kind,
                          "người nói" if kind == "speaker" else "clip cả nhóm", frames, clip=clip,
                          placeholder=ph, info=info, preview_name="" if kind == "speaker" else "3_clip")
            if typ == "ending":
                seg.preview_name = "1_clip"
            if kind == "speaker":
                mid = sc.get("member")
                if mid not in CFG["members"]:
                    raise BuildError(f"Cảnh '{sid}': member '{mid}' không có trong members.")
                m = CFG["members"][mid]
                seg.ctx = Ctx(seg.id, hex2rgb(m.get("color")), m, sc, sp.index(sc) + 1, n_sp,
                              f"scenes[{sid}]")
                seg.video_rect = L.speaker
            else:
                seg.ctx = Ctx(seg.id, (120, 160, 220), {}, sc, 0, n_sp, f"scenes[{sid}]")
                seg.video_rect = L.group_video
            # điểm lấy nét (mặt)
            foc = sc.get("focus", "auto")
            if isinstance(foc, dict):
                focus = (float(foc.get("x", 0.5)), float(foc.get("y", 0.4)))
            else:
                focus = None
                if not ph:
                    focus = video_focus(clip, info["dur"], group=(kind == "group"))
                if focus is None:
                    focus = (0.5, 0.42)
            seg.crop = crop_params(info, seg.video_rect, focus, sc.get("zoom", 1.0), group=(kind == "group"))
            segs.append(seg)
        if typ == "ending":
            ts = float(sc.get("thanks_seconds", 5) or 0)
            if ts > 0:
                segs.append(Segment(f"{sid}.thanks", sid, si, "slide", "màn cảm ơn", round(ts * fps),
                                    preview_name="2_cam_on"))
    return segs


# =============================================================================
# Vẽ đồ hoạ cho từng đoạn
# =============================================================================

def render_graphics(segs, L: Layout):
    fps = CFG["video"]["fps"]
    T = float(CFG["video"].get("transition_seconds", 0.4))
    gdir = BUILD / "gfx"
    gdir.mkdir(parents=True, exist_ok=True)
    for seg in segs:
        sc = CFG["scenes"][seg.scene_idx]
        if seg.kind == "slide":
            if seg.id.endswith(".title"):
                im = render_title_slide(seg.id)
            elif seg.id.endswith(".members"):
                im = render_members_slide(seg.id)
            else:
                im = render_thanks_slide(seg.id, sc)
            seg.image = gdir / f"{seg.id}.png"
            im.convert("RGB").save(seg.image, compress_level=1)
            continue
        chrome = render_chrome(seg.id, L, seg.kind, sc, seg.ctx)
        seg.chrome = gdir / f"{seg.id}.chrome.png"
        chrome.save(seg.chrome, compress_level=1)
        D = seg.dur
        # ---- biểu đồ / ảnh ở ô phải
        if seg.kind == "speaker":
            for k, it in enumerate(sc.get("graphics") or []):
                typ = it.get("type")
                path = f"scenes[{seg.scene_id}].graphics[{k}]"
                if typ not in RENDERERS:
                    REPORT.warn(f"[{seg.id}] graphics[{k}]: type '{typ}' không hỗ trợ "
                                f"({', '.join(RENDERERS)}). Bỏ qua.")
                    continue
                s = resolve_t(it.get("start"), D, 0.0)
                e = resolve_t(it.get("end"), D, D)
                s2, e2 = clamp(s, 0, D), clamp(e, 0, D)
                if (s2, e2) != (s, e):
                    REPORT.warn(f"[{seg.id}] graphics[{k}] ({typ}): mốc {s:.1f}–{e:.1f}s vượt độ dài clip "
                                f"{D:.1f}s → cắt còn {s2:.1f}–{e2:.1f}s")
                if e2 - s2 < 1.0:
                    REPORT.warn(f"[{seg.id}] graphics[{k}] ({typ}): hiện quá ngắn ({e2 - s2:.1f}s), bỏ qua.")
                    continue
                ctx = Ctx(seg.id, seg.ctx.accent, seg.ctx.member, sc, seg.ctx.index, seg.ctx.n, path)
                item = Item(it, s2, e2, path=path)
                alen = anim_len(it)
                if e2 - s2 < alen + 0.5:
                    REPORT.warn(f"[{seg.id}] graphics[{k}] ({typ}): thời gian hiện ({e2 - s2:.1f}s) ngắn hơn "
                                f"hiệu ứng ({alen:.1f}s).")
                n = min(int(math.ceil(alen * fps)) + 1, max(1, round((e2 - s2) * fps)))
                # luôn vẽ khung cuối để ghi nhận kiểm tra hình học/tràn chữ
                item.final = render_item_frame(it, ctx, L.panel, (n - 1) / fps, record=True)
                photo_sig = [file_sig(p) for p in [resolve_media((it.get("data") or {}).get(x) or "", PHOTO_EXTS)
                                                   for x in ("image", "file")] if p]
                key = sha(it, L.panel.t(), ctx.accent, CFG["labels"], CFG["group"].get("name"), T, fps, n,
                          photo_sig, CODE_VERSION)
                fd = BUILD / "items" / f"{seg.id}_{k}_{key}"
                if not (fd / f"f_{n - 1:04d}.png").exists():
                    tmp = fd.with_name(fd.name + "_tmp")
                    shutil.rmtree(tmp, ignore_errors=True)
                    tmp.mkdir(parents=True)
                    for fi in range(n):
                        im = item.final if fi == n - 1 else render_item_frame(it, ctx, L.panel, fi / fps, False)
                        im.save(tmp / f"f_{fi:04d}.png", compress_level=1)
                    shutil.rmtree(fd, ignore_errors=True)
                    tmp.rename(fd)
                item.frames_dir, item.n_frames = fd, n
                seg.items.append(item)
            # cảnh báo chồng lấn
            its = sorted(seg.items, key=lambda x: x.start)
            for a_, b_ in zip(its, its[1:]):
                if b_.start < a_.end - 0.01:
                    REPORT.warn(f"[{seg.id}] '{a_.spec.get('type')}' ({a_.start:.1f}–{a_.end:.1f}s) chồng thời gian "
                                f"với '{b_.spec.get('type')}' ({b_.start:.1f}–{b_.end:.1f}s): cái sau đè lên.")
        elif sc.get("graphics"):
            REPORT.warn(f"[{seg.id}] cảnh cả nhóm không hỗ trợ 'graphics' (bỏ qua).")
        # ---- phụ đề (nhóm tự gõ)
        for k, sub in enumerate(sc.get("subtitles") or []):
            txt = opt(sub.get("text"))
            if not txt:
                continue
            s = clamp(resolve_t(sub.get("start"), D, 0.0), 0, D)
            e = clamp(resolve_t(sub.get("end"), D, D), 0, D)
            if e - s < 0.2:
                REPORT.warn(f"[{seg.id}] subtitles[{k}]: mốc thời gian không hợp lệ ({s:.1f}–{e:.1f}s).")
                continue
            im = render_subtitle(L, txt, seg.ctx.accent if seg.kind == "speaker" else (120, 160, 220), seg.id)
            p = gdir / f"{seg.id}.sub{k:03d}.png"
            im.save(p, compress_level=1)
            seg.subs.append(Sub(s, e, p))


# =============================================================================
# Kiểm tra + bảng thời lượng
# =============================================================================

def run_checks(segs, L: Layout) -> bool:
    ck = CFG.get("checks", {})
    W = L.W
    ok = True
    log("\n━━━ BẢNG THỜI LƯỢNG ━━━")
    rows = []
    by_scene = {}
    for s in segs:
        by_scene.setdefault(s.scene_idx, []).append(s)
    total = 0.0
    speaker_d = []
    for si, sc in enumerate(CFG["scenes"]):
        ss = by_scene.get(si, [])
        d = sum(x.dur for x in ss)
        total += d
        clip = next((x for x in ss if x.clip is not None), None)
        note = ""
        if clip is not None:
            note = "GIỮ CHỖ (chưa có clip)" if clip.placeholder else str(clip.clip.relative_to(ROOT)) \
                if str(clip.clip).startswith(str(ROOT)) else str(clip.clip)
        who = ""
        if sc.get("type") == "speaker":
            m = CFG["members"].get(sc.get("member"), {})
            who = m.get("short_name") or sc.get("member")
            speaker_d.append((who, d))
        rows.append((str(si), sc.get("id"), who, fmt_time(d), f"{d:6.1f}s", note))
        if len(ss) > 1:
            for x in ss:
                rows.append(("", "  └ " + x.label, "", fmt_time(x.dur), f"{x.dur:6.1f}s", ""))
    hdr = ("#", "Cảnh", "Người nói", "Thời lượng", "Giây", "Clip")
    widths = [max(len(str(r[i])) for r in rows + [hdr]) for i in range(len(hdr))]
    line = lambda r: "  ".join(str(v).ljust(widths[i]) for i, v in enumerate(r))
    log(line(hdr))
    log("-" * (sum(widths) + 10))
    for r in rows:
        log(line(r))
    log("-" * (sum(widths) + 10))
    log(f"TỔNG: {fmt_time(total)}  ({total:.1f} giây)")

    warns = []
    if total < ck.get("min_total_seconds", 180):
        warns.append(f"Tổng thời lượng {fmt_time(total)} < {fmt_time(ck.get('min_total_seconds', 180))} (đề yêu cầu 3–5 phút).")
    if total > ck.get("max_total_seconds", 300):
        warns.append(f"Tổng thời lượng {fmt_time(total)} > {fmt_time(ck.get('max_total_seconds', 300))} (đề yêu cầu 3–5 phút).")
    for who, d in speaker_d:
        if d < ck.get("min_speaker_seconds", 30):
            warns.append(f"{who} chỉ nói {d:.1f}s (< {ck.get('min_speaker_seconds', 30)}s).")
    if len(speaker_d) >= 2:
        lo = min(speaker_d, key=lambda x: x[1])
        hi = max(speaker_d, key=lambda x: x[1])
        ratio = hi[1] / lo[1] if lo[1] > 0 else float("inf")
        log(f"Người nói lâu nhất: {hi[0]} {hi[1]:.1f}s · ngắn nhất: {lo[0]} {lo[1]:.1f}s · tỉ lệ {ratio:.2f}")
        if ratio > ck.get("max_speaker_ratio", 1.5):
            warns.append(f"Chênh lệch thời lượng: {hi[0]} ({hi[1]:.1f}s) dài hơn {ratio:.2f} lần {lo[0]} "
                         f"({lo[1]:.1f}s) (> {ck.get('max_speaker_ratio', 1.5)}).")
    n_ph = sum(1 for s in segs if s.placeholder)
    if n_ph:
        warns.append(f"Có {n_ph} clip đang là VIDEO GIỮ CHỖ ({CFG['video'].get('placeholder_seconds', 50)}s/clip) "
                     f"→ số liệu thời lượng ở trên chưa phải thật.")

    # ---- hình học
    log("\n━━━ KIỂM TRA BỐ CỤC ━━━")
    geo_err = []
    frame = Rect(0, 0, L.W, L.H)
    ratio = L.speaker.w / W
    min_ratio = ck.get("min_speaker_width_ratio", 0.45)
    if ratio < min_ratio:
        geo_err.append(f"Ô người nói rộng {ratio:.1%} < {min_ratio:.0%} chiều rộng khung.")
    seg_rect = {s.id: s.video_rect for s in segs if s.video_rect is not None}
    for seg_id, name, r in REPORT.elements:
        vr = seg_rect.get(seg_id)
        if vr is not None and r.intersects(vr):
            geo_err.append(f"[{seg_id}] '{name}' {r.t()} ĐÈ lên vùng video {vr.t()}")
        if not frame.contains(r):
            geo_err.append(f"[{seg_id}] '{name}' {r.t()} ra ngoài khung hình")
    overflow = []
    for tx in REPORT.texts:
        vr = seg_rect.get(tx["seg"])
        if tx["ink"] is not None and vr is not None and tx["ink"].intersects(vr):
            geo_err.append(f"[{tx['seg']}] chữ '{tx['name']}' đè lên vùng video")
        if tx["ink"] is not None and not frame.contains(tx["ink"]):
            overflow.append(tx)
        elif not tx["fits"]:
            overflow.append(tx)
    n_el = len(REPORT.elements)
    n_tx = len(REPORT.texts)
    log(f"Ô người nói: {L.speaker.w}×{L.speaker.h}px = {ratio:.1%} chiều rộng (yêu cầu ≥ {min_ratio:.0%}) "
        f"{'✓' if ratio >= min_ratio else '✗'}")
    log(f"Bảng tên + thanh trên nằm trong lớp nền tĩnh → hiện suốt thời gian người nói ✓")
    if geo_err:
        ok = False
        for e in geo_err:
            log(f"  ✗ {e}")
    else:
        log(f"Không phần tử nào đè lên vùng video người nói ({n_el} khối đồ hoạ đã kiểm) ✓")
    if overflow:
        ok = False
        for tx in overflow:
            log(f"  ✗ [{tx['seg']}] chữ tràn khung: '{tx['name']}' = \"{tx['text'][:40]}\" "
                f"({tx['reason'] or 'ra ngoài khung hình'}, cỡ {tx['size']}px) → rút gọn chữ")
    else:
        log(f"Không chữ nào tràn khung ({n_tx} dòng/khối chữ đã kiểm) ✓")
    for ch in REPORT.charts:
        mark = "✓" if ch["ok"] else "✗"
        log(f"Biểu đồ {ch['kind']} [{ch['seg']}] vẽ đúng tỉ lệ số liệu {ch['values']} {mark}")
        if not ch["ok"]:
            ok = False

    if REPORT.empty:
        log(f"\n━━━ TRƯỜNG CHƯA ĐIỀN (đang hiện {PH}) : {len(REPORT.empty)} ━━━")
        for p in REPORT.empty:
            log(f"  · {p}")
    allw = warns + REPORT.warnings
    if allw:
        log("\n━━━ CẢNH BÁO ━━━")
        for w in allw:
            log(f"  ⚠ {w}")
    return ok


# =============================================================================
# Ảnh tĩnh duyệt bố cục (--preview)
# =============================================================================

def preview_times(seg: Segment):
    fps = CFG["video"]["fps"]
    if seg.kind == "slide":
        return [("", 0.0)]
    out = []
    if seg.kind == "speaker" and seg.ctx.index == 1:
        free = 1.0
        for it in sorted(seg.items, key=lambda x: x.start):
            if it.start <= free + 0.5 < it.end:
                free = it.end + 1.0
        if free < seg.dur:
            out.append(("0_the_tieu_de", free))
    for it in seg.items:
        t = min(it.start + (it.n_frames - 1) / fps + 0.6, it.end - 0.5)
        out.append((it.spec.get("type"), max(it.start, t)))
    if not out:
        out.append(("", seg.dur / 2))
    return out


def extract_frame(seg: Segment, t: float, out: Path):
    run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", seg.clip, "-frames:v", "1",
         "-vf", crop_filter(seg.crop), out])
    return Image.open(out).convert("RGB")


def compose_still(seg: Segment, t: float, tmpdir: Path) -> Image.Image:
    fps = CFG["video"]["fps"]
    W, H = CFG["video"]["width"], CFG["video"]["height"]
    if seg.kind == "slide":
        return Image.open(seg.image).convert("RGB")
    base = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    fr = extract_frame(seg, min(t, seg.info["dur"] - 0.05), tmpdir / f"{seg.id}.png")
    base.paste(fr, (int(seg.video_rect.x), int(seg.video_rect.y)))
    base.alpha_composite(Image.open(seg.chrome).convert("RGBA"))
    T = float(CFG["video"].get("transition_seconds", 0.4))
    for it in seg.items:
        if it.start <= t < it.end:
            k = min(it.n_frames - 1, int((t - it.start) * fps))
            im = Image.open(it.frames_dir / f"f_{k:04d}.png").convert("RGBA")
            if it.end < seg.dur - 0.05 and t > it.end - T:
                a = im.getchannel("A").point(lambda v: int(v * clamp((it.end - t) / T)))
                im.putalpha(a)
            p = CFG_PANEL
            base.alpha_composite(im, (int(p.x), int(p.y)))
    for sb in seg.subs:
        if sb.start <= t < sb.end:
            base.alpha_composite(Image.open(sb.png).convert("RGBA"), (int(CFG_SUBS.x), int(CFG_SUBS.y)))
    return base.convert("RGB")


CFG_PANEL = None
CFG_SUBS = None


def do_preview(segs):
    pdir = ROOT / "preview"
    pdir.mkdir(exist_ok=True)
    for old in pdir.glob("*.png"):
        old.unlink()
    shots = []
    with tempfile.TemporaryDirectory() as td:
        for seg in segs:
            for typ, t in preview_times(seg):
                im = compose_still(seg, t, Path(td))
                nm = f"{seg.scene_idx:02d}_{seg.scene_id}"
                if seg.preview_name:
                    nm += f"_{seg.preview_name}"
                if typ:
                    nm += f"_{typ}"
                p = pdir / f"{nm}.png"
                im.save(p)
                shots.append((p, f"{nm}  @ {t:.1f}s"))
    # trang tổng quan
    cols, tw, th = 3, 640, 360
    rows_ = math.ceil(len(shots) / cols)
    sheet = Image.new("RGB", (cols * tw + (cols + 1) * 16, rows_ * (th + 44) + 16), (30, 34, 42))
    d = ImageDraw.Draw(sheet)
    f = ImageFont.truetype(str(FONTS / FONT_FILES[700]), 20)
    for i, (p, cap) in enumerate(shots):
        r, c_ = divmod(i, cols)
        x, y = 16 + c_ * (tw + 16), 16 + r * (th + 44)
        sheet.paste(Image.open(p).resize((tw, th), Image.LANCZOS), (x, y))
        d.text((x, y + th + 8), cap, font=f, fill=(230, 230, 230))
    sheet.save(pdir / "_tong_quan.png")
    log(f"\n✓ Đã xuất {len(shots)} ảnh duyệt bố cục vào preview/ (xem nhanh: preview/_tong_quan.png)")


# =============================================================================
# Render video
# =============================================================================

def loudnorm_measure(clip: Path, ln):
    k = "loud|" + json.dumps(file_sig(clip)) + json.dumps(ln, sort_keys=True)
    c = FACE_CACHE.get(k) if FACE_CACHE else None
    if c is not None:
        return c
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(clip), "-vn", "-af",
                        f"loudnorm=I={ln['I']}:TP={ln['TP']}:LRA={ln['LRA']}:print_format=json", "-f", "null", "-"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=ROOT)
    err = p.stderr.decode("utf-8", "replace")
    m = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", err, re.S)
    res = json.loads(m[-1]) if m else {}
    if FACE_CACHE:
        FACE_CACHE.set(k, res)
    return res


def render_audio(seg: Segment, out: Path):
    sr = 48000
    n_samples = seg.frames * sr // CFG["video"]["fps"]
    if seg.kind == "slide" or not seg.info.get("has_audio"):
        with wave.open(str(out), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes(b"\x00\x00\x00\x00" * n_samples)
        return
    ln = CFG["video"].get("loudnorm") or {"I": -16, "TP": -1.5, "LRA": 11}
    af = ["asetpts=PTS-STARTPTS"]
    meas = {} if seg.placeholder else loudnorm_measure(seg.clip, ln)
    try:
        ii = float(meas.get("input_i", "-inf"))
    except Exception:
        ii = float("-inf")
    if meas and ii > -60:
        af.append(f"loudnorm=I={ln['I']}:TP={ln['TP']}:LRA={ln['LRA']}:measured_I={meas['input_i']}:"
                  f"measured_TP={meas['input_tp']}:measured_LRA={meas['input_lra']}:"
                  f"measured_thresh={meas['input_thresh']}:offset={meas['target_offset']}:linear=true")
    elif not seg.placeholder:
        REPORT.warn(f"[{seg.id}] tiếng quá nhỏ/không có tiếng → không chuẩn hoá âm lượng.")
    af += ["aresample=48000", "aformat=sample_fmts=s16:channel_layouts=stereo", "apad",
           f"atrim=end_sample={n_samples}"]
    run(["ffmpeg", "-v", "error", "-y", "-i", seg.clip, "-vn", "-af", ",".join(af), "-ar", sr, "-ac", 2,
         "-c:a", "pcm_s16le", out])


def render_video(seg: Segment, out: Path, L: Layout):
    v = CFG["video"]
    fps, W, H = v["fps"], v["width"], v["height"]
    enc = ["-c:v", "libx264", "-preset", v.get("preset", "veryfast"), "-crf", "14", "-pix_fmt", "yuv420p",
           "-r", fps, "-frames:v", seg.frames, "-an"]
    if seg.kind == "slide":
        run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-framerate", fps, "-i", seg.image,
             "-vf", "format=yuv420p", "-tune", "stillimage"] + enc + [out])
        return
    T = float(v.get("transition_seconds", 0.4))
    D = seg.dur
    inputs = ["-i", seg.clip, "-i", seg.chrome]
    fc = [f"color=c=black:s={W}x{H}:r={fps}:d={D + 1:.3f}[base]",
          f"[0:v]setpts=PTS-STARTPTS,fps={fps},{crop_filter(seg.crop)},format=yuv420p,"
          f"tpad=stop_mode=clone:stop_duration=2[vid]",
          f"[base][vid]overlay={int(seg.video_rect.x)}:{int(seg.video_rect.y)}:eof_action=repeat[b0]",
          f"[1:v]format=yuva420p,loop=loop=-1:size=1:start=0,setpts=N/{fps}/TB[ch]",
          "[b0][ch]overlay=0:0:format=auto[b1]"]
    cur, idx = "b1", 2
    for it in seg.items:
        inputs += ["-framerate", fps, "-i", it.frames_dir / "f_%04d.png"]
        total_f = max(1, round((it.end - it.start) * fps))
        hold = (total_f - it.n_frames) / fps
        chain = f"[{idx}:v]format=yuva420p"
        if hold > 0:
            chain += f",tpad=stop_mode=clone:stop_duration={hold:.4f}"
        chain += f",trim=end_frame={total_f},setpts=PTS-STARTPTS+{it.start:.4f}/TB"
        if it.end < D - 0.05 and T > 0:
            chain += f",fade=t=out:st={it.end - T:.4f}:d={T:.3f}:alpha=1"
        fc.append(chain + f"[i{idx}]")
        fc.append(f"[{cur}][i{idx}]overlay={int(L.panel.x)}:{int(L.panel.y)}:eof_action=pass:format=auto[b{idx}]")
        cur = f"b{idx}"
        idx += 1
    for sb in seg.subs:
        inputs += ["-i", sb.png]
        fc.append(f"[{idx}:v]format=yuva420p,loop=loop=-1:size=1:start=0,setpts=N/{fps}/TB[s{idx}]")
        fc.append(f"[{cur}][s{idx}]overlay={int(L.subs.x)}:{int(L.subs.y)}:format=auto:"
                  f"enable='between(t,{sb.start:.3f},{sb.end:.3f})'[b{idx}]")
        cur = f"b{idx}"
        idx += 1
    fc.append(f"[{cur}]format=yuv420p[vout]")
    run(["ffmpeg", "-v", "error", "-y"] + inputs + ["-filter_complex", ";".join(fc), "-map", "[vout]"] + enc + [out])


def file_hash(p: Path):
    h = hashlib.sha1()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def seg_key(seg: Segment, L: Layout):
    parts = [CODE_VERSION, seg.kind, seg.frames, CFG["video"], seg.crop, seg.video_rect.t() if seg.video_rect else None]
    if seg.image:
        parts.append(file_hash(seg.image))
    if seg.chrome:
        parts.append(file_hash(seg.chrome))
    if seg.clip:
        parts.append(file_sig(seg.clip))
    for it in seg.items:
        parts.append([str(it.frames_dir.name), it.start, it.end, it.n_frames])
    for sb in seg.subs:
        parts.append([file_hash(sb.png), sb.start, sb.end])
    parts.append(L.panel.t())
    parts.append(L.subs.t() if L.subs else None)
    return sha(*parts)


def do_render(segs, L: Layout, out_path: Path):
    v = CFG["video"]
    fps = v["fps"]
    T = float(v.get("transition_seconds", 0.4))
    sdir = BUILD / "seg"
    sdir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    vids, auds = [], []
    for i, seg in enumerate(segs, 1):
        key = seg_key(seg, L)
        vo = sdir / f"{seg.id}_{key}.mp4"
        ao = sdir / f"{seg.id}_{sha(key, 'a', CFG['video'].get('loudnorm'))}.wav"
        st = time.time()
        if not vo.exists():
            tmp = vo.with_name(vo.stem + "_tmp.mp4")
            render_video(seg, tmp, L)
            tmp.replace(vo)
            tag = f"{time.time() - st:5.1f}s"
        else:
            tag = "  (cache)"
        if not ao.exists():
            tmp = ao.with_name(ao.stem + "_tmp.wav")
            render_audio(seg, tmp)
            tmp.replace(ao)
        log(f"  [{i:2d}/{len(segs)}] {seg.id:<20} {fmt_time(seg.dur):>7}  {tag}")
        vids.append(vo)
        auds.append(ao)
    # ghép tiếng (chính xác từng mẫu)
    full_wav = BUILD / "audio_full.wav"
    with wave.open(str(full_wav), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        for a in auds:
            with wave.open(str(a), "rb") as r:
                w.writeframes(r.readframes(r.getnframes()))
    total = sum(s.dur for s in segs)
    inputs = []
    for vf in vids:
        inputs += ["-i", vf]
    inputs += ["-i", full_wav]
    ai = len(vids)
    fc = []
    if T > 0 and len(vids) > 1:
        for k in range(len(vids)):
            pad = f",tpad=stop_mode=clone:stop_duration={T:.3f}" if k < len(vids) - 1 else ""
            fc.append(f"[{k}:v]settb=AVTB,setpts=PTS-STARTPTS{pad}[v{k}]")
        prev, off = "v0", 0.0
        for k in range(1, len(vids)):
            off += segs[k - 1].dur
            fc.append(f"[{prev}][v{k}]xfade=transition=fade:duration={T:.3f}:offset={off:.4f}[x{k}]")
            prev = f"x{k}"
        vout = prev
    else:
        fc.append("".join(f"[{k}:v]" for k in range(len(vids))) + f"concat=n={len(vids)}:v=1:a=0[vc]")
        vout = "vc"
    aout = f"{ai}:a"
    mus = CFG.get("music") or {}
    if mus.get("enabled") and mus.get("file"):
        mp = resolve_media(mus["file"], [".mp3", ".m4a", ".wav", ".aac", ".ogg"])
        if mp:
            inputs += ["-stream_loop", "-1", "-i", mp]
            vol = float(mus.get("volume", 0.05))
            fc.append(f"[{ai + 1}:a]volume={vol},atrim=0:{total:.3f},afade=t=out:st={max(0, total - 3):.3f}:d=3[mus]")
            fc.append(f"[{ai}:a][mus]amix=inputs=2:duration=first:normalize=0[aout]")
            aout = "[aout]"
        else:
            REPORT.warn(f"Không tìm thấy nhạc nền {mus['file']} → bỏ qua nhạc.")
    log("  Ghép các cảnh + chuyển cảnh ...")
    tmp_out = out_path.with_name(out_path.stem + "_tmp.mp4")
    run(["ffmpeg", "-v", "error", "-y"] + inputs + ["-filter_complex", ";".join(fc), "-map", f"[{vout}]",
         "-map", aout, "-c:v", "libx264", "-preset", v.get("preset", "veryfast"), "-crf", v.get("crf", 18),
         "-pix_fmt", "yuv420p", "-r", fps, "-c:a", "aac", "-b:a", v.get("audio_bitrate", "192k"),
         "-ar", 48000, "-t", f"{total:.3f}", "-movflags", "+faststart", tmp_out])
    tmp_out.replace(out_path)
    info = probe(out_path)
    log(f"\n✓ Xong: {out_path.name}  ({fmt_time(info['dur'])}, {out_path.stat().st_size / 1e6:.1f} MB, "
        f"{time.time() - t0:.0f}s)")


# =============================================================================
# main
# =============================================================================

def main():
    global CFG, PH, FACE_CACHE, CFG_PANEL, CFG_SUBS
    ap = argparse.ArgumentParser(description="Dựng video thuyết trình nhóm từ config.json")
    ap.add_argument("--preview", action="store_true", help="chỉ xuất ảnh tĩnh từng cảnh vào preview/")
    ap.add_argument("--config", default="config.json", help="đường dẫn config (mặc định config.json)")
    ap.add_argument("--out", default="out.mp4", help="file video xuất ra (mặc định out.mp4)")
    args = ap.parse_args()

    try:
        check_tools()
        cfg_path = Path(args.config)
        if not cfg_path.is_absolute():
            cfg_path = ROOT / cfg_path
        try:
            CFG = json.loads(cfg_path.read_text("utf-8"))
        except json.JSONDecodeError as e:
            raise BuildError(f"config.json sai cú pháp JSON ở dòng {e.lineno}, cột {e.colno}: {e.msg}\n"
                             f"(hay gặp: thiếu dấu phẩy, thừa dấu phẩy cuối, dùng nháy đơn thay vì nháy kép)")
        CFG.setdefault("video", {})
        for k, dv in dict(width=1920, height=1080, fps=30).items():
            CFG["video"].setdefault(k, dv)
        CFG.setdefault("labels", {})
        PH = CFG["labels"].get("placeholder") or "【điền】"
        BUILD.mkdir(exist_ok=True)
        FACE_CACHE = Cache(BUILD / "cache.json")
        ensure_fonts()
        if cv2 is None:
            log("• Chưa có OpenCV 4.x → không tự tìm mặt; dùng tâm khung (chỉnh 'focus' trong config nếu cần).")

        has_subs = any(opt(sb.get("text")) for sc in CFG["scenes"] for sb in (sc.get("subtitles") or []))
        L = compute_layout(has_subs)
        CFG_PANEL, CFG_SUBS = L.panel, L.subs
        log("• Đọc clip ...")
        segs = build_timeline(L)
        log("• Vẽ đồ hoạ ...")
        render_graphics(segs, L)
        ok = run_checks(segs, L)
        if args.preview:
            do_preview(segs)
            if not ok:
                log("\n✗ Có lỗi bố cục ở trên — sửa config rồi chạy lại.")
                return 1
            return 0
        if not ok:
            log("\n✗ Có lỗi bố cục (đè video / tràn chữ) — vẫn render nhưng hãy sửa config.")
        log("\n━━━ RENDER ━━━")
        out = Path(args.out)
        if not out.is_absolute():
            out = ROOT / out
        do_render(segs, L, out)
        return 0
    except BuildError as e:
        log(f"\n✗ LỖI: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
