#requires -Version 5.1
<#
.SYNOPSIS
    一键安装 mineru-pdf-to-md Skill 到 Antigravity / WorkBuddy / 豆包（Doubao）/ DeepSeek（dsh）或自定义目录。

.PARAMETER Target
    安装目标：antigravity | workbuddy | doubao | deepseek | dsh | all | custom

.PARAMETER Path
    当 -Target custom 时必填，指定目标 skill 完整安装路径（例如 D:\skills\mineru-pdf-to-md）。

.EXAMPLE
    .\install.ps1 -Target all

.EXAMPLE
    .\install.ps1 -Target doubao

.EXAMPLE
    .\install.ps1 -Target custom -Path "D:\my-skills\mineru-pdf-to-md"
#>
[CmdletBinding()]
param(
    [ValidateSet('antigravity', 'workbuddy', 'doubao', 'deepseek', 'dsh', 'all', 'custom')]
    [string]$Target = 'all',
    [string]$Path
)

$ErrorActionPreference = 'Stop'
$SkillName = 'mineru-pdf-to-md'
$SourceRoot = $PSScriptRoot

$TargetMap = [ordered]@{
    antigravity = Join-Path $env:USERPROFILE ".gemini\config\skills\$SkillName"
    workbuddy   = Join-Path $env:USERPROFILE ".workbuddy\skills\$SkillName"
    doubao      = Join-Path $env:LOCALAPPDATA "Doubao\User Data\Default\.doubao\agent_mode\workspace\.user_skills\$SkillName"
    deepseek    = Join-Path $env:USERPROFILE ".dsh\skills\$SkillName"
}

$Targets = @()
switch ($Target) {
    'all' {
        foreach ($k in $TargetMap.Keys) {
            $Targets += [pscustomobject]@{ Name = $k; Dest = $TargetMap[$k] }
        }
    }
    'dsh' {
        $Targets += [pscustomobject]@{ Name = 'deepseek(dsh)'; Dest = $TargetMap['deepseek'] }
    }
    'custom' {
        if ([string]::IsNullOrWhiteSpace($Path)) {
            throw '使用 -Target custom 时必须提供 -Path 参数。'
        }
        $Targets += [pscustomobject]@{ Name = 'custom'; Dest = $Path }
    }
    default {
        $Targets += [pscustomobject]@{ Name = $Target; Dest = $TargetMap[$Target] }
    }
}

$ItemsToCopy = @('SKILL.md', 'references', 'scripts', 'README.md', 'LICENSE')

foreach ($t in $Targets) {
    $dest = $t.Dest
    Write-Host "安装到 [$($t.Name)] -> $dest" -ForegroundColor Cyan
    if (-not (Test-Path -LiteralPath $dest)) {
        New-Item -ItemType Directory -Path $dest -Force | Out-Null
    }
    foreach ($item in $ItemsToCopy) {
        $srcItem = Join-Path $SourceRoot $item
        if (Test-Path -LiteralPath $srcItem) {
            Copy-Item -LiteralPath $srcItem -Destination $dest -Recurse -Force
        }
    }
    Write-Host "  [OK] 安装完成" -ForegroundColor Green
}

Write-Host ''
Write-Host '下一步：' -ForegroundColor White
$tokPath = Join-Path $env:USERPROFILE '.mineru_token'
if (Test-Path -LiteralPath $tokPath) {
    Write-Host "  [OK] 检测到 $tokPath 已存在" -ForegroundColor Green
} else {
    Write-Host "  [!] 未检测到 $tokPath，请前往 https://mineru.net/apiManage/token 申请 Token 并保存到该文件（或设置环境变量 MINERU_TOKEN）" -ForegroundColor Yellow
}
Write-Host '  [!] 若需处理超过 200 页大书，请确认已安装 pypdf 或 pymupdf：python -m pip install pypdf' -ForegroundColor DarkGray
