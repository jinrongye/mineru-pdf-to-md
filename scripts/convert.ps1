#requires -Version 5.1
<#
.SYNOPSIS
    用 MinerU 云端 API 把 PDF / Office 文档转成 Markdown（不本地部署、不下载模型）。

.DESCRIPTION
    流程：申请上传链接 -> 流式上传文件 -> 自动排队解析 -> 轮询进度 -> 流式下载 ZIP -> 解压并整理。
    输出：每个源文件同级的 <文件名>_md 目录，内含 <文件名>.md、images/、metadata/、figures.json、toc.json。

.PARAMETER Path
    源文件路径，或包含多个源文件的目录（递归扫描）。

.PARAMETER Model
    vlm（默认，精度最高）/ pipeline（更快）。

.PARAMETER Language
    ch（默认）/ en / auto。

.PARAMETER Ocr
    强制开启 OCR，扫描版 PDF 需要加这个开关。

.PARAMETER SkipExisting
    跳过已经存在对应 Markdown 产物的文件。

.PARAMETER NoPostProcess
    跳过 postprocess.py 图片后处理。

.PARAMETER Token
    直接传入 Token；不传则依次读取环境变量 MINERU_TOKEN、~\.mineru_token。

.PARAMETER TokenFile
    Token 文件路径，默认 ~\.mineru_token。

.EXAMPLE
    .\convert.ps1 "D:\课本\信号与系统.pdf"

.EXAMPLE
    .\convert.ps1 "D:\课本" -Ocr
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)][string]$Path,
    [ValidateSet('vlm', 'pipeline')][string]$Model = 'vlm',
    [string]$Language = 'ch',
    [switch]$Ocr,
    [switch]$SkipExisting,
    [switch]$NoPostProcess,
    [string]$Token,
    [string]$TokenFile = (Join-Path $env:USERPROFILE '.mineru_token')
)

$ErrorActionPreference = 'Stop'
$ApiBase = 'https://mineru.net/api/v4'
$MaxFileMB = 200
$MaxPdfPages = 200
$SupportedExt = @('.pdf', '.doc', '.docx', '.ppt', '.pptx', '.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp')

. (Join-Path $PSScriptRoot '_common.ps1')

$pyExe = Resolve-MineruPython
if (-not $pyExe) {
    throw '找不到可用的 Python 3.8+：请设置环境变量 MINERU_PYTHON 指向 python.exe，或将 python 加入 PATH。'
}

function Write-Step  { param([string]$Text) Write-Host "  $Text" -ForegroundColor Cyan }
function Write-Ok    { param([string]$Text) Write-Host "  [OK] $Text" -ForegroundColor Green }
function Write-Warn2 { param([string]$Text) Write-Host "  [!] $Text" -ForegroundColor Yellow }
function Write-Err2  { param([string]$Text) Write-Host "  [x] $Text" -ForegroundColor Red }

# ---------- 1. 取 Token（不回显、不写入日志或任何产物文件） ----------
$Token = Get-MineruToken -Token $Token -TokenFile $TokenFile
if (-not $Token) {
    Write-Host ''
    Write-Host '需要 MinerU API Token，获取方式：' -ForegroundColor Yellow
    Write-Host '  1. 打开 https://mineru.net/apiManage/token 注册并登录'
    Write-Host '  2. 点「创建 Token」，复制生成的字符串'
    Write-Host '  3. 粘贴到这里，或存入环境变量 MINERU_TOKEN，或自行写入文件 ' -NoNewline
    Write-Host $TokenFile -ForegroundColor Cyan
    Write-Host ''
    $Token = (Read-Host '请粘贴 Token').Trim()
    if (-not $Token) { throw '未提供 Token，已退出。' }
}

$Headers = @{ Authorization = "Bearer $Token" }

# ---------- 2. 收集文件 ----------
if (-not (Test-Path -LiteralPath $Path)) { throw "路径不存在：$Path" }
$item = Get-Item -LiteralPath $Path
if ($item.PSIsContainer) {
    $files = Get-ChildItem -LiteralPath $item.FullName -Recurse -File |
        Where-Object { $SupportedExt -contains $_.Extension.ToLower() } |
        Where-Object { -not (Test-MineruExcludedRelativeDir -BaseDir $item.FullName -FilePath $_.FullName) }
} else {
    $files = @($item)
}
$files = @($files)
if ($SkipExisting) {
    $beforeCount = $files.Count
    $files = @($files | Where-Object {
        $sep = [IO.Path]::DirectorySeparatorChar
        -not (Test-Path -LiteralPath (Join-Path $_.DirectoryName ($_.BaseName + '_md' + $sep + $_.BaseName + '.md')))
    })
    if ($beforeCount -gt $files.Count) {
        Write-Host "  跳过已完成 $($beforeCount - $files.Count) 个，待转换 $($files.Count) 个" -ForegroundColor DarkGray
    }
    if ($files.Count -eq 0) { Write-Host '  全部已转换，无需处理' -ForegroundColor Green; return }
}
if ($files.Count -eq 0) { throw '没有找到可转换的文件。' }
if ($files.Count -gt 200) { throw "单次最多 200 个文件，当前 $($files.Count) 个，请分批。" }

