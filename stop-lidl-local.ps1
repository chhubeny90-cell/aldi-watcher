$ErrorActionPreference = 'Stop'
$startupLink = Join-Path ([Environment]::GetFolderPath('Startup')) 'LidlWatcher.lnk'
. (Join-Path $PSScriptRoot 'lidl-local-processes.ps1')
$selection = Get-LidlProcessSelection -Repo $PSScriptRoot -Processes @(Get-CimInstance Win32_Process)
if (Test-Path -LiteralPath $startupLink) { Remove-Item -LiteralPath $startupLink }
foreach ($process in $selection.Matched) {
    Stop-Process -Id $process.ProcessId
}
if (@($selection.Unknown).Count -gt 0) {
    $ids = (@($selection.Unknown) | ForEach-Object { $_.ProcessId }) -join ', '
    throw "Nicht eindeutig zuordenbare Lidl-Watcher-Prozesse wurden nicht beendet (PID: $ids). Bitte im Task-Manager pruefen und bei Bedarf manuell beenden."
}
