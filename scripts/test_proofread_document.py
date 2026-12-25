"""本地验证文本审查工具的标注逻辑，不调用大模型、不启动 WebUI。

覆盖：删除线 + 红色修正字、原字体字号加粗保留、同一段多处修改、
漏字/多字、跨 run、段内换行、表格、页眉默认不审、重复片段不乱改、
保存后重新打开仍是合法 docx。
"""

import importlib.util
import io
import os
import sys
import tempfile
import zipfile
from xml.etree import ElementTree as ET

from docx import Document
from docx.enum.text import WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def load_tools():
    path = os.path.join(REPO, "tools", "proofread_document.py")
    spec = importlib.util.spec_from_file_location("proofread_document", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, mod.Tools()


def run_info(p_elem):
    """只看这个段落直接包含的 run（含超链接里的），不钻进文本框。"""
    out = []

    def walk(elem):
        for child in elem:
            tag = child.tag
            if tag == f"{W}r":
                rPr = child.find(f"{W}rPr")
                strike = rPr is not None and (
                    rPr.find(f"{W}strike") is not None or rPr.find(f"{W}dstrike") is not None
                )
                color = None
                bold = False
                sz = None
                east = None
                if rPr is not None:
                    bold = rPr.find(f"{W}b") is not None
                    c = rPr.find(f"{W}color")
                    if c is not None:
                        color = (c.get(f"{W}val") or "").upper()
                    s = rPr.find(f"{W}sz")
                    if s is not None:
                        sz = s.get(f"{W}val")
                    fonts = rPr.find(f"{W}rFonts")
                    if fonts is not None:
                        east = fonts.get(f"{W}eastAsia")
                text = "".join((t.text or "") for t in child.findall(f"{W}t"))
                out.append(
                    {"text": text, "strike": strike, "color": color, "bold": bold, "sz": sz, "east": east}
                )
            elif tag == f"{W}hyperlink":
                walk(child)
            elif not str(tag).endswith("}p"):
                # 不进入嵌套段落（文本框），其余容器（如 ins）继续
                local = str(tag).split("}")[-1]
                if local in {"ins", "sdt", "sdtContent", "smartTag"}:
                    walk(child)

    walk(p_elem)
    return out


def visible(info):
    return "".join(part["text"] for part in info)


def assert_marked(info, struck, red, plain):
    got_struck = "".join(p["text"] for p in info if p["strike"])
    got_red = "".join(p["text"] for p in info if p["color"] == "FF0000" and not p["strike"])
    got_plain = "".join(p["text"] for p in info if not p["strike"] and p["color"] != "FF0000")
    assert got_struck == struck, f"删除线文字不符：期望 {struck!r}，实际 {got_struck!r}，runs={info}"
    assert got_red == red, f"红字不符：期望 {red!r}，实际 {got_red!r}，runs={info}"
    assert got_plain == plain, f"其余文字不符：期望 {plain!r}，实际 {got_plain!r}，runs={info}"
    for part in info:
        if part["color"] == "FF0000":
            assert not part["strike"], f"红字不应带删除线：{part}"


def apply(tools, doc, raw_items):
    paragraphs = tools._collect_paragraphs(doc)
    corrections, skipped = tools._resolve_corrections(raw_items, paragraphs)
    applied = []
    for p in paragraphs:
        items = [c for c in corrections if c["p"] == p["idx"]]
        if items:
            applied.extend(tools._apply_paragraph_corrections(p["elem"], items, "FF0000"))
    return paragraphs, corrections, skipped, applied


def set_song(run, size_pt, color=None, bold=False):
    run.bold = bold
    run.font.size = Pt(size_pt)
    run.font.name = "宋体"
    rPr = run._element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    rFonts.set(qn("w:ascii"), "宋体")
    rFonts.set(qn("w:hAnsi"), "宋体")
    rFonts.set(qn("w:eastAsia"), "宋体")
    if color is not None:
        run.font.color.rgb = color


def test_markup(tools):
    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name = "宋体"
    normal.font.size = Pt(12)

    # 1. 同一 run 内错字：保留加粗、字号、东亚字体；错误字保持原来的蓝色，修正字改红
    p1 = doc.add_paragraph()
    r = p1.add_run("今天偏被风三级。")
    set_song(r, 16, RGBColor(0x00, 0x00, 0xFF), bold=True)

    # 2. 同一段两处：错字 + 漏字，互不影响
    doc.add_paragraph("明夭夜间有小到中雨。未来三天气预报。")

    # 3. 多字
    doc.add_paragraph("今天下大雨雨。")

    # 4. 跨两个 run：前一个加粗，后一个不加粗
    p4 = doc.add_paragraph()
    a = p4.add_run("气温渡")
    set_song(a, 14, bold=True)
    b = p4.add_run("较高")
    set_song(b, 12, bold=False)

    # 5. 段内换行后面的错字
    p5 = doc.add_paragraph()
    br = p5.add_run("今天")
    br.add_break(WD_BREAK.LINE)
    p5.add_run("偏被风")

    # 6. 表格里的错字，旁边单元格不动
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "降水量为5亳米"
    table.cell(0, 1).text = "相对湿度80%"
    untouched_cell = table.cell(0, 1).paragraphs[0]._element
    untouched_xml = ET.tostring(untouched_cell)

    # 7. 完全正确的段落，XML 不应被改
    p7 = doc.add_paragraph("这句没有任何错误，格式也要原样留下。")
    untouched_xml_p = ET.tostring(p7._element)

    # 8. 页眉默认不审
    header = doc.sections[0].header
    header.is_linked_to_previous = False
    header.paragraphs[0].text = "北京是气象台"

    # 9. 重复出现的短片段不能两处一起改
    doc.add_paragraph("这里有的的，那里也有的的。")

    paragraphs, corrections, skipped, applied = apply(
        tools,
        doc,
        [
            {"p": 1, "wrong": "偏被风", "right": "偏北风", "reason": "被→北"},
            {"p": 2, "wrong": "明夭", "right": "明天", "reason": "夭→天"},
            {"p": 2, "wrong": "三天气预报", "right": "三天天气预报", "reason": "漏字"},
            {"p": 3, "wrong": "大雨雨", "right": "大雨", "reason": "多字"},
            {"p": 4, "wrong": "渡较", "right": "为高", "reason": "跨run"},
            {"p": 5, "wrong": "偏被风", "right": "偏北风", "reason": "换行后"},
            {"p": 6, "wrong": "5亳米", "right": "5毫米", "reason": "亳→毫"},
            {"p": 9, "wrong": "的的", "right": "的确", "reason": "重复"},
            {"p": 1, "wrong": "这段根本不存在", "right": "不存在", "reason": "幻觉"},
        ],
    )

    assert len(applied) == 7, f"应写入 7 处，实际 {len(applied)}，skipped={skipped}"
    assert any("出现 2 次" in s for s in skipped), skipped
    assert any("未找到" in s for s in skipped), skipped
    assert all("北京是" not in p["text"] for p in paragraphs)

    info1 = run_info(paragraphs[0]["elem"])
    assert_marked(info1, "被", "北", "今天偏风三级。")
    red = next(p for p in info1 if p["text"] == "北")
    struck = next(p for p in info1 if p["text"] == "被")
    kept = next(p for p in info1 if "偏" in p["text"] and not p["strike"])
    assert red["bold"] and red["sz"] == "32" and red["east"] == "宋体", red
    assert not red["strike"] and red["color"] == "FF0000"
    assert struck["bold"] and struck["sz"] == "32" and struck["east"] == "宋体" and struck["strike"]
    assert struck["color"] == "0000FF", struck
    assert kept["bold"] and kept["color"] == "0000FF" and not kept["strike"]
    # 红字要紧挨在删除线后面
    texts = [(p["text"], p["strike"], p["color"]) for p in info1]
    struck_at = next(i for i, p in enumerate(info1) if p["text"] == "被")
    assert info1[struck_at + 1]["text"] == "北", texts

    info2 = run_info(paragraphs[1]["elem"])
    assert_marked(info2, "夭", "天天", "明夜间有小到中雨。未来三天气预报。")
    assert visible(info2) == "明夭天夜间有小到中雨。未来三天天气预报。"

    info3 = run_info(paragraphs[2]["elem"])
    assert_marked(info3, "雨", "", "今天下大雨。")
    assert visible(info3) == "今天下大雨雨。"

    info4 = run_info(paragraphs[3]["elem"])
    assert_marked(info4, "渡较", "为高", "气温高")
    assert info4[0]["text"] == "气温" and info4[0]["bold"] and not info4[0]["strike"]
    assert info4[1]["text"] == "渡" and info4[1]["bold"] and info4[1]["strike"]
    # 红字插在整个错误片段之后，格式取错误片段开头那个 run
    red4 = next(p for p in info4 if p["color"] == "FF0000")
    assert red4["text"] == "为高" and red4["bold"] and not red4["strike"]

    info5 = run_info(paragraphs[4]["elem"])
    assert_marked(info5, "被", "北", "今天偏风")
    assert "\n" in paragraphs[4]["text"] or any(
        child.tag == f"{W}br" for r in paragraphs[4]["elem"].iter(f"{W}r") for child in r
    )

    info6 = run_info(paragraphs[5]["elem"])
    assert_marked(info6, "亳", "毫", "降水量为5米")
    assert ET.tostring(untouched_cell) == untouched_xml
    assert ET.tostring(p7._element) == untouched_xml_p

    # 保存再打开，标注还在，且包内 XML 都能解析
    fd, path = tempfile.mkstemp(suffix=".docx")
    os.close(fd)
    try:
        doc.save(path)
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if name.endswith(".xml"):
                    ET.fromstring(zf.read(name))
        again = Document(path)
        again_paras = tools._collect_paragraphs(again)
        info = run_info(again_paras[0]["elem"])
        assert_marked(info, "被", "北", "今天偏风三级。")
        assert tools._paragraph_text(again_paras[1]["elem"]) == "明夭天夜间有小到中雨。未来三天天气预报。"
    finally:
        os.unlink(path)

    print("test_markup OK")


def test_resolve_and_json(mod, tools):
    paragraphs = [
        {"idx": 1, "elem": None, "text": "今天偏被风，偏被风再来一次。"},
        {"idx": 2, "elem": None, "text": "未来三天气预报"},
        {"idx": 3, "elem": None, "text": "今天下大雨雨。"},
    ]
    corrections, skipped = tools._resolve_corrections(
        [
            {"p": 1, "wrong": "偏被风", "right": "偏北风", "reason": "重复"},
            {"p": 2, "wrong": "三天气预报", "right": "三天天气预报", "reason": "漏字"},
            {"p": 3, "wrong": "大雨雨", "right": "大雨", "reason": "多字"},
            {"p": 9, "wrong": "不存在", "right": "存在", "reason": "无"},
            {
                "p": 2,
                "wrong": "未来三天气预报这段文字明显是整句改写，长度已经超过四十个字，必须在落笔前丢掉，不要写入。",
                "right": "另一句",
                "reason": "太长",
            },
            {"p": 2, "wrong": "未来三天气预报", "right": "接下来一周都以晴好天气为主，请大家注意防范", "reason": "润色"},
        ],
        paragraphs,
    )
    assert corrections == [] or all(c["p"] != 1 for c in corrections)
    assert any(c["p"] == 2 and c["core_wrong"] == "" and c["core_right"] == "天" for c in corrections)
    assert any(c["p"] == 3 and c["core_wrong"] == "雨" and c["core_right"] == "" for c in corrections)
    assert any("出现" in s for s in skipped)
    assert any("未找到" in s for s in skipped)
    assert any("过长" in s for s in skipped)

    text = """<think>先看一遍</think>
```json
{"corrections": [{"p": 2, "wrong": "三天气预报", "right": "三天天气预报", "reason": "漏字"}]}
```
"""
    data = mod._extract_json_array(text)
    assert data and data[0]["wrong"] == "三天气预报"

    messy = "结果如下：[{\"p\": 1, \"wrong\": \"偏被风\", \"right\": \"偏北风\",},]"
    data = mod._extract_json_array(messy)
    assert data and data[0]["right"] == "偏北风"

    doc = Document()
    p = doc.add_paragraph()
    p.add_run("今天")
    p.runs[0].add_break(WD_BREAK.LINE)
    p.add_run("偏被风")
    paras = tools._collect_paragraphs(doc)
    prompt = tools._build_prompt(paras, "")
    assert "⟨换行⟩" in prompt
    assert "[1] 今天⟨换行⟩偏被风" in prompt
    line = next(line for line in prompt.splitlines() if line.startswith("[1] "))
    assert "\n" not in line

    files = [
        {"type": "file", "id": "1", "name": "原稿.docx"},
        {"type": "file", "id": "2", "name": "原稿_审校标注_20260101_1200.docx"},
        {"type": "file", "id": "3", "name": "说明.pdf"},
    ]
    picked = tools._pick_source_file(files, "")
    assert picked["name"] == "原稿.docx"
    picked = tools._pick_source_file(files, "原稿")
    assert picked["id"] == "1"
    try:
        tools._pick_source_file([{"type": "file", "id": "9", "name": "旧稿.doc"}], "")
        raise AssertionError("老版 doc 应被拒绝")
    except ValueError as e:
        assert ".docx" in str(e)

    reply = tools._build_reply(
        "原稿.docx",
        [{"p": 2, "core_wrong": "被", "core_right": "北", "reason": "错字"}],
        1,
        ["「的的」在该段出现 2 次，无法确定位置，已忽略"],
        [],
        "[📄 下载 原稿_审校标注.docx](http://localhost/api/v1/files/abc/content)",
    )
    assert "http://localhost/api/v1/files/abc/content" in reply
    assert "删除线" in reply
    assert "「被」→「北」" in reply
    assert "未写入" in reply
    print("test_resolve_and_json OK")


def test_real_template(tools):
    path = os.path.join(REPO, "weather_templates", "three_day", "template.docx")
    if not os.path.isfile(path):
        print("test_real_template SKIP 没有模板")
        return
    doc = Document(path)
    paragraphs = tools._collect_paragraphs(doc)
    host = next((p for p in paragraphs if len(p["text"].strip()) >= 4), None)
    assert host is not None, "模板里没有可标注的段落"
    text = host["text"]
    # 优先取一段里只出现一次、且含汉字的两个字，避免打在模板占位符上
    snippet = None
    fallback = None
    for i in range(len(text) - 1):
        piece = text[i : i + 2]
        if not piece.strip() or "\n" in piece or "\t" in piece or text.count(piece) != 1:
            continue
        if any("\u4e00" <= ch <= "\u9fff" for ch in piece):
            snippet = piece
            break
        if fallback is None:
            fallback = piece
    snippet = snippet or fallback
    assert snippet, "模板段落里找不到唯一片段"
    wrong = snippet
    right = snippet[0] + "测"
    _, _, skipped, applied = apply(
        tools, doc, [{"p": host["idx"], "wrong": wrong, "right": right, "reason": "测试"}]
    )
    assert len(applied) == 1, skipped
    fd, out = tempfile.mkstemp(suffix=".docx")
    os.close(fd)
    try:
        doc.save(out)
        with zipfile.ZipFile(out) as zf:
            for name in zf.namelist():
                if name.endswith(".xml"):
                    ET.fromstring(zf.read(name))
        again = Document(out)
        again_host = next(p for p in tools._collect_paragraphs(again) if p["idx"] == host["idx"])
        info = run_info(again_host["elem"])
        assert any(p["strike"] and p["text"] == snippet[1] for p in info), info
        assert any(p["color"] == "FF0000" and p["text"] == "测" and not p["strike"] for p in info), info
    finally:
        os.unlink(out)
    print(f"test_real_template OK 标注「{snippet}」→「{snippet[0]}测」")


def _png(width: int, height: int, rgb: bytes) -> bytes:
    import struct
    import zlib

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw = b"".join(b"\x00" + rgb * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _story_tokens(p_elem):
    tokens = []
    for child in p_elem:
        if child.tag != f"{W}r":
            continue
        for node in child:
            if node.tag == f"{W}t":
                tokens.append(("t", node.text or ""))
            elif node.tag == f"{W}drawing":
                embed = None
                for el in node.iter():
                    for key, value in el.attrib.items():
                        if key.endswith("}embed"):
                            embed = value
                tokens.append(("img", embed))
    return tokens


def _media_blobs(path: str) -> dict:
    blobs = {}
    with zipfile.ZipFile(path) as zf:
        for name in zf.namelist():
            norm = name.replace("\\", "/")
            if "/media/" in norm.lower() and not norm.endswith("/"):
                blobs[norm] = zf.read(name)
    return blobs


def _point_first_image_at_missing(src: str, dst: str) -> None:
    """把第一张图的关系改指向不存在的 word/media/image6.png，图本身的绘图框不动。"""
    rels_name = "word/_rels/document.xml.rels"
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        rels = zin.read(rels_name).decode("utf-8")
        old = 'Target="media/image1.png"'
        new = 'Target="media/image6.png"'
        assert rels.count(old) == 1, rels
        rels = rels.replace(old, new, 1)
        for info in zin.infolist():
            data = rels.encode("utf-8") if info.filename.replace("\\", "/") == rels_name else zin.read(info.filename)
            if not info.filename.endswith("/"):
                zout.writestr(info.filename.replace("\\", "/"), data)


def _assert_word_keeps_images(path: str) -> None:
    try:
        import win32com.client
    except Exception:
        print("word image check SKIP")
        return
    word = None
    opened = None
    try:
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        opened = word.Documents.Open(
            os.path.abspath(path), ConfirmConversions=False, ReadOnly=True, AddToRecentFiles=False
        )
        assert int(opened.InlineShapes.Count) >= 2, opened.InlineShapes.Count
        header_count = int(opened.Sections(1).Headers(1).Range.InlineShapes.Count)
        assert header_count >= 1, header_count
    finally:
        if opened is not None:
            opened.Close(False)
        if word is not None:
            word.Quit()


def test_images(mod, tools):
    from docx.image.image import Image
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches

    Image.from_blob(mod._png_1x1())
    Image.from_blob(mod._JPEG_1X1)
    Image.from_blob(mod._GIF_1X1)

    picture = _png(2, 1, b"\x00\x00\xff")
    other = _png(1, 2, b"\x00\xff\x00")
    doc = Document()
    p = doc.add_paragraph()
    text_run = p.add_run("前文偏被风")
    pic_run = p.add_run()
    pic_run.add_picture(io.BytesIO(picture), width=Inches(1.2))
    drawing = pic_run._element.find(qn("w:drawing"))
    tail = OxmlElement("w:t")
    tail.text = "后文保持"
    text_run._element.append(drawing)
    text_run._element.append(tail)
    p._element.remove(pic_run._element)

    p2 = doc.add_paragraph()
    p2.add_run("下一段")
    p2.add_run().add_picture(io.BytesIO(other), width=Inches(0.6))

    header = doc.sections[0].header
    header.is_linked_to_previous = False
    header.paragraphs[0].add_run().add_picture(io.BytesIO(other), width=Inches(0.4))

    fd, healthy = tempfile.mkstemp(suffix=".docx")
    os.close(fd)
    doc.save(healthy)
    try:
        same, missing = mod._repair_missing_media(healthy)
        assert same == healthy and missing == [], missing
        original_media = _media_blobs(healthy)
        assert any(blob == picture for blob in original_media.values()), list(original_media)
        assert any(blob == other for blob in original_media.values())

        opened = Document(healthy)
        paras = tools._collect_paragraphs(opened)
        host = next(item for item in paras if "偏被风" in item["text"] and "后文保持" in item["text"])
        apply(tools, opened, [{"p": host["idx"], "wrong": "偏被风", "right": "偏北风", "reason": "错字"}])
        fd, marked = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        try:
            opened.save(marked)
            marked_media = _media_blobs(marked)
            assert picture in marked_media.values(), "原稿图片字节被改掉了"
            assert other in marked_media.values(), "另一张图片或页眉图片丢失"
            again = Document(marked)
            again_host = next(
                item for item in tools._collect_paragraphs(again) if "后文保持" in item["text"]
            )
            tokens = _story_tokens(again_host["elem"])
            img_at = next(i for i, token in enumerate(tokens) if token[0] == "img")
            before = "".join(token[1] for token in tokens[:img_at] if token[0] == "t")
            after = "".join(token[1] for token in tokens[img_at + 1 :] if token[0] == "t")
            assert before.endswith("风"), tokens
            assert "被" in before and "北" in before, tokens
            assert after.startswith("后文保持"), tokens
            header_drawings = list(again.sections[0].header._element.iter(f"{W}drawing"))
            assert header_drawings, "页眉图片没有留在原处"
            _assert_word_keeps_images(marked)
        finally:
            os.unlink(marked)

        fd, broken = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        fixed = None
        try:
            _point_first_image_at_missing(healthy, broken)
            try:
                Document(broken)
                raise AssertionError("缺少 image6.png 时不应能直接打开")
            except KeyError as e:
                assert "image6.png" in str(e), e

            fixed, missing = mod._repair_missing_media(broken)
            assert any(part.endswith("word/media/image6.png") for part in missing), missing
            repaired = Document(fixed)
            paras = tools._collect_paragraphs(repaired)
            host = next(item for item in paras if "后文保持" in item["text"])
            apply(
                tools,
                repaired,
                [{"p": host["idx"], "wrong": "偏被风", "right": "偏北风", "reason": "错字"}],
            )
            fd, out = tempfile.mkstemp(suffix=".docx")
            os.close(fd)
            try:
                repaired.save(out)
                blobs = _media_blobs(out)
                assert any(name.endswith("image6.png") for name in blobs), list(blobs)
                assert other in blobs.values(), "未缺失的图片没有按原样保留"
                out_doc = Document(out)
                out_host = next(item for item in tools._collect_paragraphs(out_doc) if "后文保持" in item["text"])
                tokens = _story_tokens(out_host["elem"])
                assert any(token[0] == "img" for token in tokens), tokens
                img_at = next(i for i, token in enumerate(tokens) if token[0] == "img")
                before = "".join(token[1] for token in tokens[:img_at] if token[0] == "t")
                after = "".join(token[1] for token in tokens[img_at + 1 :] if token[0] == "t")
                assert before.endswith("风") and after.startswith("后文保持"), tokens
            finally:
                os.unlink(out)

            reply = tools._build_reply("原稿.docx", [], 0, [], [], "[下载](http://x)", missing)
            assert "image6.png" in reply and "原来的位置" in reply
        finally:
            os.unlink(broken)
            if fixed and fixed != broken and os.path.exists(fixed):
                os.unlink(fixed)
    finally:
        os.unlink(healthy)
    print("test_images OK")


def test_baihaitun_facts(tools):
    """白海豚的四个编号按核定值改；写对的、别的台风、无关数字不动。"""
    doc = Document()
    p = doc.add_paragraph()
    run = p.add_run(
        "今年第12号台风“白海豚”（国际编号2612，热带气旋编号11w，扰动编号91C）"
        "将以12级靠近。白海豚（2026年）的过程降水量约80毫米。"
    )
    set_song(run, 16, bold=True)
    doc.add_paragraph("热带气旋编号11W不影响这段，因为没有提到这个名字。")
    doc.add_paragraph("“竹节草”国际编号2516。台风“白海豚”国际编号２６１４，扰动号92c。")
    doc.add_paragraph("第13号台风“白海豚”（国际编号2613，热带气旋编号12W，扰动编号92C）强度稳定。")

    paragraphs, corrections, skipped, applied = apply(tools, doc, [])
    assert not skipped
    by_p = {}
    for c in corrections:
        by_p.setdefault(c["p"], []).append((c["core_wrong"], c["core_right"], c["reason"]))

    assert ("12", "13", "台风编号") in by_p[1], by_p
    assert ("2612", "2613", "国际编号") in by_p[1], by_p
    assert ("11w", "12W", "热带气旋编号") in by_p[1], by_p
    assert ("91C", "92C", "扰动编号") in by_p[1], by_p
    assert all(c[0] != "12" or c[2] != "热带气旋编号" for c in by_p[1])
    assert all("80" not in c[0] and "2026" not in c[0] for c in by_p[1])
    assert 2 not in by_p
    assert ("2516", "2613", "国际编号") not in by_p.get(3, [])
    assert any(c[0] in ("２６１４", "2614") and c[1] == "2613" for c in by_p[3]), by_p
    assert ("92c", "92C", "扰动编号") in by_p[3], by_p
    assert 4 not in by_p

    # 模型想把已经写对的国际编号改掉时，以核定事实为准
    held, held_skipped = tools._resolve_corrections(
        [{"p": 4, "wrong": "国际编号2613", "right": "国际编号9999", "reason": "乱改"}],
        paragraphs,
    )
    assert all(c["core_right"] != "9999" for c in held), held
    assert held_skipped == [] or all("9999" not in s for s in held_skipped)

    info = run_info(paragraphs[0]["elem"])
    joined = visible(info)
    assert "2613" in joined and "12W" in joined and "92C" in joined, joined
    assert "12级" in joined and "2026年" in joined and "80毫米" in joined, joined
    wrong = next(part for part in info if part["text"] == "2612")
    right = next(part for part in info if part["text"] == "2613")
    assert wrong["strike"] and not right["strike"]
    assert right["color"] == "FF0000"
    assert right["bold"] and right["sz"] == "32" and right["east"] == "宋体"
    assert len(applied) >= 4
    reply = tools._build_reply("公报.docx", applied, len(applied), [], [], "[下载](http://x)")
    assert "需要注意的是，根据内置气象专业词汇「白海豚」" in reply, reply
    assert f"文档中有 {sum(1 for c in applied if c.get('fact_name') == '白海豚')} 次编号错误，请注意校对。" in reply
    assert "第13号台风" in reply and "2613" in reply and "12W" in reply and "92C" in reply
    plain = tools._build_reply(
        "公报.docx",
        [{"p": 1, "core_wrong": "被", "core_right": "北", "reason": "错字"}],
        1,
        [],
        [],
        "[下载](http://x)",
    )
    assert "内置气象专业词汇" not in plain
    model_reason = tools._build_reply(
        "公报.docx",
        [{"p": 1, "core_wrong": "3", "core_right": "2", "reason": "台风编号错误"}],
        1,
        [],
        [],
        "[下载](http://x)",
    )
    assert "根据内置气象专业词汇「白海豚」" in model_reason, model_reason
    assert "文档中有 1 次编号错误，请注意校对。" in model_reason
    print("test_baihaitun_facts OK")


def test_word_opens(tools):
    """用本机 Word 打开标注结果。没装 Word 就跳过。"""
    try:
        import win32com.client  # type: ignore
    except Exception:
        win32com = None
    else:
        win32com = win32com

    doc = Document()
    p = doc.add_paragraph()
    run = p.add_run("密云区今天偏被风，未来三天气预报。")
    set_song(run, 16, bold=True)
    apply(
        tools,
        doc,
        [
            {"p": 1, "wrong": "偏被风", "right": "偏北风", "reason": "错字"},
            {"p": 1, "wrong": "三天气预报", "right": "三天天气预报", "reason": "漏字"},
        ],
    )
    fd, path = tempfile.mkstemp(suffix=".docx")
    os.close(fd)
    doc.save(path)
    if win32com is None:
        print(f"test_word_opens SKIP 无 pywin32，文件仍保留供人工查看：{path}")
        return
    word = None
    opened = None
    try:
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        opened = word.Documents.Open(
            os.path.abspath(path), ConfirmConversions=False, ReadOnly=True, AddToRecentFiles=False
        )
        text = opened.Content.Text.replace("\r", "").replace("\x07", "")
        assert "偏被北风" in text, text
        assert "三天天气预报" in text, text

        def font_of(needle):
            rng = opened.Content
            rng.Find.ClearFormatting()
            rng.Find.Text = needle
            rng.Find.Forward = True
            rng.Find.Wrap = 0
            if not rng.Find.Execute():
                raise AssertionError(f"Word 里找不到「{needle}」")
            return rng.Font

        wrong_font = font_of("被")
        right_font = font_of("北")
        assert int(wrong_font.StrikeThrough) != 0, wrong_font.StrikeThrough
        assert int(right_font.StrikeThrough) == 0, right_font.StrikeThrough
        assert int(right_font.Color) == 255, right_font.Color
        assert str(right_font.NameFarEast) == "宋体", right_font.NameFarEast
        opened.Close(False)
        opened = None
        print("test_word_opens OK")
    finally:
        if opened is not None:
            opened.Close(False)
        if word is not None:
            word.Quit()
        os.unlink(path)


def main():
    mod, tools = load_tools()
    test_markup(tools)
    test_resolve_and_json(mod, tools)
    test_real_template(tools)
    test_images(mod, tools)
    test_baihaitun_facts(tools)
    test_word_opens(tools)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.excepthook(*sys.exc_info())
        sys.exit(1)
