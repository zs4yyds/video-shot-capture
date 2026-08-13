param(
    [ValidateSet("suite", "standalone")]
    [string]$PackageMode = "suite"
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $ProjectRoot

function Resolve-Ffmpeg {
    $ff = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
    $fp = Get-Command ffprobe.exe -ErrorAction SilentlyContinue
    if ($ff -and $fp) {
        return @{ ffmpeg = $ff; ffprobe = $fp }
    }

    $localDir = Join-Path $ProjectRoot "third_party\ffmpeg-win64"
    $localFfmpeg = Get-ChildItem -Path $localDir -Recurse -Filter ffmpeg.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    $localFfprobe = Get-ChildItem -Path $localDir -Recurse -Filter ffprobe.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($localFfmpeg -and $localFfprobe) {
        Write-Host "Using bundled ffmpeg from third_party\ffmpeg-win64"
        return @{ ffmpeg = $localFfmpeg; ffprobe = $localFfprobe }
    }

    Write-Host "ffmpeg.exe not found on PATH; downloading ffmpeg (essential build, ~100 MB) ..."
    $zip = Join-Path $env:TEMP "ffmpeg-release-essentials.zip"
    if (-not (Test-Path $zip)) {
        Invoke-WebRequest -Uri "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip" -OutFile $zip
    }
    New-Item -ItemType Directory -Force -Path $localDir | Out-Null
    Expand-Archive -Path $zip -DestinationPath $localDir -Force

    $localFfmpeg = Get-ChildItem -Path $localDir -Recurse -Filter ffmpeg.exe | Select-Object -First 1
    $localFfprobe = Get-ChildItem -Path $localDir -Recurse -Filter ffprobe.exe | Select-Object -First 1
    if (-not $localFfmpeg) {
        throw "ffmpeg download failed: ffmpeg.exe not found after extraction"
    }
    return @{ ffmpeg = $localFfmpeg; ffprobe = $localFfprobe }
}

function Get-ToolPath($tool) {
    if ($null -eq $tool) {
        return $null
    }
    if ($tool -is [System.Management.Automation.CommandInfo]) {
        return $tool.Source
    }
    return $tool.FullName
}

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

$ffmpegTools = Resolve-Ffmpeg
$Ffmpeg = $ffmpegTools.ffmpeg
$Ffprobe = $ffmpegTools.ffprobe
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
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller 构建失败，退出码 $LASTEXITCODE"
    }
} finally {
    Remove-Item Env:VIDEO_SHOT_CAPTURE_DIST_NAME -ErrorAction SilentlyContinue
    Remove-Item Env:VIDEO_SHOT_CAPTURE_PACKAGE_MODE -ErrorAction SilentlyContinue
}

$BinDir = Join-Path "dist\$DistName" "bin"
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
if ($Ffmpeg) {
    Copy-Item -LiteralPath (Get-ToolPath $Ffmpeg) -Destination (Join-Path $BinDir "ffmpeg.exe") -Force
}
if ($Ffprobe) {
    Copy-Item -LiteralPath (Get-ToolPath $Ffprobe) -Destination (Join-Path $BinDir "ffprobe.exe") -Force
}

$ZipPath = Join-Path $ProjectRoot "dist\$ZipName"
if (Test-Path $ZipPath) {
    Remove-Item $ZipPath -Force
}

Compress-Archive -Path "dist\$DistName" -DestinationPath $ZipPath -ErrorAction Stop

Write-Host "Built: dist\$DistName\VideoShotCapture.exe"
Write-Host "Zip:   dist\$ZipName"
