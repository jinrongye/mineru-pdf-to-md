#requires -Version 5.1
<#
.SYNOPSIS
    mineru-pdf-to-md 公共辅助函数库（由其他 .ps1 脚本 dot-source 引入）。
#>

function Resolve-MineruPython {
    $candidates = @()
    if ($env:MINERU_PYTHON) {
        $candidates += $env:MINERU_PYTHON
    }

    # 优先当前激活的虚拟环境与 PATH 中的 python（跳过 Microsoft Store 空壳）
    $pyCmds = @(Get-Command python -CommandType Application -All -ErrorAction SilentlyContinue)
    foreach ($cmd in $pyCmds) {
        $src = $cmd.Source
        if ($src -and ($src -notlike '*\WindowsApps\python.exe')) {
            $candidates += $src
        }
    }

    # 常见独立 Python 安装目录（Python314..Python310）
    $localPyRoot = Join-Path $env:LOCALAPPDATA 'Programs\Python'
    foreach ($ver in @('Python315', 'Python314', 'Python313', 'Python312', 'Python311', 'Python310')) {
        $candidates += (Join-Path $localPyRoot "$ver\python.exe")
    }

    # 常见 Conda 发行版
    foreach ($conda in @('miniconda3', 'miniforge3', 'anaconda3')) {
        $candidates += (Join-Path $env:USERPROFILE "$conda\python.exe")
    }

    foreach ($cand in $candidates) {
        if ($cand -and ($cand -notlike '*\WindowsApps\python.exe') -and (Test-Path -LiteralPath $cand -PathType Leaf)) {
            return $cand
        }
    }
    return $null
}

function Get-MineruToken {
    [CmdletBinding()]
    param(
        [string]$Token,
        [string]$TokenFile = (Join-Path $env:USERPROFILE '.mineru_token')
    )
    if ($Token) {
        $cleaned = $Token.Trim().TrimStart([char]0xFEFF).Trim()
        if ($cleaned) { return $cleaned }
    }
    if ($env:MINERU_TOKEN) {
        $cleaned = $env:MINERU_TOKEN.Trim().TrimStart([char]0xFEFF).Trim()
        if ($cleaned) { return $cleaned }
    }
    if ($TokenFile -and (Test-Path -LiteralPath $TokenFile -PathType Leaf)) {
        $raw = [IO.File]::ReadAllText($TokenFile, [Text.Encoding]::UTF8)
        $cleaned = $raw.Trim().TrimStart([char]0xFEFF).Trim()
        if ($cleaned) { return $cleaned }
    }
    return $null
}

