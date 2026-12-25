"""把雷达实况图 + 推送文案拼装成"短临提醒"卡片图（PNG），供 ai_forecaster_alert_tool 展示。

版式参考 sz121 APP：浅色渐变横幅 + 深绿色"▶ 标题"逐条罗列；分段完全由 alert_text
里的 "▶ ……" 行决定，文案格式变了卡片自动跟着变。
字体固定用内置 HarmonyOS Sans SC（data/fonts/，由 woff2 离线转换，见 scripts/convert_fonts.py），
不依赖系统字体。data/mascots/avatar.png 存在时贴到第一分段左侧，缺失则跳过。
"""

from __future__ import annotations

import io
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
MASCOT_DIR = DATA_DIR / "mascots"

# 尺寸按 720px 宽的设计基准，统一乘 SCALE 原生高分辨率绘制（非画完再放大）。
SCALE = 1.5


def _px(v: float) -> int:
    return round(v * SCALE)


CARD_WIDTH = _px(720)
PADDING = _px(20)

BANNER_H = _px(56)
BANNER_TITLE_SIZE = _px(27)
DATE_SIZE = _px(24)
SECTION_TITLE_SIZE = _px(26)
BODY_SIZE = _px(19)

RADAR_IMG_GAP = _px(14)      # "雷达实况"标题条 -> 雷达图 的间距
AI_CONTENT_GAP = _px(16)     # "AI预报员短临提醒"标题条 -> 正文（含外框顶边）的间距
TITLE_GAP = _px(48)          # 小标题 -> 正文第一行的间距（比正文行距大）
BODY_PITCH = _px(26)         # 正文本身换行的行距（比之前紧一点）
HIGHLIGHT_PITCH = _px(44)    # 高亮数值行（"最大…"）之间、以及它与上方正文之间的行距
BLOCK_GAP_EXTRA = _px(15)    # 下一个分段标题前的额外间距（分段之间的呼吸感）

# "AI预报员短临提醒"外框：细灰线，只包标题条下方的正文，不贴卡片边缘。
SECTION_BORDER_MARGIN = _px(16)     # 外框距卡片左右/下边缘的空白
SECTION_BORDER_BOTTOM_GAP = _px(14)  # 最后一行内容 -> 外框下边线 的空白
SECTION_BORDER_RADIUS = _px(5)
SECTION_BORDER_WIDTH = 1             # 固定 1px，不随 SCALE 放大——要的就是"细"

# 正文文字距外框的内间距，比 PADDING 大一些，避免文字紧贴边框线。
AI_TEXT_MARGIN = _px(20 + 16)

MASCOT_LEFT = _px(8)      # 吉祥物左边界，比外框还靠边——允许压在外框线上，不用完全内缩
MASCOT_COL_W = _px(190)
MASCOT_COL_H = _px(140)   # 比第一段文字（标题+2行正文）略高一点即可，太高会盖住下一段文字

_BG = (255, 255, 255)
_BANNER_LEFT = (66, 191, 153)
_BANNER_RIGHT = (255, 255, 255)
_BANNER_TITLE = (43, 45, 44)
_SECTION_GREEN = (38, 108, 76)
_DATE_COLOR = (78, 127, 108)
_BODY_COLOR = (34, 34, 34)
_SECTION_BORDER = (205, 205, 205)

_HIGHLIGHT_PREFIX = "最大"

FONT_DIR = DATA_DIR / "fonts"

# 首选内置 HarmonyOS Sans SC ttf（随镜像打包，预览与生产一致）；其余为缺失时的兜底。
_FONT_CANDIDATES = [
    str(FONT_DIR / "HarmonyOS_Sans_SC_Regular.ttf"),
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
]

# Medium 字重：大标题/日期/小标题用它，比 Regular 稍粗，不需要靠描边模拟。
_MEDIUM_FONT_CANDIDATES = [
    str(FONT_DIR / "HarmonyOS_Sans_SC_Medium.ttf"),
    "C:/Windows/Fonts/msyhbd.ttc",
]


def _find_font_path(candidates: List[str]) -> Optional[str]:
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


_FONT_PATH = _find_font_path(_FONT_CANDIDATES)
_MEDIUM_FONT_PATH = _find_font_path(_MEDIUM_FONT_CANDIDATES) or _FONT_PATH
_FONT_CACHE: Dict[Tuple[int, bool], ImageFont.FreeTypeFont] = {}

