# mineru-pdf-to-md

将 PDF 课本、教材、课件、扫描件与图片批量转换为可供 AI 高效阅读、引用和出讲义的结构化 Markdown（基于 [MinerU](https://mineru.net) 云端 API）。

- **当前版本**：`v1.1.0`
- **适用宿主**：**Antigravity** / **WorkBuddy** / **豆包（Doubao）** / **DeepSeek（dsh 等兼容 Agent Skills 的客户端）**
- **特点**：零本地模型部署、公式保留 LaTeX、图片占位符化大幅省 Token、表格支持 `colspan`/`rowspan`、超过 200 页大书自动拆合并并恢复页码、`toc.json` 章节导航、批次清单断点补下载、v1.1 质量验收体系。

> **安全提示**：本仓库**不包含任何 API Token**。使用前请前往 <https://mineru.net/apiManage/token> 申请自己的免费 Token，并保存到 `~/.mineru_token` 或环境变量 `MINERU_TOKEN`。

---

## 核心特性

1. **省 Token 的图片占位符体系**
   - 正文图片统一替换为 `[FIG F012 | p.87 | 图 3-7 ...]` 文字占位符，配合 `figures.json` + `get-figure.py` 按需取图。
   - 自动解码提取可解码的 `base64` 内联图片至 `images/b64_<hash>.<ext>` 并纳入统一编号（解决 S5）。
2. **公式与表格高质量保留**
   - 公式以 `$$ ... $$` / `$ ... $` LaTeX 形式保留，带 `\tag{...}` 编号。
   - HTML 表格转 Markdown 表格，支持 `colspan` / `rowspan` 二维网格展开，避免列错位。
   - 智能处理 `<sub>` / `<sup>`：图表编号噪声去标签保留文本，数学/科学角标（如 `10<sup>-5</sup>`、`x<sub>k+1</sub>`、`R<sup>n</sup>`）转为规范 LaTeX。
3. **厚书拆分、并发转换与合并**
   - 自动预检 PDF 页数，超过 200 页走 `convert-book.ps1`：双引擎拆页（`pypdf` / `pymupdf` 自动回退）、`--max-mb 195` 单片体积上限保护、默认**整批并发提交**、合并恢复全书页码。
   - 流式上传/下载 + 指数退避重试 + 批次清单（`%TEMP%\mineru_batches\<batch_id>.json`）精准断点补下载。
4. **章节导航与质量验收**
   - 默认生成 `toc.json` 章节目录索引，配合 `get-section.py` 实现 `--toc` / `--id` / `--search` / `--lines` 按章精准读取。
   - `validate.py` 按验收标准 v1.1（硬性项 S1–S11、提示项 W1–W8）检查，`--report` 输出标准 GFM Markdown 报告。

---

## 四端快速安装（Antigravity / WorkBuddy / 豆包 / DeepSeek）

### 方式一：一键安装脚本（推荐，Windows PowerShell）

```powershell
# 克隆仓库后一键安装到全部常用宿主
git clone https://github.com/jinrongye/mineru-pdf-to-md.git
cd mineru-pdf-to-md

# 安装到单个宿主（任选其一）
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Target antigravity
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Target workbuddy
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Target doubao
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Target deepseek

# 或一次性安装到全部已检测/默认目录
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Target all

# 或安装到任意自定义目录
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Target custom -Path "D:\my-skills\mineru-pdf-to-md"
```

### 方式二：Git Clone 直接放入各宿主技能目录

| 宿主 | 默认技能目录 |
|---|---|
| **Antigravity** | `%USERPROFILE%\.gemini\config\skills\mineru-pdf-to-md` |
| **WorkBuddy** | `%USERPROFILE%\.workbuddy\skills\mineru-pdf-to-md` |
| **豆包（Doubao）** | `%LOCALAPPDATA%\Doubao\User Data\Default\.doubao\agent_mode\workspace\.user_skills\mineru-pdf-to-md` |
| **DeepSeek / dsh** | `%USERPROFILE%\.dsh\skills\mineru-pdf-to-md` |

> **说明**：若你的 DeepSeek 或其他 Agent 客户端使用不同的技能目录或支持「上传 ZIP 导入技能」，请直接使用下面的 **方式三**。

### 方式三：下载 Release ZIP 导入（适合网页/桌面 UI 一键导入）

前往仓库右侧 **Releases** 下载 `mineru-pdf-to-md-v1.1.0.zip`（包内顶层已封装标准 `mineru-pdf-to-md/` 目录，含 `SKILL.md`、`scripts/`、`references/`）：
- **豆包 / WorkBuddy / DeepSeek** 若支持在设置中「导入 Skill / 上传技能包」，直接选择该 `.zip` 即可。
- 手动解压时，将其放入对应宿主的技能目录，确保 `<技能目录>\mineru-pdf-to-md\SKILL.md` 存在。

---

## 环境依赖与 Token 配置

1. **Windows PowerShell 5.1+**（系统自带）或 PowerShell 7（`pwsh`）。
   - 注意：仓库中 `.ps1` 脚本为 **UTF-8 with BOM** 编码，修改后请勿保存为无 BOM。
2. **Python 3.8+**，并建议安装以下任一 PDF 库（仅大书拆页与本地页数预检需要）：
   ```powershell
   python -m pip install pypdf
   # 或
   python -m pip install pymupdf
   ```
3. **配置 MinerU API Token**（任选一种，脚本读取优先级从高到低）：
   - 命令行参数 `-Token <你的Token>`
   - 环境变量 `MINERU_TOKEN`
   - Token 文件（推荐）：在 `%USERPROFILE%\.mineru_token` 中写入纯文本 Token

---

## 常用命令示例

将 `<SKILL_DIR>` 替换为你的宿主对应的实际技能目录：

```powershell
# 1. 转换单个文件
powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL_DIR>\scripts\convert.ps1" -Path "D:\book.pdf"

# 2. 批量转换整个目录（自动跳过 *_md 与 _split_*）
powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL_DIR>\scripts\convert.ps1" -Path "D:\课本" -SkipExisting

# 3. 扫描件 / 照片强制 OCR
powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL_DIR>\scripts\convert.ps1" -Path "D:\扫描件.pdf" -Ocr -Model vlm -Language ch

# 4. 超过 200 页大书：拆分 -> 整批并发转换 -> 合并 -> 后处理
powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL_DIR>\scripts\convert-book.ps1" -Book "D:\教材.pdf" -OutName "教材名" -Chunk 180 -Ocr

# 5. 超时/中断后按 batch_id 精准补下载
powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL_DIR>\scripts\fetch-missing.ps1" -BatchId "<batch_id>"

# 6. 按章导航（低 Token 阅读厚书）
python "<SKILL_DIR>\scripts\get-section.py" --md "D:\教材名_md\教材名.md" --toc
python "<SKILL_DIR>\scripts\get-section.py" --md "D:\教材名_md\教材名.md" --id S012
python "<SKILL_DIR>\scripts\get-section.py" --md "D:\教材名_md\教材名.md" --search 梯度下降 --content

# 7. 按需取图
python "<SKILL_DIR>\scripts\get-figure.py" --md "D:\教材名_md\教材名.md" --list
python "<SKILL_DIR>\scripts\get-figure.py" --md "D:\教材名_md\教材名.md" --id F019

# 8. 质量验收（输出标准 GFM Markdown 报告）
python "<SKILL_DIR>\scripts\validate.py" "D:\课本" --report "D:\验收报告.md"
```

---

## 目录结构

```text
mineru-pdf-to-md/
├── SKILL.md                          # Agent Skill 主手册（v1.1.0）
├── README.md                         # 本说明文档
├── install.ps1                       # 四端一键安装脚本（UTF-8 BOM）
├── LICENSE                           # MIT License
├── references/
│   ├── acceptance-standard.md        # 验收标准 v1.1（S1–S11 / W1–W8）
│   └── troubleshooting.md            # 常见问题与排查手册
└── scripts/
    ├── _common.ps1                   # PowerShell 公共函数库
    ├── convert.ps1                   # 单文件/目录批量转换
    ├── convert-book.ps1              # 大书（>200 页）拆分并发转换与合并
    ├── fetch-missing.ps1             # 基于批次清单的断点补下载
    ├── split_pdf.py                  # 双引擎拆页（pypdf / pymupdf）+ 体积保护
    ├── merge_md.py                   # 合并分段 Markdown、图片与页码偏移 metadata
    ├── postprocess.py                # 占位符化、base64 提取、表格展开、角标转换、toc.json
    ├── get-section.py                # 按章节目录/ID/关键词/行号读取
    ├── get-figure.py                 # 按编号/关键词取图
    ├── check_md.py                   # 乱码与替换符体检
    ├── summarize.py                  # 文档图数/图注/表格汇总
    └── validate.py                   # v1.1 验收脚本（支持 GFM 报告）
```

---

## License

[MIT](./LICENSE)
