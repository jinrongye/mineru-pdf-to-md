#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
MD 转换结果验收（给 MinerU 转换产物做一次体检）

用法：
  python validate.py [根目录]                   验收根目录下所有 <名字>_md/<名字>.md
  python validate.py [根目录] --report 报告.md  同时把报告写成标准 GFM Markdown 表格
  python validate.py [根目录] --quiet           只输出汇总和失败明细
  （不给根目录时默认使用当前工作目录 os.getcwd()）

=========================  验收标准 v1.1  =========================

硬性项（任一不满足 → 不合格）：
  S1  文件结构：<名字>_md/<名字>.md 存在且可读，文本非空（纯图页允许仅占位符）
  S2  编码健康：UTF-8 可解码；汉字数 ≥ 50 时乱码特征字占比 ≤ 15%
  S3  已后处理：同目录存在合法 figures.json（未运行 postprocess.py 后处理）
  S4  图片全部占位符化：md 中残留 `![](images/...)` 链接 = 0
  S5  无 base64 内联图片（`](data:image` = 0；postprocess.py 会自动提取可解码的 base64 图片）
  S6  表格不再以 HTML 形式残留：<table = 0
  S7  正文无 <sub>/<sup> 标签残留（保留文字并智能转数学角标）
  S8  占位符与索引一致：md 里 [FIG Fxxx] 个数 = figures.json total = figures 列表长度；
     编号连续唯一（F001..Fn）；每个 figure 的图片文件真实存在且大小 > 0
  S9  无重复图注：占位符后（允许隔 1 个空行）紧跟的非空行不是同一图注或明显中英文图注残留行
  S10 图注干净：figures.json 中的 caption 不含 HTML 标签或竖线
  S11 公式块成对：剥离围栏代码块与行内代码后，`$$` 出现次数为偶数

提示项（只报告、不影响判定）：
  W1  乱码特征字占比 > 5%（仅在汉字数 ≥ 50 时判定）
  W2  图注覆盖率 < 30%（课件类通常没图注，属正常）
  W3  存在缺页码的图（page 为空；分段合并书若未合并 metadata 会出现）
  W4  images/ 里有未被 md 引用的孤儿图
  W5  缺少 .md.orig 备份
  W6  正文字符极少（可能是纯图片页）
  W7  figures.json 缺少 context 字段（旧版后处理生成，取图 --search 效果受限）
  W8  含 U+FFFD 替换符（转换引擎 OCR 没认出来的字，非本工具编码损坏，建议人工抽查）
  （位于 _split_*/ 下的分段中间产物不参与验收，除非加 --include-split）