if _FONT_PATH is None:
    log.warning(
        "未找到中文字体，卡片文字可能显示为方块。"
        "预期内置 data/fonts/HarmonyOS_Sans_SC_Regular.ttf，请检查是否随镜像一起打包。"
    )


def _font(size: int, medium: bool = False) -> ImageFont.FreeTypeFont:
    key = (size, medium)
    f = _FONT_CACHE.get(key)
    if f is not None:
        return f
    path = _MEDIUM_FONT_PATH if medium else _FONT_PATH
    f = ImageFont.truetype(path, size) if path else ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def _text_width(draw: "ImageDraw.ImageDraw", text: str, font) -> int:
    return int(draw.textlength(text, font=font))


def _ink_bbox(draw, text: str, font) -> Tuple[int, int, int, int]:
    """文字实际墨迹包围盒（相对绘制原点），用于按视觉居中而非字体名义行高居中。"""
    return draw.textbbox((0, 0), text, font=font)


def _centered_y(draw, text: str, font, band_top: float, band_h: float) -> float:
    """让文字的墨迹（而非字体名义行高）在 [band_top, band_top+band_h] 区间里居中，返回绘制用的 y。"""
    _, top, _, bottom = _ink_bbox(draw, text, font)
    ink_h = bottom - top
    return band_top + (band_h - ink_h) / 2 - top


def _wrap_text(draw, text: str, font, max_width: int) -> List[str]:
    """按像素宽度换行；逐字符换行（中文无天然分词，这样最稳）。"""
    text = text.strip()
    if not text:
        return []
    lines: List[str] = []
    current = ""
    for ch in text:
        trial = current + ch
        if current == "" or _text_width(draw, trial, font) <= max_width:
            current = trial
        else:
            lines.append(current)
            current = ch
    if current:
        lines.append(current)
    return lines


@dataclass
class AlertBlock:
    title: str
    lines: List[str] = field(default_factory=list)
    township: Optional[List[Tuple[str, str]]] = None


def _parse_alert_blocks(text: str) -> List[AlertBlock]:
    """把推送原文按 "▶ 标题：内容" 逐条拆成分段，文案格式演变时卡片自动跟随。

    "▶ 具体影响乡镇（街道）如下" 之后的行识别成 (区县, 明细) 列表。
    """
    blocks: List[AlertBlock] = []
    cur: Optional[AlertBlock] = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("【"):
            continue
        if line.startswith("▶"):
            content = line[1:].strip()
            if "：" in content:
                title, first = content.split("：", 1)
                cur = AlertBlock(title=title.strip())
                if first.strip():
                    cur.lines.append(first.strip())
            else:
                cur = AlertBlock(title=content, township=[])
            blocks.append(cur)
            continue
        if cur is None:
            continue
        if cur.township is not None:
            sep = "：" if "：" in line else (":" if ":" in line else "")
            if sep:
                name, detail = line.split(sep, 1)
            else:
                name, detail = line, ""
            cur.township.append((name.strip(), detail.strip()))
        else:
            cur.lines.append(line)
    return blocks


def _paste_mascot(card: Image.Image, name: str, box: Tuple[int, int, int, int]) -> bool:
    """把 data/mascots/{name}.png 按比例贴到 box 内（居中，保留透明通道）；文件不存在则跳过。"""
    path = MASCOT_DIR / f"{name}.png"
    if not path.is_file():
        return False
    try:
        icon = Image.open(path).convert("RGBA")
    except Exception as e:
        log.warning("加载吉祥物图片失败 %s: %s", path, e)
        return False
    x0, y0, x1, y1 = box
    bw, bh = max(1, x1 - x0), max(1, y1 - y0)
    scale = min(bw / icon.width, bh / icon.height)
    nw, nh = max(1, int(icon.width * scale)), max(1, int(icon.height * scale))
    icon = icon.resize((nw, nh), Image.LANCZOS)
    px, py = x0 + (bw - nw) // 2, y0 + (bh - nh) // 2
    card.paste(icon, (px, py), icon)
    return True


