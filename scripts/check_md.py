#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
MD 体检脚本：扫描目录下所有 *_md 内的 Markdown，统计乱码特征字占比与替换符。

用法：
  python check_md.py [根目录]

不给根目录时默认使用当前工作目录（os.getcwd()）。
"""

import argparse
import glob
import os
import sys

# 典型「UTF-8 被按 GBK 误读」才会大量出现的字符（剔除了「为不了的上这发现实简中」等正常常用字，
# 避免正常中文文本被误判）
GARBLED = set("锛銆鐨鏄涓鎴戜笉浜嗗湪鏈夎繖涔堢幇瀹炰")

# 乱码判定阈值（与验收标准 v1.1 一致）
RATIO_WARN = 0.05
RATIO_FAIL = 0.15
MIN_CJK_FOR_GARBLED = 50


def main():
    ap = argparse.ArgumentParser(description="扫描 Markdown 文件的乱码特征字占比与替换符")
    ap.add_argument(
        "root",
        nargs="?",
        default=os.getcwd(),
        help="待扫描的根目录（缺省：当前工作目录）",
    )
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        print(f"目录不存在: {root}")
        sys.exit(1)

    rows = []
    for p in glob.glob(os.path.join(root, "**", "*.md"), recursive=True):
        if "_md" not in p:
            continue
        try:
            with open(p, encoding="utf-8") as f:
                c = f.read()
        except UnicodeDecodeError:
            rows.append((os.path.basename(p), -1, -1, "解码失败"))
            continue
        cjk = sum(1 for ch in c if "\u4e00" <= ch <= "\u9fff")
        garbled = sum(1 for ch in c if ch in GARBLED)
        ratio = (garbled / cjk) if cjk >= MIN_CJK_FOR_GARBLED else 0.0
        bad = c.count("\ufffd")
        if bad:
            status = f"含替换符x{bad}"
        elif cjk < MIN_CJK_FOR_GARBLED:
            status = "OK"
        elif ratio < RATIO_WARN:
            status = "OK"
        elif ratio < RATIO_FAIL:
            status = f"疑似乱码({ratio:.1%})"
        else:
            status = f"乱码({ratio:.1%})"
        rows.append((os.path.basename(p), len(c), cjk, status))

    print(f"根目录: {root}")
    print(f"{'文件':<34} {'字符':>7} {'中文':>6}  状态")
    print("-" * 66)
    for name, ln, cjk, st in sorted(rows):
        print(f"{name[:32]:<34} {ln:>7} {cjk:>6}  {st}")
    print(f"\n共 {len(rows)} 个 md 文件")


if __name__ == "__main__":
    main()
