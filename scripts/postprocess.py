#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
MinerU 产物后处理：图片占位符化 + 图注索引 + 章节索引 + 表格转 Markdown

解决的问题：
  1. 原文里的 ![](images/xxx.jpg) 会被 agent 当成"可以打开的图"，
     一旦全量读图，token 爆炸（一张 1024x1024 约 1300-1500 视觉 token）。
  2. 图注信息占一张图价值的七成，却常常散落在正文里，没有被结构化。
  3. 被渲染成图片的实验表格最该补救，而 MinerU 的 metadata 里其实
     已经带了 table_body（HTML），不转换等于浪费。
  4. 大部头教材需要按章节精准导航，避免一次性读入整本书。

做法：
  - 自动解码提取 base64 内联图片到 images/b64_<sha1前12位>.<ext> 并纳入统一编号
  - 用 metadata/*content_list*.json 建立 图片文件 → (页码, 图注) 的映射
  - 把 md 里的图片引用替换成 [FIG F012 | p.87 | 图 3-7 三种激活函数对比]
  - 支持中英文图注去重（允许隔 1 个空行）与缺图注时的正文反向补全
  - 生成 figures.json 索引（含所在章节 context），供 agent 按需取图
  - 生成 toc.json 章节目录索引（含行号、估算 token、图数、页码范围），供 get-section.py 导航
  - 把 <table> HTML（支持 colspan/rowspan）转成 Markdown 表格
  - 智能清理正文残留的 <sub>/<sup> 标签（图表编号去标签，数学角标转 LaTeX）

用法：
  python postprocess.py <目录>              处理该目录下所有 *_md
  python postprocess.py <目录> --dry-run    只看统计，不改文件
  python postprocess.py <目录> --no-table   不转表格
  python postprocess.py <目录> --no-toc     不生成 toc.json
  python postprocess.py <目录> --restore    从 .md.orig 还原
  python postprocess.py <目录> --force      从 .orig 重做（幂等）
  python postprocess.py <目录> --prune-images  额外删除 images/ 里未被引用的图片
"""

import argparse
import base64
import glob
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime
from html.parser import HTMLParser

IMG_RE = re.compile(r'!\[([^\]]*)\]\((images/[^)\s]+)\)')
BASE64_IMG_RE = re.compile(r'!\[([^\]]*)\]\(data:image/([a-zA-Z0-9+.-]+);base64,([^)]+)\)', re.I)
BASE64_ANY_RE = re.compile(r'!\[[^\]]*\]\(data:image', re.I)
TABLE_RE = re.compile(r'<table[^>]*>.*?</table>', re.S | re.I)
SUBSUP_TAG_RE = re.compile(r'</?(?:sub|sup)\b[^>]*>', re.I)
ANY_TAG_RE = re.compile(r'<[^>]+>')
HEADING_RE = re.compile(r'^(#{1,6})\s+(.+?)\s*#*\s*$')
FENCE_RE = re.compile(r'^\s*(`{3,}|~{3,})')
FIG_ID_RE = re.compile(r'\[FIG (F\d+)')

# 中英文图注行识别（严格词边界避免 Figures show 等正文误匹配）
CAPTION_LINE_RE = re.compile(
    r'^(?:图|附图|Figure|Fig\.?)(?![A-Za-z])\s*(?:<(?:sub|sup)\b[^>]*>)?\s*[\d一二三四五六七八九十A-Za-z]',
    re.I,
)
# 常见正文引用句特征（如 "图1展示了..." / "Figure 2 shows..."），避免反向补全误吞正文
CAPTION_PROSE_RE = re.compile(
    r'^(?:图|附图|Figure|Fig\.?)(?![A-Za-z])\s*(?:[\d一二三四五六七八九十]+(?:[.\-]\d+)*|[A-Z]\.?\d+)\s*'
    r'(?:(?:展示|显示|给出|表明|说明|描述|比较|绘制|列出|呈现)|'
    r'[中上内](?:的|，|,|给出|展示|显示|表明|说明|可|能|有)|'
    r'(?:shows?|depicts?|illustrates?|demonstrates?|presents?|compares?|plots?|displays?)\b)',
    re.I,
)

# 切分代码块 / 行内代码 / 数学公式块
TOKEN_SPLIT_RE = re.compile(
    r'(?P<fenced>```[\s\S]*?```|~~~[\s\S]*?~~~)'
    r'|(?P<inline_code>`[^`\n]+`)'
    r'|(?P<display_math>\$\$[\s\S]*?\$\$|\\\[[\s\S]*?\\\])'
    r'|(?P<inline_math>(?<!\\)\$(?!\s)(?:\\.|[^$\\\n])+?(?<!\s)\$|\\\([\s\S]*?\\\))'
)

# 图表标题编号噪声，如 图<sub>3.1.3:</sub>、表<sub>2.1</sub>、Fig. <sub>1</sub>
LABEL_SUBSUP_RE = re.compile(
    r'(图|附图|表|Figure|Fig\.?|Table)(\s*)<(sub|sup)\b[^>]*>(.*?)</\3>',
    re.I | re.S,
)
# 连续 <sub>...</sub> / <sup>...</sup> 片段
SUBSUP_PAIR_RE = re.compile(r'<(sub|sup)\b[^>]*>(.*?)</\1>', re.I | re.S)
MATH_BASE_SUBSUP_RE = re.compile(
    r'(?P<base>\([A-Za-z0-9+\-*/.,\s]{1,24}\)|[A-Za-z0-9]+|\))(?P<scripts>(?:\s*<(?:sub|sup)\b[^>]*>.*?</(?:sub|sup)>)+)',
    re.I | re.S,
)
MATH_SCRIPT_CONTENT_RE = re.compile(r'^[A-Za-z0-9+\-*/=.,()\'∗⋆∞±\s]+$')
CITATION_BRACKET_RE = re.compile(r'^\[\d+(?:[\-,–\s]+\d+)*\]$')


