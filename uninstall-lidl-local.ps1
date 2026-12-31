# Deinstalliert den lokalen Lidl-Watcher: beendet den Prozess, entfernt die
# Autostart-Verknüpfung und löscht auf Wunsch die lokalen Daten.
param([switch]$RemoveData, [switch]$KeepData)
$ErrorActionPreference = 'Stop'

if ($RemoveData -and $KeepData) { throw 'Bitte nur -RemoveData oder -KeepData angeben, nicht beides.' }

$startupLink = Join-Path ([Environment]::GetFolderPath('Startup')) 'LidlWatcher.lnk'
$statePath = Join-Path $env:LOCALAPPDATA 'LidlWatcher'

# Vor allen Aenderungen pruefen, welche Prozesse eindeutig zu diesem Repository gehoeren.
. (Join-Path $PSScriptRoot 'lidl-local-processes.ps1')
$selection = Get-LidlProcessSelection -Repo $PSScriptRoot -Processes @(Get-CimInstance Win32_Process)
if (@($selection.Unknown).Count -gt 0) {
    $ids = (@($selection.Unknown) | ForEach-Object { $_.ProcessId }) -join ', '
    throw "Nicht eindeutig zuordenbare Lidl-Watcher-Prozesse (PID: $ids). Es wurde nichts beendet oder geloescht. Bitte im Task-Manager pruefen und danach erneut ausfuehren."
}

# 1. Laufenden Watcher beenden (nur Prozesse, die genau dieses Skript ausfuehren).
$stopped = 0
foreach ($process in $selection.Matched) {
    Stop-Process -Id $process.ProcessId -Force
    $stopped++
}
Write-Host "Beendete Watcher-Prozesse: $stopped"

# Kurz warten, bis Windows die Dateien des Browserprofils freigibt.
if ($stopped -gt 0) { Start-Sleep -Seconds 2 }

# 2. Autostart-Verknüpfung entfernen.
if (Test-Path -LiteralPath $startupLink) {
    Remove-Item -LiteralPath $startupLink
    Write-Host "Autostart-Verknüpfung entfernt: $startupLink"
} else {
    Write-Host 'Keine Autostart-Verknüpfung vorhanden.'
}

# 3. Lokale Daten optional löschen.
if (-not (Test-Path -LiteralPath $statePath)) {
    Write-Host "Keine lokalen Daten vorhanden: $statePath"
    return
}
$delete = $false
if ($RemoveData) {
    $delete = $true
} elseif (-not $KeepData) {
    $answer = Read-Host "Lokale Daten in $statePath löschen (Konfiguration, Sitzung, Journal)? (j/N)"
    $delete = $answer -match '^(j|ja|y|yes)$'
}
if ($delete) {
    Remove-Item -LiteralPath $statePath -Recurse -Force
    Write-Host "Lokale Daten gelöscht: $statePath"
} else {
    Write-Host "Lokale Daten bleiben erhalten: $statePath"
}
Write-Host 'Der Repository-Ordner und .venv-lidl wurden nicht verändert.'
