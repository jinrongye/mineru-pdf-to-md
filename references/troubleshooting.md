# 故障排查手册（troubleshooting）

按现象归类。处置前先确认产物目录、原始文件未被改动；所有重做与清理都在 `*_md` 产物目录内进行。

## 1. Token 读取失败 / 401 / 403

**现象**：脚本提示未提供 Token；接口返回 401 未授权、403 禁止访问。

**排查顺序**：

1. 确认 Token 读取来源（优先级从高到低）：命令行 `-Token <str>` → 环境变量 `MINERU_TOKEN` → 文件 `~/.mineru_token`（`%USERPROFILE%\.mineru_token`），可用 `-TokenFile <path>` 指定其他文件。
2. 检查环境变量是否在当前 PowerShell 会话中生效：重开终端后再跑脚本。
3. 检查 Token 文件内容是否为空、是否带多余空格或换行；文件应为纯 Token 文本。
4. 401/403 通常是 Token 过期、复制不全或账号无权限；重新获取 Token 后覆盖写入 Token 文件，不要在日志或回复中粘贴 Token 值。

**注意**：Token 只从命令行参数、环境变量或 Token 文件读取，禁止把 Token 写进脚本、报告、日志或对话回复。

## 2. 额度用尽 / 排队变慢

**现象**：转换明显变慢、长时间停在排队状态。

**说明**：每日 2000 页高优先级额度；超出后降级排队，仍可转换只是变慢。无需重复提交同一文件，避免占用更多额度。

**处置**：等待队列推进；若长时间无响应，按第 4 节用 `fetch-missing.ps1` 补取已完成部分。

## 3. 单文件 200 页 / 200 MB 硬限制

**现象**：上传或转换被拒绝，提示文件过大、页数超限，或 `convert.ps1` 本地预检直接跳过。

**说明**：单文件硬限制为 **200 页、200 MB**（实测）。`convert.ps1` 在上传前会自动调用 Python（依次尝试 `pypdf` / `pymupdf`）预检 PDF 页数；未安装任何 PDF 库时仅告警放行。

**处置**：

- 超过 200 页的书必须走大书流程：`convert-book.ps1 -Book <pdf> -OutName <名字> [-Chunk 180] [-MaxMB 195]`。
- `split_pdf.py` 支持 `pypdf` 与 `pymupdf` 双引擎回退，并在单片体积超过 `--max-mb`（默认 195 MB）时自动缩减本段页数重写，确保严格不超 200 MB。
- `convert-book.ps1` 默认将所有未完成分片整批并发提交给 MinerU；若遇到接口限流或排查需要，可加 `-Serial` 切回逐段串行模式。

## 4. 云端排队卡住 / 轮询超时 / 脚本中断

**现象**：任务提交后长时间不返回；脚本中断、退出码为 2（部分失败或未完成）。

**处置**：

1. 每次提交的批次映射保存在 `%TEMP%\mineru_batches\<batch_id>.json`（含 `data_id`、`file_name`、`source_path`、`out_dir`、`no_postprocess`）；最近一次 `batch_id` 仍记录在 `%TEMP%\mineru_last_batch.txt`。
2. 存在批次清单时，直接按 `batch_id` 补取即可精准还原到原始子目录，并自动继承原批次的 `no_postprocess` 设置：

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL_DIR>\scripts\fetch-missing.ps1" -BatchId "<batch_id>"
   ```

3. 若批次清单丢失，补充 `-SourceDir`；脚本会先在 `-SourceDir` 下递归查找同名源文件位置（排除 `*_md` / `_split_*`），找不到再落到根目录：

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL_DIR>\scripts\fetch-missing.ps1" -BatchId "<batch_id>" -SourceDir "<目录>"
   ```

4. 补取后自动执行后处理（`--force`）；失败分段可重跑 `convert-book.ps1`，已成功分段自动跳过，只补失败段。
5. 若重新转换覆盖了已有 `*_md`，`convert.ps1` 与 `fetch-missing.ps1` 会自动清理旧的 `.md.orig`、`figures.json`、`toc.json`，避免状态错乱。

## 5. 分段合并后中文乱码（如「娣卞害瀛︿範」）

**现象**：合并后的 Markdown 中文全是乱码字符，或出现大量替换符。

**原因**：用 `Get-Content`、记事本或其他按 GBK 解码的方式合并 UTF-8 文件导致编码损坏。

**处置**：

- 必须用 `merge_md.py` 合并分段 Markdown，不要用 `Get-Content` / 记事本 / PowerShell 字符串拼接。
- `merge_md.py` 在覆盖写出前会自动清理旧的 `<输出名>.md.orig`，防止后续 `postprocess.py` 沿用旧版原文。
- 若已损坏，从分段目录重新合并：`merge_md.py <分段目录> <输出目录> <输出名>`；旧目录缺 metadata 时用 `merge_md.py --meta-only <分段目录> <输出目录>` 重建页码。

## 6. 图注覆盖率低（W2）

**现象**：验收提示图注覆盖率 < 30%，很多图只有编号和页码。

**说明**：课件、PPT 导出的 PDF 本身常无图注，覆盖率低属正常；不是转换缺陷。

**处置**：

- v1.1 的 `postprocess.py` 已支持从正文紧邻的中英文图注行（`图`/`附图`/`Figure`/`Fig.`，允许隔 1 个空行）反向补全图注；重做可跑 `postprocess.py <目录> --force`。
- 无图注的图仍可靠 `context`（所在章节标题）检索：`get-figure.py --md <md> --search 关键词`。
- 需要补图注时，先取图查看内容，再手工补充到 `figures.json` 对应条目与正文占位符；不要臆造图注。

## 7. 扫描件识别差 / 个别字符错漏