def _ext_from_mime(subtype):
    s = (subtype or '').lower().strip()
    mapping = {
        'jpeg': 'jpg',
        'pjpeg': 'jpg',
        'svg+xml': 'svg',
        'x-icon': 'ico',
        'vnd.microsoft.icon': 'ico',
    }
    if s in mapping:
        return mapping[s]
    cleaned = re.sub(r'[^a-z0-9]+', '', s)
    return cleaned or 'bin'


def extract_base64_images(text, md_dir, dry_run=False):
    """提取 base64 内联图片为 images/b64_<sha1前12位>.<ext>，替换为普通图片引用。

    返回: (新文本, extracted_count, failed_count, virtual_sizes)
    """
    extracted = 0
    failed = 0
    virtual_sizes = {}
    img_dir = os.path.join(md_dir, 'images')

    def repl(m):
        nonlocal extracted, failed
        alt, subtype, payload = m.group(1), m.group(2), m.group(3)
        try:
            raw_b64 = re.sub(r'\s+', '', payload)
            data = base64.b64decode(raw_b64, validate=False)
            if not data:
                raise ValueError('empty decoded image')
        except Exception:
            failed += 1
            return m.group(0)

        ext = _ext_from_mime(subtype)
        digest = hashlib.sha1(data).hexdigest()[:12]
        fname = f'b64_{digest}.{ext}'
        rel = f'images/{fname}'
        virtual_sizes[rel] = len(data)
        if not dry_run:
            os.makedirs(img_dir, exist_ok=True)
            dst = os.path.join(img_dir, fname)
            if not os.path.exists(dst):
                with open(dst, 'wb') as fh:
                    fh.write(data)
        extracted += 1
        return f'![{alt}]({rel})'

    new_text = BASE64_IMG_RE.sub(repl, text)
    # 统计未匹配到完整 base64 语法但仍含 data:image 的残余
    remaining = len(BASE64_ANY_RE.findall(new_text))
    failed = max(failed, remaining)
    return new_text, extracted, failed, virtual_sizes


def _scripts_to_latex(scripts_html):
    parts = []
    for m in SUBSUP_PAIR_RE.finditer(scripts_html):
        tag = m.group(1).lower()
        val = ANY_TAG_RE.sub('', m.group(2)).strip()
        if not val:
            continue
        op = '_' if tag == 'sub' else '^'
        parts.append(f'{op}{{{val}}}')
    return ''.join(parts)


