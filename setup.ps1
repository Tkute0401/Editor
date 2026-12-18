<#
.SYNOPSIS
    Pre-install disk-gated Windows setup for the Digital Supremacy video-editor pipeline.
.DESCRIPTION
    Checks mounted Windows drives BEFORE writing heavy packages, routes caches/.venv/FFmpeg/projects
    under VIDEO_EDITOR_STORAGE_ROOT, creates Python 3.12 .venv, and verifies/provisions portable FFmpeg.
#>
param(
    [switch]$WithVoxCPM,
    [switch]$SkipRemotion,
    [string]$StorageRoot
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$RequiredGB = if ($WithVoxCPM) { 15.0 } else { 5.0 }

Write-Host "`n=== Digital Supremacy Video Editor Setup ===" -ForegroundColor Cyan

# 1. Inspect real drive free space via .NET DriveInfo (reliable in Windows & sandboxes)
$drives = [System.IO.DriveInfo]::GetDrives() | Where-Object { $_.IsReady } | ForEach-Object {
    [PSCustomObject]@{
        Name    = $_.Name
        FreeGB  = [math]::Round($_.AvailableFreeSpace / 1GB, 2)
        TotalGB = [math]::Round($_.TotalSize / 1GB, 2)
    }
}

Write-Host "Available Windows Drives:"
$drives | ForEach-Object { Write-Host ("  - {0}  Free: {1} GB / {2} GB" -f $_.Name, $_.FreeGB, $_.TotalGB) }

$eligible = $drives | Where-Object { $_.FreeGB -ge $RequiredGB }
if (-not $eligible) {
    Write-Host "`n[ABORTED] No mounted drive meets the required $RequiredGB GB free-space gate." -ForegroundColor Red
    Write-Host "Free at least $RequiredGB GB or attach another drive (D:\ / USB SSD), then re-run .\setup.ps1." -ForegroundColor Yellow
    exit 1
}

if (-not $StorageRoot) {
    $bestDrive = ($eligible | Sort-Object FreeGB -Descending | Select-Object -First 1).Name.TrimEnd('\')
    $defaultPath = Join-Path $RepoRoot ".video_editor_storage"
    if ($bestDrive -eq "C:") {
        $StorageRoot = $defaultPath
    } else {
        $StorageRoot = "$bestDrive\DigitalSupremacyStorage"
    }
}

Write-Host "`nSelected VIDEO_EDITOR_STORAGE_ROOT: $StorageRoot" -ForegroundColor Green
$DirsToCreate = @(
    $StorageRoot,
    (Join-Path $StorageRoot "hf_cache"),
    (Join-Path $StorageRoot "projects"),
    (Join-Path $StorageRoot "tools_cache\bin"),
    (Join-Path $StorageRoot "temp"),
    (Join-Path $StorageRoot "remotion_cache")
)
foreach ($d in $DirsToCreate) {
    New-Item -ItemType Directory -Force -Path $d | Out-Null
}

# 2. Generate .env if missing
$EnvPath = Join-Path $RepoRoot ".env"
if (-not (Test-Path $EnvPath)) {
    $ExampleContent = Get-Content (Join-Path $RepoRoot ".env.example") -Raw
    $Updated = $ExampleContent -replace 'VIDEO_EDITOR_STORAGE_ROOT=.*', "VIDEO_EDITOR_STORAGE_ROOT=$StorageRoot"
    Set-Content -Path $EnvPath -Value $Updated -Encoding UTF8
    Write-Host "Created .env pointing to $StorageRoot" -ForegroundColor Green
}

$env:HF_HUB_DISABLE_SYMLINKS = "1"
$env:HF_HOME = Join-Path $StorageRoot "hf_cache"
$env:TEMP = Join-Path $StorageRoot "temp"
$env:TMP = Join-Path $StorageRoot "temp"

# 3. Create .venv under StorageRoot preferring native CPython (Scripts\python.exe) over MSYS2
$VenvDir = Join-Path $StorageRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Host "`nCreating Python virtual environment at $VenvDir..."
    $PyCmd = $null
    $PyArgs = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3.12 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            $PyCmd = "py"
            $PyArgs = @("-3.12")
        } else {
            & py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) {
                $PyCmd = "py"
                $PyArgs = @("-3")
            }
        }
    }
    if (-not $PyCmd -and (Get-Command python -ErrorAction SilentlyContinue)) {
        & python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            $PyCmd = "python"
            $PyArgs = @()
        }
    }
    if (-not $PyCmd) {
        Write-Host "`n[ABORTED] Python 3.12 or newer is required (checked 'py -3.12', 'py -3', and 'python')." -ForegroundColor Red
        exit 1
    }
    & $PyCmd @PyArgs -m venv $VenvDir
}
if (-not (Test-Path $VenvPython)) {
    $VenvPython = Join-Path $VenvDir "bin\python.exe"
}

Write-Host "Installing core Python dependencies..."
& $VenvPython -m pip install --upgrade pip
& $VenvPython -m pip install -r (Join-Path $RepoRoot "tools\video_editor\requirements.txt")

if ($WithVoxCPM) {
    Write-Host "`nInstalling optional VoxCPM TTS stack (CPU PyTorch + voxcpm + soundfile)..."
    & $VenvPython -m pip install --index-url https://download.pytorch.org/whl/cpu torch==2.5.1
    & $VenvPython -m pip install soundfile==0.13.1 "voxcpm>=0.1.0"
}

# 4. Generate default CC0 SFX/music + fallback font
Write-Host "`nGenerating CC0 starter SFX & music assets..."
& $VenvPython -m tools.video_editor.generate_assets

# 5. Optional Remotion deps
if (-not $SkipRemotion) {
    $RemotionDir = Join-Path $RepoRoot "tools\video_editor\motion_remotion"
    Push-Location $RemotionDir
    try {
        $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $StorageRoot "remotion_cache"
        npm install --no-audit --no-fund
    } finally {
        Pop-Location
    }
}

Write-Host "`nRunning preflight check..."
& $VenvPython -m tools.video_editor.cli preflight
Write-Host "`nSetup complete!" -ForegroundColor Cyan
