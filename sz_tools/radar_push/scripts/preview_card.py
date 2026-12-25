"""生成一张"短临提醒"卡片图预览（吉祥物先留空），用于人工检查版式效果。

用法：
    python scripts/preview_card.py [输出路径]
默认输出到仓库根目录 test/card_preview.png。
"""

import io
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PIL import Image, ImageDraw

from app.card_render import _font, render_alert_card


def _fake_radar_png() -> bytes:
    """占位灰底图代替真实雷达渲染结果（实际部署用 plotter.render_radar_png），不画边框。"""
    img = Image.new("RGB", (900, 760), (245, 245, 245))
    d = ImageDraw.Draw(img)
    text = "（此处为真实雷达实况 PNG）"
    font = _font(22)
    tw = d.textlength(text, font=font)
    d.text(((900 - tw) / 2, 365), text, font=font, fill=(90, 90, 90))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


SAMPLE_TEXT = (
    "【AI预报员短临提醒2026年8月13日10:54】\n"
    "▶ 雷达监测：嘉兴、湖州、常州、无锡、苏州吴中区有对流云团正在发展，最强回波位于嘉兴，强度达50dBZ。\n"
    "▶ 实况提醒：09:50-10:50最大小时雨强24.7毫米（湖州市长兴县画溪湿地），"
    "极大风8.9米/秒（5级，上海市金山区金山漕泾水库村）。\n"
    "▶ 趋势预测：预计未来一小时回波移动缓慢，强度基本维持。吴中区、吴江区将出现雷电活动，"
    "部分地区可能伴有短时强降水等强对流天气。\n"
    "▶ 具体影响乡镇（街道）如下\n"
    "吴江区：桃源镇\n"
    "▶ 风掣预报：预计11-12时苏州吴中降水明显，北部局地伴有较强阵风。\n"
    "最大小时雨强吴中区30-40毫米，高新区0-5毫米。\n"
    "最大阵风张家港市7级，太仓市、常熟市6级。"
)


def main() -> None:
    out_path = (
        sys.argv[1]
        if len(sys.argv) > 1
        else os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "test", "card_preview.png"))
    )
    card_bytes = render_alert_card(
        radar_png=_fake_radar_png(),
        alert_text=SAMPLE_TEXT,
        observe_time=datetime(2026, 8, 13, 10, 54),
    )
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(card_bytes)
    print(f"OK: {out_path} ({len(card_bytes)} bytes)")


if __name__ == "__main__":
    main()
