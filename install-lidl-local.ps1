param([switch]$Configured)
$ErrorActionPreference = 'Stop'
$repo = $PSScriptRoot
$python = Join-Path $repo '.venv-lidl\Scripts\python.exe'
$pythonw = Join-Path $repo '.venv-lidl\Scripts\pythonw.exe'
$scriptPath = Join-Path $repo 'lidl_local.py'
$statePath = Join-Path $env:LOCALAPPDATA 'LidlWatcher'
New-Item -ItemType Directory -Path $statePath -Force | Out-Null
# Keep account identifiers and reusable browser session private to this Windows user.
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
& icacls.exe $statePath /inheritance:r /grant:r "${identity}:(OI)(CI)F" 'SYSTEM:(OI)(CI)F' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Lokaler Sitzungsschutz konnte nicht gesetzt werden.' }
Set-Location -LiteralPath $repo
if ($Configured -or (Test-Path -LiteralPath (Join-Path $statePath 'config.json'))) {
    & $python $scriptPath --configured-setup
} else {
    & $python $scriptPath --setup --once
}
if ($LASTEXITCODE -ne 0) { throw "Die Einrichtung ist noch nicht bestätigt. Status: $statePath\status.json" }
$startupPath = [Environment]::GetFolderPath('Startup')
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut((Join-Path $startupPath 'LidlWatcher.lnk'))
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = '"' + $scriptPath + '" --service'
$shortcut.WorkingDirectory = $repo
$shortcut.Description = 'Lidl-Prüfung im eingestellten Intervall (Standard 5 Minuten); Gratis-Refill nur bei lokaler Freigabe'
$shortcut.WindowStyle = 7
$shortcut.Save()
Start-Process -FilePath $pythonw -ArgumentList ('"' + $scriptPath + '" --service') -WorkingDirectory $repo -WindowStyle Hidden
