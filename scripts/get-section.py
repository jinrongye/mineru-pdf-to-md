#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
按章导航工具：配合 postprocess.py 生成的 toc.json 实现厚书低 token 精准阅读。

常用：
  python get-section.py --md <某.md> --toc                        打印全书章节目录
  python get-section.py --md <某.md> --id S012                    打印指定章节正文
  python get-section.py --md <某.md> --search 关键词               按标题关键词搜章节（仅列目录）
  python get-section.py --md <某.md> --search 关键词 --content     搜索并输出匹配章节正文
  python get-section.py --md <某.md> --lines 100-180              按行号切片输出（1-based inclusive）
"""

import argparse
import json
import os
import sys


def toc_path(md_path):
    return os.path.join(os.path.dirname(os.path.abspath(md_path)), 'toc.json')


def load_toc(md_path):
    p = toc_path(md_path)
    if not os.path.isfile(p):
        return None
    try:
        with open(p, encoding='utf-8') as fh:
            return json.load(fh)
    except Exception:
        return None


def fmt_tokens(tok):
    if tok >= 1000:
        return f'~{tok / 1000:.1f}k tok'
    return f'~{tok} tok'


def fmt_pages(page_range):
    if not page_range or len(page_range) != 2:
        return ''
    a, b = page_range
    return f'p.{a}' if a == b else f'p.{a}-{b}'


def print_section_row(sec):
    indent = '  ' * max(0, int(sec.get('level', 1)) - 1)
    line_rng = f"L{sec['start_line']}-{sec['end_line']}"
    tok = fmt_tokens(sec.get('approx_tokens', 0))
    nfig = len(sec.get('figures') or [])
    fig_s = f'{nfig}图' if nfig else ''
    pg_s = fmt_pages(sec.get('page_range'))
    meta_parts = [line_rng, tok]
    if fig_s:
        meta_parts.append(fig_s)
    if pg_s:
        meta_parts.append(pg_s)
    print(f"  {sec['id']:<6} {indent}{sec['title']}  ({', '.join(meta_parts)})")


def read_lines_slice(md_path, start_line, end_line):
    with open(md_path, encoding='utf-8') as fh:
        lines = fh.read().split('\n')
    total = len(lines)
    if total == 0:
        return ''
    s = max(1, start_line)
    e = min(total, end_line)
    if s > e:
        return ''
    return '\n'.join(lines[s - 1:e])


def parse_line_range(spec):
    spec = spec.strip()
    if '-' in spec:
        parts = spec.split('-', 1)
        if not parts[0].strip().isdigit() or not parts[1].strip().isdigit():
            raise ValueError(f'无效的行号范围：{spec}（示例：120-200）')
        a, b = int(parts[0].strip()), int(parts[1].strip())
        if a <= 0 or b <= 0 or a > b:
            raise ValueError(f'无效的行号范围：{spec}（需满足 1 <= 起始 <= 结束）')
        return a, b
    if spec.isdigit() and int(spec) > 0:
        n = int(spec)
        return n, n
    raise ValueError(f'无效的行号范围：{spec}（示例：120-200）')


def emit_section_content(md_path, sec):
    pg_s = fmt_pages(sec.get('page_range'))
    pg_info = f' | {pg_s}' if pg_s else ''
    print(f"=== [{sec['id']}] {sec['title']} (L{sec['start_line']}-{sec['end_line']} | {fmt_tokens(sec.get('approx_tokens', 0))}{pg_info}) ===")
    print(read_lines_slice(md_path, sec['start_line'], sec['end_line']))


def main():
    ap = argparse.ArgumentParser(description='按 toc.json 导航并精准读取 Markdown 章节')
    ap.add_argument('--md', required=True, help='目标 Markdown 文件路径')
    ap.add_argument('--toc', action='store_true', help='打印全书章节目录')
    ap.add_argument('--id', help='章节编号，如 S012')
    ap.add_argument('--search', help='按标题关键词搜索章节')
    ap.add_argument('--content', action='store_true', help='与 --search 搭配，直接输出匹配章节正文')
    ap.add_argument('--lines', help='按行号切片输出（1-based inclusive，如 120-200）')
    args = ap.parse_args()

    md_path = os.path.abspath(args.md)
    if not os.path.isfile(md_path):
        print(f'文件不存在: {md_path}')
        sys.exit(1)

    if args.lines:
        try:
            start_ln, end_ln = parse_line_range(args.lines)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)
        print(read_lines_slice(md_path, start_ln, end_ln))
        return

    toc = load_toc(md_path)
    if not toc:
        print(f'同目录没有 toc.json，请先跑 postprocess.py（勿加 --no-toc）：{os.path.dirname(md_path)}')
        sys.exit(1)

    sections = toc.get('sections', [])

    if args.id:
        hit = next((s for s in sections if (s.get('id') or '').upper() == args.id.upper()), None)
        if not hit:
            print(f'没有 {args.id}，可用 --toc 查看章节编号')
            sys.exit(1)
        emit_section_content(md_path, hit)
        return

    if args.search:
        key = args.search.lower()
        hits = [s for s in sections if key in (s.get('title') or '').lower()]
        if not hits:
            print(f'没有标题包含「{args.search}」的章节')
            sys.exit(1)
        if args.content:
            for idx, sec in enumerate(hits):
                if idx > 0:
                    print()
                emit_section_content(md_path, sec)
        else:
            print(f"{toc.get('source', os.path.basename(md_path))}：匹配「{args.search}」共 {len(hits)} 节\n")
            for sec in hits:
                print_section_row(sec)
        return

    # 默认（含 --toc）打印全书目录
    print(
        f"{toc.get('source', os.path.basename(md_path))}："
        f"共 {toc.get('total_sections', len(sections))} 节，"
        f"{toc.get('total_lines', 0)} 行，"
        f"{toc.get('total_chars', 0)} 字符\n"
    )
    for sec in sections:
        print_section_row(sec)


if __name__ == '__main__':
    main()