def _draw_banner(draw: "ImageDraw.ImageDraw", y: int, title: str,
                  date_text: str = "") -> None:
    """浅色渐变横幅（左深右白）+ 左侧深色标题（+ 可选右侧日期）。"""
    w = CARD_WIDTH
    for x in range(w):
        t = min(1.0, x / (0.92 * w))
        r = int(_BANNER_LEFT[0] + (_BANNER_RIGHT[0] - _BANNER_LEFT[0]) * t)
        g = int(_BANNER_LEFT[1] + (_BANNER_RIGHT[1] - _BANNER_LEFT[1]) * t)
        b = int(_BANNER_LEFT[2] + (_BANNER_RIGHT[2] - _BANNER_LEFT[2]) * t)
        draw.line([(x, y), (x, y + BANNER_H)], fill=(r, g, b))
    font_title = _font(BANNER_TITLE_SIZE, medium=True)
    ty = _centered_y(draw, title, font_title, y, BANNER_H)
    draw.text((PADDING, ty), title, font=font_title, fill=_BANNER_TITLE)
    if date_text:
        font_date = _font(DATE_SIZE, medium=True)
        dw = draw.textlength(date_text, font=font_date)
        dy = _centered_y(draw, date_text, font_date, y, BANNER_H)
        draw.text((w - PADDING - dw, dy), date_text, font=font_date, fill=_DATE_COLOR)


def _draw_bullet_title(draw, x: int, y: int, title: str, font, band_h: float) -> int:
    """深绿色实心右向三角 + 标题，两者按文字实际墨迹居中对齐；返回标题右边界 x。"""
    ty = _centered_y(draw, title, font, y, band_h)
    _, top, _, bottom = _ink_bbox(draw, title, font)
    text_cy = ty + (top + bottom) / 2

    tri_h = (bottom - top) * 0.62
    tri_w = tri_h * 0.85
    draw.polygon(
        [(x, text_cy - tri_h / 2), (x, text_cy + tri_h / 2), (x + tri_w, text_cy)],
        fill=_SECTION_GREEN,
    )
    tx = x + tri_w + 8
    draw.text((tx, ty), title, font=font, fill=_SECTION_GREEN)
    return int(tx + draw.textlength(title, font=font))