function Test-MineruExcludedRelativeDir {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$BaseDir,
        [Parameter(Mandatory = $true)][string]$FilePath
    )
    $baseFull = [IO.Path]::GetFullPath($BaseDir).TrimEnd('\', '/')
    $parentFull = [IO.Path]::GetFullPath([IO.Path]::GetDirectoryName($FilePath)).TrimEnd('\', '/')

    if ([string]::Equals($parentFull, $baseFull, [StringComparison]::OrdinalIgnoreCase)) {
        return $false
    }

    $prefix = $baseFull + [IO.Path]::DirectorySeparatorChar
    if ($parentFull.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
        $rel = $parentFull.Substring($prefix.Length)
    } else {
        $rel = $parentFull
    }

    if ([string]::IsNullOrEmpty($rel)) { return $false }
    $segments = $rel -split '[\\/]+'
    foreach ($seg in $segments) {
        if ($seg -like '*_md' -or $seg -like '_split_*') {
            return $true
        }
    }
    return $false
}

function Invoke-MineruDownloadWithRetry {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$Uri,
        [Parameter(Mandatory = $true)][string]$OutFile,
        [int]$MaxRetries = 3,
        [int]$TimeoutMinutes = 30
    )
    $ProgressPreference = 'SilentlyContinue'

    if ([string]::IsNullOrWhiteSpace($Uri) -or -not $Uri.StartsWith('https://', [StringComparison]::OrdinalIgnoreCase)) {
        throw "下载链接缺失或非 https://：$Uri"
    }

    Add-Type -AssemblyName System.Net.Http
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}

    $outParent = [IO.Path]::GetDirectoryName($OutFile)
    if ($outParent -and -not (Test-Path -LiteralPath $outParent)) {
        New-Item -ItemType Directory -Path $outParent -Force | Out-Null
    }

    $lastErr = ''
    for ($attempt = 1; $attempt -le $MaxRetries; $attempt++) {
        $client = $null
        $resp = $null
        $srcStream = $null
        $dstStream = $null
        try {
            $client = New-Object System.Net.Http.HttpClient
            $client.Timeout = [TimeSpan]::FromMinutes($TimeoutMinutes)
            $resp = $client.GetAsync($Uri, [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead).GetAwaiter().GetResult()
            if (-not $resp.IsSuccessStatusCode) {
                throw "HTTP $([int]$resp.StatusCode) $($resp.ReasonPhrase)"
            }
            $srcStream = $resp.Content.ReadAsStreamAsync().GetAwaiter().GetResult()
            $dstStream = [IO.File]::Open($OutFile, [IO.FileMode]::Create, [IO.FileAccess]::Write, [IO.FileShare]::None)
            $srcStream.CopyTo($dstStream)
            $dstStream.Flush()
            return
        } catch {
            $lastErr = $_.Exception.Message
            if ($dstStream) { $dstStream.Dispose(); $dstStream = $null }
            if (Test-Path -LiteralPath $OutFile) {
                Remove-Item -LiteralPath $OutFile -Force -ErrorAction SilentlyContinue
            }
            if ($attempt -lt $MaxRetries) {
                $waitSec = [int](2 * [math]::Pow(2, $attempt - 1))
                Write-Host "  [!] 下载中断（$lastErr），第 $attempt 次失败，${waitSec}s 后重试..." -ForegroundColor Yellow
                Start-Sleep -Seconds $waitSec
            }
        } finally {
            if ($dstStream) { $dstStream.Dispose() }
            if ($srcStream) { $srcStream.Dispose() }
            if ($resp) { $resp.Dispose() }
            if ($client) { $client.Dispose() }
        }
    }
    throw "下载失败（已重试 $MaxRetries 次）：$lastErr"
}

function Save-MineruBatchManifest {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$BatchId,
        [Parameter(Mandatory = $true)][array]$Files,
        [bool]$NoPostProcess = $false,
        [string]$ManifestDir = (Join-Path $env:TEMP 'mineru_batches')
    )
    if ($BatchId -match '[\\/:*?"<>|]') {
        throw "非法的 batch_id 字符：$BatchId"
    }
    $defaultDir = Join-Path $env:TEMP 'mineru_batches'
    if (-not (Test-Path -LiteralPath $ManifestDir)) {
        New-Item -ItemType Directory -Path $ManifestDir -Force | Out-Null
    }
    $normFiles = @()
    foreach ($f in $Files) {
        $normFiles += [ordered]@{
            data_id     = [string]$f.data_id
            file_name   = [string]$f.file_name
            source_path = [string]$f.source_path
            out_dir     = [string]$f.out_dir
        }
    }
    $manifest = [ordered]@{
        batch_id       = $BatchId
        created_at     = (Get-Date).ToString('yyyy-MM-ddTHH:mm:ss')
        no_postprocess = [bool]$NoPostProcess
        files          = $normFiles
    }
    $json = $manifest | ConvertTo-Json -Depth 6
    $path = Join-Path $ManifestDir "$BatchId.json"
    [IO.File]::WriteAllText($path, $json, (New-Object System.Text.UTF8Encoding($false)))

    if ([string]::Equals([IO.Path]::GetFullPath($ManifestDir).TrimEnd('\', '/'),
        [IO.Path]::GetFullPath($defaultDir).TrimEnd('\', '/'),
        [StringComparison]::OrdinalIgnoreCase)) {
        $batchLog = Join-Path $env:TEMP 'mineru_last_batch.txt'
        try {
            [IO.File]::WriteAllText($batchLog, $BatchId, [Text.Encoding]::ASCII)
        } catch {}
    }
    return $path
}

function Load-MineruBatchManifest {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$BatchId,
        [string]$ManifestDir = (Join-Path $env:TEMP 'mineru_batches')
    )
    if ([string]::IsNullOrWhiteSpace($BatchId) -or $BatchId -match '[\\/:*?"<>|]') {
        return $null
    }
    $path = Join-Path $ManifestDir "$BatchId.json"
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        return $null
    }
    try {
        $raw = [IO.File]::ReadAllText($path, [Text.Encoding]::UTF8)
        return ($raw | ConvertFrom-Json)
    } catch {
        return $null
    }
}
