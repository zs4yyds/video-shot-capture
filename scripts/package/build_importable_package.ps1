param(
    [string]$ProjectRoot = "",
    [string]$Version = "0.4.10"
)

$ErrorActionPreference = "Stop"

if (-not $ProjectRoot) {
    # scripts/package/build_importable_package.ps1 -> 仓库根（往上三级）
    $ProjectRoot = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path))
}
$ProjectRoot = (Resolve-Path $ProjectRoot).Path

$BuildDir = Join-Path $ProjectRoot "dist\VideoShotCapture"
$PackageDir = Join-Path $ProjectRoot "dist\package"
$Manifest = Join-Path $ProjectRoot "scripts\package\tool.json"

if (-not (Test-Path (Join-Path $BuildDir "VideoShotCapture.exe"))) {
    throw "未找到构建产物：$BuildDir\VideoShotCapture.exe（请先运行 scripts\build-windows.ps1 -PackageMode suite）"
}
if (-not (Test-Path $Manifest)) {
    throw "缺少单包清单：$Manifest"
}

# 1) 干净的分段目录
if (Test-Path $PackageDir) {
    Remove-Item $PackageDir -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $PackageDir | Out-Null

# 2) 只复制运行产物（exe / _internal / bin），绝不复制授权文件
Copy-Item (Join-Path $BuildDir "VideoShotCapture.exe") $PackageDir -Force
Copy-Item (Join-Path $BuildDir "_internal") $PackageDir -Recurse -Force
Copy-Item (Join-Path $BuildDir "bin") $PackageDir -Recurse -Force -ErrorAction SilentlyContinue

# 3) 使用单包专用 manifest（入口在 zip 根目录，授权走 {license_file}）
Copy-Item $Manifest (Join-Path $PackageDir "tool.json") -Force

# 4) 清理运行时残留（日志/状态/字节码），并确认没有打包任何授权文件
Get-ChildItem -Path $PackageDir -Recurse -Force -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -in @("tool_state", "__pycache__") -or $_.Extension -eq ".log" } |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
if (Get-ChildItem -Path $PackageDir -Recurse -Filter "license.json" -ErrorAction SilentlyContinue) {
    throw "不允许把授权文件打包进单包：$PackageDir 下存在 license.json"
}

# 5) 校验清单与产物结构
$manifestJson = Get-Content (Join-Path $PackageDir "tool.json") -Raw | ConvertFrom-Json
if ($manifestJson.entry.path -ne "VideoShotCapture.exe") {
    throw "单包 manifest entry.path 必须为 VideoShotCapture.exe，当前为 $($manifestJson.entry.path)"
}
if ($manifestJson.entry.env.VIDEOCLEAN_LICENSE_FILE -ne "{license_file}") {
    throw "单包 manifest 必须使用 {license_file} 授权占位符"
}
if (-not (Test-Path (Join-Path $PackageDir "VideoShotCapture.exe"))) {
    throw "单包缺少 VideoShotCapture.exe"
}
if (-not (Test-Path (Join-Path $PackageDir "_internal"))) {
    throw "单包缺少 _internal"
}

# 6) 打包（文件位于 zip 根目录，供套件“导入 ZIP”使用）
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$zip = Join-Path $ProjectRoot ("dist\VideoShotCapture-package_{0}.zip" -f $stamp)
if (Test-Path $zip) {
    Remove-Item $zip -Force
}
Compress-Archive -Path (Join-Path $PackageDir "*") -DestinationPath $zip -Force

Write-Host "单包已生成：$zip"
Write-Host "版本：$($manifestJson.version)（脚本参数 Version=$Version，以 manifest 为准）"