def render_alert_card(
    *,
    radar_png: bytes,
    alert_text: str,
    observe_time: datetime,
) -> bytes:
    """拼装完整的"短临提醒"卡片图，返回 PNG 字节。"""
    blocks = _parse_alert_blocks(alert_text)

    W = CARD_WIDTH
    radar_img = Image.open(io.BytesIO(radar_png)).convert("RGB")
    radar_w = W - 2 * PADDING
    radar_h = int(radar_img.height * radar_w / radar_img.width)
    if radar_img.width != radar_w:
        radar_img = radar_img.resize((radar_w, radar_h), Image.LANCZOS)

    font_title = _font(SECTION_TITLE_SIZE, medium=True)
    font_body = _font(BODY_SIZE)

    # 先在临时画布上量出每个分段的高度，再统一画到定稿画布。
    tmp = Image.new("RGB", (W, 10))
    draw = ImageDraw.Draw(tmp)

    has_avatar = (MASCOT_DIR / "avatar.png").is_file()

    def content_x(is_first: bool) -> int:
        return MASCOT_LEFT + MASCOT_COL_W + 14 if (is_first and has_avatar) else AI_TEXT_MARGIN

    def content_w(is_first: bool) -> int:
        return W - content_x(is_first) - AI_TEXT_MARGIN

    def block_lines(block: AlertBlock, is_first: bool) -> List[Tuple[str, bool]]:
        """返回该分段要绘制的 [(文本行, 是否高亮加粗)]（不含标题行）。"""
        cw = content_w(is_first)
        out: List[Tuple[str, bool]] = []
        if block.township is not None:
            for name, detail in block.township:
                label = f"{name}：{detail}" if detail else name
                out.extend((ln, False) for ln in _wrap_text(draw, label, font_body, cw))
            return out
        for raw_line in block.lines:
            hi = raw_line.startswith(_HIGHLIGHT_PREFIX)
            font_use = font_title if hi else font_body
            out.extend((ln, hi) for ln in _wrap_text(draw, raw_line, font_use, cw))
        return out

    prepared: List[Tuple[AlertBlock, List[Tuple[str, bool]], bool]] = []
    for idx, block in enumerate(blocks):
        is_first = idx == 0
        prepared.append((block, block_lines(block, is_first), is_first))

    def line_pitch(idx: int, lines: List[Tuple[str, bool]]) -> int:
        """行 idx 之后的间距：本行或下一行是高亮行时用 HIGHLIGHT_PITCH（含正文->高亮的过渡）。"""
        hi = lines[idx][1]
        next_hi = lines[idx + 1][1] if idx + 1 < len(lines) else False
        return HIGHLIGHT_PITCH if (hi or next_hi) else BODY_PITCH

    def block_advance(y0: int, is_first: bool, lines: List[Tuple[str, bool]]) -> int:
        """从 y0（该分段开始前）推进到下一分段开始前的 y；吉祥物图不参与这个计算。"""
        y = y0 + BLOCK_GAP_EXTRA + TITLE_GAP
        for i in range(len(lines)):
            y += line_pitch(i, lines)
        return y

    body_h = 0
    for _, lines, is_first in prepared:
        body_h = block_advance(body_h, is_first, lines)

    radar_block_h = BANNER_H + RADAR_IMG_GAP + radar_h + PADDING
    ai_block_h = (
        BANNER_H + AI_CONTENT_GAP + body_h
        + SECTION_BORDER_BOTTOM_GAP + SECTION_BORDER_MARGIN
    )
    total_h = radar_block_h + ai_block_h

    card = Image.new("RGB", (W, total_h), _BG)
    draw = ImageDraw.Draw(card)

    y = 0
    _draw_banner(draw, y, "雷达实况")
    y += BANNER_H + RADAR_IMG_GAP
    card.paste(radar_img, (PADDING, y))
    y += radar_h + PADDING

    date_str = observe_time.strftime("%Y-%m-%d %H:%M")
    _draw_banner(draw, y, "AI预报员短临提醒", date_str)
    y += BANNER_H + AI_CONTENT_GAP
    border_top = y  # 外框只包标题条下方的正文部分，不包标题条本身

    section_top = y

    for block, lines, is_first in prepared:
        cx = content_x(is_first)
        y += BLOCK_GAP_EXTRA
        _draw_bullet_title(draw, cx, y, block.title, font_title, TITLE_GAP)
        y += TITLE_GAP
        for i, (text_line, hi) in enumerate(lines):
            if hi:
                draw.text((cx, y), text_line, font=font_title, fill=_SECTION_GREEN)
            else:
                draw.text((cx, y), text_line, font=font_body, fill=_BODY_COLOR)
            y += line_pitch(i, lines)

    border_bottom = y + SECTION_BORDER_BOTTOM_GAP
    m = SECTION_BORDER_MARGIN
    draw.rounded_rectangle(
        (m, border_top, W - m, border_bottom),
        radius=SECTION_BORDER_RADIUS,
        outline=_SECTION_BORDER,
        width=SECTION_BORDER_WIDTH,
    )

    # 最后贴吉祥物，压在正文和边框线之上；比第一段文字高时会盖住一点下面的内容。
    if has_avatar:
        _paste_mascot(
            card, "avatar",
            (MASCOT_LEFT, section_top, MASCOT_LEFT + MASCOT_COL_W, section_top + MASCOT_COL_H),
        )

    buf = io.BytesIO()
    card.save(buf, format="PNG")
    return buf.getvalue()


def save_card(
    card_bytes: bytes,
    observe_time: datetime,
    output_dir: str,
    max_keep: int = 300,
) -> str:
    """按 ai_forecaster_alert_tool 约定的 MMDDHHMM.png 命名落盘，并清理过旧文件。"""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    filename = observe_time.strftime("%m%d%H%M") + ".png"
    path = out_dir / filename
    path.write_bytes(card_bytes)
    _prune_old(out_dir, max_keep)
    return str(path)


def _prune_old(out_dir: Path, max_keep: int) -> None:
    if max_keep <= 0:
        return
    try:
        files = sorted(out_dir.glob("*.png"), key=lambda p: p.stat().st_mtime)
        excess = len(files) - max_keep
        for p in files[:max(0, excess)]:
            p.unlink(missing_ok=True)
    except Exception as e:
        log.warning("清理旧卡片图失败: %s", e)
