# Shared process detection for stop-lidl-local.ps1 and uninstall-lidl-local.ps1.
# Dot-sourced by those scripts.

function Get-LidlWatcherWorkingDirectory([int]$ProcessId) {
    # Windows does not expose a process's working directory through Win32_Process.
    try {
        if (-not ('LidlWatcher.ProcessInfo' -as [type])) {
            Add-Type -TypeDefinition @'
using System;
using System.Text;
using System.Runtime.InteropServices;

namespace LidlWatcher {
  public static class ProcessInfo {
    [StructLayout(LayoutKind.Sequential)]
    struct BasicInformation {
      public IntPtr Reserved1;
      public IntPtr PebBaseAddress;
      public IntPtr Reserved2a;
      public IntPtr Reserved2b;
      public IntPtr UniqueProcessId;
      public IntPtr Reserved3;
    }
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern IntPtr OpenProcess(int access, bool inherit, int pid);
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool ReadProcessMemory(IntPtr handle, IntPtr address, byte[] buffer, IntPtr size, out IntPtr read);
    [DllImport("ntdll.dll")]
    static extern int NtQueryInformationProcess(IntPtr handle, int infoClass, ref BasicInformation info, int length, out int returned);
    [DllImport("ntdll.dll", EntryPoint="NtQueryInformationProcess")]
    static extern int NtQueryInformationProcessPtr(IntPtr handle, int infoClass, ref IntPtr info, int length, out int returned);
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool IsWow64Process(IntPtr handle, out bool wow64);

    static byte[] Read(IntPtr h, long address, int size) {
      if (address == 0) throw new InvalidOperationException();
      byte[] b = new byte[size];
      IntPtr n;
      if (!ReadProcessMemory(h, new IntPtr(address), b, new IntPtr(size), out n) || n.ToInt64() != size)
        throw new InvalidOperationException();
      return b;
    }
    static long Pointer(IntPtr h, long address, bool target64) {
      byte[] b = Read(h, address, target64 ? 8 : 4);
      return target64 ? BitConverter.ToInt64(b, 0) : (long)BitConverter.ToUInt32(b, 0);
    }
    public static string WorkingDirectory(int pid) {
      IntPtr h = OpenProcess(0x0410, false, pid); // QUERY_INFORMATION | VM_READ
      if (h == IntPtr.Zero) return null;
      try {
        BasicInformation info = new BasicInformation();
        int returned;
        if (NtQueryInformationProcess(h, 0, ref info, Marshal.SizeOf(typeof(BasicInformation)), out returned) != 0)
          return null;
        bool caller64 = IntPtr.Size == 8;
        bool callerWow;
        bool targetWow;
        if (!IsWow64Process(new IntPtr(-1), out callerWow) || !IsWow64Process(h, out targetWow))
          return null;
        long peb = info.PebBaseAddress.ToInt64();
        bool target64 = caller64;
        if (caller64 && targetWow) {
          IntPtr peb32 = IntPtr.Zero;
          if (NtQueryInformationProcessPtr(h, 26, ref peb32, IntPtr.Size, out returned) != 0) return null;
          peb = peb32.ToInt64();
          target64 = false;
        } else if (!caller64 && callerWow) {
          return null;
        }
        long parameters = Pointer(h, peb + (target64 ? 0x20 : 0x10), target64);
        long current = parameters + (target64 ? 0x38 : 0x24);
        int length = BitConverter.ToUInt16(Read(h, current, 2), 0);
        if (length == 0 || length % 2 != 0) return null;
        long buffer = Pointer(h, current + (target64 ? 8 : 4), target64);
        return Encoding.Unicode.GetString(Read(h, buffer, length));
      } catch {
        return null;
      } finally {
        CloseHandle(h);
      }
    }
  }
}
'@
        }
        return [LidlWatcher.ProcessInfo]::WorkingDirectory($ProcessId)
    } catch {
        return $null
    }
}

function Test-LidlAbsolutePath([string]$Path) {
    return ($Path -match '^[A-Za-z]:[\\/]' -or $Path -match '^[\\/]{2}[^\\/]')
}