def _is_math_script(base, scripts_html):
    pairs = list(SUBSUP_PAIR_RE.finditer(scripts_html))
    if not pairs:
        return False
    has_sub = False
    for m in pairs:
        tag = m.group(1).lower()
        if tag == 'sub':
            has_sub = True
        inner = ANY_TAG_RE.sub('', m.group(2)).strip()
        if not inner:
            return False
        if CITATION_BRACKET_RE.match(inner):
            return False
        if not MATH_SCRIPT_CONTENT_RE.match(inner):
            return False
    if base == ')' or base.startswith('('):
        return True
    if base.isdigit():
        return True
    if has_sub:
        return True
    # 长纯小写英文单词后紧跟纯数字上标（如 footnote<sup>1</sup>）视为脚注，不包成 LaTeX
    if len(base) >= 4 and base.islower() and base.isalpha():
        all_pos_int = all(ANY_TAG_RE.sub('', m.group(2)).strip().isdigit() for m in pairs)
        if all_pos_int:
            return False
    return True


def _convert_subsup_in_text(seg):
    # 1. 图表标题编号噪声（图<sub>3.1</sub>、表<sub>2</sub>、Fig.<sub>1</sub>）：直接去标签保留纯文本
    seg = LABEL_SUBSUP_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{ANY_TAG_RE.sub('', m.group(4))}", seg)

    # 2. 紧邻数学/科学基数：转为规范行内 LaTeX
    def repl_math(m):
        base = m.group('base')
        scripts_html = m.group('scripts')
        if not _is_math_script(base, scripts_html):
            return base + SUBSUP_TAG_RE.sub('', scripts_html)
        latex_scripts = _scripts_to_latex(scripts_html)
        if not latex_scripts:
            return base
        # 若基数是孤立的右括号 ')'，不要把未配对括号放进 $...$
        if base == ')':
            return f')${latex_scripts}$'
        return f'${base}{latex_scripts}$'

    seg = MATH_BASE_SUBSUP_RE.sub(repl_math, seg)

    # 3. 其余普通文本角标：去标签保留纯文本
    seg = SUBSUP_TAG_RE.sub('', seg)
    return seg


def _convert_subsup_in_math(seg):
    def repl(m):
        tag = m.group(1).lower()
        val = ANY_TAG_RE.sub('', m.group(2)).strip()
        if not val:
            return ''
        return f'{"_" if tag == "sub" else "^"}{{{val}}}'

    seg = SUBSUP_PAIR_RE.sub(repl, seg)
    return SUBSUP_TAG_RE.sub('', seg)


def convert_subsup(text):
    """智能处理 <sub>/<sup> 标签，返回 (新文本, 原标签命中数)。

    保证输出文本中 <sub>/<sup> 标签数为 0（满足 S7）。
    """
    before = len(SUBSUP_TAG_RE.findall(text))
    if before == 0:
        return text, 0

    out = []
    last = 0
    for m in TOKEN_SPLIT_RE.finditer(text):
        if m.start() > last:
            out.append(_convert_subsup_in_text(text[last:m.start()]))
        if m.group('display_math') or m.group('inline_math'):
            out.append(_convert_subsup_in_math(m.group(0)))
        else:
            # 代码块/行内代码：仅去标签，避免插入 $ 破坏代码
            out.append(SUBSUP_TAG_RE.sub('', m.group(0)))
        last = m.end()
    if last < len(text):
        out.append(_convert_subsup_in_text(text[last:]))

    res = ''.join(out)
    # 兜底清理任何孤立未闭合的 <sub>/<sup> 标签
    res = SUBSUP_TAG_RE.sub('', res)
    return res, before


def clean_caption(cap):
    """图注规范化：去 HTML 标签、去多余空白、竖线换成全角避免破坏占位符"""
    cap = ANY_TAG_RE.sub('', cap or '')
    cap = cap.replace('|', '｜').replace('\n', ' ')
    cap = re.sub(r'\s+', ' ', cap).strip()
    return cap


