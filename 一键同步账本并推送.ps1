# 一键同步加密账本并推送到 GitHub (01_量化部 方案A)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectDir

$GhUser = "dafegeng"
$RepoName = "quant-grid-pwa"
$Scheme = "https"
$GhHost = "github.com"
$RemoteUrl = "{0}://{1}/{2}/{3}.git" -f $Scheme, $GhHost, $GhUser, $RepoName
$PagesUrl = "{0}://{1}.github.io/{2}/" -f $Scheme, $GhUser, $RepoName

Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "  01_量化部 加密雷达 PWA — 同步账本并推送到 GitHub" -ForegroundColor Cyan
Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "项目目录: $ProjectDir"
Write-Host "目标仓库: $GhUser/$RepoName"
Write-Host ""

# 1. 检测 Python
$PythonExe = $null
foreach ($cand in @("python", "py", "D:\python.exe")) {
    try {
        $ver = & $cand --version 2>&1
        if ($LASTEXITCODE -eq 0) {
            $PythonExe = $cand
            Write-Host "[OK] Python: $ver ($cand)" -ForegroundColor Green
            break
        }
    } catch {}
}
if (-not $PythonExe) {
    Write-Host "[ERR] 未找到 Python，请确认 Python 已加入 PATH。" -ForegroundColor Red
    exit 1
}

# 2. 获取加密口令（不落盘、不回显）
$Pass = $env:QUANT_PASSPHRASE
if ([string]::IsNullOrWhiteSpace($Pass)) {
    $SecPass = Read-Host "请输入量化雷达加密口令 (与 GitHub Secrets 中的 QUANT_PASSPHRASE 一致)" -AsSecureString
    $Bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($SecPass)
    try {
        $Pass = [System.Runtime.InteropServices.Marshal]::PtrToStringAuto($Bstr)
    } finally {
        [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($Bstr)
    }
}
if ([string]::IsNullOrWhiteSpace($Pass)) {
    Write-Host "[ERR] 口令不能为空。" -ForegroundColor Red
    exit 1
}

# 3. 加密同步最新账本 (仅读取 daily_state.json，绝不修改原文件，且自动剥离 000783)
Write-Host ""
Write-Host "[1/3] 正在加密本地账本 -> data\ledger.enc.json ..." -ForegroundColor Yellow
$env:QUANT_PASSPHRASE = $Pass
try {
    & $PythonExe (Join-Path $ProjectDir "scripts\sync_encrypt_ledger.py")
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERR] 账本加密失败 (exit=$LASTEXITCODE)。" -ForegroundColor Red
        exit $LASTEXITCODE
    }
} finally {
    Remove-Item Env:\QUANT_PASSPHRASE -ErrorAction SilentlyContinue
    $Pass = $null
}

# 4. 初始化 Git 仓库与远程地址
Write-Host ""
Write-Host "[2/3] 检查 Git 仓库与远程配置..." -ForegroundColor Yellow
if (-not (Test-Path (Join-Path $ProjectDir ".git"))) {
    git init -b main
}
$ExistingRemote = git remote get-url origin 2>$null
if ([string]::IsNullOrWhiteSpace($ExistingRemote)) {
    git remote add origin $RemoteUrl
} elseif ($ExistingRemote -ne $RemoteUrl) {
    git remote set-url origin $RemoteUrl
}

# 5. 安全自检：禁止任何明文账本被跟踪
$StagedCheck = git status --short
if ($StagedCheck -match "daily_state\.json" -or $StagedCheck -match "ledger_plain") {
    Write-Host "[ERR] 检测到明文账本文件，已中止推送！" -ForegroundColor Red
    exit 2
}

# 6. 提交并推送
Write-Host ""
Write-Host "[3/3] 提交加密账本并推送到 GitHub (main)..." -ForegroundColor Yellow
git add -A
$DiffStat = git diff --cached --stat
if (-not [string]::IsNullOrWhiteSpace($DiffStat)) {
    $Stamp = Get-Date -Format "yyyy-MM-dd HH:mm"
    git commit -m "chore: sync encrypted quant ledger ($Stamp)"
} else {
    Write-Host "[INFO] 加密账本无变更，跳过 commit。" -ForegroundColor DarkGray
}

git branch -M main
git push -u origin main
if ($LASTEXITCODE -ne 0) {
    Write-Host ""
    Write-Host "[ERR] 推送失败。请确认：" -ForegroundColor Red
    Write-Host "  1) 已在 GitHub 创建空仓库 $GhUser/$RepoName (Public)"
    Write-Host "  2) 本机 Git 凭据已登录 $GhUser"
    exit $LASTEXITCODE
}

Write-Host ""
Write-Host "==================================================" -ForegroundColor Green
Write-Host "  推送成功！GitHub Actions 将在约 1-2 分钟内自动更新雷达" -ForegroundColor Green
Write-Host "  手机访问地址: $PagesUrl" -ForegroundColor Green
Write-Host "==================================================" -ForegroundColor Green