================================================================
"""

import argparse
import glob
import json
import os
import re
import sys
from datetime import datetime

# ---- 阈值（验收标准 v1.1）----
GARBLED_FAIL = 0.15      # 乱码特征字 / 汉字 比例上限（超过判不合格）
GARBLED_WARN = 0.05
MIN_CJK_FOR_GARBLED = 50 # 汉字数低于此值跳过乱码比例判定（避免纯英文/公式文档误报）
CAPTION_WARN = 0.30      # 图注覆盖率提示线
MIN_TEXT_CHARS = 200     # 正文非空白字符少于该值 → 提示 W6
MIN_TEXT_FAIL = 20       # 少于该值 → 判空文档 S1
# 典型 UTF-8 被按 GBK 误读才会大量出现的字符（排除正常常用字）
GARBLED_CHARS = set("锛銆鐨鏄涓鎴戜笉浜嗗湪鏈夎繖涔堢幇瀹炰")

IMG_REF_RE = re.compile(r'!\[[^\]]*\]\((images/[^)\s]+)\)')
BASE64_RE = re.compile(r'!\[[^\]]*\]\(data:image', re.I)
FIG_ID_RE = re.compile(r'\[FIG (F\d+)')
PLACEHOLDER_LINE_RE = re.compile(r'^\[FIG F\d+([^\]]*)\]\s*$')
HEADING_RE = re.compile(r'^(#{1,6})\s+')
CAPTION_AFTER_RE = re.compile(
    r'^(?:图|附图|Figure|Fig\.?)(?![A-Za-z])\s*(?:<(?:sub|sup)\b[^>]*>)?\s*[\d一二三四五六七八九十A-Za-z]',
    re.I,
)
CAPTION_PROSE_RE = re.compile(
    r'^(?:图|附图|Figure|Fig\.?)(?![A-Za-z])\s*(?:[\d一二三四五六七八九十]+(?:[.\-]\d+)*|[A-Z]\.?\d+)\s*'
    r'(?:(?:展示|显示|给出|表明|说明|描述|比较|绘制|列出|呈现)|'
    r'[中上内](?:的|，|,|给出|展示|显示|表明|说明|可|能|有)|'
    r'(?:shows?|depicts?|illustrates?|demonstrates?|presents?|compares?|plots?|displays?)\b)',
    re.I,
)
TABLE_TAG_RE = re.compile(r'<table', re.I)
SUBSUP_RE = re.compile(r'</?(?:sub|sup)\b', re.I)
ANY_TAG_RE = re.compile(r'<[^>]+>')
FENCED_CODE_RE = re.compile(r'```[\s\S]*?```|~~~[\s\S]*?~~~')
INLINE_CODE_RE = re.compile(r'`[^`\n]+`')


def _norm_cmp(s):
    return re.sub(r'\s+', '', ANY_TAG_RE.sub('', s or ''))


def _strip_code(text):
    t = FENCED_CODE_RE.sub('', text)
    t = INLINE_CODE_RE.sub('', t)
    return t


def _extract_placeholder_caption(line):
    m = PLACEHOLDER_LINE_RE.match(line.strip())
    if not m:
        return None
    rest = m.group(1).strip()
    if not rest:
        return ''
    parts = [p.strip() for p in rest.split('|') if p.strip()]
    cap_parts = [p for p in parts if not re.match(r'^p\.\d+$', p)]
    return ' '.join(cap_parts)


def find_md_files(root, include_split=False):
    result = []
    for p in glob.glob(os.path.join(root, '**', '*.md'), recursive=True):
        d = os.path.dirname(p)
        base = os.path.splitext(os.path.basename(p))[0]
        if os.path.basename(d) != base + '_md':
            continue
        # _split_xxx/xxx_p01_md 是分段中间产物，不是最终交付物
        if not include_split and any(part.startswith('_split_') for part in p.split(os.sep)):
            continue
        result.append(p)
    return sorted(result)


def check_one(md_path):
    """返回 (metrics dict, fails list, warns list)"""
    md_dir = os.path.dirname(md_path)
    name = os.path.basename(md_path)
    fails, warns = [], []
    m = {
        'name': name, 'path': md_path, 'figs': 0, 'with_caption': 0, 'caption_rate': 0.0,
        'missing_page': 0, 'raw_refs': -1, 'html_tables': -1, 'subsup': -1, 'dup_caption': -1,
        'orphan': -1, 'garbled_ratio': 0.0, 'cjk': 0, 'kb': 0.0, 'chars': 0,
    }

    # S1 文件可读
    if not os.path.isfile(md_path):
        fails.append('S1 文件不存在')
        return m, fails, warns
    try:
        with open(md_path, 'rb') as fh:
            raw = fh.read()
        text = raw.decode('utf-8')
    except UnicodeDecodeError as e:
        fails.append(f'S1/S2 UTF-8 解码失败: {e}')
        return m, fails, warns

    m['kb'] = round(len(raw) / 1024, 1)
    chars = len(re.sub(r'\s', '', text))
    m['chars'] = chars
    if chars < MIN_TEXT_FAIL:
        # 纯图片页（有占位符）属正常，没图又没字才是空文档
        if not FIG_ID_RE.search(text):
            fails.append(f'S1 正文为空（非空白字符 {chars}，且无图）')
        else:
            warns.append(f'W6 正文极少（{chars} 字符，纯图片页）')
    elif chars < MIN_TEXT_CHARS:
        warns.append(f'W6 正文字符极少（{chars}，可能是纯图片页）')

    # S2 编码（汉字数 < 50 时跳过乱码比例判定，避免纯英文/公式文档误报）
    bad = text.count('\ufffd')
    if bad:
        warns.append(f'W8 含 {bad} 处 U+FFFD 替换符（转换引擎 OCR 未识别的字，非编码损坏，建议抽查）')
    cjk = sum(1 for ch in text if '\u4e00' <= ch <= '\u9fff')
    m['cjk'] = cjk
    garbled = sum(1 for ch in text if ch in GARBLED_CHARS)
    ratio = (garbled / cjk) if cjk >= MIN_CJK_FOR_GARBLED else 0.0
    m['garbled_ratio'] = ratio
    if cjk >= MIN_CJK_FOR_GARBLED:
        if ratio > GARBLED_FAIL:
            fails.append(f'S2 乱码特征字占比 {ratio:.1%} > {GARBLED_FAIL:.0%}')
        elif ratio > GARBLED_WARN:
            warns.append(f'W1 乱码特征字占比 {ratio:.1%}')

    # S4/S5/S6/S7 文本残留
    raw_refs = len(IMG_REF_RE.findall(text))
    m['raw_refs'] = raw_refs
    if raw_refs:
        fails.append(f'S4 残留 {raw_refs} 处 ![](images/...) 图片链接（未占位符化）')
    b64 = len(BASE64_RE.findall(text))
    if b64:
        fails.append(f'S5 残留 {b64} 处 base64 内联图片')
    tables = len(TABLE_TAG_RE.findall(text))
    m['html_tables'] = tables
    if tables:
        fails.append(f'S6 残留 {tables} 处 <table> HTML 表格')
    subsup = len(SUBSUP_RE.findall(text))
    m['subsup'] = subsup
    if subsup:
        fails.append(f'S7 残留 {subsup} 处 <sub>/<sup> 标签')

    # S9 重复图注（支持中英文图注，允许占位符与图注间最多隔 1 个空行）
    lines = text.split('\n')
    dup = 0
    for i, line in enumerate(lines):
        pcap = _extract_placeholder_caption(line)
        if pcap is None:
            continue
        k = i + 1
        if k < len(lines) and not lines[k].strip():
            k += 1
        if k >= len(lines):
            continue
        nxt_raw = lines[k].strip()
        if not nxt_raw or len(nxt_raw) > 200:
            continue
        if HEADING_RE.match(nxt_raw) or IMG_REF_RE.search(nxt_raw) or nxt_raw.startswith('[FIG '):
            continue
        pcap_cmp = _norm_cmp(pcap)
        nxt_cmp = _norm_cmp(nxt_raw)
        is_dup = False
        if pcap_cmp and (nxt_cmp == pcap_cmp or (len(nxt_cmp) > 4 and (nxt_cmp in pcap_cmp or pcap_cmp in nxt_cmp))):
            is_dup = True
        elif CAPTION_AFTER_RE.match(nxt_raw) and not CAPTION_PROSE_RE.match(nxt_raw):
            is_dup = True
        if is_dup:
            dup += 1
    m['dup_caption'] = dup
    if dup:
        fails.append(f'S9 占位符后残留重复图注行 {dup} 处')

    # S11 公式（剥离围栏代码块和行内代码后再统计 $$）
    dd = _strip_code(text).count('$$')
    if dd % 2 != 0:
        fails.append(f'S11 $$ 数量为奇数（{dd}），公式块未成对')

    # S3/S8 figures.json
    fid = os.path.join(md_dir, 'figures.json')
    man = None
    if not os.path.isfile(fid):
        fails.append('S3 缺少 figures.json（未运行 postprocess.py 后处理）')
    else:
        try:
            with open(fid, encoding='utf-8') as fh:
                man = json.load(fh)
        except Exception as e:
            fails.append(f'S3 figures.json 无法解析: {e}')
    if man is not None:
        figs = man.get('figures', [])
        total = man.get('total', -1)
        m['figs'] = len(figs)
        m['with_caption'] = sum(1 for x in figs if x.get('caption'))
        m['caption_rate'] = (m['with_caption'] / len(figs)) if figs else 0.0

        ids_md = FIG_ID_RE.findall(text)
        ids_man = [x.get('id') for x in figs]
        if total != len(figs):
            fails.append(f'S8 figures.json total={total} 与 figures 列表长度 {len(figs)} 不一致')
        if len(ids_md) != len(figs):
            fails.append(f'S8 md 占位符数 {len(ids_md)} ≠ figures.json 图数 {len(figs)}')
        expect = [f'F{i:03d}' for i in range(1, len(figs) + 1)]
        if ids_man != expect:
            fails.append('S8 figures.json 的 id 不是连续的 F001..Fn')
        if ids_md != ids_man:
            fails.append('S8 md 占位符编号序列与 figures.json 不一致')

        missing_file = [x.get('id') for x in figs if not x.get('exists')]
        empty_file = []
        for x in figs:
            p = os.path.join(md_dir, (x.get('path') or '').replace('/', os.sep))
            if not os.path.isfile(p):
                if x.get('id') not in missing_file:
                    missing_file.append(x.get('id'))
            elif os.path.getsize(p) == 0:
                empty_file.append(x.get('id'))
        if missing_file:
            fails.append(f'S8 {len(missing_file)} 张图的文件缺失（如 {", ".join(missing_file[:5])}）')
        if empty_file:
            fails.append(f'S8 {len(empty_file)} 张图的文件大小为 0（如 {", ".join(empty_file[:5])}）')

        dirty_cap = [x.get('id') for x in figs if ANY_TAG_RE.search(x.get('caption') or '') or '|' in (x.get('caption') or '')]
        if dirty_cap:
            fails.append(f'S10 {len(dirty_cap)} 条图注含 HTML 标签或竖线（如 {", ".join(dirty_cap[:5])}）')

        # 提示项
        if figs and m['caption_rate'] < CAPTION_WARN:
            warns.append(f'W2 图注覆盖率 {m["caption_rate"]:.0%}（{m["with_caption"]}/{len(figs)}）')
        no_page = sum(1 for x in figs if not x.get('page'))
        m['missing_page'] = no_page
        if no_page:
            warns.append(f'W3 {no_page} 张图缺页码（共 {len(figs)} 张）')
        if figs and not all('context' in x for x in figs):
            warns.append('W7 figures.json 缺少 context 字段（旧版后处理生成）')
        img_dir = os.path.join(md_dir, 'images')
        if os.path.isdir(img_dir):
            referenced = {x.get('file') for x in figs}
            files = {f for f in os.listdir(img_dir) if os.path.isfile(os.path.join(img_dir, f))}
            orphan = len(files - referenced)
            m['orphan'] = orphan
            if orphan:
                warns.append(f'W4 images/ 有 {orphan} 个未被引用的孤儿文件')

    if not os.path.isfile(md_path + '.orig'):
        warns.append('W5 缺少 .md.orig 备份')

    return m, fails, warns


def pad(s, width):
    """按显示宽度对齐（中文占 2 列）"""
    s = str(s)
    w = sum(2 if ord(ch) > 0x2E80 else 1 for ch in s)
    return s + ' ' * max(0, width - w)


def build_markdown_report(root, results, passed, failed, total_figs, total_cap, ts):
    lines = [
        '# MD 转换结果验收报告',
        '',
        f'- **扫描目录**：`{root}`',
        f'- **时间**：{ts}',
        f'- **文档数**：{len(results)}（合格 {len(passed)}，不合格 {len(failed)}）',
    ]
    if total_figs:
        lines.append(f'- **图片总数**：{total_figs}（带图注 {total_cap}，覆盖率 {total_cap / total_figs:.0%}）')
    else:
        lines.append('- **图片总数**：0')
    lines.extend([
        '',
        '| 文档 | 图 | 图注率 | 缺页码 | 图链残留 | HTML表 | sub/sup | 重复图注 | 孤儿图 | 乱码率 | 结论 |',
        '| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |',
    ])
    for m, fails, _ in results:
        doc_name = m['name'].replace('|', '\\|')
        cap_rate = f"{m['caption_rate']:.0%}" if m['figs'] else '-'
        miss_pg = str(m['missing_page']) if m['figs'] else '-'
        garb = f"{m['garbled_ratio']:.1%}" if m['cjk'] >= MIN_CJK_FOR_GARBLED else '-'
        verdict = '合格' if not fails else f'不合格({len(fails)})'
        lines.append(
            f"| {doc_name} | {m['figs']} | {cap_rate} | {miss_pg} | {max(m['raw_refs'], 0)} "
            f"| {max(m['html_tables'], 0)} | {max(m['subsup'], 0)} | {max(m['dup_caption'], 0)} "
            f"| {max(m['orphan'], 0)} | {garb} | {verdict} |"
        )

    if failed:
        lines.extend(['', '## 不合格明细（硬性项）'])
        for m, fails, warns in failed:
            lines.append(f"\n### {m['name']}")
            for f in fails:
                lines.append(f'- ✗ {f}')
            for w in warns:
                lines.append(f'- ! {w}')

    warn_docs = [(m, warns) for m, _, warns in results if warns]
    if warn_docs:
        lines.extend(['', '## 提示项（不影响合格判定）', ''])
        for m, warns in warn_docs:
            for w in warns:
                lines.append(f"- `{m['name']}`：{w}")

    return '\n'.join(lines) + '\n'


def main():
    ap = argparse.ArgumentParser(description='MinerU 转换产物验收（验收标准 v1.1）')
    ap.add_argument('root', nargs='?', default=os.getcwd(), help='待验收的根目录（缺省：当前工作目录）')
    ap.add_argument('--report', help='把标准 GFM Markdown 验收报告写到该路径')
    ap.add_argument('--quiet', action='store_true', help='只输出汇总和失败明细')
    ap.add_argument('--include-split', action='store_true', help='连 _split_* 下的分段中间产物一起验收')
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        print(f'目录不存在: {root}')
        sys.exit(1)

    mds = find_md_files(root, include_split=args.include_split)
    if not mds:
        print(f'在 {root} 下没有找到 <名字>_md/<名字>.md 结构的文件')
        sys.exit(1)

    results = []
    for p in mds:
        m, fails, warns = check_one(p)
        results.append((m, fails, warns))

    passed = [r for r in results if not r[1]]
    failed = [r for r in results if r[1]]
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    if not args.quiet:
        print('=' * 118)
        print(f'MD 转换结果验收  |  {root}')
        print(f'时间: {ts}   文档数: {len(results)}')
        print('=' * 118)
        head = (pad('文档', 30) + pad('图', 5) + pad('图注率', 8) + pad('缺页码', 7) + pad('图链残留', 9)
                + pad('HTML表', 7) + pad('sub/sup', 8) + pad('重复图注', 9) + pad('孤儿图', 7) + pad('乱码率', 8) + '结论')
        print(head)
        print('-' * 118)
        for m, fails, _ in results:
            garb_s = f"{m['garbled_ratio']:.1%}" if m['cjk'] >= MIN_CJK_FOR_GARBLED else '-'
            print(pad(m['name'][:28], 30) + pad(m['figs'], 5)
                  + pad(f"{m['caption_rate']:.0%}" if m['figs'] else '-', 8)
                  + pad(m['missing_page'] if m['figs'] else '-', 7)
                  + pad(max(m['raw_refs'], 0), 9) + pad(max(m['html_tables'], 0), 7)
                  + pad(max(m['subsup'], 0), 8) + pad(max(m['dup_caption'], 0), 9)
                  + pad(max(m['orphan'], 0), 7)
                  + pad(garb_s, 8)
                  + ('合格' if not fails else f'不合格({len(fails)})'))
        print('-' * 118)

    total_figs = sum(m['figs'] for m, _, _ in results)
    total_cap = sum(m['with_caption'] for m, _, _ in results)
    if total_figs:
        print(f'\n总计: 文档 {len(results)} 份，合格 {len(passed)} 份，不合格 {len(failed)} 份；'
              f'图 {total_figs} 张，带图注 {total_cap} 张（{total_cap / total_figs:.0%}）')
    else:
        print(f'\n总计: 文档 {len(results)} 份，合格 {len(passed)} 份，不合格 {len(failed)} 份')

    if failed:
        print('\n=== 不合格明细（硬性项）===')
        for m, fails, warns in failed:
            print(f"\n[{m['name']}]")
            for f in fails:
                print(f'  ✗ {f}')
            for w in warns:
                print(f'  ! {w}')

    warn_docs = [(m, warns) for m, _, warns in results if warns]
    if warn_docs:
        print('\n=== 提示项（不影响合格判定）===')
        for m, warns in warn_docs:
            for w in warns:
                print(f"  · {m['name']}: {w}")

    if args.report:
        md_report = build_markdown_report(root, results, passed, failed, total_figs, total_cap, ts)
        report_dir = os.path.dirname(os.path.abspath(args.report))
        if report_dir:
            os.makedirs(report_dir, exist_ok=True)
        with open(args.report, 'w', encoding='utf-8', newline='\n') as f:
            f.write(md_report)
        print(f'\n报告已写入: {args.report}')

    sys.exit(0 if not failed else 1)


if __name__ == '__main__':
    main()
