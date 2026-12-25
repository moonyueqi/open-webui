"""把语料库里每个一级目录下的所有 .md 文件平铺（复制）到该一级目录下。

    python flatten_md.py                 # 处理 D:\\jx-db
    python flatten_md.py D:\\other-db     # 处理别的语料库
    python flatten_md.py --dry-run       # 只打印计划，不写文件

只复制 .md，原有子目录、图片和 meta.json 都不动。

同一个一级目录下出现同名 md 时：
  - 内容完全相同：只保留一份；
  - 内容不同：全部保留，文件名后面加上原来所在的子目录，
    例如 冰雹\\上海\\X\\X.md -> X__冰雹_上海.md。
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from collections import defaultdict
from pathlib import Path

DEFAULT_ROOT = Path(r"D:\jx-db")


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def origin_suffix(src: Path, top: Path) -> str:
    """用 md 原来所在的子目录生成后缀；与文件同名的那层文档目录不算。"""
    parts = list(src.parent.relative_to(top).parts)
    if parts and parts[-1] == src.stem:
        parts.pop()
    return "_".join(parts)


def build_plan(top: Path) -> tuple[list[tuple[Path, str]], list[tuple[Path, Path]]]:
    """返回 (要复制的 [(源文件, 目标文件名)], 内容重复而略过的 [(略过的, 保留的)])。"""
    sources = sorted(
        p
        for p in top.rglob("*")
        if p.is_file() and p.suffix.lower() == ".md" and p.parent != top
    )

    # Windows 文件名不区分大小写，按 casefold 分组判断重名
    by_name: dict[str, list[Path]] = defaultdict(list)
    for src in sources:
        by_name[src.name.casefold()].append(src)

    plan: list[tuple[Path, str]] = []
    duplicates: list[tuple[Path, Path]] = []
    for group in by_name.values():
        kept_by_hash: dict[str, Path] = {}
        for src in group:
            kept = kept_by_hash.setdefault(file_hash(src), src) if len(group) > 1 else src
            if kept is not src:
                duplicates.append((src, kept))
        distinct = list(kept_by_hash.values()) if len(group) > 1 else group

        if len(distinct) == 1:
            plan.append((distinct[0], distinct[0].name))
            continue
        for src in distinct:
            suffix = origin_suffix(src, top)
            name = f"{src.stem}__{suffix}{src.suffix}" if suffix else src.name
            plan.append((src, name))

    # 兜底：加了后缀之后仍然撞名的，追加序号
    used: set[str] = set()
    final: list[tuple[Path, str]] = []
    for src, name in plan:
        candidate, n = name, 2
        while candidate.casefold() in used:
            candidate = f"{Path(name).stem}_{n}{Path(name).suffix}"
            n += 1
        used.add(candidate.casefold())
        final.append((src, candidate))
    return final, duplicates


def flatten(top: Path, root: Path, *, dry_run: bool, overwrite: bool) -> int:
    """处理一个一级目录，返回因目标已存在且内容不同而未写入的文件数。"""
    plan, duplicates = build_plan(top)
    if not plan:
        return 0

    copied = unchanged = 0
    blocked: list[Path] = []
    renamed: list[tuple[Path, str]] = []
    for src, name in plan:
        dest = top / name
        if name != src.name:
            renamed.append((src, name))
        if dest.exists():
            if file_hash(dest) == file_hash(src):
                unchanged += 1
                continue
            if not overwrite:
                blocked.append(dest)
                continue
        if not dry_run:
            shutil.copy2(src, dest)
        copied += 1

    verb = "将复制" if dry_run else "已复制"
    print(
        f"[{top.name}] {verb} {copied} 个，已存在且相同 {unchanged} 个，"
        f"重名改名 {len(renamed)} 个，内容重复略过 {len(duplicates)} 个，"
        f"目标已存在且内容不同未写入 {len(blocked)} 个"
    )
    for src, name in renamed:
        print(f"    改名: {src.relative_to(root)} -> {name}")
    for src, kept in duplicates:
        print(f"    重复: {src.relative_to(root)} 与 {kept.relative_to(root)} 内容相同，略过")
    for dest in blocked:
        print(f"    未写入: {dest.relative_to(root)} 已存在且内容不同（加 --overwrite 可覆盖）")
    return len(blocked)


def main() -> int:
    parser = argparse.ArgumentParser(description="把每个一级目录下的所有 md 平铺到该一级目录下")
    parser.add_argument("root", nargs="?", type=Path, default=DEFAULT_ROOT, help=f"语料库根目录，默认 {DEFAULT_ROOT}")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不写文件")
    parser.add_argument("--overwrite", action="store_true", help="目标文件已存在且内容不同时覆盖")
    args = parser.parse_args()

    # 控制台是 GBK 时，个别字符打印不出来也不要中断
    sys.stdout.reconfigure(errors="replace")

    root: Path = args.root
    if not root.is_dir():
        print(f"目录不存在: {root}", file=sys.stderr)
        return 2

    blocked = 0
    for top in sorted(p for p in root.iterdir() if p.is_dir()):
        blocked += flatten(top, root, dry_run=args.dry_run, overwrite=args.overwrite)
    return 1 if blocked else 0


if __name__ == "__main__":
    sys.exit(main())
