# Installs kickr-trainer on Windows 10/11: a virtualenv in .venv, plus Start menu
# and desktop shortcuts. Run install.bat (or: powershell -ExecutionPolicy Bypass -File install.ps1)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$Here = $PSScriptRoot

# Find Python 3.10+ (the py launcher first, then python on PATH)
$py = $null
$candidates = @(
    @{ Exe = "py"; Args = @("-3") },
    @{ Exe = "python"; Args = @() }
)
foreach ($c in $candidates) {
    if (-not (Get-Command $c.Exe -ErrorAction SilentlyContinue)) { continue }
    $cArgs = $c.Args
    try {
        $ver = (& $c.Exe @cArgs -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null | Select-Object -First 1)
        if ($LASTEXITCODE -eq 0 -and $ver -and [version]$ver -ge [version]"3.10") { $py = $c; break }
    } catch { }
}
if (-not $py) {
    Write-Host "Python 3.10 or newer is needed. Install it from https://www.python.org/downloads/"
    Write-Host "(tick 'Add python.exe to PATH'), or run:  winget install Python.Python.3.13"
    exit 1
}
$exe = $py.Exe; $pyArgs = $py.Args
Write-Host "Using $(& $exe @pyArgs --version)"

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    & $exe @pyArgs -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "could not create the virtualenv" }
}
$venvPy = Join-Path $Here ".venv\Scripts\python.exe"
& $venvPy -m pip install --upgrade pip
& $venvPy -m pip install -e ".[test]"
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

# Shortcuts: pythonw runs the app without a console window
$pythonw = Join-Path $Here ".venv\Scripts\pythonw.exe"
$shell = New-Object -ComObject WScript.Shell
$targets = @(
    (Join-Path ([Environment]::GetFolderPath("Programs")) "KICKR Trainer.lnk"),
    (Join-Path ([Environment]::GetFolderPath("Desktop")) "KICKR Trainer.lnk")
)
foreach ($lnk in $targets) {
    $s = $shell.CreateShortcut($lnk)
    $s.TargetPath = $pythonw
    $s.Arguments = "-m kickr_trainer"
    $s.WorkingDirectory = $Here
    $s.Description = "Adaptive heart-rate trainer"
    $s.Save()
}

& $venvPy -m pytest -q tests
Write-Host ""
Write-Host "Installed. Start 'KICKR Trainer' from the Start menu or the desktop, or run:"
Write-Host "  .venv\Scripts\kickr-trainer.exe                 (real devices)"
Write-Host "  .venv\Scripts\kickr-trainer.exe --sim --speed 10 (simulator, 10x speed)"
