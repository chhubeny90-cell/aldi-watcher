
"""Run the Windows stop/uninstall scripts in PowerShell with all system actions mocked."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PWSH = shutil.which("pwsh")
pytestmark = pytest.mark.skipif(PWSH is None, reason="PowerShell is not installed")

REPO = r"C:\My Repo\aldi-watcher"
OTHER = r"D:\other"


def proc(pid, command, name="pythonw.exe", cwd=None):
    return {"ProcessId": pid, "Name": name, "CommandLine": command, "cwd": cwd}


PROCESSES = [
    proc(1, f'"{REPO}\\.venv-lidl\\Scripts\\pythonw.exe" "{REPO}\\lidl_local.py" --service'),
    proc(2, '.venv-lidl\\Scripts\\pythonw.exe "lidl_local.py" --service', cwd=REPO + "\\"),
    proc(3, r"python.exe -u .\lidl_local.py --service --once", cwd=REPO),
    proc(4, r"python.exe ..\aldi-watcher\lidl_local.py --service", cwd=r"C:\My Repo\other"),
    proc(5, f'python.exe "{OTHER}\\lidl_local.py" --service'),
    proc(6, r"python.exe lidl_local.py --service", cwd=OTHER),
    proc(7, f'python.exe other.py "{REPO}\\lidl_local.py" --service'),
    proc(8, f'python.exe "{REPO}\\lidl_local.py.bak" --service'),
    proc(9, f'notepad.exe "{REPO}\\lidl_local.py"', name="notepad.exe"),
    proc(10, 'python.exe -c "print(1)" lidl_local.py', cwd=REPO),
    proc(11, 'python.exe my_lidl_local.py --service', cwd=REPO),
    proc(12, 'python.exe "c:/my repo/aldi-watcher/lidl_local.py" --setup'),
]


HARNESS = r'''
$ErrorActionPreference = 'Stop'
$global:scenario = Get-Content -LiteralPath $env:LIDL_TEST_SCENARIO -Raw | ConvertFrom-Json
$global:stopped = New-Object System.Collections.Generic.List[int]

function Get-CimInstance { param($ClassName) return @($global:scenario.processes) }
function Stop-Process {
    param([int]$Id, [switch]$Force)
    $global:stopped.Add($Id)
}
function Start-Sleep { param($Seconds) }
function Read-Host { param($Prompt) throw 'Unexpected prompt' }

. (Join-Path $env:LIDL_TEST_ROOT 'lidl-local-processes.ps1')

# Override only after the real helper has been loaded.
$helper = Join-Path $env:LIDL_TEST_COPY 'lidl-local-processes.ps1'
$override = @'

function Get-LidlWatcherWorkingDirectory([int]$ProcessId) {
    foreach ($item in $global:scenario.processes) {
        if ([int]$item.ProcessId -eq $ProcessId) { return $item.cwd }
    }
    return $null
}
'@
Add-Content -LiteralPath $helper -Value $override -Encoding UTF8

$errorText = $null
try {
    if ($global:scenario.script -eq 'uninstall-lidl-local.ps1') {
        & (Join-Path $env:LIDL_TEST_COPY 'uninstall-lidl-local.ps1') -KeepData
    } else {
        & (Join-Path $env:LIDL_TEST_COPY $global:scenario.script)
    }
} catch {
    $errorText = $_.Exception.Message
}
[pscustomobject]@{ stopped = @($global:stopped); error = $errorText } |
    ConvertTo-Json -Compress | Set-Content -LiteralPath $env:LIDL_TEST_RESULT -Encoding UTF8
'''


def run_script(tmp_path, script, processes):
    copy = tmp_path / "copy"
    copy.mkdir()
    # Use a Windows-style repository path on every test host.
    for name in ("stop-lidl-local.ps1", "uninstall-lidl-local.ps1", "lidl-local-processes.ps1"):
        text = (ROOT / name).read_text(encoding="utf-8")
        if name != "lidl-local-processes.ps1":
            text = text.replace("-Repo $PSScriptRoot", "-Repo '" + REPO + "'")
        (copy / name).write_text(text, encoding="utf-8")

    startup = tmp_path / "startup"
    startup.mkdir()
    link = startup / "LidlWatcher.lnk"
    link.write_text("shortcut", encoding="utf-8")
    local = tmp_path / "local"
    state = local / "LidlWatcher"
    state.mkdir(parents=True)
    (state / "config.json").write_text("{}", encoding="utf-8")

    # Redirect the two filesystem targets to temporary directories.
    for name in ("stop-lidl-local.ps1", "uninstall-lidl-local.ps1"):
        path = copy / name
        text = path.read_text(encoding="utf-8")
        text = text.replace(
            "$startupLink = Join-Path ([Environment]::GetFolderPath('Startup')) 'LidlWatcher.lnk'",
            "$startupLink = $env:LIDL_TEST_LINK")
        text = text.replace(
            "$statePath = Join-Path $env:LOCALAPPDATA 'LidlWatcher'",
            "$statePath = $env:LIDL_TEST_STATE")
        # Join-Path on Linux accepts forward slashes; use platform path for helper loading.
        text = text.replace("(Join-Path $PSScriptRoot 'lidl-local-processes.ps1')",
                            "$env:LIDL_TEST_HELPER")
        path.write_text(text, encoding="utf-8")

    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps({"script": script, "processes": processes}), encoding="utf-8")
    harness = tmp_path / "harness.ps1"
    harness.write_text(HARNESS, encoding="utf-8")
    result = tmp_path / "result.json"
    env = dict(os.environ,
               LIDL_TEST_SCENARIO=str(scenario), LIDL_TEST_ROOT=str(ROOT),
               LIDL_TEST_COPY=str(copy), LIDL_TEST_RESULT=str(result),
               LIDL_TEST_LINK=str(link), LIDL_TEST_STATE=str(state),
               LIDL_TEST_HELPER=str(copy / "lidl-local-processes.ps1"),
               LOCALAPPDATA=str(local))
    completed = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-File", str(harness)],
                               env=env, capture_output=True, text=True, timeout=60)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    data = json.loads(result.read_text(encoding="utf-8-sig"))
    return data, link.exists(), state.exists()


@pytest.mark.parametrize("script", ["stop-lidl-local.ps1", "uninstall-lidl-local.ps1"])
def test_scripts_stop_absolute_and_relative_watchers_only(tmp_path, script):
    data, link, state = run_script(tmp_path, script, PROCESSES)
    assert data["error"] is None
    assert sorted(data["stopped"]) == [1, 2, 3, 4, 12]
    assert not link
    assert state


def test_uninstall_aborts_without_changes_when_relative_process_is_unknown(tmp_path):
    processes = PROCESSES + [proc(20, "python.exe lidl_local.py --service", cwd=None)]
    data, link, state = run_script(tmp_path, "uninstall-lidl-local.ps1", processes)
    assert "20" in data["error"]
    assert data["stopped"] == []
    assert link and state


def test_stop_does_not_terminate_unknown_relative_process(tmp_path):
    processes = [proc(20, "python.exe lidl_local.py --service", cwd=None)]
    data, _, _ = run_script(tmp_path, "stop-lidl-local.ps1", processes)
    assert "20" in data["error"]
    assert data["stopped"] == []


def test_working_directory_helper_compiles(tmp_path):
    helper = ROOT / "lidl-local-processes.ps1"
    env = dict(os.environ, LIDL_TEST_HELPER=str(helper))
    command = (
        ". $env:LIDL_TEST_HELPER; "
        "[void](Get-LidlWatcherWorkingDirectory $PID); "
        "if (-not ('LidlWatcher.ProcessInfo' -as [type])) { exit 3 }"
    )
    completed = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-Command", command],
                               env=env, capture_output=True, text=True, timeout=60)
    assert completed.returncode == 0, completed.stdout + completed.stderr
