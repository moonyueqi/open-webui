"""缩略图效果对比：旧方法（单步 LANCZOS）vs 新方法（裁白边 + 两步缩放 + 锐化）。

聊天里附件图的显示宽度等于位图宽度，为了一行排两张只能停在 420px 量级，
没法靠加分辨率提清晰度，只能在固定宽度下压榨成像质量。调参时用这个脚本先看效果。

跑法：
    cd sz_tools/tools_python
    python tests/preview_thumbnail.py
输出：
    tests/_thumb_preview/<原图名>_compare.png   左=旧 右=新，上=整图 下=局部2倍放大
"""

import io
import os
import sys

from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ec_situation_tool import _maybe_thumbnail  # noqa: E402


WIDTH = 420
SAMPLES = [
    "850wind_500gh_2026072900UTC_F24.png",  # 等值线 + 风羽，细线最多
    "t_pre_3h_2026072900UTC.png",           # 4752px 宽，缩放比例最大，小字最多
]


def old_thumbnail(raw: bytes, max_width: int) -> bytes:
    """改动前的做法：直接一步 LANCZOS 缩到目标宽度。"""
    with Image.open(io.BytesIO(raw)) as im:
        im.load()
        w, h = im.size
        new_h = max(1, round(h * (max_width / w)))
        resized = im.resize(
            (max_width, new_h), resample=Image.Resampling.LANCZOS
        )
        buf = io.BytesIO()
        resized.convert("RGB").save(buf, format="PNG", optimize=True)
        return buf.getvalue()


def detail_crop(im: Image.Image, zoom: int = 2) -> Image.Image:
    """取中心偏上的一块做 2 倍最近邻放大，用来看细线有没有被抹掉。"""
    w, h = im.size
    cw, ch = w // 3, h // 3
    left, upper = w // 3, h // 4
    crop = im.crop((left, upper, left + cw, upper + ch))
    return crop.resize((cw * zoom, ch * zoom), resample=Image.NEAREST)


def label(im: Image.Image, text: str) -> Image.Image:
    out = Image.new("RGB", (im.size[0], im.size[1] + 18), "white")
    out.paste(im, (0, 18))
    ImageDraw.Draw(out).text((4, 4), text, fill="black")
    return out


def build_compare(raw: bytes) -> tuple[Image.Image, int, int]:
    old_bytes = old_thumbnail(raw, WIDTH)
    new_bytes, _ = _maybe_thumbnail(
        raw, "image/png", enabled=True, max_width=WIDTH,
        sharpen=True, trim_border=True,
    )

    old_im = Image.open(io.BytesIO(old_bytes)).convert("RGB")
    new_im = Image.open(io.BytesIO(new_bytes)).convert("RGB")

    top = [
        label(old_im, f"OLD  {old_im.size[0]}x{old_im.size[1]}  {len(old_bytes)//1024}KB"),
        label(new_im, f"NEW  {new_im.size[0]}x{new_im.size[1]}  {len(new_bytes)//1024}KB"),
    ]
    bottom = [
        label(detail_crop(old_im), "OLD detail x2"),
        label(detail_crop(new_im), "NEW detail x2"),
    ]

    gap = 12
    top_w = sum(i.size[0] for i in top) + gap
    top_h = max(i.size[1] for i in top)
    bot_w = sum(i.size[0] for i in bottom) + gap
    bot_h = max(i.size[1] for i in bottom)

    canvas = Image.new("RGB", (max(top_w, bot_w), top_h + gap + bot_h), "#dddddd")
    x = 0
    for i in top:
        canvas.paste(i, (x, 0))
        x += i.size[0] + gap
    x = 0
    for i in bottom:
        canvas.paste(i, (x, top_h + gap))
        x += i.size[0] + gap

    return canvas, len(old_bytes), len(new_bytes)


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(here)))
    sample_dir = os.path.join(repo_root, "test", "sample_data", "20260729")
    out_dir = os.path.join(here, "_thumb_preview")

    if not os.path.isdir(sample_dir):
        print(f"样例目录不存在：{sample_dir}")
        return 1
    os.makedirs(out_dir, exist_ok=True)

    for name in SAMPLES:
        src = os.path.join(sample_dir, name)
        if not os.path.isfile(src):
            print(f"[skip] {name} 不存在")
            continue
        raw = open(src, "rb").read()
        with Image.open(src) as im:
            src_size = im.size

        canvas, old_n, new_n = build_compare(raw)
        out = os.path.join(out_dir, os.path.splitext(name)[0] + "_compare.png")
        canvas.save(out)
        print(
            f"{name}  源 {src_size[0]}x{src_size[1]}  "
            f"旧 {old_n // 1024}KB → 新 {new_n // 1024}KB\n  -> {out}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
