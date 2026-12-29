"""Chinese-labelled preview image composition for batch proposals (before/after, face strip, overview)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONT_PATH = r"C:\Windows\Fonts\msyh.ttc"
BG = "#17191D"
FG = "#E6E9EF"
SUB = "#AEB6C2"
ACCENT = "#7FB3FF"


def cjk_font(size: int):
    for path in (FONT_PATH, r"C:\Windows\Fonts\simhei.ttf"):
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                pass
    return ImageFont.load_default()


def to_u8(arr: np.ndarray) -> np.ndarray:
    return np.round(np.clip(np.asarray(arr, dtype=np.float32), 0.0, 1.0) * 255.0).astype(np.uint8)


def draw_text_cn(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, size: int = 22, fill: str = FG) -> None:
    """Draw Chinese text with the local Microsoft YaHei font (fallback: PIL default)."""
    font = cjk_font(size)
    draw.text(xy, str(text), font=font, fill=fill)


def _fit_image(arr_u8: np.ndarray, width: int, height: int) -> Image.Image:
    if arr_u8.dtype != np.uint8:
        arr_u8 = to_u8(arr_u8)
    h, w = arr_u8.shape[:2]
    scale = min(width / float(max(w, 1)), height / float(max(h, 1)))
    tw, th = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    resized = cv2.resize(arr_u8, (tw, th), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    cell = Image.new("RGB", (width, height), "#0E1013")
    cell.paste(Image.fromarray(resized), ((width - tw) // 2, (height - th) // 2))
    return cell


def _save_jpeg(img: Image.Image, out_path: Path, quality: int = 92) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp{out_path.suffix}")
    img.save(tmp, quality=quality)
    os.replace(tmp, out_path)
    return out_path


def make_before_after_panel(
    before: np.ndarray,
    after: np.ndarray,
    out_path: Path,
    scheme_name: str,
    snow_line: str,
    *,
    snow_enabled: bool,
) -> Path:
    """Left original / right edited (incl. snow) with scheme name + explicit synthetic snow state labels."""
    b, a = to_u8(before), to_u8(after)
    panel_h = 520
    scale = panel_h / float(max(1, b.shape[0]))
    bw = max(64, int(round(b.shape[1] * scale)))
    aw = max(64, int(round(a.shape[1] * scale)))
    b_img = cv2.resize(b, (bw, panel_h), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    a_img = cv2.resize(a, (aw, panel_h), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    gutter, header = 14, 86
    canvas = Image.new("RGB", (bw + aw + gutter, panel_h + header), BG)
    canvas.paste(Image.fromarray(b_img), (0, header))
    canvas.paste(Image.fromarray(a_img), (bw + gutter, header))
    draw = ImageDraw.Draw(canvas)
    draw_text_cn(draw, (16, 12), "原图", 22, FG)
    draw_text_cn(draw, (bw + gutter + 16, 12), f"{scheme_name} · 修后{'（含合成雪）' if snow_enabled else ''}", 22, FG)
    draw_text_cn(draw, (16, 46), "方案预览对比 | Before / After", 17, SUB)
    draw_text_cn(draw, (bw + gutter + 16, 46), snow_line, 17, ACCENT if snow_enabled else SUB)
    return _save_jpeg(canvas, out_path)


def make_face_compare_strip(
    before: np.ndarray,
    afters: list[np.ndarray],
    labels: list[str],
    union_box: tuple[int, int, int, int],
    out_path: Path,
) -> Path | None:
    """Horizontal strip: original + each scheme, same crop box, column headers with scheme name/id."""
    b = to_u8(before)
    h, w = b.shape[:2]
    x0, y0, x1, y1 = union_box
    x0, y0 = max(0, int(x0)), max(0, int(y0))
    x1, y1 = min(w, int(x1)), min(h, int(y1))
    if x1 - x0 < 16 or y1 - y0 < 16:
        return None
    target_h = 460
    cw, ch = x1 - x0, y1 - y0
    scale = target_h / float(ch)
    tw = max(32, int(round(cw * scale)))
    header, gutter = 60, 12
    n = 1 + len(afters)
    canvas = Image.new("RGB", (tw * n + gutter * (n - 1), target_h + header), BG)
    crop_b = cv2.resize(b[y0:y1, x0:x1], (tw, target_h), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    canvas.paste(Image.fromarray(crop_b), (0, header))
    draw = ImageDraw.Draw(canvas)
    draw_text_cn(draw, (12, 16), "原图（统一裁剪）", 20, FG)
    for i, (arr, label) in enumerate(zip(afters, labels), start=1):
        a = to_u8(arr)
        crop_a = cv2.resize(a[y0:y1, x0:x1], (tw, target_h), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
        x = i * (tw + gutter)
        canvas.paste(Image.fromarray(crop_a), (x, header))
        draw_text_cn(draw, (x + 12, 16), label, 20, FG)
    return _save_jpeg(canvas, out_path)


def make_overview(
    rows: list[dict[str, Any]],
    schemes: list[dict[str, str]],
    out_path: Path,
) -> Path:
    """Matrix overview: rows=representative images; cols=原图 + each scheme; explicit snow-state footers.

    rows[*]: {"image_id", "scene", "before": u8, "afters": [u8, ...], "snow_lines": [str, ...], "tags": [str, ...]}
    schemes: [{"id","name"}]
    """
    n_schemes = len(schemes)
    cell_w, cell_h = 320, 270
    header_h, row_header_w, footer_h = 68, 190, 56
    width = row_header_w + cell_w * (1 + n_schemes)
    height = header_h + len(rows) * (cell_h + footer_h)
    canvas = Image.new("RGB", (width, height), BG)
    draw = ImageDraw.Draw(canvas)
    draw_text_cn(draw, (10, 22), "代表图 / 场景", 19, SUB)
    col_titles = ["原图 Before"] + [f"{s['name']}" for s in schemes]
    sub_titles = [""] + [f"方案 id: {s['id']}" for s in schemes]
    for c, title in enumerate(col_titles):
        x = row_header_w + c * cell_w + 10
        draw_text_cn(draw, (x, 8 + 2), title[:16], 18, FG)
        if sub_titles[c]:
            draw_text_cn(draw, (x, 36), sub_titles[c], 14, SUB)
    for r, row in enumerate(rows):
        y = header_h + r * (cell_h + footer_h)
        draw_text_cn(draw, (10, y + 12), str(row.get("image_id", "")), 20, FG)
        draw_text_cn(draw, (10, y + 42), f"场景: {row.get('scene', 'unknown')}", 17, SUB)
        draw_text_cn(draw, (10, y + 68), "代表图", 16, SUB)
        before = _fit_image(row["before"], cell_w - 8, cell_h - 8)
        canvas.paste(before, (row_header_w + 4, y + 4))
        for c, after in enumerate(row.get("afters", [])):
            x = row_header_w + (c + 1) * cell_w
            canvas.paste(_fit_image(after, cell_w - 8, cell_h - 8), (x + 4, y + 4))
            fy = y + cell_h
            tag = row.get("tags", [""] * n_schemes)[c] if c < len(row.get("tags", [])) else ""
            draw_text_cn(draw, (x + 8, fy + 4), f"{schemes[c]['id']} · {tag}", 14, FG)
            snow_line = row.get("snow_lines", [""] * n_schemes)[c]
            draw_text_cn(draw, (x + 8, fy + 26), snow_line, 14, ACCENT if "已添加" in snow_line else SUB)
    return _save_jpeg(canvas, out_path, quality=92)
