# Sync encrypted quant ledger and push to GitHub (Plan A)
$ErrorActionPreference = "Continue"

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectDir

$GhUser = "dafegeng"
$RepoName = "quant-grid-pwa"
$Scheme = "https"
$GhHost = "github.com"
$RemoteUrl = "{0}://{1}@{2}/{1}/{3}.git" -f $Scheme, $GhUser, $GhHost, $RepoName
$PagesUrl = "{0}://{1}.github.io/{2}/" -f $Scheme, $GhUser, $RepoName

Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "  Quant Daily PWA - Encrypt Ledger & Push to GitHub" -ForegroundColor Cyan
Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "Dir : $ProjectDir"
Write-Host "Repo: $GhUser/$RepoName"
Write-Host ""

# 1. Find Python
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
    Write-Host "[ERR] Python not found in PATH." -ForegroundColor Red
    exit 1
}

# 2. Prompt passphrase (hidden, never saved to disk)
$Pass = $env:QUANT_PASSPHRASE
if ([string]::IsNullOrWhiteSpace($Pass)) {
    Write-Host "Enter QUANT_PASSPHRASE (same as GitHub Secret; input is hidden):" -ForegroundColor Yellow
    $SecPass = Read-Host "Passphrase" -AsSecureString
    $Bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($SecPass)
    try {
        $Pass = [System.Runtime.InteropServices.Marshal]::PtrToStringAuto($Bstr)
    } finally {
        [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($Bstr)
    }
}
if ([string]::IsNullOrWhiteSpace($Pass)) {
    Write-Host "[ERR] Passphrase cannot be empty." -ForegroundColor Red
    exit 1
}

# 3. Encrypt local daily_state.json -> data\ledger.enc.json (read-only on source)
Write-Host ""
Write-Host "[1/3] Encrypting local ledger -> data\ledger.enc.json ..." -ForegroundColor Yellow
$env:QUANT_PASSPHRASE = $Pass
try {
    & $PythonExe (Join-Path $ProjectDir "scripts\sync_encrypt_ledger.py")
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERR] Encryption failed (exit=$LASTEXITCODE)." -ForegroundColor Red
        Write-Host "Hint: If cryptography is missing, run: $PythonExe -m pip install cryptography" -ForegroundColor Yellow
        exit $LASTEXITCODE
    }
} finally {
    Remove-Item Env:\QUANT_PASSPHRASE -ErrorAction SilentlyContinue
    $Pass = $null
}

# 4. Init git & remote
Write-Host ""
Write-Host "[2/3] Checking Git repo and remote..." -ForegroundColor Yellow
if (-not (Test-Path (Join-Path $ProjectDir ".git"))) {
    git init -b main
}
# Isolate credential per repo path so gengzexin4604-dev (daily-intel-pwa) is untouched
git config credential.useHttpPath true
$Remotes = @(git remote)
if ($Remotes -contains "origin") {
    $ExistingRemote = git remote get-url origin
    if ($ExistingRemote -ne $RemoteUrl) {
        git remote set-url origin $RemoteUrl
    }
} else {
    git remote add origin $RemoteUrl
}

# 5. Safety check: block plaintext ledger
$StagedCheck = git status --short
if ($StagedCheck -match "daily_state\.json" -or $StagedCheck -match "ledger_plain") {
    Write-Host "[ERR] Plaintext ledger detected! Aborting push." -ForegroundColor Red
    exit 2
}

# 6. Ensure repo-local git author identity (privacy-safe GitHub noreply email)
$CurName = git config user.name
if ([string]::IsNullOrWhiteSpace($CurName)) {
    git config user.name $GhUser
}
$CurEmail = git config user.email
if ([string]::IsNullOrWhiteSpace($CurEmail)) {
    git config user.email "$GhUser@users.noreply.github.com"
}

# 7. Commit & push
Write-Host ""
Write-Host "[3/3] Committing and pushing to GitHub (main)..." -ForegroundColor Yellow
git add -A
$DiffStat = git diff --cached --stat
if (-not [string]::IsNullOrWhiteSpace($DiffStat)) {
    $Stamp = Get-Date -Format "yyyy-MM-dd HH:mm"
    git commit -m "chore: sync encrypted quant ledger ($Stamp)"
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERR] git commit failed (exit=$LASTEXITCODE)." -ForegroundColor Red
        exit $LASTEXITCODE
    }
} else {
    Write-Host "[INFO] No changes to commit." -ForegroundColor DarkGray
}

git branch -M main
git push -u origin main
if ($LASTEXITCODE -ne 0) {
    Write-Host ""
    Write-Host "[ERR] git push failed (exit=$LASTEXITCODE)." -ForegroundColor Red
    Write-Host "Check that repo $GhUser/$RepoName exists and Git is logged in as $GhUser." -ForegroundColor Yellow
    exit $LASTEXITCODE
}

Write-Host ""
Write-Host "==================================================" -ForegroundColor Green
Write-Host "  PUSH SUCCESS! GitHub Actions will build in ~1-2 min." -ForegroundColor Green
Write-Host "  PWA URL: $PagesUrl" -ForegroundColor Green
Write-Host "==================================================" -ForegroundColor Green
