#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
大书 PDF 拆段工具：支持 pypdf / pymupdf 双引擎回退，并提供单片体积上限保护。

用法:
  split_pdf.py <源PDF> <输出目录> <每段页数> [文件名前缀] [--max-mb 195]
"""

import argparse
import json
import os
import sys


def load_engine():
    """优先使用 pypdf；未安装时自动回退到 pymupdf / fitz。"""
    try:
        from pypdf import PdfReader, PdfWriter
        return "pypdf", (PdfReader, PdfWriter)
    except ImportError:
        pass
    try:
        import pymupdf as fitz
        return "pymupdf", fitz
    except ImportError:
        pass
    try:
        import fitz
        return "pymupdf", fitz
    except ImportError:
        pass
    return None, None


def write_slice_pypdf(reader, writer_cls, start, end, out_path):
    writer = writer_cls()
    for i in range(start, end):
        writer.add_page(reader.pages[i])
    with open(out_path, "wb") as fh:
        writer.write(fh)


def write_slice_pymupdf(fitz_mod, doc, start, end, out_path):
    out_doc = fitz_mod.open()
    try:
        out_doc.insert_pdf(doc, from_page=start, to_page=end - 1)
        out_doc.save(out_path, garbage=3, deflate=True)
    finally:
        out_doc.close()


def main():
    ap = argparse.ArgumentParser(
        description="拆分大书 PDF 并生成 split_manifest.json（支持 pypdf / pymupdf 双引擎与单片体积保护）"
    )
    ap.add_argument("src", help="源 PDF 路径")
    ap.add_argument("outdir", help="输出分片目录")
    ap.add_argument("chunk", type=int, help="每段页数")
    ap.add_argument("prefix", nargs="?", default=None, help="输出文件名前缀（默认取源 PDF 文件名）")
    ap.add_argument("--max-mb", type=float, default=195.0, help="单片体积上限（MB），默认 195")
    args = ap.parse_args()

    if args.chunk <= 0:
        print("错误：每段页数必须大于 0", file=sys.stderr)
        sys.exit(1)
    if args.max_mb <= 0:
        print("错误：--max-mb 必须大于 0", file=sys.stderr)
        sys.exit(1)
    if not os.path.isfile(args.src):
        print(f"错误：源文件不存在: {args.src}", file=sys.stderr)
        sys.exit(1)

    engine, backend = load_engine()
    if not engine:
        print(
            "错误：未安装 PDF 拆页库。请执行 python -m pip install pypdf 或 python -m pip install pymupdf。",
            file=sys.stderr,
        )
        sys.exit(1)

    prefix = args.prefix if args.prefix else os.path.splitext(os.path.basename(args.src))[0]
    os.makedirs(args.outdir, exist_ok=True)

    reader = None
    doc = None
    writer_cls = None
    try:
        if engine == "pypdf":
            pdf_reader_cls, writer_cls = backend
            reader = pdf_reader_cls(args.src)
            total = len(reader.pages)
        else:
            doc = backend.open(args.src)
            total = len(doc)

        if total == 0:
            print("错误：源 PDF 页数为 0", file=sys.stderr)
            sys.exit(1)

        print(f"源文件共 {total} 页，引擎：{engine}，按每段 {args.chunk} 页拆分（单片上限 {args.max_mb:.1f} MB）")

        parts = []
        manifest_parts = []
        start = 0
        while start < total:
            cur_pages = min(args.chunk, total - start)
            idx = len(parts) + 1
            name = f"{prefix}_p{idx:02d}.pdf"
            path = os.path.join(args.outdir, name)

            while True:
                end = start + cur_pages
                if engine == "pypdf":
                    write_slice_pypdf(reader, writer_cls, start, end, path)
                else:
                    write_slice_pymupdf(backend, doc, start, end, path)
                size_mb = os.path.getsize(path) / (1024 * 1024)
                if size_mb <= args.max_mb or cur_pages <= 1:
                    break
                # 按比例缩小并留 10% 余量，保底至少减少 1 页
                est = int(cur_pages * (args.max_mb / size_mb) * 0.9)
                next_pages = max(1, min(cur_pages - 1, est if est >= 1 else cur_pages // 2))
                print(
                    f"  [!] {name}（{cur_pages} 页）体积 {size_mb:.2f} MB 超过上限 {args.max_mb:.1f} MB，"
                    f"缩减为 {next_pages} 页重写"
                )
                cur_pages = next_pages

            if size_mb > args.max_mb and cur_pages == 1:
                print(
                    f"  [警告] {name} 单页体积 {size_mb:.2f} MB 仍超过上限 {args.max_mb:.1f} MB，已保留单页"
                )

            parts.append(path)
            manifest_parts.append(
                {
                    "file": name,
                    "start": start + 1,
                    "end": end,
                    "pages": end - start,
                    "size_mb": round(size_mb, 3),
                }
            )
            print(f"  {name}  第 {start + 1}-{end} 页  {size_mb:.2f}MB")
            start = end

        # 分段清单：merge_md.py 靠它把各段 page_idx 换算成全书页码
        manifest = {
            "source": os.path.basename(args.src),
            "total_pages": total,
            "chunk": args.chunk,
            "max_mb": args.max_mb,
            "engine": engine,
            "parts": manifest_parts,
        }
        with open(os.path.join(args.outdir, "split_manifest.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)

        print(f"PARTS={len(parts)}")
        print("PARTFILE=" + "|".join(parts))
    finally:
        if doc is not None:
            doc.close()


if __name__ == "__main__":
    main()
