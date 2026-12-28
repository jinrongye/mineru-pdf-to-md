#requires -Version 5.1
<#
.SYNOPSIS
    把一本厚书 PDF 拆段 -> 走 convert.ps1 云端转换 -> 合并 Markdown -> 统一后处理。

.DESCRIPTION
    流程：split_pdf.py 拆分 -> convert.ps1 批量并发提交分片（或 -Serial 逐段转换；分段不做后处理）-> merge_md.py 合并 -> postprocess.py 后处理。

.PARAMETER Book
    源图书 PDF 路径。

.PARAMETER OutName
    输出文件名（不含扩展名），同时用于分片目录与最终产物目录命名。

.PARAMETER Chunk
    每段页数，默认 180。

.PARAMETER Model
    vlm（默认）/ pipeline。

.PARAMETER Language
    ch（默认）/ en / auto。

.PARAMETER Ocr
    强制开启 OCR，扫描版图书需要加这个开关。

.PARAMETER Token
    直接传入 Token；不传则依次读取环境变量 MINERU_TOKEN、~\.mineru_token。

.PARAMETER TokenFile
    Token 文件路径，默认 ~\.mineru_token。

.PARAMETER MaxMB
    单片体积上限（MB），默认 195，确保不超过 MinerU 200MB 限制。

.PARAMETER Serial
    切回逐段串行转换模式（默认为整批并发提交）。

.EXAMPLE
    .\convert-book.ps1 "D:\课本\信号与系统.pdf" "信号与系统" -Chunk 180
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Book,
    [Parameter(Mandatory = $true)][string]$OutName,
    [int]$Chunk = 180,
    [ValidateSet('vlm', 'pipeline')][string]$Model = 'vlm',
    [string]$Language = 'ch',
    [switch]$Ocr,
    [string]$Token,
    [string]$TokenFile,
    [int]$MaxMB = 195,
    [switch]$Serial
)

# 注意：Windows PowerShell 5.1 在 Stop 模式下会把原生命令写往 stderr 的警告当成终止错误，
# 因此这里用 Continue，并通过 $LASTEXITCODE 显式判断每一步是否成功。
$ErrorActionPreference = 'Continue'
$toolDir = $PSScriptRoot
$convPs1 = Join-Path $toolDir 'convert.ps1'
$splitPy = Join-Path $toolDir 'split_pdf.py'
$mergePy = Join-Path $toolDir 'merge_md.py'
$postPy  = Join-Path $toolDir 'postprocess.py'

. (Join-Path $toolDir '_common.ps1')

if (-not (Test-Path -LiteralPath $Book)) { throw "图书文件不存在：$Book" }

# 优先 Windows PowerShell（powershell.exe），找不到再回退 pwsh
$psHost = $null
$psCmd = Get-Command powershell.exe -ErrorAction SilentlyContinue
if (-not $psCmd) { $psCmd = Get-Command powershell -ErrorAction SilentlyContinue }
if ($psCmd) { $psHost = $psCmd.Source }
if (-not $psHost) {
    $pwCmd = Get-Command pwsh.exe -ErrorAction SilentlyContinue
    if (-not $pwCmd) { $pwCmd = Get-Command pwsh -ErrorAction SilentlyContinue }
    if ($pwCmd) { $psHost = $pwCmd.Source }
}
if (-not $psHost) { throw '找不到 powershell.exe，也找不到 pwsh，无法调用分段转换脚本。' }

$py = Resolve-MineruPython
if (-not $py) { throw '找不到 Python 3.8+：请设置 MINERU_PYTHON 或将 python 加入 PATH，并安装 pypdf 或 pymupdf。' }

$bookItem = Get-Item -LiteralPath $Book
$workDir = Join-Path $bookItem.DirectoryName ('_split_' + $OutName)

Write-Host ''
Write-Host '[1/4] 拆分' -ForegroundColor Cyan
$out = & $py -X utf8 $splitPy $Book $workDir $Chunk $OutName --max-mb $MaxMB 2>&1
$out | ForEach-Object { Write-Host ('   ' + $_) }
if ($LASTEXITCODE -ne 0) { throw '拆分失败' }
$partLine = ($out | Where-Object { "$_" -like 'PARTFILE=*' } | Select-Object -First 1)
if (-not $partLine) { throw '拆分失败，未拿到分片列表' }
$parts = "$partLine".Substring('PARTFILE='.Length).Split('|')

# 构造透传参数（不打印 Token）
$passArgs = @(
    '-SkipExisting', '-NoPostProcess',
    '-Model', $Model,
    '-Language', $Language
)
if ($Ocr) { $passArgs += '-Ocr' }
if ($Token) { $passArgs += @('-Token', $Token) }
if ($TokenFile) { $passArgs += @('-TokenFile', $TokenFile) }

Write-Host ''
if ($Serial) {
    Write-Host "[2/4] 逐段串行转换（共 $($parts.Count) 段；分段不做后处理，合并后统一做）" -ForegroundColor Cyan
    $convFail = 0
    foreach ($p in $parts) {
        Write-Host ('  -> ' + (Split-Path $p -Leaf)) -ForegroundColor Yellow
        $invokeArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $convPs1, '-Path', $p) + $passArgs
        & $psHost @invokeArgs 2>&1 | ForEach-Object { Write-Host ('     ' + $_) }
        if ($LASTEXITCODE -ne 0) {
            Write-Host ("     [!] 本段转换未完全成功（退出码 $LASTEXITCODE）") -ForegroundColor Yellow
            $convFail++
        }
    }
    if ($convFail -gt 0) { throw "有 $convFail 段转换失败。已成功的段会保留，重跑本脚本时自动跳过，只补转失败的段。" }
} else {
    Write-Host "[2/4] 整批并发转换（共 $($parts.Count) 段；分段不做后处理，合并后统一做）" -ForegroundColor Cyan
    $invokeArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $convPs1, '-Path', $workDir) + $passArgs
    & $psHost @invokeArgs 2>&1 | ForEach-Object { Write-Host ('     ' + $_) }
    if ($LASTEXITCODE -ne 0) {
        throw "批量转换未完全成功（退出码 $LASTEXITCODE）。已成功的段会保留，重跑本脚本时自动跳过，或用 fetch-missing.ps1 续取。"
    }
}

Write-Host ''
Write-Host '[3/4] 合并（走 Python，避免 PowerShell 按 GBK 解码损坏中文；同时合并 metadata 恢复全书页码）' -ForegroundColor Cyan
$finalDir = Join-Path $bookItem.DirectoryName ($OutName + '_md')
& $py -X utf8 $mergePy $workDir $finalDir $OutName 2>&1 | ForEach-Object { Write-Host ('   ' + $_) }
if ($LASTEXITCODE -ne 0) { throw '合并失败' }

Write-Host ''
Write-Host '[4/4] 后处理（图片占位符 / figures.json / toc.json / 表格转 Markdown）' -ForegroundColor Cyan
if (Test-Path -LiteralPath $postPy) {
    & $py -X utf8 $postPy $finalDir --force 2>&1 | ForEach-Object { Write-Host ('   ' + $_) }
    if ($LASTEXITCODE -ne 0) { throw '后处理失败' }
} else {
    Write-Host '   [!] 缺少 postprocess.py，已跳过' -ForegroundColor Yellow
}

$finalMd = Join-Path $finalDir ($OutName + '.md')
$kb = [math]::Round((Get-Item -LiteralPath $finalMd).Length / 1KB, 1)
Write-Host ''
Write-Host ("[DONE] {0}  {1} KB" -f $finalMd, $kb) -ForegroundColor Green
