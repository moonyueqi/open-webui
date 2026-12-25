"""
title: 文本审查工具
description: 审查用户上传的 Word 文稿（.docx）：保持原排版和图片位置，把错别字和笔误打上删除线，紧随其后用红色字体写出正确写法；并按已核定的台风事实改正编号（当前：白海豚，第13号，国际编号2613，热带气旋编号12W，扰动编号92C）。生成标注版文档并在聊天中提供下载
author: lyq
version: 1.0.4
requirements: python-docx
"""

import os
import re
import io
import copy
import json
import zlib
import struct
import asyncio
import logging
import tempfile
import zipfile
import posixpath
from datetime import datetime
from typing import Any, Optional
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from pydantic import BaseModel, Field


# 输出文件名里的标记：用于把本工具生成的"标注版"从候选输入文件里排除掉，
# 避免用户连续调用时把上一次的标注结果又当成原稿审一遍。
OUTPUT_MARKER = "_审校标注"

DOCX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)

# OOXML 里 w:rPr 子元素的规定顺序（CT_RPr）。往已有 rPr 里插入 w:strike / w:color 时
# 按这个顺序放，避免 Word 因元素顺序不合规而提示"文件已损坏"。
_RPR_ORDER = [
    "rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps", "strike",
    "dstrike", "outline", "shadow", "emboss", "imprint", "noProof", "snapToGrid",
    "vanish", "webHidden", "color", "spacing", "w", "kern", "position", "sz",
    "szCs", "highlight", "u", "effect", "bdr", "shd", "fitText", "vertAlign",
    "rtl", "cs", "em", "lang", "eastAsianLayout", "specVanish", "oMath",
]

# 段落里会"包住" w:r 的容器元素：遍历文本时要钻进去，但不钻进 w:r 本身
# （w:r 里的 w:drawing/文本框内容另算作独立段落），也不进 w:del（已删除的修订文本不可见）。
_RUN_CONTAINER_LOCAL_TAGS = {
    "hyperlink", "smartTag", "sdt", "sdtContent", "ins", "fldSimple",
    "customXml", "dir", "bdo", "moveTo",
}

_THINK_BLOCK_RE = re.compile(r"<\s*think\s*>.*?<\s*/\s*think\s*>", re.IGNORECASE | re.DOTALL)
_THINK_OPEN_TAIL_RE = re.compile(r"<\s*think\s*>.*\Z", re.IGNORECASE | re.DOTALL)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)

# 段内换行/制表符送给模型时换成可见占位，避免一条段落被拆成多行后编号对不上。
# 模型如果把占位原样抄进 wrong/right，落笔前会换回真正的换行和制表符。
_NL_MARK = "⟨换行⟩"
_TAB_MARK = "⟨制表⟩"
_ZW_CHARS = ("\u200b", "\ufeff", "\u200c", "\u200d")


def _strip_thinking(text: str) -> str:
    if not text:
        return text
    text = _THINK_BLOCK_RE.sub("", text)
    text = _THINK_OPEN_TAIL_RE.sub("", text)
    return text.strip()


def _coerce_correction_list(data) -> Optional[list]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("corrections", "items", "result", "data", "errors"):
            value = data.get(key)
            if isinstance(value, list):
                return value
        lists = [v for v in data.values() if isinstance(v, list)]
        if len(lists) == 1:
            return lists[0]
    return None


def _loads_json_lenient(snippet: str):
    try:
        return json.loads(snippet)
    except json.JSONDecodeError:
        return json.loads(re.sub(r",\s*([\]}])", r"\1", snippet))


def _extract_json_array(text: str) -> Optional[list]:
    """从模型回复里尽量稳妥地抠出 JSON 数组。"""
    if not text:
        return None
    candidates: list[str] = []
    for m in _CODE_FENCE_RE.finditer(text):
        candidates.append(m.group(1))
    candidates.append(text)
    for cand in candidates:
        cand = cand.strip()
        spans = []
        array_start, array_end = cand.find("["), cand.rfind("]")
        if array_start >= 0 and array_end > array_start:
            spans.append((array_start, array_end))
        obj_start, obj_end = cand.find("{"), cand.rfind("}")
        if obj_start >= 0 and obj_end > obj_start:
            spans.append((obj_start, obj_end))
        spans.sort()
        for start, end in spans:
            try:
                data = _loads_json_lenient(cand[start : end + 1])
            except json.JSONDecodeError:
                continue
            coerced = _coerce_correction_list(data)
            if coerced is not None:
                return coerced
    return None


def _restore_marks(text: str) -> str:
    text = text.replace(_NL_MARK, "\n").replace(_TAB_MARK, "\t")
    for ch in _ZW_CHARS:
        text = text.replace(ch, "")
    return text


def _display_for_model(text: str) -> str:
    return text.replace("\n", _NL_MARK).replace("\t", _TAB_MARK)


# 已经核定的台风事实。段落里出现台风名时，只改写错的这四项编号，不交给模型判断。
# 日期、风力、雨量，以及离该台风名更近的其他台风编号，保持原样。
_TYPHOON_FACTS = (
    {
        "name": "白海豚",
        "seq": "13",  # 第13号台风
        "intl": "2613",  # 国际编号
        "tc": "12W",  # 热带气旋编号
        "disturbance": "92C",  # 扰动编号
    },
)
_TYPHOON_TRANS = str.maketrans("０１２３４５６７８９ＷｗＣｃ", "0123456789WwCc")
_TYPHOON_NAME_GAP = r"[“”\"'‘’「」『』\s]{0,4}"
_TYPHOON_LABEL_NEAR = 80


def _typhoon_fact_rules() -> str:
    parts = []
    for fact in _TYPHOON_FACTS:
        parts.append(
            f"{fact['name']}：今年第{fact['seq']}号台风，国际编号{fact['intl']}，"
            f"热带气旋编号{fact['tc']}，扰动编号{fact['disturbance']}"
        )
    return (
        "2.1 下列台风事实已经核定。出现该台风名时，把写错的第几号、国际编号、热带气旋编号、扰动编号改成核定值，"
        f"写对的不要改：{'；'.join(parts)}。"
        "只改这四个编号本身，不要连带改日期、风力、雨量，也不要改别的台风的编号。\n"
    )


def _norm_typhoon_text(text: str) -> str:
    return text.translate(_TYPHOON_TRANS)


