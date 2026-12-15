# =====================================================================
#  first_run.ps1 - Uncle Jay Knows first run
#
#  1. Checks Python (3.12+), finds or creates the venv, activates it
#  2. Installs / updates requirements (only when pyproject.toml changed)
#  3. Checks the spaCy model and .env
#  4. Then: guided setup (setup_rest.py) or the step-by-step commands
#
#  Run from anywhere (dot + space keeps the venv active afterwards):
#      . "P:\TrenD-BoT - Copy\first_run.ps1"
# =====================================================================

$ErrorActionPreference = "Continue"
$Root = $PSScriptRoot
Set-Location $Root

$steps = @("Python", "Virtual environment", "Requirements", "spaCy model", ".env")
$i = 0
function Step($name) {
    $script:i++
    Write-Progress -Activity "Uncle Jay Knows first run" -Status "[$script:i/$($steps.Count)] $name" `
        -PercentComplete ($script:i / $steps.Count * 100)
    Write-Host "`n== $name ==" -ForegroundColor Cyan
}
function Ok($msg)   { Write-Host "  OK  $msg" -ForegroundColor Green }
function Info($msg) { Write-Host "  ..  $msg" -ForegroundColor Gray }
function Fail($msg) { Write-Progress -Activity "Uncle Jay Knows first run" -Completed; Write-Host "  !!  $msg" -ForegroundColor Red; return }

# ---------- 1. Python ----------
Step "Python"
$venvDir = @("venv", ".venv") | Where-Object { Test-Path (Join-Path $Root "$_\Scripts\Activate.ps1") } | Select-Object -First 1
if (-not $venvDir) {
    $py = $null
    foreach ($cand in @("py -3.13", "py -3.12", "python")) {
        $exe, $arg = $cand -split " ", 2
        if (Get-Command $exe -ErrorAction SilentlyContinue) {
            $v = & $exe $arg -c "import sys;print('%d.%d' % sys.version_info[:2])" 2>$null
            if ($v -and [version]$v -ge [version]"3.12") { $py = $cand; break }
        }
    }
    if (-not $py) { Fail "Python 3.12 or newer not found. Install it from python.org, then run this again."; return }
    Ok "Using $py ($v)"
} else {
    Ok "Existing environment found: $venvDir"
}

# ---------- 2. Virtual environment ----------
Step "Virtual environment"
if (-not $venvDir) {
    $venvDir = ".venv"
    Info "Creating $venvDir ..."
    $exe, $arg = $py -split " ", 2
    & $exe $arg -m venv $venvDir
}
& (Join-Path $Root "$venvDir\Scripts\Activate.ps1")
$pyver = python -c "import sys;print('%d.%d' % sys.version_info[:2])"
if ([version]$pyver -lt [version]"3.12") { Fail "$venvDir uses Python $pyver; 3.12+ needed. Delete $venvDir and run again."; return }
Ok "Active: $venvDir (Python $pyver)"

# ---------- 3. Requirements ----------
Step "Requirements"
$marker = Join-Path $Root "$venvDir\.installed_hash"
$hash = (Get-FileHash (Join-Path $Root "pyproject.toml")).Hash
$trendExe = Join-Path $Root "$venvDir\Scripts\trend.exe"
if ((Test-Path $trendExe) -and (Test-Path $marker) -and ((Get-Content $marker) -eq $hash)) {
    Ok "Already installed (pyproject.toml unchanged)"
} else {
    Info "Installing requirements (a few minutes the first time) ..."
    python -m pip install --upgrade pip -q
    python -m pip install -e ".[dev,sources]"
    if ($LASTEXITCODE -ne 0) { Fail "pip install failed - see the messages above."; return }
    Set-Content $marker $hash
    Ok "Requirements installed"
}

# ---------- 4. spaCy model ----------
Step "spaCy model"
python -c "import en_core_web_sm" 2>$null
if ($LASTEXITCODE -ne 0) {
    Info "Downloading en_core_web_sm ..."
    python -m spacy download en_core_web_sm
    if ($LASTEXITCODE -ne 0) { Fail "spaCy model download failed."; return }
}
Ok "en_core_web_sm ready"

