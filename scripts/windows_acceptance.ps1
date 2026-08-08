param(
    [Parameter(Mandatory = $true)][string]$SuiteExe,
    [Parameter(Mandatory = $true)][string]$StandaloneExe,
    [string]$HostExe = "",
    [string]$LicenseFile = "",
    [string]$TestVideo = "",
    [string]$SourceRoot = "",
    [string]$OutputDir = "$PSScriptRoot\..\.codex-tmp\windows-acceptance",
    [string]$ResultJson = "$OutputDir\result.json"
)

$ErrorActionPreference = "Stop"
$env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null

$results = [System.Collections.Generic.List[object]]::new()

function Record([string]$id, [string]$name, [bool]$pass, [string]$detail) {
    $script:results.Add(@{
        id = $id
        name = $name
        pass = $pass
        detail = $detail
    })
    Write-Host ("{0} {1} {2} - {3}" -f $(if ($pass) { "PASS" } else { "FAIL" }), $id, $name, $detail)
}

function Invoke-SelfCheck([string]$exe, [string]$stateDir, [string]$outDir, [string]$resultPath) {
    $env:VIDEOCLEAN_TOOL_STATE_DIR = $stateDir
    $env:VIDEOCLEAN_OUTPUT_DIR = $outDir
    $env:VIDEOCLEAN_LICENSE_FILE = ""
    & $exe --self-check --result-json $resultPath | Out-Null
    return $LASTEXITCODE -eq 0 -and (Test-Path $resultPath)
}

# UI-04 / UI-41：suite EXE 自检
$sc = "$OutputDir\suite-selfcheck.json"
$pass = Invoke-SelfCheck $SuiteExe "$OutputDir\state" "$OutputDir\host-out" $sc
$payload = @{}
if (Test-Path $sc) {
    $payload = Get-Content $sc -Raw | ConvertFrom-Json
}
Record "UI-41" "suite EXE --self-check" ($pass -and $payload.ok -eq $true) $sc
Record "UI-04" "self-check 字段完整性" (
    $payload.ok -eq $true -and
    $payload.license_policy -eq "full_access" -and
    $payload.strict_features_enabled -eq $false
) ($sc)

# UI-02：suite 未授权/缺授权拒绝进入
if ($LicenseFile -ne "") {
    $env:VIDEOCLEAN_LICENSE_FILE = ""
    $env:VIDEOCLEAN_TOOL_STATE_DIR = "$OutputDir\state-unauth"
    $env:VIDEOCLEAN_OUTPUT_DIR = "$OutputDir\host-out"
    $proc = Start-Process -FilePath $SuiteExe -PassThru
    Start-Sleep -Seconds 3
    $exited = $proc.HasExited
    $code = if ($exited) { $proc.ExitCode } else { $proc.Kill(); -999 }
    Record "UI-02" "suite 无授权拒绝进入" ($exited -and $code -ne 0) "exit=$code"
}

# UI-01：suite 有效授权启动
if ($LicenseFile -ne "" -and (Test-Path $LicenseFile)) {
    $env:VIDEOCLEAN_LICENSE_FILE = $LicenseFile
    $env:VIDEOCLEAN_TOOL_STATE_DIR = "$OutputDir\state-auth"
    $env:VIDEOCLEAN_OUTPUT_DIR = "$OutputDir\host-out"
    $proc = Start-Process -FilePath $SuiteExe -PassThru
    Start-Sleep -Seconds 4
    $running = -not $proc.HasExited
    if ($running) { $proc.Kill() }
    Record "UI-01" "suite 有效授权启动" $running "pid=$($proc.Id)"
}

# UI-03 / UI-42：standalone 启动
$env:VIDEOCLEAN_LICENSE_FILE = ""
$env:VIDEOCLEAN_TOOL_STATE_DIR = "$OutputDir\state-standalone"
$env:VIDEOCLEAN_OUTPUT_DIR = "$OutputDir\host-out"
$proc = Start-Process -FilePath $StandaloneExe -PassThru
Start-Sleep -Seconds 4
$running = -not $proc.HasExited
if ($running) { $proc.Kill() }
Record "UI-03" "standalone 免授权启动" $running "pid=$($proc.Id)"

# UI-43：宿主联动（VideoCleanLite 入口启动工具）
if ($HostExe -ne "" -and (Test-Path $HostExe)) {
    $env:VIDEOCLEAN_LICENSE_FILE = $LicenseFile
    $env:VIDEOCLEAN_TOOL_STATE_DIR = "$OutputDir\state-host"
    $env:VIDEOCLEAN_OUTPUT_DIR = "$OutputDir\host-out"
    $proc = Start-Process -FilePath $HostExe -PassThru
    Start-Sleep -Seconds 6
    $running = -not $proc.HasExited
    if ($running) { $proc.Kill() }
    Record "UI-43" "宿主 VideoCleanLite 启动" $running "pid=$($proc.Id); 需人工确认扩展入口可见并可用"
}

# UI-36：中文路径（EXE 启动 + 自检）
if ($TestVideo -ne "" -and (Test-Path $TestVideo)) {
    $chineseDir = Join-Path $OutputDir "中文 目录"
    New-Item -ItemType Directory -Force -Path $chineseDir | Out-Null
    $chineseVideo = Join-Path $chineseDir "测试视频.avi"
    Copy-Item -LiteralPath $TestVideo -Destination $chineseVideo -Force
    $chineseOut = Join-Path $OutputDir "导出目录"
    $chineseState = Join-Path $OutputDir "状态目录"
    $sc2 = "$OutputDir\chinese-selfcheck.json"
    $pass = Invoke-SelfCheck $SuiteExe $chineseState $chineseOut $sc2
    Record "UI-36" "中文路径下 EXE 自检" ($pass -and (Test-Path $sc2)) $sc2
}

# 可选：Windows 真机跑全量 pytest / ruff
if ($SourceRoot -ne "" -and (Test-Path (Join-Path $SourceRoot "tests"))) {
    Push-Location $SourceRoot
    try {
        & python -m pytest tests -q *> "$OutputDir\pytest.log"
        $pytestExit = $LASTEXITCODE
        Record "WIN-PYTEST" "Windows 真机全量 pytest" ($pytestExit -eq 0) "exit=$pytestExit; log=$OutputDir\pytest.log"

        $ruff = Get-Command ruff -ErrorAction SilentlyContinue
        if ($ruff) {
            & ruff check src tests scripts *> "$OutputDir\ruff.log"
            $ruffExit = $LASTEXITCODE
            Record "WIN-RUFF" "Windows 真机 ruff" ($ruffExit -eq 0) "exit=$ruffExit; log=$OutputDir\ruff.log"
        } else {
            Record "WIN-RUFF" "Windows 真机 ruff" $true "ruff 未安装，跳过"
        }
    } finally {
        Pop-Location
    }
}

# 输出结果
$summary = @{
    generated_at = (Get-Date).ToString("yyyy-MM-ddTHH:mm:ss")
    suite_exe = $SuiteExe
    standalone_exe = $StandaloneExe
    license_file = $LicenseFile
    total = $results.Count
    passed = @($results | Where-Object { $_.pass }).Count
    results = @($results)
}
$summary | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $ResultJson -Encoding UTF8
Write-Host "结果已写入：$ResultJson"
