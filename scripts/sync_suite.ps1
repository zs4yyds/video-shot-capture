param([string[]]$SyncArgs)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $ProjectRoot

if (Test-Path ".venv\Scripts\python.exe") {
    & ".venv\Scripts\python.exe" "scripts\sync_suite.py" @SyncArgs
} else {
    python "scripts\sync_suite.py" @SyncArgs
}
