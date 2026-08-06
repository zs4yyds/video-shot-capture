param(
    [ValidateSet("suite", "standalone")]
    [string]$PackageMode = "suite"
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $ProjectRoot

if ($PackageMode -eq "standalone") {
    $DistName = "VideoShotCapture_standalone"
    $ZipName = "VideoShotCapture-windows_standalone.zip"
} else {
    $DistName = "VideoShotCapture"
    $ZipName = "VideoShotCapture-windows.zip"
}

Write-Host "== Building VideoShotCapture $PackageMode package =="

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    python -m venv .venv
}

& ".venv\Scripts\python.exe" -m pip install -U pip
& ".venv\Scripts\python.exe" -m pip install -e ".[build]"

$Ffmpeg = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
$Ffprobe = Get-Command ffprobe.exe -ErrorAction SilentlyContinue
if (-not $Ffmpeg) {
    Write-Warning "ffmpeg.exe not found on PATH. The ffmpeg scene detection strategy will be unavailable in the built package."
}
if (-not $Ffprobe) {
    Write-Warning "ffprobe.exe not found on PATH. It is optional for this tool."
}

if (Test-Path "dist\$DistName") {
    Remove-Item "dist\$DistName" -Recurse -Force
}

$env:VIDEO_SHOT_CAPTURE_DIST_NAME = $DistName
$env:VIDEO_SHOT_CAPTURE_PACKAGE_MODE = $PackageMode
try {
    & ".venv\Scripts\pyinstaller.exe" --clean --noconfirm VideoShotCapture.windows.spec
} finally {
    Remove-Item Env:VIDEO_SHOT_CAPTURE_DIST_NAME -ErrorAction SilentlyContinue
    Remove-Item Env:VIDEO_SHOT_CAPTURE_PACKAGE_MODE -ErrorAction SilentlyContinue
}

$BinDir = Join-Path "dist\$DistName" "bin"
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
if ($Ffmpeg) {
    Copy-Item -LiteralPath $Ffmpeg.Source -Destination (Join-Path $BinDir "ffmpeg.exe") -Force
}
if ($Ffprobe) {
    Copy-Item -LiteralPath $Ffprobe.Source -Destination (Join-Path $BinDir "ffprobe.exe") -Force
}

$ZipPath = Join-Path $ProjectRoot "dist\$ZipName"
if (Test-Path $ZipPath) {
    Remove-Item $ZipPath -Force
}

Compress-Archive -Path "dist\$DistName" -DestinationPath $ZipPath -ErrorAction Stop

Write-Host "Built: dist\$DistName\VideoShotCapture.exe"
Write-Host "Zip:   dist\$ZipName"