# ---------- 5. .env ----------
Step ".env"
function Count-Keys($path) {
    if (-not (Test-Path $path)) { return 0 }
    @(Get-Content $path | Where-Object { $_ -match '^\s*[A-Za-z_]\w*\s*=\s*[^#\s]' }).Count
}
$envFile = Join-Path $Root ".env"
$envTxt  = Join-Path $Root ".env.txt"     # Notepad's "Save as .env" trap: Windows hides the .txt
if (-not (Test-Path $envFile) -and (Test-Path $envTxt)) {
    Rename-Item $envTxt ".env"
    Ok ".env.txt renamed to .env ($(Count-Keys $envFile) values filled in)"
} elseif (-not (Test-Path $envFile)) {
    Copy-Item (Join-Path $Root ".env.example") $envFile
    Info ".env created from .env.example (the guided setup asks for your keys)"
} else {
    $nEnv = Count-Keys $envFile
    if (Test-Path $envTxt) {
        $nTxt = Count-Keys $envTxt
        if ($nTxt -gt $nEnv) {
            Write-Host "  !!  .env.txt has $nTxt values filled in, .env only $nEnv. The program only reads .env." -ForegroundColor Yellow
            if ((Read-Host "  Use .env.txt as .env? (old .env kept as .env.bak) [Y/n]") -notmatch '^[Nn]') {
                Copy-Item $envFile (Join-Path $Root ".env.bak") -Force
                Remove-Item $envFile
                Rename-Item $envTxt ".env"
                $nEnv = $nTxt
            }
        }
    }
    Ok ".env found ($nEnv values filled in)"
}
Write-Progress -Activity "Uncle Jay Knows first run" -Completed

# ---------- Next: setup ----------
function Run-Step($desc, $cmd) {
    Write-Host "`n$desc" -ForegroundColor Cyan
    Write-Host "  > $cmd" -ForegroundColor DarkGray
    $a = Read-Host "  Run it? [Y]es / [S]kip / [Q]uit"
    if ($a -match '^[Qq]') { return $false }
    if ($a -notmatch '^[Ss]') { Invoke-Expression $cmd }
    return $true
}

Write-Host "`nEnvironment ready." -ForegroundColor Green
Write-Host @"

  [1] Guided setup   python scripts/setup_rest.py
                     (keys, watchlist, key test, backup, Windows auto-start - all in one go)
  [2] Step by step   sources > validate > collect > coldstart > dashboard / run --serve
  [K] Check keys     python scripts/check_keys.py (tests each key you filled in)
  [T] Run tests      python -m pytest -q
  [Q] Quit           (venv stays active if you started this with ". .\first_run.ps1")
"@
$choice = Read-Host "Choose"

if ($choice -eq "1") {
    python scripts/setup_rest.py
}
elseif ($choice -match '^[Kk]') {
    python scripts/check_keys.py
}
elseif ($choice -match '^[Tt]') {
    python -m pytest -q
}
elseif ($choice -eq "2") {
    $plan = @(
        @("What's configured and which keys are missing", "trend sources"),
        @("Ping every source once, store nothing (about 2 min)", "trend validate"),
        @("One pass over every source (about 2 min)", "trend collect"),
        @("Backfill everything with history (GDELT incl.) + detect + report (about 20-60 min)", "trend coldstart")
    )
    $n = 0
    foreach ($p in $plan) {
        $n++
        Write-Progress -Activity "Step-by-step setup" -Status "[$n/$($plan.Count)] $($p[1])" -PercentComplete ($n / $plan.Count * 100)
        if (-not (Run-Step $p[0] $p[1])) { break }
    }
    Write-Progress -Activity "Step-by-step setup" -Completed
    Write-Host "`nLast step - pick one:" -ForegroundColor Cyan
    Write-Host "  [D] trend dashboard     explore, read the briefing, review trends (http://127.0.0.1:8000)"
    Write-Host "  [R] trend run --serve   leave running: collect, score, alert, report + dashboard on schedule"
    Write-Host "  [Q] quit"
    switch -Regex (Read-Host "Choose") {
        '^[Dd]' { trend dashboard }
        '^[Rr]' { trend run --serve }
    }
}