Write-Host ''
Write-Host "准备转换 $($files.Count) 个文件（模型：$Model）" -ForegroundColor White

$tooBig = @($files | Where-Object { $_.Length -gt $MaxFileMB * 1MB })
if ($tooBig.Count -gt 0) {
    foreach ($f in $tooBig) { Write-Warn2 "超过 ${MaxFileMB}MB 已跳过：$($f.Name)" }
    $files = @($files | Where-Object { $_.Length -le $MaxFileMB * 1MB })
}

# 本地 PDF 页数预检（>200 页提示改用 convert-book.ps1；无库时仅告警放行）
if ($files.Count -gt 0) {
    $pageCheckCode = @"
import sys
p = sys.argv[1]
try:
    from pypdf import PdfReader
    print(len(PdfReader(p).pages))
except ImportError:
    try:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        doc = fitz.open(p)
        n = len(doc)
        doc.close()
        print(n)
    except ImportError:
        print('NO_LIB')
except Exception as e:
    print(f'ERR:{e}')
"@
    $warnedNoPdfLib = $false
    $kept = @()
    foreach ($f in $files) {
        if ($f.Extension.ToLower() -ne '.pdf') {
            $kept += $f
            continue
        }
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        $pgOut = (& $pyExe -X utf8 -c $pageCheckCode $f.FullName 2>$null | Select-Object -Last 1)
        $pyExit = $LASTEXITCODE
        $ErrorActionPreference = $prevEap
        $pgStr = ("$pgOut").Trim()
        if ($pyExit -eq 0 -and $pgStr -eq 'NO_LIB') {
            if (-not $warnedNoPdfLib) {
                Write-Warn2 '未安装 pypdf / pymupdf，跳过本地 PDF 页数预检（直接放行）'
                $warnedNoPdfLib = $true
            }
            $kept += $f
        } elseif ($pyExit -eq 0 -and $pgStr -match '^\d+$') {
            $pages = [int]$pgStr
            if ($pages -gt $MaxPdfPages) {
                Write-Warn2 "超过 ${MaxPdfPages} 页（共 ${pages} 页）已跳过：$($f.Name)，请改用 convert-book.ps1 拆分转换"
            } else {
                $kept += $f
            }
        } else {
            Write-Warn2 "无法预检页数（放行）：$($f.Name)"
            $kept += $f
        }
    }
    $files = @($kept)
}
if ($files.Count -eq 0) {
    Write-Warn2 '没有符合体积和页数限制的可转换文件，已结束。'
    return
}

