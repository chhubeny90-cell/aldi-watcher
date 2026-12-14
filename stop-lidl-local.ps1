$ErrorActionPreference = 'Stop'
$scriptPath = Join-Path $PSScriptRoot 'lidl_local.py'
$startupLink = Join-Path ([Environment]::GetFolderPath('Startup')) 'LidlWatcher.lnk'
if (Test-Path -LiteralPath $startupLink) { Remove-Item -LiteralPath $startupLink }
Get-CimInstance Win32_Process | Where-Object {
    $_.Name -in @('python.exe','pythonw.exe') -and $_.CommandLine -and $_.CommandLine.Contains($scriptPath)
} | ForEach-Object { Stop-Process -Id $_.ProcessId }
