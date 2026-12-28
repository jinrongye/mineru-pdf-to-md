#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
取图工具：给 agent 按需打开某一张图，而不是把整个 images/ 目录丢过去。

配合 postprocess.py 生成的 figures.json 使用。

常用：
  python get-figure.py --md <某.md> --list               列出这份文档的全部图
  python get-figure.py --md <某.md> --id F019            取指定 id 的图（打印绝对路径）
  python get-figure.py --md <某.md> --search 激活函数      按图注关键词找
  python get-figure.py --root <目录> --search 计算图       跨所有文档搜

输出第一行是元信息，第二行是图片绝对路径，agent 拿到路径后用 Read 打开即可。
"""

import os
import re
import sys
import json
import glob
import argparse


def manifest_path(md_path):
    return os.path.join(os.path.dirname(os.path.abspath(md_path)), 'figures.json')


def _match(item, key):
    """图注或所在章节标题命中关键词。图注覆盖率低的课件靠 context 也能搜到。"""
    k = key.lower()
    return k in (item.get('caption') or '').lower() or k in (item.get('context') or '').lower()


def load(md_path):
    j = manifest_path(md_path)
    if not os.path.exists(j):
        return None
    try:
        return json.load(open(j, encoding='utf-8'))
    except Exception:
        return None


def abs_of(item, md_path):
    d = os.path.dirname(os.path.abspath(md_path))
    return os.path.abspath(os.path.join(d, item['path'].replace('/', os.sep)))


def emit(item, md_path, source=None):
    page = f"p.{item['page']}" if item.get('page') else 'p.?'
    cap = item.get('caption') or '(无图注)'
    if not item.get('caption') and item.get('context'):
        cap = f"(无图注 · {item['context']})"
    head = f"[{item['id']}] {page} | {cap}"
    if source:
        head = f"[{source} {item['id']}] {page} | {cap}"
    print(head)
    path = abs_of(item, md_path)
    print(path)
    if not os.path.exists(path):
        print('  [!] 文件不存在', file=sys.stderr)
    print()


def collect(root):
    """遍历 root 下所有 figures.json → [(md_path, manifest)]"""
    out = []
    for j in glob.glob(os.path.join(root, '**', 'figures.json'), recursive=True):
        md_dir = os.path.dirname(j)
        try:
            man = json.load(open(j, encoding='utf-8'))
        except Exception:
            continue
        md = os.path.join(md_dir, man.get('source', ''))
        out.append((md if os.path.exists(md) else j, man))
    return out


def fmt_size(kb):
    if kb >= 1024:
        return f'{kb / 1024:.1f} MB'
    return f'{kb} KB'


def list_doc(md_path, man):
    figs = man.get('figures', [])
    print(f"{man.get('source')}：共 {len(figs)} 张图，"
          f"带图注 {man.get('with_caption', 0)} 张\n")
    for it in figs:
        page = f"p.{it['page']}" if it.get('page') else 'p.?'
        cap = it.get('caption') or (f"({it['context']})" if it.get('context') else '')
        print(f"  {it['id']:<6} {page:<7} {fmt_size(it.get('size_kb', 0)):<9} {cap}")


def main():
    ap = argparse.ArgumentParser(description='按 id 或图注关键词取一张图')
    ap.add_argument('--md', help='目标 Markdown 文件（需同目录有 figures.json）')
    ap.add_argument('--root', help='目录：跨所有文档搜索')
    ap.add_argument('--id', help='图片编号，如 F019')
    ap.add_argument('--search', help='按图注关键词模糊搜索')
    ap.add_argument('--list', action='store_true', help='列出该文档全部图')
    args = ap.parse_args()

    if not args.md and not args.root:
        ap.error('需要 --md 或 --root')

    # 跨文档搜索
    if args.root and not args.md:
        if not args.search:
            ap.error('--root 模式下需要 --search')
        hits = 0
        for md_path, man in collect(args.root):
            src = man.get('source', '')
            for it in man.get('figures', []):
                if _match(it, args.search):
                    emit(it, md_path, source=src)
                    hits += 1
        if hits == 0:
            print('没有匹配的图注')
        else:
            print(f'共 {hits} 张')
        return

    md_path = os.path.abspath(args.md)
    if not os.path.exists(md_path):
        print(f'文件不存在: {md_path}')
        sys.exit(1)

    man = load(md_path)
    if not man:
        print(f'同目录没有 figures.json，请先跑 postprocess.py：{os.path.dirname(md_path)}')
        sys.exit(1)

    figs = man.get('figures', [])

    if args.list or (not args.id and not args.search):
        list_doc(md_path, man)
        return

    if args.id:
        hit = next((x for x in figs if x['id'].upper() == args.id.upper()), None)
        if not hit:
            print(f'没有 {args.id}，可用 --list 查看编号')
            sys.exit(1)
        emit(hit, md_path)
        return

    key = args.search.lower()
    hits = [x for x in figs if _match(x, key)]
    if not hits:
        print('没有匹配的图注')
        sys.exit(1)
    for it in hits:
        emit(it, md_path)
    print(f'共 {len(hits)} 张')


if __name__ == '__main__':
    main()
