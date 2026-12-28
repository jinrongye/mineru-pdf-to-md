#!/usr/bin/env python
# -*- coding: utf-8 -*-
import sys, os, re, json, glob, shutil

# 用法:
#   merge_md.py <分段目录> <输出目录> <输出文件名(不含扩展名)>   合并 md + 复制被引用的图 + 合并 metadata（页码按分段偏移换算成全书页码）
#   merge_md.py --meta-only <分段目录> <输出目录>                 只重建合并后的 metadata（补做旧的分段目录）

# 与 postprocess.py 对齐的图片引用正则（兼容 Windows 反斜杠）
IMG_RE = re.compile(r'!\[[^\]]*\]\((images[\\/][^)\s]+)\)')


def load_manifest(splitdir):
    p = os.path.join(splitdir, "split_manifest.json")
    if not os.path.exists(p):
        return {}
    try:
        with open(p, encoding="utf-8") as fh:
            m = json.load(fh)
    except Exception:
        return {}
    return {os.path.splitext(x["file"])[0]: x for x in m.get("parts", [])}


def merge_metadata(splitdir, outdir, verbose=True):
    """把各分段 _md/metadata/*content_list*.json 合并，page_idx 加上分段起始页偏移

    MinerU 会同时产出 content_list.json（v1，图注在顶层）和 content_list_v2.json
    （图注嵌在 content.image_caption 里），两者的图注并不完全重合，必须都保留，
    后处理时按图片文件名取并集。
    """
    man = load_manifest(splitdir)
    buckets = {}   # 输出文件名 -> items
    chunks = 0
    for md_dir in sorted(glob.glob(os.path.join(splitdir, "*_md"))):
        if not os.path.isdir(md_dir):
            continue
        chunk_name = os.path.basename(md_dir)[:-3]  # 去掉 _md
        info = man.get(chunk_name)
        offset = (info["start"] - 1) if info else None
        metas = sorted(glob.glob(os.path.join(md_dir, "metadata", "*content_list*.json")))
        for mf in metas:
            try:
                with open(mf, encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception as e:
                print(f"    [!] 读取 {mf} 失败: {e}")
                continue
            items = []
            if isinstance(data, list) and data and isinstance(data[0], list):
                # 按页嵌套: [[item, ...], ...]
                for pi, page in enumerate(data):
                    for d in page or []:
                        if isinstance(d, dict):
                            d.setdefault("page_idx", pi)
                            items.append(d)
            elif isinstance(data, list):
                items = [d for d in data if isinstance(d, dict)]
            if offset is not None:
                for d in items:
                    if isinstance(d.get("page_idx"), int):
                        d["page_idx"] += offset
            else:
                # 没有分段清单就无法换算全书页码，宁可去掉也不要标错
                for d in items:
                    d.pop("page_idx", None)
            suffix = "_v2_merged.json" if "v2" in os.path.basename(mf) else "_merged.json"
            buckets.setdefault(suffix, []).extend(items)
            chunks += 1
    if not buckets:
        if verbose:
            print("  没有找到可合并的 metadata")
        return None, 0, chunks
    meta_out = os.path.join(outdir, "metadata")
    os.makedirs(meta_out, exist_ok=True)
    # 先清掉旧的合并文件，避免旧结果残留
    for old in glob.glob(os.path.join(meta_out, "*content_list*.json")):
        os.remove(old)
    total_items = 0
    first_dst = None
    for suffix, merged in buckets.items():
        if not merged:
            continue
        dst = os.path.join(meta_out, "content_list" + suffix)
        with open(dst, "w", encoding="utf-8", newline="\n") as f:
            json.dump(merged, f, ensure_ascii=False)
        total_items += len(merged)
        first_dst = first_dst or dst
        if verbose:
            pages = [d.get("page_idx") for d in merged if isinstance(d.get("page_idx"), int)]
            rng = f"p.{min(pages)+1}–{max(pages)+1}" if pages else "无页码"
            print(f"  metadata: {len(merged)} 条 -> {os.path.basename(dst)}，页码范围 {rng}")
    if verbose:
        print(f"  共合并 {chunks} 个分段 metadata 文件，{total_items} 条记录")
    return first_dst, total_items, chunks


def main():
    if len(sys.argv) >= 4 and sys.argv[1] == "--meta-only":
        splitdir, outdir = sys.argv[2], sys.argv[3]
        os.makedirs(outdir, exist_ok=True)
        dst, n, _ = merge_metadata(splitdir, outdir)
        sys.exit(0 if n else 1)

    if len(sys.argv) < 4:
        print(__doc__ or "用法: merge_md.py <分段目录> <输出目录> <输出文件名>  |  merge_md.py --meta-only <分段目录> <输出目录>")
        sys.exit(1)

    splitdir, outdir, outname = sys.argv[1], sys.argv[2], sys.argv[3]

    man = load_manifest(splitdir)
    parts = sorted(glob.glob(os.path.join(splitdir, "*_md", "*.md")))
    if not parts:
        print("找不到分段 md")
        sys.exit(1)
    if man:
        # 按分段清单的顺序排，防止 p10 排在 p2 前面
        order = {k: i for i, k in enumerate(man.keys())}
        parts.sort(key=lambda p: order.get(os.path.splitext(os.path.basename(p))[0], 9999))

    print(f"找到 {len(parts)} 个分段")

    img_out = os.path.join(outdir, "images")
    os.makedirs(img_out, exist_ok=True)

    chunks = []
    img_copied = 0
    img_missing = 0
    img_seen = set()
    for p in parts:
        with open(p, encoding="utf-8") as f:
            text = f.read()
        if "[FIG " in text and not IMG_RE.search(text):
            print(f"  [!] {os.path.basename(p)} 看起来已经被后处理成占位符了；")
            print("      分段应在转换时加 -NoPostProcess，合并后再统一后处理（convert-book.ps1 已自动这样做）")
        chunks.append(text)
        print(f"  {os.path.basename(p)}  {len(text)} 字符")
        chunk_dir = os.path.dirname(p)
        # 只复制 md 里真正引用到的图片（与 postprocess.py IMG_RE 对齐并归一化路径分隔符）
        refs = {m.group(1).replace("\\", "/") for m in IMG_RE.finditer(text)}
        for rel in sorted(refs):
            if rel in img_seen:
                continue
            src = os.path.join(chunk_dir, rel.replace("/", os.sep))
            if os.path.isfile(src):
                dst = os.path.join(outdir, rel.replace("/", os.sep))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
                img_seen.add(rel)
                img_copied += 1
            else:
                img_missing += 1
                print(f"    [!] 引用的图片不存在: {rel}")

    os.makedirs(outdir, exist_ok=True)
    out_path = os.path.join(outdir, outname + ".md")
    orig_bak = out_path + ".orig"
    # 覆盖写出前清理旧的 .md.orig，避免后续 postprocess.py 复用旧版本原文
    if os.path.exists(orig_bak):
        os.remove(orig_bak)
        print(f"  已清理旧备份: {os.path.basename(orig_bak)}")

    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n\n".join(chunks))

    dst, n_items, _ = merge_metadata(splitdir, outdir)

    size = os.path.getsize(out_path)
    print(f"OK: {out_path}")
    print(f"    {size/1024:.1f} KB, 引用图片 {img_copied} 张（缺失 {img_missing} 张）")
    if not dst:
        print("    [!] 未能生成合并 metadata（缺 split_manifest.json 或分段 metadata），页码信息不可用；")
        print("        可先用 split_pdf.py 重新拆分生成清单，或跑 postprocess.py 时加 --no-page")

    # 自检
    with open(out_path, encoding="utf-8") as f:
        c = f.read()
    print(f"    自检 中文可读: {'是' if '的' in c else '否'}  公式数: {c.count('$$')//2}")


if __name__ == "__main__":
    main()
