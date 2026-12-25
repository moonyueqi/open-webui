"""把「降雨实况通报」范文 docx 转成带占位符的模板 docx。

范文里每个要填的位置都被 Word 拆成了好几个 run（比如正文那句被拆成 20 个），
直接做字符串替换会因为占位符跨 run 而匹配不上。这里的做法是：保留每段/每个单元格
的第一个 run（连同它的字体、字号、颜色等格式），把文字整段换成 `{{KEY}}`，其余 run 删掉。
这样运行时只要遍历 run 做一次纯字符串替换即可，占位符一定落在单个 run 内。

红头、边框、字体、表格线宽这些都在段落/表格属性上，不受影响，原样保留。

用法：
    python scripts/make_rain_report_template.py tests/降雨实况通报.docx templates/rain_report_template.docx
"""

from __future__ import annotations

import sys
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph


def set_paragraph_text(paragraph: Paragraph, text: str) -> None:
    """把整段文字换成 text，只保留第一个 run 的格式；段落原本没有 run 时不动它。"""
    runs = paragraph.runs
    if not runs:
        return
    runs[0].text = text
    for run in runs[1:]:
        run._element.getparent().remove(run._element)


def strip_auto_numbering(paragraph: Paragraph) -> bool:
    """去掉段落的 Word 自动编号，返回是否真的去掉了。

    范文里"一、降水实况"的"一、"是自动编号（chineseCounting + "%1、"），段落文字其实
    只有"降水实况"——这个编号在文字里看不见，在文字前面再补一个"一、"就会渲染成
    "一、一、降水实况"。而同一份范文里"二、天气预测"又是手打的纯文字。这里统一改成纯文字，
    模板所见即所得，也不会再有人踩这个坑。
    编号级别自身没有定义缩进，段落属性里除 numPr 外与"二、天气预测"完全一致，去掉不影响排版。
    """
    pPr = paragraph._p.pPr
    if pPr is None or pPr.numPr is None:
        return False
    pPr.remove(pPr.numPr)
    return True


def body_blocks(doc: Document):
    """按文档顺序返回 [(kind, obj)]，kind 为 'p' 或 't'。"""
    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:p"):
            yield "p", Paragraph(child, doc)
        elif child.tag == qn("w:tbl"):
            yield "t", Table(child, doc)


# 表格 8 列的顺序，与范文表头一致；工具侧按同样的 key 填值。
COLUMN_KEYS = ["SZ", "CS", "ZJG", "KS", "WJ", "TC", "WZ", "XC"]


def build_template(src: Path, dst: Path) -> None:
    doc = Document(str(src))
    blocks = list(body_blocks(doc))

    paragraphs = [obj for kind, obj in blocks if kind == "p"]
    tables = [obj for kind, obj in blocks if kind == "t"]

    if len(paragraphs) < 6 or len(tables) < 2:
        raise SystemExit(
            f"范文结构与预期不符（段落 {len(paragraphs)} 个、表格 {len(tables)} 个），"
            "请确认传入的是「降雨实况通报」范文。"
        )

    head_table, data_table = tables[0], tables[1]

    # 红头右侧的成文日期："2026年05月26日16时"
    set_paragraph_text(head_table.rows[1].cells[1].paragraphs[0], "{{HEAD_DATE}}")

    set_paragraph_text(paragraphs[0], "{{TITLE}}")          # 大标题
    if strip_auto_numbering(paragraphs[1]):
        set_paragraph_text(paragraphs[1], "一、降水实况")   # 编号改成纯文字，与"二、天气预测"一致
    set_paragraph_text(paragraphs[2], "{{OBS_BODY}}")       # 降水实况正文
    set_paragraph_text(paragraphs[3], "各区（市）降雨实况（{{PERIOD}}）：")
    set_paragraph_text(paragraphs[5], "{{FORECAST}}")       # 二、天气预测正文

    if len(data_table.rows) < 4 or len(data_table.columns) < 9:
        raise SystemExit("实况表格不是预期的 4 行 9 列，请确认范文未被改动。")

    for idx, key in enumerate(COLUMN_KEYS):
        col = idx + 1  # 第 0 列是行标题（站点 / 各国家站雨量 / ……）
        # 第 1 行：各国家站雨量，单元格只有一个段落
        set_paragraph_text(data_table.rows[1].cells[col].paragraphs[0], f"{{{{NAT_{key}}}}}")
        # 第 2、3 行：数值 + 站名，两个段落
        for row, prefix in ((2, "MAXR"), (3, "MAXH")):
            cell = data_table.rows[row].cells[col]
            set_paragraph_text(cell.paragraphs[0], f"{{{{{prefix}_{key}}}}}")
            if len(cell.paragraphs) > 1:
                set_paragraph_text(cell.paragraphs[1], f"{{{{{prefix}S_{key}}}}}")

    dst.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(dst))
    print(f"模板已生成：{dst}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(f"用法：python {sys.argv[0]} <范文.docx> <模板输出路径.docx>")
    build_template(Path(sys.argv[1]), Path(sys.argv[2]))
