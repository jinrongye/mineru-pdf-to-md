#requires -Version 5.1
<#
.SYNOPSIS
    按 batch_id 回补 MinerU 云端尚未下载 / 下载失败的结果。

.DESCRIPTION
    查询批次结果，把 state=done 的 ZIP 流式下载解压到对应 <文件名>_md 目录。
    优先读取 %TEMP%\mineru_batches\<batch_id>.json 批次清单精准还原到原目录；
    无清单时按 -SourceDir 递归查找同名源文件位置，找不到再落到 -SourceDir 根目录。

.PARAMETER BatchId
    MinerU 批次号（batch_id）。

.PARAMETER SourceDir
    可选。当缺少批次清单或清单未命中时，用于查找源文件或作为产物根目录。

.PARAMETER NoPostProcess
    跳过 postprocess.py 后处理；未显式指定且命中批次清单时，继承原批次的 no_postprocess 设置。

.PARAMETER SkipExisting
    跳过已经存在目标 Markdown 文件的条目。

.PARAMETER Token
    直接传入 Token；不传则依次读取环境变量 MINERU_TOKEN、~\.mineru_token。

.PARAMETER TokenFile
    Token 文件路径，默认 ~\.mineru_token。

.EXAMPLE
    .\fetch-missing.ps1 -BatchId 1234567890abcdef

.EXAMPLE
    .\fetch-missing.ps1 -BatchId 1234567890abcdef -SourceDir "D:\课本"
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$BatchId,
    [string]$SourceDir,
    [switch]$NoPostProcess,
    [switch]$SkipExisting,
    [string]$Token,
    [string]$TokenFile = (Join-Path $env:USERPROFILE '.mineru_token')
)

$ErrorActionPreference = 'Continue'
$thisDir = $PSScriptRoot
. (Join-Path $thisDir '_common.ps1')

$pyExe = Resolve-MineruPython
if (-not $pyExe) {
    Write-Host '找不到可用的 Python（MINERU_PYTHON / PATH / 常见安装目录均未命中），图片后处理将跳过。' -ForegroundColor Yellow
    Write-Host '  可设置环境变量 MINERU_PYTHON 指向 python.exe，或将 python 加入 PATH。' -ForegroundColor DarkGray
}

# ---------- 1. 取 Token（去 BOM、去空白；不回显、不写入日志） ----------
$resolvedToken = Get-MineruToken -Token $Token -TokenFile $TokenFile
if (-not $resolvedToken) {
    Write-Host '找不到 MinerU Token（参数 -Token / 环境变量 MINERU_TOKEN / ~\.mineru_token）' -ForegroundColor Red
    exit 1
}
$h = @{ Authorization = "Bearer $resolvedToken" }

# ---------- 2. 加载批次清单 ----------
$manifest = Load-MineruBatchManifest -BatchId $BatchId
if ($manifest) {
    Write-Host "已加载批次清单：$BatchId（共 $(@($manifest.files).Count) 条记录）" -ForegroundColor DarkGray
} elseif ([string]::IsNullOrWhiteSpace($SourceDir)) {
    Write-Host "未找到批次清单（%TEMP%\\mineru_batches\\$BatchId.json），请补充 -SourceDir 参数。" -ForegroundColor Red
    exit 1
}

$effectiveNoPost = $false
if ($PSBoundParameters.ContainsKey('NoPostProcess')) {
    $effectiveNoPost = [bool]$NoPostProcess
} elseif ($manifest -and ($null -ne $manifest.no_postprocess)) {
    $effectiveNoPost = [bool]$manifest.no_postprocess
}

try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}

$r = Invoke-RestMethod -Uri "https://mineru.net/api/v4/extract-results/batch/$BatchId" -Headers $h -TimeoutSec 60
$done = @($r.data.extract_result | Where-Object { $_.state -eq 'done' })
$notDone = @($r.data.extract_result | Where-Object { $_.state -ne 'done' })
Write-Host "云端状态：done $($done.Count) / 共 $($r.data.extract_result.Count)" -ForegroundColor Cyan
if ($notDone.Count -gt 0) {
    Write-Host " 未完成：$($notDone.file_name -join ', ')" -ForegroundColor Yellow
}
if ($done.Count -eq 0) { Write-Host '没有可下载的结果'; exit 1 }

