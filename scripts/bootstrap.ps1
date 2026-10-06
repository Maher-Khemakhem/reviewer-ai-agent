[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VirtualEnvironment = Join-Path $ProjectRoot ".venv"

$PythonCommand = Get-Command python -ErrorAction SilentlyContinue
$LauncherCommand = Get-Command py -ErrorAction SilentlyContinue

if ($PythonCommand) {
    $Version = & $PythonCommand.Source -c "import platform; print(platform.python_version())"
    if ([version]$Version -lt [version]"3.14") {
        throw "Expected Python 3.14 or newer, but 'python' resolves to $Version."
    }
    & $PythonCommand.Source -m venv $VirtualEnvironment
}
elseif ($LauncherCommand) {
    $Version = & $LauncherCommand.Source -3.14 -c "import platform; print(platform.python_version())"
    if ([version]$Version -lt [version]"3.14") {
        throw "Expected Python 3.14 or newer, but the Python launcher resolves 3.14 to $Version."
    }
    & $LauncherCommand.Source -3.14 -m venv $VirtualEnvironment
}
else {
    throw "Python was not found on PATH. Restart the terminal after installing Python 3.14."
}

$EnvironmentFile = Join-Path $ProjectRoot ".env"
if (-not (Test-Path -LiteralPath $EnvironmentFile)) {
    Copy-Item -LiteralPath (Join-Path $ProjectRoot ".env.example") -Destination $EnvironmentFile
    Write-Host "Created .env from .env.example; add your API keys before running a review"
}

Write-Host "Environment ready"
& (Join-Path $VirtualEnvironment "Scripts\python.exe") --version
Write-Host "To activate in a restricted PowerShell session, run:"
Write-Host "Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass"
Write-Host ".\.venv\Scripts\Activate.ps1"