def _find_all(text: str, needle: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    start = 0
    while True:
        i = text.find(needle, start)
        if i < 0:
            return spans
        spans.append((i, i + len(needle)))
        start = i + len(needle)


def _near_span(span: tuple[int, int], anchors: list[tuple[int, int]], limit: int) -> bool:
    s, e = span
    return any(max(a0 - e, s - a1, 0) <= limit for a0, a1 in anchors)


def _closer_to_other_named_typhoon(norm: str, span: tuple[int, int], anchors: list[tuple[int, int]]) -> bool:
    """编号若离别的引号台风名更近，就不是这一条事实，不改。"""
    s, e = span
    nearest = min(max(a0 - e, s - a1, 0) for a0, a1 in anchors)
    known = {fact["name"] for fact in _TYPHOON_FACTS}
    for matched in re.finditer(r"[“\"「『]([^”\"」』]{2,8})[”\"」』]", norm):
        other = matched.group(1)
        if other in known:
            continue
        dist = max(matched.start() - e, s - matched.end(), 0)
        if dist <= nearest:
            return True
    return False


def _queue_typhoon_span(raw: list, text: str, start: int, end: int, canonical: str, reason: str) -> None:
    if start < 0 or end <= start or end > len(text):
        return
    raw.append((start, end, canonical, reason, text[start:end] != canonical))


def _typhoon_fact_corrections(paragraphs: list[dict]) -> tuple[list[dict], list[dict]]:
    """返回 (要写入的事实改动, 已经写对、模型不得再改的区间)。"""
    items: list[dict] = []
    protected: list[dict] = []
    gap = _TYPHOON_NAME_GAP
    for para in paragraphs:
        text = para["text"]
        norm = _norm_typhoon_text(text)
        for fact in _TYPHOON_FACTS:
            name = fact["name"]
            anchors = _find_all(norm, name)
            if not anchors:
                continue
            name_re = re.escape(name)
            raw: list[tuple] = []

            def add(start: int, end: int, canonical: str, reason: str) -> None:
                if _closer_to_other_named_typhoon(norm, (start, end), anchors):
                    return
                _queue_typhoon_span(raw, text, start, end, canonical, reason)

            for matched in re.finditer(rf"第(?P<num>\d{{1,2}})号(?:台风)?{gap}{name_re}", norm):
                add(matched.start("num"), matched.end("num"), fact["seq"], "台风编号")
            for matched in re.finditer(rf"(?<!第)(?P<num>\d{{1,2}})号台风{gap}{name_re}", norm):
                add(matched.start("num"), matched.end("num"), fact["seq"], "台风编号")
            for matched in re.finditer(rf"{name_re}{gap}[（(]\s*第(?P<num>\d{{1,2}})号", norm):
                add(matched.start("num"), matched.end("num"), fact["seq"], "台风编号")
            for matched in re.finditer(rf"{name_re}{gap}[（(]\s*(?P<num>\d{{1,2}})号台风", norm):
                add(matched.start("num"), matched.end("num"), fact["seq"], "台风编号")
            for matched in re.finditer(r"第(?P<num>\d{1,2})号台风", norm):
                if _near_span(matched.span("num"), anchors, 16):
                    add(matched.start("num"), matched.end("num"), fact["seq"], "台风编号")

            for matched in re.finditer(
                r"国际编号\s*[为是]?\s*[：:]?\s*(?P<num>\d{2,6})(?![年月日时分秒\d])",
                norm,
            ):
                if _near_span(matched.span("num"), anchors, _TYPHOON_LABEL_NEAR):
                    add(matched.start("num"), matched.end("num"), fact["intl"], "国际编号")
            for matched in re.finditer(
                rf"{name_re}{gap}[（(]\s*(?P<num>\d{{4}})(?!\d)(?![年月日时分秒])",
                norm,
            ):
                num = matched.group("num")
                if not num.startswith(("19", "20")):
                    add(matched.start("num"), matched.end("num"), fact["intl"], "国际编号")

            for matched in re.finditer(
                r"热带气旋编号\s*[为是]?\s*[：:]?\s*(?P<num>\d{1,2}\s*[Ww])(?![A-Za-z0-9])",
                norm,
            ):
                if _near_span(matched.span("num"), anchors, _TYPHOON_LABEL_NEAR):
                    add(matched.start("num"), matched.end("num"), fact["tc"], "热带气旋编号")
            for matched in re.finditer(
                rf"{name_re}{gap}[（(]?\s*(?P<num>\d{{1,2}}\s*[Ww])(?![A-Za-z0-9])",
                norm,
            ):
                add(matched.start("num"), matched.end("num"), fact["tc"], "热带气旋编号")
            for matched in re.finditer(
                rf"(?P<num>\d{{1,2}}\s*[Ww])(?![A-Za-z0-9]){gap}[）)]?\s*{name_re}",
                norm,
            ):
                add(matched.start("num"), matched.end("num"), fact["tc"], "热带气旋编号")

            for matched in re.finditer(
                r"(?:扰动编号|扰动号)\s*[为是]?\s*[：:]?\s*(?P<num>\d{1,3}\s*[Cc])(?![A-Za-z0-9℃])",
                norm,
            ):
                if _near_span(matched.span("num"), anchors, _TYPHOON_LABEL_NEAR):
                    add(matched.start("num"), matched.end("num"), fact["disturbance"], "扰动编号")
            for matched in re.finditer(
                rf"{name_re}{gap}[（(]?\s*(?P<num>\d{{1,3}}\s*[Cc])(?![A-Za-z0-9℃])",
                norm,
            ):
                add(matched.start("num"), matched.end("num"), fact["disturbance"], "扰动编号")
            for matched in re.finditer(
                rf"(?P<num>\d{{1,3}}\s*[Cc])(?![A-Za-z0-9℃]){gap}[）)]?\s*{name_re}",
                norm,
            ):
                add(matched.start("num"), matched.end("num"), fact["disturbance"], "扰动编号")

            raw.sort(key=lambda span: (span[0], -(span[1] - span[0])))
            last_end = -1
            for start, end, canonical, reason, changed in raw:
                if start < last_end:
                    continue
                last_end = end
                if changed:
                    items.append(
                        {
                            "p": para["idx"],
                            "start": start,
                            "end": end,
                            "core_wrong": text[start:end],
                            "core_right": canonical,
                            "reason": reason,
                            "fact_name": name,
                            "_fact": True,
                        }
                    )
                else:
                    protected.append({"p": para["idx"], "start": start, "end": end})
    return items, protected


_FACT_REASON_HINTS = ("台风编号", "国际编号", "热带气旋编号", "扰动编号", "扰动号", "编号错误")


def _fact_name_for_correction(correction: dict) -> Optional[str]:
    """内置规则打过标的算事实；模型若把原因写成「台风编号错误」这一类，同样算。"""
    name = correction.get("fact_name")
    if name:
        return name
    reason = str(correction.get("reason") or "")
    if not reason or len(_TYPHOON_FACTS) != 1:
        return None
    if any(hint in reason for hint in _FACT_REASON_HINTS):
        return _TYPHOON_FACTS[0]["name"]
    return None


def _fact_attention_lines(corrections: list[dict]) -> list[str]:
    """事实类改动单独说清依据和次数，普通错字不进这句话。"""
    grouped: dict[str, int] = {}
    for c in corrections:
        name = _fact_name_for_correction(c)
        if name:
            grouped[name] = grouped.get(name, 0) + 1
    lines = []
    known = {fact["name"]: fact for fact in _TYPHOON_FACTS}
    for name, count in grouped.items():
        fact = known.get(name)
        if fact:
            basis = (
                f"「{name}」（今年第{fact['seq']}号台风，国际编号{fact['intl']}，"
                f"热带气旋编号{fact['tc']}，扰动编号{fact['disturbance']}）"
            )
        else:
            basis = f"「{name}」"
        lines.append(
            f"需要注意的是，根据内置气象专业词汇{basis}，"
            f"文档中有 {count} 次编号错误，请注意校对。"
        )
    return lines


def _spans_overlap(a0: int, a1: int, b0: int, b1: int) -> bool:
    return a0 < b1 and b0 < a1


def _drop_overlapping_corrections(items: list[dict]) -> list[dict]:
    """同段落按位置排序，丢掉区间重叠或正好接在上一处末尾的纯插入。"""
    ordered = sorted(items, key=lambda c: (c["p"], c["start"], c["end"]))
    final: list[dict] = []
    last_p, last_end = None, -1
    for c in ordered:
        if c["p"] != last_p:
            last_p, last_end = c["p"], -1
        if c["start"] < last_end:
            continue
        if c["start"] == c["end"] and c["start"] == last_end:
            continue
        final.append(c)
        last_end = max(last_end, c["end"])
    return final


def _ancestor_tag_in(elem, tags: set) -> bool:
    node = elem.getparent()
    while node is not None:
        if node.tag in tags:
            return True
        node = node.getparent()
    return False


_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_IMAGE_EXTS = {"png", "jpg", "jpeg", "gif", "bmp", "tif", "tiff", "emf", "wmf"}
_IMAGE_CONTENT_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "bmp": "image/bmp",
    "tif": "image/tiff",
    "tiff": "image/tiff",
    "emf": "image/x-emf",
    "wmf": "image/x-wmf",
}