function Resolve-OutTarget {
    param(
        $ResultItem,
        $Manifest,
        [string]$FallbackSourceDir
    )
    $name = [string]$ResultItem.file_name
    $base = [IO.Path]::GetFileNameWithoutExtension($name)

    # 1. 优先查批次清单（data_id -> file_name）
    if ($Manifest -and $Manifest.files) {
        $entry = $null
        if ($ResultItem.data_id) {
            $entry = @($Manifest.files) | Where-Object { $_.data_id -eq $ResultItem.data_id } | Select-Object -First 1
        }
        if (-not $entry -and $name) {
            $entry = @($Manifest.files) | Where-Object {
                [string]::Equals([string]$_.file_name, $name, [StringComparison]::OrdinalIgnoreCase)
            } | Select-Object -First 1
        }
        if ($entry -and $entry.out_dir) {
            $entryBase = if ($entry.file_name) { [IO.Path]::GetFileNameWithoutExtension([string]$entry.file_name) } else { $base }
            return [pscustomobject]@{
                BaseName = $entryBase
                OutDir   = [string]$entry.out_dir
                MdPath   = (Join-Path ([string]$entry.out_dir) ($entryBase + '.md'))
            }
        }
    }

    # 2. 无清单命中时，在 SourceDir 下递归找同名源文件（排除 *_md / _split_*）
    if (-not [string]::IsNullOrWhiteSpace($FallbackSourceDir)) {
        if (Test-Path -LiteralPath $FallbackSourceDir -PathType Container) {
            $found = Get-ChildItem -LiteralPath $FallbackSourceDir -Recurse -File |
                Where-Object { [string]::Equals($_.Name, $name, [StringComparison]::OrdinalIgnoreCase) } |
                Where-Object { -not (Test-MineruExcludedRelativeDir -BaseDir $FallbackSourceDir -FilePath $_.FullName) } |
                Select-Object -First 1
            if ($found) {
                $od = Join-Path $found.DirectoryName ($found.BaseName + '_md')
                return [pscustomobject]@{
                    BaseName = $found.BaseName
                    OutDir   = $od
                    MdPath   = (Join-Path $od ($found.BaseName + '.md'))
                }
            }
        }
        # 3. 找不到源文件则回落 SourceDir 根目录
        $odRoot = Join-Path $FallbackSourceDir ($base + '_md')
        return [pscustomobject]@{
            BaseName = $base
            OutDir   = $odRoot
            MdPath   = (Join-Path $odRoot ($base + '.md'))
        }
    }
    return $null
}

$ok = 0; $fail = 0; $skipped = 0
foreach ($item in $done) {
    $name = [string]$item.file_name
    if ([string]::IsNullOrWhiteSpace($item.full_zip_url) -or -not $item.full_zip_url.StartsWith('https://', [StringComparison]::OrdinalIgnoreCase)) {
        Write-Host ("  [x] {0}  下载链接缺失或非 https://，已跳过" -f $name) -ForegroundColor Red
        $fail++
        continue
    }

    $tgt = Resolve-OutTarget -ResultItem $item -Manifest $manifest -FallbackSourceDir $SourceDir
    if (-not $tgt) {
        Write-Host ("  [x] {0}  无法定位输出目录（清单未命中且未指定 -SourceDir）" -f $name) -ForegroundColor Red
        $fail++
        continue
    }

    $base = $tgt.BaseName
    $outDir = $tgt.OutDir
    $target = $tgt.MdPath

    if ($SkipExisting -and (Test-Path -LiteralPath $target -PathType Leaf)) {
        Write-Host ("  [SKIP] {0}  已存在：{1}" -f ($base + '.md'), $target) -ForegroundColor DarkGray
        $skipped++
        continue
    }

    $tmp = Join-Path $env:TEMP ('mru_' + [guid]::NewGuid().ToString('N'))
    try {
        New-Item -ItemType Directory -Path $tmp -Force | Out-Null
        $zip = Join-Path $tmp 'r.zip'
        Invoke-MineruDownloadWithRetry -Uri $item.full_zip_url -OutFile $zip -MaxRetries 3 -TimeoutMinutes 10
        Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force

        $md = Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter '*.md' |
            Sort-Object Length -Descending | Select-Object -First 1
        if (-not $md) { throw '压缩包里没有 md' }
        if (-not (Test-Path -LiteralPath $outDir)) { New-Item -ItemType Directory -Path $outDir -Force | Out-Null }
        Copy-Item -LiteralPath $md.FullName -Destination $target -Force

        # 覆盖写入后清理旧状态文件，确保后续后处理不会跳过或沿用旧 .orig
        foreach ($stale in @("$target.orig", (Join-Path $outDir 'figures.json'), (Join-Path $outDir 'toc.json'))) {
            if (Test-Path -LiteralPath $stale) {
                Remove-Item -LiteralPath $stale -Force -ErrorAction SilentlyContinue
            }
        }

        $imgDirs = Get-ChildItem -LiteralPath $tmp -Recurse -Directory -Filter 'images'
        if ($imgDirs) {
            $imgDst = Join-Path $outDir 'images'
            if (-not (Test-Path -LiteralPath $imgDst)) { New-Item -ItemType Directory -Path $imgDst -Force | Out-Null }
            foreach ($d in $imgDirs) {
                Copy-Item -Path (Join-Path $d.FullName '*') -Destination $imgDst -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
        $meta = Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter '*content_list*.json'
        if ($meta) {
            $metaDst = Join-Path $outDir 'metadata'
            if (-not (Test-Path -LiteralPath $metaDst)) { New-Item -ItemType Directory -Path $metaDst -Force | Out-Null }
            $meta | Copy-Item -Destination $metaDst -Force
        }
        $kb = [math]::Round((Get-Item -LiteralPath $target).Length / 1KB, 1)
        Write-Host ("  [OK] {0}  {1} KB  ->  {2}" -f ($base + '.md'), $kb, $outDir) -ForegroundColor Green

        if (-not $effectiveNoPost) {
            $postPy = Join-Path $thisDir 'postprocess.py'
            if ($pyExe -and (Test-Path -LiteralPath $postPy)) {
                & $pyExe -X utf8 $postPy $outDir --force 2>&1 | ForEach-Object { Write-Host ('       ' + $_) }
            } else {
                Write-Host '       [!] 跳过图片后处理（缺 python 或 postprocess.py）' -ForegroundColor Yellow
            }
        }
        $ok++
    } catch {
        Write-Host ("  [x] {0}  {1}" -f $name, $_.Exception.Message) -ForegroundColor Red
        $fail++
    } finally {
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}
Write-Host "`n完成：成功 $ok，跳过 $skipped，失败 $fail" -ForegroundColor White
if ($fail -gt 0) { exit 2 }
exit 0
