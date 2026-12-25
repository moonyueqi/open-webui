"""把 open-webui 前端用的 HarmonyOS Sans SC（static/assets/fonts/*.woff2）离线转换成
ttf，放到 sz_tools/radar_push/data/fonts/，供 card_render.py 用 Pillow 加载
（Pillow 底层 FreeType 大多不支持直接读 woff2，需要先转成 ttf/otf）。

只在字体文件更新时手动跑一次，转换结果（ttf）随仓库提交，运行时不依赖本脚本。

用法（需要 pip install fonttools brotli）：
    python scripts/convert_fonts.py
"""

import os
import sys

from fontTools.ttLib.woff2 import decompress

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
SRC_DIR = os.path.join(REPO_ROOT, "static", "assets", "fonts")
DST_DIR = os.path.join(os.path.dirname(__file__), "..", "data", "fonts")

# Regular 用于正文，Medium 用于大标题/日期/小标题（比常规字重粗一点，不是真正的 Bold）。
FONTS = ["HarmonyOS_Sans_SC_Regular", "HarmonyOS_Sans_SC_Medium"]


def main() -> None:
    os.makedirs(DST_DIR, exist_ok=True)
    for name in FONTS:
        src = os.path.join(SRC_DIR, f"{name}.woff2")
        dst = os.path.join(DST_DIR, f"{name}.ttf")
        if not os.path.isfile(src):
            print(f"跳过（源文件不存在）: {src}")
            continue
        decompress(src, dst)
        print(f"OK: {src} -> {dst}")


if __name__ == "__main__":
    sys.exit(main())