def _png_1x1() -> bytes:
    """1×1 的红色 PNG。缺失图片用它占位时，Word 会按原稿里的尺寸把这一像素拉开，位置不变。"""
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    # 过滤字节 0 + 一个 RGB 红像素
    idat = zlib.compress(b"\x00\xff\x00\x00")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


# 1×1 JPEG（JFIF）。给缺失的 .jpg 用，避免把 PNG 字节塞进 jpeg 关系里导致 Word 显示成红叉。
_JPEG_1X1 = bytes.fromhex(
    "ffd8ffe000104a46494600010100000100010000ffdb00430008060607060508070707090908"
    "0a0c140d0c0b0b0c1912130f141d1a1f1e1d1a1c1c20242e2720222c231c1c2837292c303134"
    "34341f27393d38323c2e333432ffc0000b080001000101011100ffc4001f0000010501010101"
    "010100000000000000000102030405060708090a0bffc400b510000201030302040305050404"
    "0000017d01020300041105122131410613516107227114328191a1082342b1c11552d1f02433"
    "627282090a161718191a25262728292a3435363738393a434445464748494a53545556575859"
    "5a636465666768696a737475767778797a838485868788898a92939495969798999aa2a3a4a5"
    "a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1e2e3e4e5e6"
    "e7e8e9eaf1f2f3f4f5f6f7f8f9faffda00080001000100003f00fbffd9"
)
_GIF_1X1 = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\x00\x00\xff\xff\xff!"
    b"\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
)


def _placeholder_image(part: str) -> bytes:
    ext = part.rsplit(".", 1)[-1].lower() if "." in part else ""
    if ext in ("jpg", "jpeg"):
        return _JPEG_1X1
    if ext == "gif":
        return _GIF_1X1
    return _png_1x1()


def _source_part_for_rels(rels_name: str) -> str:
    rels_name = rels_name.replace("\\", "/").lstrip("/")
    if rels_name == "_rels/.rels":
        return ""
    if rels_name.startswith("_rels/"):
        name = rels_name[len("_rels/") :]
        return name[:-5] if name.endswith(".rels") else name
    marker = "/_rels/"
    if marker not in rels_name:
        return ""
    folder, rest = rels_name.split(marker, 1)
    if rest.endswith(".rels"):
        rest = rest[:-5]
    return f"{folder}/{rest}"


def _resolve_rels_target(rels_name: str, target: str) -> Optional[str]:
    """把关系文件里的 Target 解析成 zip 内的部件路径。外部链接返回 None。"""
    target = unquote((target or "").strip()).replace("\\", "/")
    if not target or "://" in target:
        return None
    target = target.split("#", 1)[0]
    if not target:
        return None
    if target.startswith("/"):
        part = posixpath.normpath(target.lstrip("/"))
    else:
        source = _source_part_for_rels(rels_name)
        source_dir = source.rsplit("/", 1)[0] if "/" in source else ""
        part = posixpath.normpath(posixpath.join(source_dir, target) if source_dir else target)
    if part.startswith("../") or part in ("", "."):
        return None
    return part


def _is_image_relationship(rel_type: str, part: str) -> bool:
    rel = (rel_type or "").lower()
    ext = part.rsplit(".", 1)[-1].lower() if "." in part else ""
    if rel.endswith("/image") or rel.endswith("/hdphoto"):
        return True
    return ext in _IMAGE_EXTS


def _missing_image_parts(zf: zipfile.ZipFile) -> list[str]:
    """关系里指向、但 zip 里没有的图片部件。大小写不一致视为同一文件，不当成缺失。"""
    actual = {}
    for name in zf.namelist():
        norm = name.replace("\\", "/").lstrip("/")
        actual.setdefault(norm.lower(), norm)
    missing: list[str] = []
    seen: set[str] = set()
    for rels_name in list(actual.values()):
        if not rels_name.lower().endswith(".rels"):
            continue
        try:
            root = ET.fromstring(zf.read(rels_name))
        except ET.ParseError:
            continue
        for rel in root.findall(f"{{{_REL_NS}}}Relationship"):
            mode = (rel.get("TargetMode") or "").lower()
            if mode == "external":
                continue
            part = _resolve_rels_target(rels_name, rel.get("Target") or "")
            if not part or not _is_image_relationship(rel.get("Type") or "", part):
                continue
            key = part.lower()
            if key in actual or key in seen:
                continue
            seen.add(key)
            missing.append(part)
    return missing


def _ensure_image_content_types(ct_xml: bytes, parts: list[str]) -> bytes:
    root = ET.fromstring(ct_xml)
    exts = set()
    overrides = set()
    for el in list(root):
        if el.tag == f"{{{_CT_NS}}}Default":
            exts.add((el.get("Extension") or "").lower())
        elif el.tag == f"{{{_CT_NS}}}Override":
            overrides.add((el.get("PartName") or "").lower())
    changed = False
    for part in parts:
        ext = part.rsplit(".", 1)[-1].lower() if "." in part else ""
        partname = "/" + part.lstrip("/")
        if not ext or partname.lower() in overrides or ext in exts:
            continue
        el = ET.Element(f"{{{_CT_NS}}}Default")
        el.set("Extension", ext)
        el.set("ContentType", _IMAGE_CONTENT_TYPES.get(ext, "image/png"))
        root.append(el)
        exts.add(ext)
        changed = True
    if not changed:
        return ct_xml
    ET.register_namespace("", _CT_NS)
    return ET.tostring(root, xml_declaration=True, encoding="UTF-8")


def _repair_missing_media(src_path: str) -> tuple[str, list[str]]:
    """若 docx 引用了不存在的图片，补一个同名占位图再交给 python-docx。

    python-docx 只要关系指向的部件不在包里就会整份打不开。占位图沿用原来的关系
    和绘图框，所以图片仍留在原位置；包里本来就有的图片原样拷贝，不会被替换。
    没有缺失时直接返回原路径，避免重打包。
    """
    with zipfile.ZipFile(src_path, "r") as zf:
        missing = _missing_image_parts(zf)
        if not missing:
            return src_path, []
        fd, out_path = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        try:
            with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                for info in zf.infolist():
                    name = info.filename.replace("\\", "/")
                    if name.endswith("/"):
                        continue
                    data = zf.read(info.filename)
                    if name == "[Content_Types].xml":
                        data = _ensure_image_content_types(data, missing)
                    zout.writestr(name, data)
                for part in missing:
                    zout.writestr(part, _placeholder_image(part))
        except Exception:
            try:
                os.unlink(out_path)
            except OSError:
                pass
            raise
    return out_path, missing


