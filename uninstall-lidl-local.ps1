# Deinstalliert den lokalen Lidl-Watcher: beendet den Prozess, entfernt die
# Autostart-Verknüpfung und löscht auf Wunsch die lokalen Daten.
param([switch]$RemoveData, [switch]$KeepData)
$ErrorActionPreference = 'Stop'

if ($RemoveData -and $KeepData) { throw 'Bitte nur -RemoveData oder -KeepData angeben, nicht beides.' }

$scriptPath = Join-Path $PSScriptRoot 'lidl_local.py'
$startupLink = Join-Path ([Environment]::GetFolderPath('Startup')) 'LidlWatcher.lnk'
$statePath = Join-Path $env:LOCALAPPDATA 'LidlWatcher'

# 1. Laufenden Watcher beenden (nur Prozesse, die genau dieses Skript ausführen).
$stopped = 0
Get-CimInstance Win32_Process | Where-Object {
    $_.Name -in @('python.exe', 'pythonw.exe') -and $_.CommandLine -and $_.CommandLine.Contains($scriptPath)
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force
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
