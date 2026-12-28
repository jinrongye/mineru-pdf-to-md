#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
按 figures.json 汇总各 Markdown 的图片、图注、表格行与体积。

用法：
  python summarize.py [根目录]

不给根目录时默认使用当前工作目录（os.getcwd()）。
"""

import argparse
import glob
import json
import os
import re
import sys


def main():
    ap = argparse.ArgumentParser(description="按 figures.json 汇总图片 / 图注 / 表格行统计")
    ap.add_argument(
        "root",
        nargs="?",
        default=os.getcwd(),
        help="待汇总的根目录（缺省：当前工作目录）",
    )
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        print(f"目录不存在: {root}")
        sys.exit(1)

    rows = []
    for j in glob.glob(os.path.join(root, "**", "figures.json"), recursive=True):
        try:
            with open(j, encoding="utf-8") as f:
                m = json.load(f)
        except Exception:
            # 损坏 / 无法解码的 figures.json 直接跳过（维持原语义）
            continue
        d = os.path.dirname(j)
        md = os.path.join(d, m.get("source", ""))
        tabs = 0
        size = 0
        if os.path.exists(md):
            try:
                with open(md, encoding="utf-8") as f:
                    t = f.read()
                tabs = len(re.findall(r"^\|.*\|$", t, re.M))
                size = round(os.path.getsize(md) / 1024, 1)
            except UnicodeDecodeError:
                tabs = 0
                size = 0
        rows.append(
            (
                m.get("source", "?"),
                m.get("total", 0),
                m.get("with_caption", 0),
                m.get("base64_inlined", 0),
                tabs,
                size,
            )
        )

    rows.sort()
    print(f"{'文件':<30} {'图':>5} {'有图注':>6} {'表格行':>7} {'KB':>8}")
    print("-" * 62)
    tf = tc = tt = 0
    for name, tot, cap, b64, tabs, size in rows:
        print(f"{name[:28]:<30} {tot:>5} {cap:>6} {tabs:>7} {size:>8}")
        tf += tot
        tc += cap
        tt += tabs

    print("-" * 62)
    print(f"{'合计 ' + str(len(rows)) + ' 个文件':<30} {tf:>5} {tc:>6} {tt:>7}")
    print("\n表格行是 md 里以 | 开头的行数（含表头与分隔线）")


if __name__ == "__main__":
    main()