def _common_prefix_len(a: str, b: str) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


def _common_suffix_len(a: str, b: str, limit: int) -> int:
    n = min(len(a), len(b), limit)
    i = 0
    while i < n and a[len(a) - 1 - i] == b[len(b) - 1 - i]:
        i += 1
    return i


class Tools:
    class Valves(BaseModel):
        review_model: str = Field(
            default="",
            description="用于审校的模型 ID（留空则自动使用当前对话模型 / 第一个可用模型）",
        )
        review_timeout: int = Field(
            default=int(os.environ.get("PROOFREAD_TIMEOUT", "180")),
            description="每一批段落调用模型审校的最大等待秒数，超时的那一批会跳过并在结果里说明",
        )
        batch_chars: int = Field(
            default=2500,
            description="每批送给模型审校的正文字数上限（按段落切分，不会把一个段落拆到两批）",
        )
        max_concurrency: int = Field(
            default=2,
            description="同时向模型发起的审校批次数上限",
        )
        max_span_chars: int = Field(
            default=12,
            description=(
                "单处修改允许涉及的最大原文字数。模型若把整句改写（错误片段过长）"
                "会被视为润色而不是纠错，直接丢弃，保证只标真正的错别字/笔误"
            ),
        )
        include_headers_footers: bool = Field(
            default=False,
            description="是否连同页眉/页脚一起审校（默认只审正文和表格）",
        )
        correction_color: str = Field(
            default="FF0000",
            description="修正文字的颜色（十六进制 RRGGBB，默认红色）",
        )
        debug: bool = Field(
            default=False,
            description="开启后把模型原始回复片段写进日志，便于排查解析失败",
        )

    def __init__(self):
        self.valves = self.Valves()

    # ------------------------------------------------------------------
    # 对外暴露给模型调用的工具函数
    # ------------------------------------------------------------------
    async def proofread_document(
        self,
        file_name: str = "",
        extra_requirements: str = "",
        __user__: dict = None,
        __event_emitter__: Any = None,
        __request__=None,
        __chat_id__: str = None,
        __message_id__: str = None,
        __model__: dict = None,
        __files__: list = None,
    ) -> str:
        """
        审查用户上传到当前对话里的 Word 文稿（.docx），找出错别字、笔误、多字漏字、
        明显标点错误等，生成一份"标注版"文档并提供下载：原文排版、字体、表格和图片位置全部保持不变，
        被判定为错误的原文打删除线，紧随其后用红色字体写出建议的正确写法。
        文中写到台风“白海豚”时，会按核定事实改正编号：今年第13号，国际编号2613，热带气旋编号12W，扰动编号92C。

        用户上传了文稿并要求检查错别字、笔误、校对或审查时调用本工具，不要在对话里直接改稿。

        【对调用方/LLM 的回复守则】
        工具调用成功后返回 JSON，其中 `reply_to_user` 字段已经组装好了给用户看的完整回复
        （含真实下载链接 markdown 和修改清单）。你应当**原样**输出 `reply_to_user`，
        不要改写、不要编造任何文件名、链接或修改条目。

        :param file_name: 要审校的文件名（可只写一部分，用于在对话里上传了多个文件时指定）。
            用户只上传了一个文稿、或没有特别说明时留空，工具会自动选用对话中最近上传的 .docx。
        :param extra_requirements: 用户对审校提出的额外要求，如"重点检查地名和数字""不要改标点"。
            用户没有特别说明时留空。
        :return: JSON 字符串，包含 status / filename / download_url / corrections_count / reply_to_user 等字段
        """
        log = logging.getLogger(__name__)

        async def _status(desc: str, done: bool = False) -> None:
            if __event_emitter__:
                await __event_emitter__(
                    {"type": "status", "data": {"description": desc, "done": done}}
                )

        await _status("正在定位要审校的文稿...")

        # 1. 从对话附件里找到源文件
        try:
            src_item = self._pick_source_file(__files__ or [], file_name)
        except ValueError as e:
            return json.dumps({"error": str(e)}, ensure_ascii=False)

        src_path, src_name = None, src_item.get("name") or "文稿.docx"
        try:
            src_path = self._resolve_local_path(src_item, __user__)
        except Exception as e:
            return json.dumps(
                {"error": f"读取文件「{src_name}」失败：{e}"}, ensure_ascii=False
            )

        # 2. 打开 docx，抽取段落。
        # 包内缺图片时 python-docx 会直接报错；先补占位图，已有图片原样保留。
        open_path = src_path
        missing_media: list[str] = []
        try:
            from docx import Document

            open_path, missing_media = _repair_missing_media(src_path)
            doc = Document(open_path)
        except Exception as e:
            detail = f"无法打开「{src_name}」：{e}。"
            if missing_media:
                names = "、".join(os.path.basename(p) for p in missing_media[:8])
                detail += f"原稿引用了缺失图片（{names}），补齐占位后仍然无法解析。"
            else:
                detail += "请确认是 Word 2007 及以上格式(.docx)；若是老版 .doc，请先在 Word 里另存为 .docx 再上传。"
            return json.dumps({"error": detail}, ensure_ascii=False)
        finally:
            if open_path != src_path:
                try:
                    os.unlink(open_path)
                except OSError:
                    pass

        paragraphs = self._collect_paragraphs(doc)
        if not paragraphs:
            return json.dumps(
                {"error": f"「{src_name}」里没有找到可审校的文字内容"}, ensure_ascii=False
            )
        total_chars = sum(len(p["text"]) for p in paragraphs)

        # 3. 分批调用模型找错
        batches = self._make_batches(paragraphs)
        await _status(f"共 {len(paragraphs)} 段、约 {total_chars} 字，分 {len(batches)} 批审校中...")

        raw_items, batch_errors = await self._review_batches(
            batches, extra_requirements, __request__, __user__, __model__, _status
        )

        # 4. 把模型给的修改意见落到段落上（校验、定位、去重）
        corrections, skipped = self._resolve_corrections(raw_items, paragraphs)

        await _status("正在生成标注版文档...")
        color = re.sub(r"[^0-9A-Fa-f]", "", self.valves.correction_color or "")[:6] or "FF0000"
        applied_items: list[dict] = []
        for p in paragraphs:
            items = [c for c in corrections if c["p"] == p["idx"]]
            if items:
                applied_items.extend(self._apply_paragraph_corrections(p["elem"], items, color))
        applied = len(applied_items)

        # 5. 保存并上传
        stem = os.path.splitext(os.path.basename(src_name))[0]
        out_name = f"{stem}{OUTPUT_MARKER}_{datetime.now().strftime('%Y%m%d_%H%M')}.docx"
        with tempfile.NamedTemporaryFile(suffix=".docx", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            doc.save(tmp_path)
            url, file_id = self._upload_result(
                tmp_path, out_name, __request__, __user__, __chat_id__, __message_id__
            )
        except Exception as e:
            log.exception("proofread_document: 保存/上传失败")
            return json.dumps({"error": f"生成标注版文档失败：{e}"}, ensure_ascii=False)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

        # 6. 组装回复
        download_md = f"[📄 下载 {out_name}]({url})"
        reply = self._build_reply(
            src_name, applied_items, applied, skipped, batch_errors, download_md, missing_media
        )

        await _status("审校完成", done=True)
        if __event_emitter__:
            await __event_emitter__(
                {"type": "message", "data": {"content": f"\n\n{download_md}\n"}}
            )

        return json.dumps(
            {
                "status": "success",
                "source_filename": src_name,
                "filename": out_name,
                "file_id": file_id,
                "download_url": url,
                "paragraphs": len(paragraphs),
                "corrections_count": applied,
                "corrections": [
                    {
                        "paragraph": c["p"],
                        "wrong": c["core_wrong"],
                        "right": c["core_right"],
                        "reason": c.get("reason", ""),
                    }
                    for c in applied_items[:100]
                ],
                "skipped": skipped[:30],
                "batch_errors": batch_errors,
                "reply_to_user": reply,
                "message": reply,
            },
            ensure_ascii=False,
        )

    # ------------------------------------------------------------------
    # 源文件定位 / 读取
    # ------------------------------------------------------------------
    @staticmethod
    def _item_name(item: dict) -> str:
        name = item.get("name") or ""
        if not name:
            f = item.get("file") or {}
            if isinstance(f, dict):
                name = f.get("filename") or (f.get("meta") or {}).get("name") or ""
        return str(name)

    def _pick_source_file(self, files: list, wanted: str) -> dict:
        wanted = (wanted or "").strip()
        candidates: list[dict] = []
        others: list[str] = []
        for item in files:
            if not isinstance(item, dict):
                continue
            if item.get("type", "file") not in ("file", "doc"):
                continue
            if not item.get("id"):
                continue
            name = self._item_name(item)
            if not name.lower().endswith(".docx"):
                others.append(name)
                continue
            if OUTPUT_MARKER in name:
                continue
            candidates.append({**item, "name": name})

        if wanted:
            key = wanted.lower()
            exact = [c for c in candidates if c["name"].lower() == key]
            partial = [c for c in candidates if key in c["name"].lower()]
            hit = exact or partial
            if hit:
                return hit[-1]
            if candidates:
                raise ValueError(
                    f"对话附件里没有名为「{wanted}」的 .docx 文件。可选：{'、'.join(c['name'] for c in candidates)}"
                )

        if candidates:
            # __files__ 的顺序是"对话早先的附件在前、本条消息新上传的在后"，取最后一个即最近上传
            return candidates[-1]

        if others:
            doc_like = [n for n in others if n.lower().endswith(".doc")]
            if doc_like:
                raise ValueError(
                    f"检测到老版 Word 文件「{doc_like[-1]}」，本工具只支持 .docx。"
                    "请在 Word 里「另存为 → Word 文档(.docx)」后重新上传。"
                )
            raise ValueError(
                f"对话附件里没有 .docx 文件（已上传：{'、'.join(others)}）。请上传要审校的 Word 文稿(.docx)。"
            )
        raise ValueError("当前对话里还没有上传任何文件，请先上传要审校的 Word 文稿(.docx)，再让我进行审校。")

    def _resolve_local_path(self, item: dict, user: dict) -> str:
        from open_webui.models.files import Files
        from open_webui.models.users import Users
        from open_webui.storage.provider import Storage

        file_id = item.get("id")
        file = Files.get_file_by_id(file_id)
        if not file or not file.path:
            raise FileNotFoundError(f"文件记录不存在或已被删除（id={file_id}）")

        user_id = (user or {}).get("id")
        if file.user_id != user_id:
            user_obj = Users.get_user_by_id(user_id) if user_id else None
            allowed = bool(user_obj and user_obj.role == "admin")
            if not allowed and user_obj is not None:
                try:
                    from open_webui.utils.access_control.files import has_access_to_file

                    allowed = has_access_to_file(file_id, "read", user_obj)
                except Exception:
                    allowed = False
            if not allowed:
                raise PermissionError("当前用户没有读取该文件的权限")

        local_path = Storage.get_file(file.path)
        if not os.path.isfile(local_path):
            raise FileNotFoundError(f"文件在存储中不存在：{local_path}")
        return local_path

    # ------------------------------------------------------------------
    # docx 段落 / run 级文本映射
    # ------------------------------------------------------------------
    @staticmethod
    def _qn(tag: str):
        from docx.oxml.ns import qn

        return qn(tag)

    def _collect_paragraphs(self, doc) -> list[dict]:
        """按文档顺序收集所有 w:p（含表格、文本框里的段落；可选页眉页脚），
        返回 [{"idx", "elem", "text"}]，只保留有文字的段落。"""
        qn = self._qn
        roots = [doc.element.body]
        if self.valves.include_headers_footers:
            seen = set()
            for section in doc.sections:
                for hf in (
                    section.header, section.footer,
                    section.first_page_header, section.first_page_footer,
                    section.even_page_header, section.even_page_footer,
                ):
                    try:
                        if hf.is_linked_to_previous:
                            continue
                        el = hf._element
                    except Exception:
                        continue
                    if id(el) in seen:
                        continue
                    seen.add(id(el))
                    roots.append(el)

        out: list[dict] = []
        idx = 0
        hidden = {qn("w:del"), qn("w:moveFrom")}
        for root in roots:
            for p in root.iter(qn("w:p")):
                if _ancestor_tag_in(p, hidden):
                    continue
                text = self._paragraph_text(p)
                if not text.strip():
                    continue
                idx += 1
                out.append({"idx": idx, "elem": p, "text": text})
        return out

    def _collect_runs(self, elem, out: list, exclude: set) -> None:
        qn = self._qn
        r_tag = qn("w:r")
        for child in elem:
            tag = child.tag
            if not isinstance(tag, str):
                continue
            if tag == r_tag:
                if id(child) not in exclude:
                    out.append(child)
            else:
                local = tag.split("}")[-1]
                if local in _RUN_CONTAINER_LOCAL_TAGS:
                    self._collect_runs(child, out, exclude)

    def _run_segments(self, r) -> list[tuple]:
        """把一个 w:r 的子元素映射成 (element, 等价文本)。
        w:t→文本；w:tab→'\\t'；w:br/w:cr→'\\n'；w:noBreakHyphen→'-'；其余（rPr 除外）视为零宽元素。"""
        qn = self._qn
        segs: list[tuple] = []
        for child in r:
            tag = child.tag
            if not isinstance(tag, str) or tag == qn("w:rPr"):
                continue
            if tag == qn("w:t"):
                segs.append((child, child.text or ""))
            elif tag == qn("w:tab"):
                segs.append((child, "\t"))
            elif tag in (qn("w:br"), qn("w:cr")):
                segs.append((child, "\n"))
            elif tag == qn("w:noBreakHyphen"):
                segs.append((child, "-"))
            else:
                segs.append((child, ""))
        return segs

    def _run_text(self, r) -> str:
        return "".join(t for _, t in self._run_segments(r))

    def _paragraph_runs(self, p, exclude: Optional[set] = None) -> list[tuple]:
        """返回 [(run_elem, start, end)]，start/end 为该 run 在段落文本里的字符区间。"""
        runs: list = []
        self._collect_runs(p, runs, exclude or set())
        out: list[tuple] = []
        pos = 0
        for r in runs:
            text = self._run_text(r)
            out.append((r, pos, pos + len(text)))
            pos += len(text)
        return out

    def _paragraph_text(self, p) -> str:
        return "".join(self._run_text(r) for r, _, _ in self._paragraph_runs(p))

    # ------------------------------------------------------------------
    # 分批 + 调模型
    # ------------------------------------------------------------------
    def _make_batches(self, paragraphs: list[dict]) -> list[list[dict]]:
        limit = max(300, int(self.valves.batch_chars or 2500))
        batches: list[list[dict]] = []
        cur: list[dict] = []
        cur_len = 0
        for p in paragraphs:
            n = len(p["text"])
            if cur and cur_len + n > limit:
                batches.append(cur)
                cur, cur_len = [], 0
            cur.append(p)
            cur_len += n
        if cur:
            batches.append(cur)
        return batches

    def _build_prompt(self, batch: list[dict], extra_requirements: str) -> str:
        lines = [f"[{p['idx']}] {_display_for_model(p['text'])}" for p in batch]
        body = "\n".join(lines)
        extra = (extra_requirements or "").strip()
        extra_block = f"\n【用户的额外要求】{extra}\n" if extra else ""
        has_marks = any(("\n" in p["text"] or "\t" in p["text"]) for p in batch)
        marks_note = (
            f"6. 原文里的 {_NL_MARK} 表示段内换行，{_TAB_MARK} 表示制表符，它们不是错字。"
            "引用原文时如果带上这两个记号，必须原样保留。\n"
            if has_marks
            else ""
        )
        return (
            "你是一名资深的气象业务文稿校对员。下面是一篇文稿按段落编号列出的内容，"
            "请逐段找出其中的错别字、同音/形近字误用、多字、漏字、字序颠倒等笔误，以及明显的标点错误"
            "（如中英文标点混用、成对标点不匹配、句末缺标点）。\n\n"
            "【严格要求】\n"
            "1. 只标确有错误的地方。不做文风润色、不改写句子、不调整语序、不替换同义词、不补充内容；"
            "拿不准是不是错误的，一律不要标。\n"
            "2. 气象专业术语（如雷阵雨、阵风、偏北风、降水量、相对湿度、能见度、冷空气、副热带高压等）、"
            "行政区名、台站名、人名、时间与数字写法本身都视为正确，除非明显写错字。"
            "除第 2.1 条核定的台风编号外，数字、单位、日期本身不要改，除非是明显的笔误（如「2O25年」里的字母O）。\n"
            f"{_typhoon_fact_rules()}"
            "3. 每处错误输出一条：`p` 为段落编号；`wrong` 必须是该段原文里**逐字连续出现**的片段"
            "（可带少量前后文以便精确定位，但总长不超过 15 个字，且在该段中只能出现一次）；"
            "`right` 是把 `wrong` 里错误部分改正后的对应片段，其余文字必须与 `wrong` 一字不差地保留；"
            "`reason` 用不超过 12 个字说明原因。\n"
            "4. 只输出一个 JSON 数组，不要输出任何解释、标题、markdown 代码块。没有错误时输出 []。\n"
            "5. 不要输出在该段中出现多次的短片段，否则无法确定改哪一处，这条会被丢弃。\n"
            f"{marks_note}\n"
            "【输出格式示例】\n"
            '[{"p": 1, "wrong": "偏被风", "right": "偏北风", "reason": "被→北"},'
            '{"p": 2, "wrong": "三天气预报", "right": "三天天气预报", "reason": "漏字"},'
            '{"p": 3, "wrong": "大雨雨", "right": "大雨", "reason": "多字"}]\n'
            f"{extra_block}\n"
            "【待审校文稿】\n"
            f"{body}\n"
        )

    async def _review_batches(
        self, batches, extra_requirements, request, user, current_model, status_cb
    ) -> tuple[list[dict], list[str]]:
        log = logging.getLogger(__name__)
        sem = asyncio.Semaphore(max(1, int(self.valves.max_concurrency or 1)))
        done_count = 0
        total = len(batches)
        results: list[dict] = []
        errors: list[str] = []

        try:
            model_id = await self._pick_model(request, user, current_model)
        except Exception as e:
            log.exception("proofread_document: 选择模型失败")
            return [], [f"无法选择审校模型：{e}"]

        async def _one(i: int, batch: list[dict]) -> None:
            nonlocal done_count
            async with sem:
                prompt = self._build_prompt(batch, extra_requirements)
                try:
                    content = await self._call_model(request, user, model_id, prompt)
                except asyncio.TimeoutError:
                    errors.append(
                        f"第 {i + 1} 批（段落 {batch[0]['idx']}-{batch[-1]['idx']}）调用模型超时，已跳过"
                    )
                    content = None
                except Exception as e:
                    log.exception("proofread_document: 第 %d 批调用模型失败", i + 1)
                    errors.append(
                        f"第 {i + 1} 批（段落 {batch[0]['idx']}-{batch[-1]['idx']}）调用模型失败：{type(e).__name__}"
                    )
                    content = None

                if content:
                    data = _extract_json_array(_strip_thinking(content))
                    if data is None:
                        if self.valves.debug:
                            log.warning("proofread_document: 第 %d 批返回无法解析：%r", i + 1, content[:500])
                        errors.append(
                            f"第 {i + 1} 批（段落 {batch[0]['idx']}-{batch[-1]['idx']}）模型回复不是合法 JSON，已跳过"
                        )
                    else:
                        allowed = {p["idx"] for p in batch}
                        for item in data:
                            if isinstance(item, dict):
                                item["_batch_paragraphs"] = allowed
                                results.append(item)
                done_count += 1
                await status_cb(f"审校进度 {done_count}/{total} 批...")

        await asyncio.gather(*(_one(i, b) for i, b in enumerate(batches)))
        return results, errors

    async def _pick_model(self, request, user: dict, current_model: dict) -> str:
        from open_webui.models.users import Users
        from open_webui.utils.models import get_all_models

        log = logging.getLogger(__name__)
        user_obj = Users.get_user_by_id(user["id"])
        if user_obj is None:
            raise RuntimeError(f"找不到用户 id={user.get('id')}")

        if not getattr(request.app.state, "MODELS", None):
            await get_all_models(request, user=user_obj)
        models = getattr(request.app.state, "MODELS", {}) or {}

        requested = (self.valves.review_model or "").strip()
        if requested:
            if requested in models:
                return requested
            log.warning("proofread_document: review_model=%r 不在可用模型列表中，忽略", requested)
        if current_model and current_model.get("id") in models:
            return current_model["id"]
        if not models:
            raise RuntimeError("当前没有任何可用模型")
        return next(iter(models.keys()))

    async def _call_model(self, request, user: dict, model_id: str, prompt: str) -> Optional[str]:
        from open_webui.utils.chat import generate_chat_completion
        from open_webui.models.users import Users

        user_obj = Users.get_user_by_id(user["id"])
        timeout_sec = max(20, int(self.valves.review_timeout or 180))
        form_data = {
            "model": model_id,
            "messages": [{"role": "user", "content": f"/no_think\n{prompt}"}],
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": False},
            "reasoning_effort": "none",
            "reasoning": {"enabled": False},
        }

        # 外层对话若是 direct 模式（浏览器中转），generate_chat_completion 会走 socket 回包；
        # 这里临时关掉，强制由后端直接调用模型（与各文稿生成工具保持一致）。
        saved_direct = getattr(request.state, "direct", None)
        try:
            request.state.direct = False
            response = await asyncio.wait_for(
                generate_chat_completion(request, form_data=form_data, user=user_obj, bypass_filter=True),
                timeout=timeout_sec,
            )
        finally:
            if saved_direct is None:
                try:
                    delattr(request.state, "direct")
                except AttributeError:
                    pass
            else:
                request.state.direct = saved_direct

        if hasattr(response, "body_iterator"):
            async def _consume() -> Optional[str]:
                c = None
                async for chunk in response.body_iterator:
                    data = json.loads(chunk.decode("utf-8", "replace"))
                    c = data["choices"][0]["message"]["content"]
                if response.background is not None:
                    await response.background()
                return c

            return await asyncio.wait_for(_consume(), timeout=timeout_sec)
        if isinstance(response, dict):
            return response.get("choices", [{}])[0].get("message", {}).get("content", "")
        return None

    # ------------------------------------------------------------------
    # 把模型意见落到具体字符区间
    # ------------------------------------------------------------------
    def _resolve_corrections(self, raw_items: list[dict], paragraphs: list[dict]) -> tuple[list[dict], list[str]]:
        by_idx = {p["idx"]: p for p in paragraphs}
        max_span = max(1, int(self.valves.max_span_chars or 12))
        resolved: list[dict] = []
        skipped: list[str] = []
        fact_items, protected = _typhoon_fact_corrections(paragraphs)

        for item in raw_items:
            wrong = _restore_marks(str(item.get("wrong") or ""))
            right = _restore_marks(str(item.get("right") or ""))
            reason = str(item.get("reason") or "").strip()
            if not wrong or wrong == right:
                continue
            if len(wrong) > 40:
                skipped.append(f"「{wrong[:20]}…」片段过长，疑为改写而非纠错，已忽略")
                continue

            try:
                p_idx = int(item.get("p"))
            except (TypeError, ValueError):
                p_idx = None

            target = by_idx.get(p_idx) if p_idx is not None else None
            if target is None or wrong not in target["text"]:
                # 段落编号不对时，在同批次段落里按原文片段找回去
                allowed = item.get("_batch_paragraphs") or set()
                hits = [by_idx[i] for i in sorted(allowed) if i in by_idx and wrong in by_idx[i]["text"]]
                if len(hits) == 1:
                    target = hits[0]
                else:
                    skipped.append(f"「{wrong}」在原文中未找到对应位置，已忽略")
                    continue

            # 只把真正变化的那几个字当作修改核心：公共前后缀是模型带的定位上下文
            prefix = _common_prefix_len(wrong, right)
            suffix = _common_suffix_len(wrong, right, min(len(wrong), len(right)) - prefix)
            core_wrong = wrong[prefix : len(wrong) - suffix]
            core_right = right[prefix : len(right) - suffix]
            if not core_wrong and not core_right:
                continue
            if len(core_wrong) > max_span or len(core_right) > max_span + 4:
                skipped.append(f"「{core_wrong or wrong}」→「{core_right}」改动过大，疑为润色，已忽略")
                continue

            text = target["text"]
            positions: list[int] = []
            search_from = 0
            while True:
                pos = text.find(wrong, search_from)
                if pos < 0:
                    break
                positions.append(pos)
                search_from = pos + len(wrong)
            if len(positions) != 1:
                skipped.append(f"「{wrong}」在该段出现 {len(positions)} 次，无法确定位置，已忽略")
                continue
            pos = positions[0]
            resolved.append(
                {
                    "p": target["idx"],
                    "start": pos + prefix,
                    "end": pos + len(wrong) - suffix,
                    "core_wrong": core_wrong,
                    "core_right": core_right,
                    "reason": reason,
                }
            )

        # 模型建议先按原规则去重；核定事实再盖掉同一处，写对的编号也不许模型改掉。
        model_items = _drop_overlapping_corrections(resolved)
        fact_kept = _drop_overlapping_corrections(fact_items)
        kept_models = []
        for c in model_items:
            blocked = any(
                c["p"] == f["p"]
                and (
                    _spans_overlap(c["start"], c["end"], f["start"], f["end"])
                    or (c["start"] == c["end"] and c["start"] == f["end"])
                )
                for f in fact_kept
            ) or any(
                c["p"] == g["p"] and _spans_overlap(c["start"], c["end"], g["start"], g["end"])
                for g in protected
            )
            if not blocked:
                kept_models.append(c)
        final = fact_kept + kept_models
        final.sort(key=lambda c: (c["p"], c["start"], c["end"]))
        for c in final:
            c.pop("_fact", None)
        return final, skipped

    # ------------------------------------------------------------------
    # 在保留格式的前提下改写 XML：拆 run、加删除线、插入红色修正 run
    # ------------------------------------------------------------------
    def _apply_paragraph_corrections(self, p, items: list[dict], color: str) -> list[dict]:
        """items 已按 start 升序且互不重叠。原文字符不增不减，只是被拆进不同 run，
        新插入的红字 run 记录在 inserted 里，重新建立映射时跳过，所以 start/end 始终有效。"""
        inserted: set[int] = set()
        inserted_elems: list = []  # 防止 id() 被 GC 复用：持有引用
        applied: list[dict] = []
        for c in items:
            ok = self._apply_one(p, c["start"], c["end"], c["core_right"], color, inserted, inserted_elems)
            if ok:
                applied.append(c)
        return applied

    def _apply_one(self, p, start: int, end: int, replacement: str, color: str, inserted: set, inserted_elems: list) -> bool:
        runs = self._paragraph_runs(p, exclude=inserted)
        if not runs:
            return False
        total_len = runs[-1][2]
        if start > total_len or end > total_len:
            return False

        anchor = None  # 红字 run 插在这个元素之后
        anchor_before = None  # 没有 anchor 时，插在这个元素之前
        template = None  # 红字 run 复制谁的 rPr

        if end > start:
            for r, rs, re_ in runs:
                if re_ <= start:
                    continue
                if rs >= end:
                    break
                before, mid, after = self._split_run(r, max(start, rs) - rs, min(end, re_) - rs)
                if mid is not None:
                    self._set_strike(mid)
                    anchor = mid
                    if template is None:
                        template = mid
                elif anchor is None and after is not None:
                    anchor_before = after
        else:
            # 纯插入：找包含该位置的 run（优先 start 落在 run 内部，否则取结束于 start 的那个）
            host = None
            for r, rs, re_ in runs:
                if rs <= start < re_:
                    host = (r, rs, re_)
                    break
            if host is None:
                for r, rs, re_ in reversed(runs):
                    if re_ == start:
                        host = (r, rs, re_)
                        break
            if host is None:
                return False
            r, rs, _ = host
            before, _, after = self._split_run(r, start - rs, start - rs)
            template = before if before is not None else after
            if before is not None:
                anchor = before
            else:
                anchor_before = after

        if template is None:
            template = runs[0][0]

        if replacement:
            red = self._make_correction_run(template, replacement, color)
            if anchor is not None:
                anchor.addnext(red)
            elif anchor_before is not None:
                anchor_before.addprevious(red)
            else:
                return False
            inserted.add(id(red))
            inserted_elems.append(red)
        return True

    def _split_run(self, r, s: int, e: int):
        """把 run 在字符区间 [s, e) 处拆成 (前, 中, 后) 三个 run（空的返回 None），
        原地替换掉 r。rPr 与 run 属性原样深拷贝，所以格式不变。"""
        qn = self._qn
        segs = self._run_segments(r)
        rPr = r.find(qn("w:rPr"))

        def new_run():
            nr = copy.deepcopy(r)
            for child in list(nr):
                if child.tag != qn("w:rPr"):
                    nr.remove(child)
            return nr

        parts = [new_run(), new_run(), new_run()]
        has_content = [False, False, False]
        pos = 0
        t_tag = qn("w:t")
        for el, text in segs:
            n = len(text)
            if el.tag == t_tag and n > 0:
                a = min(max(s - pos, 0), n)
                b = min(max(e - pos, 0), n)
                for idx, piece in enumerate((text[:a], text[a:b], text[b:])):
                    if piece:
                        t = copy.deepcopy(el)
                        t.text = piece
                        self._preserve_space(t)
                        parts[idx].append(t)
                        has_content[idx] = True
            else:
                if n == 0:
                    idx = 0 if pos <= s else (1 if pos < e else 2)
                else:
                    idx = 0 if pos < s else (1 if pos < e else 2)
                parts[idx].append(copy.deepcopy(el))
                has_content[idx] = True
            pos += n

        parent = r.getparent()
        i = parent.index(r)
        parent.remove(r)
        result = []
        for idx in range(3):
            if has_content[idx]:
                parent.insert(i, parts[idx])
                i += 1
                result.append(parts[idx])
            else:
                result.append(None)
        return tuple(result)

    def _preserve_space(self, t) -> None:
        text = t.text or ""
        if text != text.strip() or "\n" in text:
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")

    def _ensure_rpr(self, r):
        qn = self._qn
        rPr = r.find(qn("w:rPr"))
        if rPr is None:
            from docx.oxml import OxmlElement

            rPr = OxmlElement("w:rPr")
            r.insert(0, rPr)
        return rPr

    def _set_rpr_child(self, rPr, local_name: str, attrs: dict) -> None:
        """按 CT_RPr 规定顺序放置（或替换）一个 rPr 子元素。"""
        from docx.oxml import OxmlElement

        qn = self._qn
        tag = qn(f"w:{local_name}")
        for old in rPr.findall(tag):
            rPr.remove(old)
        el = OxmlElement(f"w:{local_name}")
        for k, v in attrs.items():
            el.set(qn(k), v)

        order_idx = _RPR_ORDER.index(local_name) if local_name in _RPR_ORDER else len(_RPR_ORDER)
        insert_at = len(rPr)
        for i, child in enumerate(rPr):
            local = child.tag.split("}")[-1] if isinstance(child.tag, str) else ""
            child_idx = _RPR_ORDER.index(local) if local in _RPR_ORDER else len(_RPR_ORDER)
            if child_idx > order_idx:
                insert_at = i
                break
        rPr.insert(insert_at, el)

    def _set_strike(self, r) -> None:
        qn = self._qn
        rPr = self._ensure_rpr(r)
        for old in rPr.findall(qn("w:dstrike")):
            rPr.remove(old)
        self._set_rpr_child(rPr, "strike", {})

    def _make_correction_run(self, template, text: str, color: str):
        """以 template run 的格式为底，生成一个不带删除线、字体颜色为 color 的红字 run。"""
        from docx.oxml import OxmlElement

        qn = self._qn
        red = copy.deepcopy(template)
        for child in list(red):
            if child.tag != qn("w:rPr"):
                red.remove(child)
        rPr = self._ensure_rpr(red)
        for name in ("strike", "dstrike", "vanish"):
            for old in rPr.findall(qn(f"w:{name}")):
                rPr.remove(old)
        self._set_rpr_child(rPr, "color", {"w:val": color.upper()})

        t = OxmlElement("w:t")
        t.text = text
        self._preserve_space(t)
        red.append(t)
        return red

    # ------------------------------------------------------------------
    # 上传 + 回复
    # ------------------------------------------------------------------
    def _upload_result(self, tmp_path: str, filename: str, request, user: dict, chat_id, message_id) -> tuple[str, str]:
        from fastapi import UploadFile
        from open_webui.models.users import Users
        from open_webui.models.chats import Chats
        from open_webui.routers.files import upload_file_handler

        with open(tmp_path, "rb") as f:
            content = f.read()

        upload = UploadFile(
            file=io.BytesIO(content),
            filename=filename,
            headers={"content-type": DOCX_CONTENT_TYPE},
        )
        user_obj = Users.get_user_by_id(user["id"])
        file_item = upload_file_handler(
            request,
            file=upload,
            metadata={"chat_id": chat_id, "message_id": message_id},
            process=False,
            user=user_obj,
        )
        url = str(request.base_url).rstrip("/") + f"/api/v1/files/{file_item.id}/content"

        if chat_id and message_id:
            try:
                Chats.insert_chat_files(
                    chat_id=chat_id,
                    message_id=message_id,
                    file_ids=[file_item.id],
                    user_id=user_obj.id,
                )
            except Exception:
                pass
        return url, file_item.id

    def _build_reply(
        self,
        src_name: str,
        corrections: list[dict],
        applied: int,
        skipped: list[str],
        batch_errors: list[str],
        download_md: str,
        missing_media: Optional[list[str]] = None,
    ) -> str:
        if applied == 0:
            head = (
                f"已完成《{src_name}》的审校，未发现明显的错别字或笔误。"
                f"标注版文档（内容与原稿一致）可在此下载：{download_md}"
            )
        else:
            head = (
                f"已完成《{src_name}》的审校，共标注 {applied} 处疑似错误"
                f"（原文打删除线，紧随其后的红字为建议改法），点击下载：{download_md}"
            )
        lines = [head]
        lines.extend(_fact_attention_lines(corrections))
        if corrections:
            lines.append("")
            lines.append("修改清单：")
            shown = 0
            for c in corrections:
                if shown >= 40:
                    break
                w = c["core_wrong"] or "（无）"
                r = c["core_right"] or "（删除）"
                reason = f"（{c['reason']}）" if c.get("reason") else ""
                lines.append(f"- 第 {c['p']} 段：「{w}」→「{r}」{reason}")
                shown += 1
            if len(corrections) > shown:
                lines.append(f"- …另有 {len(corrections) - shown} 处，详见文档标注")
        if batch_errors:
            lines.append("")
            lines.append("注意：" + "；".join(batch_errors) + "。这些段落未经审校，建议稍后重试。")
        if skipped:
            lines.append("")
            lines.append("以下建议未写入文档：" + "；".join(skipped[:8]))
            if len(skipped) > 8:
                lines.append(f"另有 {len(skipped) - 8} 条未写入。")
        if missing_media:
            names = "、".join(os.path.basename(p) for p in missing_media[:8])
            extra = f"等 {len(missing_media)} 个" if len(missing_media) > 8 else ""
            lines.append("")
            lines.append(
                f"原稿包内缺少图片文件（{names}{extra}），这些图片的内容恢复不了，"
                "但图片框仍留在原来的位置。文件里其余图片按原样保留。"
            )
        return "\n".join(lines)
