param([switch]$Apply)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$scriptPath = Join-Path $root 'lidl_local.py'
$python = Join-Path $root '.venv-lidl\Scripts\pythonw.exe'
$state = Join-Path $env:LOCALAPPDATA 'LidlWatcher'
$startupLink = Join-Path ([Environment]::GetFolderPath('Startup')) 'LidlWatcher.lnk'
$mutexName = 'Local\LidlWatcherSupervisor-' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$mutex = New-Object System.Threading.Mutex($false, $mutexName)
$owned = $false
$restartGate = $null

function Get-WatcherProcesses {
    @(Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
        Where-Object { $_.CommandLine -and
            $_.CommandLine -match ('(?i)(?:^|[\s"])' + [regex]::Escape($scriptPath) + '(?:[\s"]|$)') -and
            $_.CommandLine -match '(?:^|\s)--service(?:\s|$)' })
}
function Write-SupervisorEvent([string]$reason) {
    $entry = '{0} {1}' -f [DateTimeOffset]::UtcNow.ToString('o'), $reason
    Write-Output $entry
    if ($Apply) {
        $path = Join-Path $state 'supervisor.log'
        if ((Test-Path -LiteralPath $path) -and (Get-Item -LiteralPath $path).Length -ge 1048576) {
            Move-Item -LiteralPath $path -Destination ($path + '.previous') -Force
        }
        Add-Content -LiteralPath $path -Value $entry -Encoding UTF8
    }
}
function Start-Watcher {
    if (@(Get-WatcherProcesses).Count -ne 0) { return }
    if ($Apply) {
        Start-Process -FilePath $python -ArgumentList ('"' + $scriptPath + '" --service') -WorkingDirectory $root -WindowStyle Hidden
    }
}
try {
    try { $owned = $mutex.WaitOne(0) }
    catch [System.Threading.AbandonedMutexException] { $owned = $true }
    if (-not $owned) { return }
    if (-not (Test-Path -LiteralPath $startupLink)) { return } # intentional stop
    if (-not (Test-Path -LiteralPath $python) -or -not (Test-Path -LiteralPath $scriptPath)) {
        throw 'Watcher executable or entry point missing.'
    }
    # Do not let a booking start between the final marker check and Stop-Process.
    if ($Apply) {
        try {
            $restartGate = [IO.File]::Open((Join-Path $state 'booking-watchdog.lock'), [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::ReadWrite)
            $restartGate.Lock(0, 1)
        } catch { Write-SupervisorEvent 'booking_gate_busy_no_restart'; return }
    }
    if (Test-Path -LiteralPath (Join-Path $state 'booking-inflight.json')) {
        Write-SupervisorEvent 'booking_inflight_no_restart'; return
    }
    $holdPath = Join-Path $state 'provider-hold.json'
    if (Test-Path -LiteralPath $holdPath) {
        try {
            $hold = Get-Content -LiteralPath $holdPath -Raw | ConvertFrom-Json
            if ($hold.denied -isnot [bool] -or $null -eq $hold.until) { throw 'invalid hold' }
            $until = [double]$hold.until
            if ([double]::IsNaN($until) -or [double]::IsInfinity($until) -or $until -lt 0) { throw 'invalid hold' }
            if ($hold.denied -or $until -gt [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()) {
                Write-SupervisorEvent 'provider_hold_no_restart'; return
            }
        } catch { Write-SupervisorEvent 'provider_hold_unverified_no_restart'; return }
    }
    $running = @(Get-WatcherProcesses)
    if ($running.Count -eq 0) {
        Write-SupervisorEvent 'watcher_missing'
        Start-Watcher
        return
    }
    $ids = @($running | ForEach-Object { [int]$_.ProcessId })
    $roots = @($running | Where-Object { [int]$_.ParentProcessId -notin $ids })
    if ($roots.Count -ne 1) { Write-SupervisorEvent 'ambiguous_process_tree_no_restart'; return }
    try {
        $status = Get-Content -LiteralPath (Join-Path $state 'status.json') -Raw | ConvertFrom-Json
        if (-not $status.heartbeat_at -or -not $status.watcher_pid -or
            [int]$status.watcher_pid -notin $ids) { return }
        if ($status.watchdog_phase -eq 'booking' -or $status.booking_blocker.reason -in @('unresolved_pending','booking_journal_unavailable')) { return }
        $heartbeat = [DateTimeOffset]::Parse([string]$status.heartbeat_at)
        $owner = $running | Where-Object { [int]$_.ProcessId -eq [int]$status.watcher_pid }
        if ($heartbeat -lt [DateTimeOffset]$owner.CreationDate) { return }
        $poll = [double]$status.poll_target_seconds
        if ($poll -lt 1 -or $poll -gt 31536000) { return }
        $limit = [Math]::Max(300, $poll + 180)
        $age = ([DateTimeOffset]::UtcNow - $heartbeat).TotalSeconds
        if ($age -le $limit) { return }
    } catch { Write-SupervisorEvent 'heartbeat_unverified_no_restart'; return }
    $lastPath = Join-Path $state 'supervisor-last-restart.txt'
    if (Test-Path -LiteralPath $lastPath) {
        try {
            $last = [DateTimeOffset]::Parse((Get-Content -LiteralPath $lastPath -Raw).Trim())
            if (([DateTimeOffset]::UtcNow - $last).TotalSeconds -lt 600) { return }
        } catch { return }
    }
    Write-SupervisorEvent 'stale_heartbeat_restart_candidate'
    if (-not $Apply) { return }
    # Recheck exact process identity before stopping; never remove journal or lock files.
    $current = @(Get-WatcherProcesses)
    if ($current.Count -ne $running.Count) { return }
    foreach ($p in $running) {
        if (-not ($current | Where-Object { $_.ProcessId -eq $p.ProcessId -and $_.CreationDate -eq $p.CreationDate })) { return }
    }
    $latest = Get-Content -LiteralPath (Join-Path $state 'status.json') -Raw | ConvertFrom-Json
    if ($latest.heartbeat_at -ne $status.heartbeat_at -or $latest.watcher_pid -ne $status.watcher_pid) { return }
    if (-not (Test-Path -LiteralPath $startupLink)) { return }
    if ((Test-Path -LiteralPath (Join-Path $state 'booking-inflight.json')) -or $latest.watchdog_phase -eq 'booking' -or $latest.booking_blocker.reason -in @('unresolved_pending','booking_journal_unavailable')) { return }
    if (Test-Path -LiteralPath $holdPath) {
        try {
            $latestHold = Get-Content -LiteralPath $holdPath -Raw | ConvertFrom-Json
            if ($latestHold.denied -isnot [bool] -or $null -eq $latestHold.until -or $latestHold.denied -or [double]$latestHold.until -gt [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()) { return }
        } catch { return }
    }
    Set-Content -LiteralPath $lastPath -Value ([DateTimeOffset]::UtcNow.ToString('o')) -Encoding ASCII
    foreach ($p in @($roots) + @($running | Where-Object { $_.ProcessId -ne $roots[0].ProcessId })) {
        $live = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $p.ProcessId)
        if ($live -and $live.CreationDate -eq $p.CreationDate -and $live.CommandLine -eq $p.CommandLine) {
            Stop-Process -Id $p.ProcessId -ErrorAction Stop
        }
    }
    if (@(Get-WatcherProcesses).Count -eq 0) {
        Start-Watcher
        Write-SupervisorEvent 'restart_requested'
    }
} finally {
    if ($null -ne $restartGate) { $restartGate.Dispose() }
    if ($owned) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