# ---------- 3. 申请上传链接 ----------
$fileDefs = @()
$manifestFiles = @()
foreach ($f in $files) {
    $did = 'f' + [guid]::NewGuid().ToString('N').Substring(0, 12)
    $fileDefs += [ordered]@{
        name    = $f.Name
        data_id = $did
        is_ocr  = [bool]$Ocr
    }
    $manifestFiles += [ordered]@{
        data_id     = $did
        file_name   = $f.Name
        source_path = $f.FullName
        out_dir     = (Join-Path $f.DirectoryName ($f.BaseName + '_md'))
    }
}
$body = [ordered]@{
    files          = $fileDefs
    model_version  = $Model
    language       = $Language
    enable_formula = $true
    enable_table   = $true
}
$bodyJson = $body | ConvertTo-Json -Depth 6 -Compress
Write-Step '申请上传链接...'
try {
    $resp = Invoke-RestMethod -Uri "$ApiBase/file-urls/batch" -Method Post -Headers $Headers `
        -ContentType 'application/json' -Body ([Text.Encoding]::UTF8.GetBytes($bodyJson)) -TimeoutSec 60
} catch {
    throw "申请上传链接失败：$($_.Exception.Message)"
}
if ($resp.code -ne 0) { throw "接口返回错误：$($resp.msg)" }

$batchId = $resp.data.batch_id
$uploadUrls = @($resp.data.file_urls)
Write-Ok "batch_id = $batchId"
# 记下批次清单与最近一次 batch_id：中断 / 超时后可直接交给 fetch-missing.ps1 精准续取
try {
    $null = Save-MineruBatchManifest -BatchId $batchId -Files $manifestFiles -NoPostProcess ([bool]$NoPostProcess)
} catch {
    Write-Warn2 "保存批次清单失败：$($_.Exception.Message)"
}

# ---------- 4. 流式上传 ----------
Add-Type -AssemblyName System.Net.Http
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
function New-UploadClient {
    $c = New-Object System.Net.Http.HttpClient
    $c.Timeout = [TimeSpan]::FromMinutes(30)
    return $c
}
$http = New-UploadClient
try {
    for ($i = 0; $i -lt $files.Count; $i++) {
        $f = $files[$i]
        Write-Step "上传 ($($i+1)/$($files.Count))：$($f.Name)  [$([math]::Round($f.Length/1MB,1)) MB]"
        $uploaded = $false
        $lastErr = ''
        for ($attempt = 1; $attempt -le 4; $attempt++) {
            $fs = $null
            $content = $null
            $r = $null
            try {
                $fs = [IO.File]::OpenRead($f.FullName)
                $content = [System.Net.Http.StreamContent]::new($fs)
                $content.Headers.ContentLength = $f.Length
                $r = $http.PutAsync($uploadUrls[$i], $content).GetAwaiter().GetResult()
                if ($r.IsSuccessStatusCode) { $uploaded = $true; break }
                $lastErr = "HTTP $([int]$r.StatusCode)"
            } catch {
                $lastErr = $_.Exception.Message
            } finally {
                if ($r) { $r.Dispose() }
                if ($content) { $content.Dispose() }
                if ($fs) { $fs.Dispose() }
            }
            if ($attempt -lt 4) {
                Write-Warn2 "上传中断（$lastErr），${attempt} 次失败，等待重试..."
                $http.Dispose()
                Start-Sleep -Seconds (3 * $attempt)
                $http = New-UploadClient
            }
        }
        if (-not $uploaded) { throw "上传失败（已重试 3 次）：$($f.Name) —— $lastErr" }
    }
} finally {
    $http.Dispose()
}
Write-Ok '全部上传完成，云端开始排队解析'

# ---------- 5. 轮询 ----------
Write-Step '等待解析结果（大文件可能需要几分钟到十几分钟）...'
$deadline = (Get-Date).AddMinutes(60)
$lastLine = ''
$results = $null
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 6
    try {
        $q = Invoke-RestMethod -Uri "$ApiBase/extract-results/batch/$batchId" -Headers $Headers -TimeoutSec 60
    } catch {
        Write-Warn2 "查询失败，稍后重试：$($_.Exception.Message)"
        continue
    }
    if ($q.code -ne 0) { Write-Warn2 "查询返回：$($q.msg)"; continue }
    $results = @($q.data.extract_result)
    $done = @($results | Where-Object { $_.state -in @('done', 'failed') }).Count
    $line = "  进度：完成 $done / $($results.Count)"
    if ($line -ne $lastLine) { Write-Host $line -ForegroundColor DarkGray; $lastLine = $line }
    if ($done -eq $results.Count) { break }
}

if (-not $results) { throw '轮询超时，未取到任何结果。' }
$pending = @($results | Where-Object { $_.state -notin @('done', 'failed') })
if ($pending.Count -gt 0) {
    Write-Warn2 "$($pending.Count) 个文件仍未完成，下面只处理已完成的部分。"
    Write-Warn2 "可稍后用 fetch-missing.ps1 续取：powershell -File fetch-missing.ps1 -BatchId $batchId"
}

# ---------- 6. 下载并整理 ----------
$okCount = 0
$failCount = 0
foreach ($r in $results) {
    if ($r.state -ne 'done') {
        Write-Err2 "$($r.file_name) 解析失败：$($r.err_msg)"
        $failCount++
        continue
    }
    # 下载链接必须是 https://，否则报错跳过，避免把请求发到未知地址
    if ([string]::IsNullOrWhiteSpace($r.full_zip_url) -or -not $r.full_zip_url.StartsWith('https://', [StringComparison]::OrdinalIgnoreCase)) {
        Write-Err2 "下载链接缺失或非 https://，跳过：$($r.file_name)"
        $failCount++
        continue
    }
    # 优先用 data_id 对应源文件（同名文件在不同子目录时不会被张冠李戴），没有再用文件名兜底
    $srcFile = $null
    if ($r.data_id) {
        for ($fi = 0; $fi -lt $fileDefs.Count; $fi++) {
            if ($fileDefs[$fi].data_id -eq $r.data_id) { $srcFile = $files[$fi]; break }
        }
    }
    if (-not $srcFile) { $srcFile = $files | Where-Object { $_.Name -eq $r.file_name } | Select-Object -First 1 }
    if (-not $srcFile) { Write-Warn2 "找不到源文件对应关系：$($r.file_name)"; $failCount++; continue }

    $outDir = Join-Path $srcFile.DirectoryName ($srcFile.BaseName + '_md')
    $tmpZip = Join-Path $env:TEMP ('mineru_' + [guid]::NewGuid().ToString('N') + '.zip')
    $tmpDir = Join-Path $env:TEMP ('mineru_' + [guid]::NewGuid().ToString('N'))

    Write-Step "下载结果：$($srcFile.Name)"
    try {
        Invoke-MineruDownloadWithRetry -Uri $r.full_zip_url -OutFile $tmpZip -MaxRetries 3 -TimeoutMinutes 10
    } catch {
        Write-Err2 "$($srcFile.Name) —— $($_.Exception.Message)"
        Remove-Item -LiteralPath $tmpZip -Force -ErrorAction SilentlyContinue
        $failCount++
        continue
    }
    Expand-Archive -LiteralPath $tmpZip -DestinationPath $tmpDir -Force
    Remove-Item -LiteralPath $tmpZip -Force -ErrorAction SilentlyContinue

    # 找主 markdown（取体积最大的 .md）
    $md = Get-ChildItem -LiteralPath $tmpDir -Recurse -File -Filter '*.md' |
        Sort-Object Length -Descending | Select-Object -First 1
    if (-not $md) {
        Write-Err2 "$($srcFile.Name) 的结果里没有 .md 文件"
        Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
        $failCount++
        continue
    }

    if (-not (Test-Path -LiteralPath $outDir)) { New-Item -ItemType Directory -Path $outDir -Force | Out-Null }
    $mdTarget = Join-Path $outDir ($srcFile.BaseName + '.md')
    Copy-Item -LiteralPath $md.FullName -Destination $mdTarget -Force

    # 覆盖重转后清理旧状态文件，确保 .orig 始终对应最新转换原文且后处理不会误跳过
    foreach ($stale in @("$mdTarget.orig", (Join-Path $outDir 'figures.json'), (Join-Path $outDir 'toc.json'))) {
        if (Test-Path -LiteralPath $stale) {
            Remove-Item -LiteralPath $stale -Force -ErrorAction SilentlyContinue
        }
    }

    # 图片
    $imgDirs = Get-ChildItem -LiteralPath $tmpDir -Recurse -Directory -Filter 'images'
    if ($imgDirs) {
        $imgTarget = Join-Path $outDir 'images'
        if (-not (Test-Path -LiteralPath $imgTarget)) { New-Item -ItemType Directory -Path $imgTarget -Force | Out-Null }
        foreach ($d in $imgDirs) {
            Copy-Item -Path (Join-Path $d.FullName '*') -Destination $imgTarget -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
    # 结构化数据（含页码 page_idx，后续定位章节有用）
    $metaDirs = Get-ChildItem -LiteralPath $tmpDir -Recurse -File -Filter '*content_list*.json'
    if ($metaDirs) {
        $metaTarget = Join-Path $outDir 'metadata'
        if (-not (Test-Path -LiteralPath $metaTarget)) { New-Item -ItemType Directory -Path $metaTarget -Force | Out-Null }
        foreach ($m in $metaDirs) { Copy-Item -LiteralPath $m.FullName -Destination $metaTarget -Force }
    }
    Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue

    $kb = [math]::Round((Get-Item -LiteralPath $mdTarget).Length / 1KB, 1)
    Write-Ok "$($srcFile.BaseName).md  ${kb} KB  ->  $outDir"

    # 后处理：图片引用 -> 带图注的文字占位符 + figures.json + toc.json
    if (-not $NoPostProcess) {
        $postPy = Join-Path $PSScriptRoot 'postprocess.py'
        if ((Test-Path -LiteralPath $postPy) -and $pyExe -and (Test-Path -LiteralPath $pyExe)) {
            $prevEap = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            & $pyExe -X utf8 $postPy $outDir --force 2>&1 | ForEach-Object { Write-Host ('     ' + $_) }
            $ErrorActionPreference = $prevEap
        } else {
            Write-Warn2 '跳过图片后处理（缺 postprocess.py 或 python）'
        }
    }
    $okCount++
}

Write-Host ''
Write-Host "完成：成功 $okCount，失败 $failCount，未完成 $($pending.Count)" -ForegroundColor White
if ($failCount -gt 0 -or $pending.Count -gt 0) { exit 2 }
if ($okCount -eq 0) { exit 1 }
exit 0