**现象**：扫描版 PDF 转出的正文少字、错字，公式符号识别不准。

**处置**：

- 转换时加 `-Ocr`（对应云端 `is_ocr`）强制 OCR；大书流程同样支持 `convert-book.ps1 ... -Ocr`。
- 个别字符识别错误或丢失属于 OCR 质量问题，人工抽查相关页；在 Antigravity 中可按页码用 `read_file` 定点核对原 PDF 1–2 页。
- 不要把 OCR 误识的符号直接引用到讲义或答复中。

## 8. U+FFFD 替换符（�，W8）

**现象**：正文出现 ``，验收 W8 计数。

**说明**：`` 是转换引擎 OCR 未识别出的字，**不是本工具的编码损坏**；不要按编码问题去转码文件。

**处置**：按上下文判断原字并修正；无法确定时在 Antigravity 中按页码用 `read_file` 核对原 PDF 1–2 页（或取对应图片核对）。替换符集中在某一段落时，考虑对该段重转。

## 9. 孤儿图（W4）

**现象**：`images/` 中存在未被正文引用的图片文件。

**原因**：早期产物遗留、后处理重做后图片未清理、合并时残留。

**处置**：

- 确认正文不需要这些图后，用后处理参数清理：`postprocess.py <目录> --prune-images`。
- 大书合并流程只复制正文真正引用到的图片；若仍有孤儿图，检查分段 metadata 是否完整。

## 10. 缺页码（W3）

**现象**：图占位符或 `figures.json` 中缺少页码。

**原因**：分段书未合并 metadata，或后处理显式关闭了页码。

**处置**：

- 跑 `merge_md.py`（或 `--meta-only`）按分段起始偏移重建合并 metadata，恢复全书页码。
- 若确实不需要页码，后处理加 `--no-page`，此时占位符不标页码属预期行为。

## 11. base64 内联图片残留（S5）

**现象**：正文出现 `data:image/...;base64,...` 内联图片；验收 S5 失败。

**处置**：

1. v1.1 的 `postprocess.py` 会自动解码可识别的 base64 内联图片到 `images/b64_<sha1前12位>.<ext>` 并纳入统一 `Fxxx` 编号与 `figures.json`（统计在 `base64_extracted` 字段）。
2. 对旧产物跑：`postprocess.py <目录> --force`，然后重新运行 `validate.py`。
3. 若 `figures.json` 中 `base64_inlined > 0`，说明存在损坏或无法解码的 base64 片段，建议回炉重转该文档。

## 12. 编码与 BOM 注意事项

- **`.ps1` 脚本为 UTF-8 BOM 编码**（前 3 字节 `EF BB BF`），不要改成无 BOM，否则 PowerShell 5.1 可能按 GBK 读取中文导致解析失败。
- **Python 脚本、文档、JSON 为 UTF-8 无 BOM 编码（LF 换行）**。
- PowerShell 5.1 的 `Get-Content` / `Out-File` 默认可能走 GBK，涉及中文文件读写时优先用 Python 脚本，不要手工拼接。
- 出现乱码先区分是「OCR 未识别（U+FFFD）」还是「编码损坏（成段乱码）」：前者按第 8 节处理，后者按第 5 节从正确来源重新合并。

## 13. 后处理重跑与回滚

| 需求 | 命令 |
|---|---|
| 只统计，不改文件 | `postprocess.py <目录> --dry-run` |
| 从 `.md.orig` 幂等重做（含重新生成 `toc.json`） | `postprocess.py <目录> --force` |
| 重做但不生成 `toc.json` | `postprocess.py <目录> --force --no-toc` |
| 从原始备份还原正文 | `postprocess.py <目录> --restore` |
| 不转换 HTML 表格 | `postprocess.py <目录> --no-table` |
| 额外指定 metadata 目录（可重复传入） | `postprocess.py <目录> --meta-dir DIR` |
| 占位符不标页码 | `postprocess.py <目录> --no-page` |
| 删除未被引用的图片 | `postprocess.py <目录> --prune-images` |

**回滚说明**：

- `.md.orig` 是占位符化之前的原始正文备份；`--restore` 用它覆盖当前 `.md`。
- 重做后处理以 `.orig` 为基准，保证幂等；不要在多次手工修改后的文件上直接叠加 `--force`，以免丢失手工修订。
- 回滚与清理只作用于产物目录，原始 PDF / 课件保持只读。

## 14. 缺少 `toc.json` / `get-section.py` 报错

**现象**：运行 `get-section.py --toc` / `--id` / `--search` 提示同目录缺少 `toc.json`。

**处置**：

- 对旧版产物补跑一次 `postprocess.py <目录> --force`（不要加 `--no-toc`）即可生成 `toc.json`。
- 如果仅想按行号切片阅读，可直接用 `get-section.py --md <某.md> --lines 100-180`（不依赖 `toc.json`）。

## 15. 其他已知现象

| 现象 | 原因 | 应对 |
|---|---|---|
| 箭头、⚫ 等项目符号变方块，或出现乱码字符 | 字体缺字形 / OCR 未识别（W8） | 按上下文修正，不要照抄。 |
| 纯图片页（思维导图）只有占位符 | 页面本身没有文字层 | 属正常，需要时取图查看。 |
| 课件图注很少（覆盖率 < 10%） | PPT 本身没有图注 | 正常，取图靠 `context` 关键词命中。 |
| 跨页公式被拆成两块、页眉重复 | 分段合并的章节边界问题 | 按上下文接回；以合并后 metadata 页码为准。 |
| Python 未找到或命中 Windows Store 空壳 | PATH 中 Microsoft Store 别名排在前面 | `Resolve-MineruPython` 会自动跳过 `WindowsApps\python.exe`；也可手动设置环境变量 `MINERU_PYTHON`。 |