def _parse_span(attrs_dict, name):
    raw = attrs_dict.get(name, '1')
    try:
        val = int(str(raw).strip())
    except (ValueError, TypeError):
        return 1
    if val < 1:
        return 1
    return min(val, 100)


class TableParser(HTMLParser):
    """把 HTML table 拆成二维网格行/列文本，正确展开 colspan 与 rowspan。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.grid = {}        # (r, c) -> text
        self.occupied = set() # 被单元格或 span 占用的 (r, c)
        self.cur_row = -1
        self.cur_col = 0
        self.row_has_cell = False
        self.actual_rows = []
        self.in_cell = False
        self.cell_colspan = 1
        self.cell_rowspan = 1
        self.buf = []
        self.max_col = -1

    def _flush_cell(self):
        if not self.in_cell or self.cur_row < 0:
            self.in_cell = False
            self.buf = []
            return
        text = ' '.join(''.join(self.buf).split())
        r0 = self.cur_row
        c0 = self.cur_col
        for dr in range(self.cell_rowspan):
            for dc in range(self.cell_colspan):
                coord = (r0 + dr, c0 + dc)
                self.occupied.add(coord)
                # rowspan 向下重复文本便于阅读与对齐；colspan 向右留空避免表头冗余重复
                if dc == 0:
                    self.grid[coord] = text
                else:
                    self.grid.setdefault(coord, '')
                if c0 + dc > self.max_col:
                    self.max_col = c0 + dc
        self.cur_col = c0 + self.cell_colspan
        self.in_cell = False
        self.buf = []

    def _close_row(self):
        if self.in_cell:
            self._flush_cell()
        if self.row_has_cell and self.cur_row >= 0:
            self.actual_rows.append(self.cur_row)
        self.row_has_cell = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == 'tr':
            if self.row_has_cell or self.in_cell:
                self._close_row()
            self.cur_row += 1
            self.cur_col = 0
            self.row_has_cell = False
        elif tag in ('td', 'th'):
            if self.cur_row < 0:
                self.cur_row = 0
                self.cur_col = 0
            if self.in_cell:
                self._flush_cell()
            while (self.cur_row, self.cur_col) in self.occupied:
                self.cur_col += 1
            attr_map = {k.lower(): v for k, v in attrs if k}
            self.cell_colspan = _parse_span(attr_map, 'colspan')
            self.cell_rowspan = _parse_span(attr_map, 'rowspan')
            self.in_cell = True
            self.row_has_cell = True
            self.buf = []
        elif tag in ('br', 'p', 'div') and self.in_cell:
            self.buf.append(' ')

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ('td', 'th'):
            self._flush_cell()
        elif tag == 'tr':
            self._close_row()

    def handle_data(self, data):
        if self.in_cell:
            self.buf.append(data)

    def get_rows(self):
        if self.in_cell or self.row_has_cell:
            self._close_row()
        if not self.actual_rows or self.max_col < 0:
            return []
        width = self.max_col + 1
        rows = []
        for r in self.actual_rows:
            row = [self.grid.get((r, c), '') for c in range(width)]
            if any(cell.strip() for cell in row):
                rows.append(row)
        return rows


def html_table_to_markdown(html):
    p = TableParser()
    p.feed(html)
    p.close()
    rows = p.get_rows()
    if not rows:
        return None
    width = max(len(r) for r in rows)
    norm = [r + [''] * (width - len(r)) for r in rows]
    head = norm[0]
    body = norm[1:]

    def esc(c):
        return c.replace('|', '\\|').replace('\n', ' ')

    lines = ['| ' + ' | '.join(esc(c) for c in head) + ' |',
             '|' + '|'.join([' --- '] * width) + '|']
    for r in body:
        lines.append('| ' + ' | '.join(esc(c) for c in r) + ' |')
    return '\n'.join(lines)


def _flatten(data):
    """content_list 可能是扁平列表，也可能按页嵌套成 [[...], [...]]"""
    if not isinstance(data, list):
        return []
    if data and isinstance(data[0], list):
        out = []
        for page_i, page in enumerate(data):
            if isinstance(page, list):
                for d in page:
                    if isinstance(d, dict):
                        d.setdefault('page_idx', page_i)
                        out.append(d)
        return out
    return [d for d in data if isinstance(d, dict)]


def load_meta(md_dir, extra_meta_dirs=None):
    """图片文件名 → {page, caption, type}

    extra_meta_dirs: 额外搜索 metadata 的目录（递归找 *content_list*.json），
    用于分段合并的教材——它的 metadata 留在各个 _split_xxx/xxx_p01_md 下。
    """
    index = {}
    files = glob.glob(os.path.join(md_dir, 'metadata', '*content_list*.json'))
    for d0 in (extra_meta_dirs or []):
        if os.path.isdir(d0):
            files += glob.glob(os.path.join(d0, '**', '*content_list*.json'), recursive=True)
    files = sorted(set(files))

    for f in files:
        try:
            with open(f, encoding='utf-8') as fh:
                data = json.load(fh)
        except Exception as e:
            print(f'    [!] 读取 {os.path.basename(f)} 失败: {e}')
            continue
        for d in _flatten(data):
            p = d.get('img_path')
            if not p and isinstance(d.get('content'), dict):
                # v2 结构：content.image_source.path
                p = (d['content'].get('image_source') or {}).get('path')
            if not p:
                continue
            cap = d.get('image_caption') or d.get('table_caption') or d.get('chart_caption') or []
            if isinstance(cap, str):
                cap = [cap]
            if not cap and isinstance(d.get('content'), dict):
                cap = (d['content'].get('image_caption') or [])
            cap = clean_caption(' '.join(x.strip() for x in cap if isinstance(x, str) and x.strip()))
            page_idx = d.get('page_idx')
            key = os.path.basename(p)
            new = {
                'page': (page_idx + 1) if isinstance(page_idx, int) else None,
                'caption': cap,
                'type': d.get('type'),
            }
            old = index.get(key)
            if old:
                if old.get('caption') and not new['caption']:
                    new['caption'] = old['caption']
                if old.get('page') and not new['page']:
                    new['page'] = old['page']
            index[key] = new
    return index


def _norm_cmp(s):
    """用于图注去重比较的规范化：去 HTML 标签再去所有空白"""
    return re.sub(r'\s+', '', ANY_TAG_RE.sub('', s or ''))


def _is_caption_candidate(raw_line):
    s = raw_line.strip()
    if not s or len(s) > 200:
        return False
    if HEADING_RE.match(s) or IMG_RE.search(s) or s.startswith('[FIG '):
        return False
    if not CAPTION_LINE_RE.match(s):
        return False
    cleaned = clean_caption(s)
    if not cleaned or len(cleaned) > 200:
        return False
    if CAPTION_PROSE_RE.match(cleaned):
        return False
    return True


def _approx_tokens(text):
    cjk = sum(1 for ch in text if '\u4e00' <= ch <= '\u9fff')
    other = len(text) - cjk
    return int(round(cjk / 1.5 + other / 4.0))


def build_toc(text, figures, source_name):
    """从最终 Markdown 生成章节目录索引 toc.json。"""
    lines = text.split('\n')
    fig_page_map = {x['id']: x.get('page') for x in figures}

    headings = []
    in_fence = False
    fence_char = None
    fence_len = 0
    for idx, line in enumerate(lines):
        fm = FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                in_fence = False
                fence_char = None
                fence_len = 0
            continue
        if in_fence:
            continue
        hm = HEADING_RE.match(line.strip())
        if hm:
            headings.append((idx + 1, len(hm.group(1)), hm.group(2).strip()))

    raw_sections = []
    if not headings:
        raw_sections.append((1, len(lines), 1, '(全文)'))
    else:
        if headings[0][0] > 1:
            preamble = '\n'.join(lines[:headings[0][0] - 1])
            if preamble.strip():
                raw_sections.append((1, headings[0][0] - 1, 1, '(前言)'))
        for hi, (start_ln, lvl, title) in enumerate(headings):
            end_ln = headings[hi + 1][0] - 1 if hi + 1 < len(headings) else len(lines)
            raw_sections.append((start_ln, end_ln, lvl, title))

    sections = []
    for si, (start_ln, end_ln, lvl, title) in enumerate(raw_sections, start=1):
        sec_text = '\n'.join(lines[start_ln - 1:end_ln])
        sec_figs = FIG_ID_RE.findall(sec_text)
        pages = [fig_page_map.get(fid) for fid in sec_figs if isinstance(fig_page_map.get(fid), int)]
        page_range = [min(pages), max(pages)] if pages else None
        sections.append({
            'id': f'S{si:03d}',
            'level': lvl,
            'title': title,
            'start_line': start_ln,
            'end_line': end_ln,
            'chars': len(sec_text),
            'approx_tokens': _approx_tokens(sec_text),
            'figures': sec_figs,
            'page_range': page_range,
        })

    return {
        'source': source_name,
        'generated': datetime.now().isoformat(timespec='seconds'),
        'total_lines': len(lines),
        'total_chars': len(text),
        'total_sections': len(sections),
        'sections': sections,
    }


def _format_placeholder(fid, shown_page, cap):
    parts = [fid]
    if shown_page:
        parts.append(f'p.{shown_page}')
    if cap:
        parts.append(cap)
    return '[FIG ' + ' | '.join(parts) + ']'


def process_one(md_path, do_table=True, dry_run=False, extra_meta_dirs=None, no_page=False, force=False,
                prune_images=False, do_toc=True):
    md_dir = os.path.dirname(md_path)
    name = os.path.basename(md_path)

    if not force and not dry_run and os.path.exists(md_path + '.orig') \
            and os.path.exists(os.path.join(md_dir, 'figures.json')):
        print(f'  {name} —— 已处理过，跳过（加 --force 可重做）')
        return 0, 0

    origin_backup = md_path + '.orig'
    # --force 时总是回到原始文件重做，保证幂等
    read_path = origin_backup if (force and os.path.exists(origin_backup)) else md_path
    if dry_run:
        with open(read_path, encoding='utf-8') as fh:
            text = fh.read()
    else:
        if not os.path.exists(origin_backup):
            shutil.copy2(md_path, origin_backup)
        with open(read_path, encoding='utf-8') as fh:
            text = fh.read()

    # 1. 自动提取 base64 内联图片并转为普通 images/ 引用，纳入统一编号
    text, b64_extracted, b64_failed, virtual_sizes = extract_base64_images(text, md_dir, dry_run=dry_run)

    meta = load_meta(md_dir, extra_meta_dirs)

    lines = text.split('\n')
    out = []
    figures = []
    i = 0
    fig_no = 0
    dropped_caption_lines = 0
    reverse_completed = 0
    current_heading = ''
    in_fence = False
    fence_char = None
    fence_len = 0

    while i < len(lines):
        line = lines[i]
        fm = FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                in_fence = False
                fence_char = None
                fence_len = 0
            out.append(line)
            i += 1
            continue

        if not in_fence:
            hm = HEADING_RE.match(line.strip())
            if hm:
                current_heading = hm.group(2).strip()[:80]

        matches = list(IMG_RE.finditer(line))
        if not matches:
            out.append(line)
            i += 1
            continue

        caps_here = []
        placeholder_indices = []
        pos = 0
        for m in matches:
            prefix = line[pos:m.start()].strip()
            if prefix:
                out.append(prefix)
            rel = m.group(2).replace('\\', '/')
            fname = os.path.basename(rel)
            info = meta.get(fname, {})
            page = info.get('page')
            cap = info.get('caption', '') or ''
            kind = info.get('type') or 'image'

            fig_no += 1
            fid = f'F{fig_no:03d}'
            shown_page = None if no_page else page
            placeholder = _format_placeholder(fid, shown_page, cap)
            out.append(placeholder)
            placeholder_indices.append(len(out) - 1)
            if cap:
                caps_here.append(_norm_cmp(cap))

            abs_img = os.path.join(md_dir, rel.replace('/', os.sep))
            if os.path.exists(abs_img):
                size_kb = round(os.path.getsize(abs_img) / 1024, 1)
                exists = True
            elif rel in virtual_sizes:
                size_kb = round(virtual_sizes[rel] / 1024, 1)
                exists = not dry_run
            else:
                size_kb = 0
                exists = False

            figures.append({
                'id': fid,
                'page': shown_page,
                'caption': cap,
                'context': current_heading,
                'type': kind,
                'file': fname,
                'path': rel,
                'size_kb': size_kb,
                'exists': exists,
            })
            pos = m.end()
        suffix = line[pos:].strip()
        if suffix:
            out.append(suffix)

        jump = i + 1
        if caps_here:
            # 吞掉紧跟其后的重复图注行（允许最多跳过 1 个空行）
            k = i + 1
            blank_skipped = 0
            pending_blanks = 0
            while k < len(lines) and (k - i) <= 3:
                raw_next = lines[k]
                if not raw_next.strip():
                    if blank_skipped < 1:
                        blank_skipped += 1
                        pending_blanks += 1
                        k += 1
                        continue
                    break
                nxt = _norm_cmp(raw_next)
                if nxt and any(nxt == c or (len(nxt) > 4 and (nxt in c or c in nxt)) for c in caps_here):
                    dropped_caption_lines += 1
                    pending_blanks = 0
                    k += 1
                    continue
                break
            jump = k - pending_blanks
        elif len(matches) == 1 and figures and not figures[-1]['caption']:
            # 反向补全：metadata 缺图注时，向后查找紧邻的非空行（允许隔 1 个空行）
            k = i + 1
            if k < len(lines) and not lines[k].strip():
                k += 1
            if k < len(lines) and _is_caption_candidate(lines[k]):
                extracted_cap = clean_caption(lines[k])
                figures[-1]['caption'] = extracted_cap
                out[placeholder_indices[0]] = _format_placeholder(
                    figures[-1]['id'], figures[-1]['page'], extracted_cap
                )
                reverse_completed += 1
                jump = k + 1

        i = jump

    text2 = '\n'.join(out)

    # 2. 智能处理 <sub>/<sup> 标签（须在 HTML 表格转换前，避免表格内数学角标被剥成纯文本）
    text2, before_subsup = convert_subsup(text2)

    # 3. 表格转换（支持 colspan / rowspan）
    table_count = 0
    if do_table:
        def repl_tbl(mt):
            nonlocal table_count
            md_tbl = html_table_to_markdown(mt.group(0))
            if md_tbl is None:
                return mt.group(0)
            table_count += 1
            return md_tbl

        text2 = TABLE_RE.sub(repl_tbl, text2)

    # 4. 生成章节目录索引 toc.json
    toc = build_toc(text2, figures, name) if do_toc else None

    pruned = 0
    if not dry_run:
        with open(md_path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text2)
        manifest = {
            'source': name,
            'generated': datetime.now().isoformat(timespec='seconds'),
            'total': len(figures),
            'with_caption': sum(1 for x in figures if x['caption']),
            'base64_extracted': b64_extracted,
            'base64_inlined': b64_failed,
            'figures': figures,
        }
        with open(os.path.join(md_dir, 'figures.json'), 'w', encoding='utf-8', newline='\n') as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        if toc is not None:
            with open(os.path.join(md_dir, 'toc.json'), 'w', encoding='utf-8', newline='\n') as f:
                json.dump(toc, f, ensure_ascii=False, indent=2)
        if prune_images:
            keep = {x['file'] for x in figures}
            img_dir = os.path.join(md_dir, 'images')
            if os.path.isdir(img_dir):
                for fn in os.listdir(img_dir):
                    fp = os.path.join(img_dir, fn)
                    if os.path.isfile(fp) and fn not in keep:
                        os.remove(fp)
                        pruned += 1

    print(f'  {name}')
    print(f'    图片占位符 {fig_no} 个（带图注 {sum(1 for x in figures if x["caption"])} 个）')
    if b64_extracted:
        print(f'    自动提取 base64 内联图片 {b64_extracted} 张 -> images/b64_*')
    if reverse_completed:
        print(f'    正文反向补全图注 {reverse_completed} 条')
    if dropped_caption_lines:
        print(f'    顺手去重图注行 {dropped_caption_lines} 行')
    if before_subsup:
        print(f'    处理 <sub>/<sup> 标签 {before_subsup} 处')
    if do_table:
        print(f'    HTML 表格转 Markdown {table_count} 个')
    if toc is not None:
        print(f'    章节目录 toc.json：{toc["total_sections"]} 节')
    if pruned:
        print(f'    清理未引用图片 {pruned} 个')
    if b64_failed:
        print(f'    [警告] 仍有 {b64_failed} 处无法解码的 base64 内联图片，建议回炉重转')
    missing = [x for x in figures if x['page'] is None]
    if missing and not no_page:
        print(f'    注意：{len(missing)} 张图缺页码信息（metadata 里没有 page_idx）')
    return fig_no, b64_failed


def restore(md_path):
    bak = md_path + '.orig'
    if os.path.exists(bak):
        shutil.copy2(bak, md_path)
        print(f'  已还原 {os.path.basename(md_path)}')
        return True
    return False


def find_md_dirs(root):
    """找出所有待处理的 md：优先 *_md 目录下的主 md"""
    result = []
    for p in glob.glob(os.path.join(root, '**', '*.md'), recursive=True):
        d = os.path.dirname(p)
        base = os.path.splitext(os.path.basename(p))[0]
        # 只处理 <名字>_md 目录里与其同名的 md，跳过 figures.json 等辅助文件
        if os.path.basename(d) == base + '_md':
            result.append(p)
    return sorted(result)


def main():
    ap = argparse.ArgumentParser(description='MinerU 产物后处理：图片占位符化 + 图注索引 + 章节索引 + 表格转 MD')
    ap.add_argument('target', help='目录（可以是 *_md 目录，也可以是包含多个 *_md 的上级目录）')
    ap.add_argument('--dry-run', action='store_true', help='只统计，不修改文件')
    ap.add_argument('--no-table', action='store_true', help='不转换 HTML 表格')
    ap.add_argument('--no-toc', action='store_true', help='不生成章节目录索引 toc.json')
    ap.add_argument('--restore', action='store_true', help='从 .md.orig 还原')
    ap.add_argument('--meta-dir', action='append', default=[],
                    help='额外的 metadata 目录（可重复），会递归查找 content_list.json。'
                         '用于分段合并的教材：合并目录里没有 metadata')
    ap.add_argument('--no-page', action='store_true',
                    help='不标注页码。分段合并的书，page_idx 是段内计数，标出来会误导')
    ap.add_argument('--force', action='store_true', help='已处理过的也重做')
    ap.add_argument('--prune-images', action='store_true', help='删除 images/ 中未被 md 引用的图片')
    args = ap.parse_args()

    target = os.path.abspath(args.target)
    if not os.path.isdir(target):
        print(f'目录不存在: {target}')
        sys.exit(1)

    mds = find_md_dirs(target)
    if not mds:
        print('没有找到 <名字>_md/<名字>.md 结构的文件')
        sys.exit(1)

    print(f'共 {len(mds)} 个文件{"（演练模式，不写盘）" if args.dry_run else ""}\n')

    if args.restore:
        n = sum(1 for m in mds if restore(m))
        print(f'\n还原 {n} 个文件')
        return

    total_fig = 0
    total_b64 = 0
    for m in mds:
        f, b = process_one(
            m,
            do_table=not args.no_table,
            dry_run=args.dry_run,
            extra_meta_dirs=args.meta_dir,
            no_page=args.no_page,
            force=args.force,
            prune_images=args.prune_images,
            do_toc=not args.no_toc,
        )
        total_fig += f
        total_b64 += b

    print(f'\n合计：{len(mds)} 个文件，{total_fig} 张图')
    if total_b64:
        print(f'[!] 仍有 {total_b64} 处未解码的 base64 内联图片')
    if not args.dry_run:
        suffix = 'figures.json / toc.json' if not args.no_toc else 'figures.json'
        print(f'已生成 {suffix} 索引，原文件备份为 .md.orig（可用 --restore 还原）')


if __name__ == '__main__':
    main()