function Resolve-LidlPath([string]$Path, [string]$Base) {
    try {
        $p = $Path.Replace('/', '\')
        if (-not (Test-LidlAbsolutePath $p)) {
            if (-not $Base) { return $null }
            # Drive-relative (C:file) and root-relative (\file) paths are ambiguous.
            if ($p -match '^[A-Za-z]:' -or $p.StartsWith('\')) { return $null }
            $p = $Base.Replace('/', '\').TrimEnd('\') + '\' + $p
        }
        # Normalize Windows paths lexically, independent of the current shell directory.
        $prefix = ''
        if ($p.StartsWith('\\')) {
            $parts = @($p.Substring(2).Split('\'))
            if ($parts.Count -lt 2) { return $null }
            $prefix = '\\' + $parts[0] + '\' + $parts[1]
            $rest = @($parts | Select-Object -Skip 2)
        } else {
            $prefix = $p.Substring(0, 2)
            $rest = @($p.Substring(3).Split('\'))
        }
        $stack = New-Object System.Collections.Generic.List[string]
        foreach ($part in $rest) {
            if ($part -eq '' -or $part -eq '.') { continue }
            if ($part -eq '..') {
                if ($stack.Count -gt 0) { $stack.RemoveAt($stack.Count - 1) }
                continue
            }
            $stack.Add($part)
        }
        return $prefix + '\' + ($stack -join '\')
    } catch {
        return $null
    }
}

function Test-LidlSamePath([string]$Left, [string]$Right) {
    if (-not $Left -or -not $Right) { return $false }
    $a = Resolve-LidlPath $Left ''
    $b = Resolve-LidlPath $Right ''
    if (-not $a -or -not $b) { return $false }
    return [string]::Equals($a, $b, [System.StringComparison]::OrdinalIgnoreCase)
}

function Get-LidlProcessSelection([string]$Repo, [object[]]$Processes) {
    $expected = Resolve-LidlPath ($Repo.TrimEnd('\', '/') + '\lidl_local.py') ''
    if (-not $expected) { throw 'Der Repository-Pfad konnte nicht bestimmt werden.' }
    $matched = New-Object System.Collections.Generic.List[object]
    $unknown = New-Object System.Collections.Generic.List[object]

    foreach ($process in $Processes) {
        if (-not $process) { continue }
        if ($process.Name -notin @('python.exe', 'pythonw.exe')) { continue }
        if (-not $process.CommandLine) { continue }
        $command = [string]$process.CommandLine

        $ambiguousSyntax = $false
        $tokens = New-Object System.Collections.Generic.List[string]
        $token = New-Object System.Text.StringBuilder
        $quoted = $false
        $started = $false
        for ($i = 0; $i -lt $command.Length; $i++) {
            $ch = $command[$i]
            if ($ch -eq '"') {
                $quoted = -not $quoted
                $started = $true
            } elseif (-not $quoted -and [char]::IsWhiteSpace($ch)) {
                if ($started) {
                    $tokens.Add($token.ToString())
                    [void]$token.Clear()
                    $started = $false
                }
            } else {
                [void]$token.Append($ch)
                $started = $true
            }
        }
        if ($started) { $tokens.Add($token.ToString()) }
        if ($quoted) { $ambiguousSyntax = $true }

        $candidate = $null
        $index = 1
        while ($index -lt $tokens.Count) {
            $arg = $tokens[$index]
            if ($arg -ceq '--') {
                $index++
                if ($index -lt $tokens.Count) { $candidate = $tokens[$index] }
                break
            }
            if ($arg -ceq '-c' -or $arg -ceq '-m') {
                if ($arg -ceq '-m' -and ($index + 1) -lt $tokens.Count -and $tokens[$index + 1] -ceq 'lidl_local') {
                    $ambiguousSyntax = $true
                }
                break
            }
            if ($arg -ceq '-X' -or $arg -ceq '-W') { $index += 2; continue }
            if ($arg -cmatch '^-[XW].+' ) { $index++; continue }
            if ($arg -cmatch '^-[bBdEhiIOqRsSuvxP]+$') { $index++; continue }
            if ($arg -ceq '-') { break }
            if ($arg.StartsWith('-')) { $ambiguousSyntax = $true; break }
            $candidate = $arg
            break
        }

        if ($ambiguousSyntax) {
            if ($command -match '(?i)lidl_local') { $unknown.Add($process) }
            continue
        }
        if (-not $candidate) { continue }
        $leaf = ($candidate -split '[\\/]')[-1]
        if (-not [string]::Equals($leaf, 'lidl_local.py', [System.StringComparison]::OrdinalIgnoreCase)) { continue }

        if (Test-LidlAbsolutePath $candidate) {
            if (Test-LidlSamePath $candidate $expected) { $matched.Add($process) }
            continue
        }

        $working = Get-LidlWatcherWorkingDirectory ([int]$process.ProcessId)
        $resolved = Resolve-LidlPath $candidate $working
        if ($resolved) {
            if (Test-LidlSamePath $resolved $expected) { $matched.Add($process) }
            continue
        }

        # Never terminate a process that cannot be attributed to this repository.
        $unknown.Add($process)
    }
    return [pscustomobject]@{ Matched = $matched.ToArray(); Unknown = $unknown.ToArray() }
}
