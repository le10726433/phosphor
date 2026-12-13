"""Windows update handoff, independent of Qt and the download implementation.

The app writes pending.json and this BOM-prefixed PowerShell 5.1 script in the
external state directory, then launches it before quitting. Paths and settings
travel only in PHOSPHOR_UPDATE_* environment variables. The helper probes the
unpacked folder, swaps siblings, and waits for startup's started-<token> marker.
Failures write error.txt before relaunching the previous app; helper.log records
recovery steps. Startup times out after 180 seconds by default and rolls back;
pending.json is cleared on every exit.
"""

import os
from pathlib import Path
import subprocess
import sys


SCRIPT_NAME = 'phosphor-update.ps1'
ENV_PREFIX = 'PHOSPHOR_UPDATE_'

_SCRIPT = r'''Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'

function Log([string]$message) {
    try {
        $logPath = [System.IO.Path]::Combine($env:PHOSPHOR_UPDATE_STATE_DIR, 'helper.log')
        [System.IO.File]::AppendAllText($logPath, ([DateTime]::Now.ToString('o') + ' ' + $message + [Environment]::NewLine))
    } catch { }
}

function ClearPending {
    try {
        $pendingPath = [System.IO.Path]::Combine($env:PHOSPHOR_UPDATE_STATE_DIR, 'pending.json')
        [System.IO.File]::Delete($pendingPath)
    } catch { Log ('Could not delete pending.json: ' + $_.Exception.Message) }
}

function Start([string]$dir) {
    try {
        $info = New-Object System.Diagnostics.ProcessStartInfo
        $info.FileName = [System.IO.Path]::Combine($dir, $env:PHOSPHOR_UPDATE_EXE)
        $info.WorkingDirectory = $dir
        $info.UseShellExecute = $true
        $info.WindowStyle = [System.Diagnostics.ProcessWindowStyle]$env:PHOSPHOR_UPDATE_SHOW
        Log ('Starting ' + $info.FileName)
        return [System.Diagnostics.Process]::Start($info)
    } catch {
        Log ('Start failed: ' + $_.Exception.Message)
        return $null
    }
}

function Fail([string]$message, [string]$launchDir) {
    Log $message
    try {
        $errorPath = [System.IO.Path]::Combine($env:PHOSPHOR_UPDATE_STATE_DIR, 'error.txt')
        $logPath = [System.IO.Path]::Combine($env:PHOSPHOR_UPDATE_STATE_DIR, 'helper.log')
        [System.IO.File]::WriteAllText($errorPath, ($message + [Environment]::NewLine + 'Details: ' + $logPath), [System.Text.Encoding]::UTF8)
    } catch { Log ('Could not write error.txt: ' + $_.Exception.Message) }
    ClearPending
    if ($launchDir -and [System.IO.File]::Exists([System.IO.Path]::Combine($launchDir, $env:PHOSPHOR_UPDATE_EXE))) {
        # PowerShell's built-in 'start' alias takes precedence over functions.
        $ignoredProcess = & ${function:Start} $launchDir
    }
    exit 1
}

function MoveDir([string]$src, [string]$dst, [int]$attempts = $script:retries) {
    for ($attempt = 1; $attempt -le $attempts; $attempt++) {
        try {
            [System.IO.Directory]::Move($src, $dst)
            Log ('Moved ' + $src + ' -> ' + $dst)
            return $true
        } catch {
            Log ('Move failed (' + $attempt + '/' + $attempts + ') ' + $src + ' -> ' + $dst + ': ' + $_.Exception.Message)
            if ($attempt -lt $attempts) {
                try { Start-Sleep -Milliseconds $script:retryMs }
                catch { Log ('Retry sleep failed: ' + $_.Exception.Message) }
            }
        }
    }
    return $false
}

function RemoveDir([string]$dir, [int]$attempts = 1) {
    for ($attempt = 1; $attempt -le $attempts; $attempt++) {
        try {
            if (Test-Path -LiteralPath $dir) {
                Remove-Item -LiteralPath $dir -Recurse -Force
            }
            return
        } catch {
            Log ('Remove failed (' + $attempt + '/' + $attempts + ') ' + $dir + ': ' + $_.Exception.Message)
            if ($attempt -lt $attempts) {
                Start-Sleep -Milliseconds $script:retryMs
            }
        }
    }
}

function RollbackStart([string]$message) {
    Log 'New version did not start; rolling back'
    $fallbackMessage = 'phosphor ' + $version + ' did not start. Your previous version is in ' + $oldDir + '.'
    if (-not (MoveDir $appDir $failedDir $rollbackRetries)) {
        Fail $fallbackMessage $oldDir
    }
    if (-not (MoveDir $oldDir $appDir $rollbackRetries)) {
        $recoveredNew = MoveDir $failedDir $appDir $rollbackRetries
        Fail $fallbackMessage $oldDir
    }
    RemoveDir $failedDir
    Fail $message $appDir
}

try {
    $appDir = $env:PHOSPHOR_UPDATE_APP_DIR
    $newDir = $env:PHOSPHOR_UPDATE_NEW_DIR
    $oldDir = $env:PHOSPHOR_UPDATE_OLD_DIR
    $failedDir = $env:PHOSPHOR_UPDATE_FAILED_DIR
    $stateDir = $env:PHOSPHOR_UPDATE_STATE_DIR
    $token = $env:PHOSPHOR_UPDATE_TOKEN
    $version = $env:PHOSPHOR_UPDATE_VERSION
    $exeName = $env:PHOSPHOR_UPDATE_EXE
    $appProcessId = [int]$env:PHOSPHOR_UPDATE_PID
    $waitExit = [int]$env:PHOSPHOR_UPDATE_WAIT_EXIT
    $waitStart = [int]$env:PHOSPHOR_UPDATE_WAIT_START
    $script:retries = [int]$env:PHOSPHOR_UPDATE_RETRIES
    $script:retryMs = [int]$env:PHOSPHOR_UPDATE_RETRY_MS
    $rollbackRetries = 3 * $script:retries
    $ready = $newDir + '-ready'
    $marker = [System.IO.Path]::Combine($stateDir, ('started-' + $token))
    Log ('Waiting for app process ' + $appProcessId)
    $appProcess = Get-Process -Id $appProcessId -ErrorAction SilentlyContinue
    if ($null -ne $appProcess) {
        if (-not $appProcess.WaitForExit($waitExit * 1000)) {
            Fail 'phosphor did not quit, so the update was not installed. Nothing was changed.' ''
        }
    }

    Log 'Checking app folders'
    if (-not [System.IO.File]::Exists([System.IO.Path]::Combine($newDir, $exeName))) {
        Fail 'The unpacked update is missing its app. Nothing was changed.' $appDir
    }
    if (-not [System.IO.File]::Exists([System.IO.Path]::Combine($appDir, $exeName))) {
        Fail 'The installed phosphor app is missing. Nothing was changed.' $appDir
    }
    if (Test-Path -LiteralPath $oldDir) {
        $ours = [System.IO.Directory]::Exists($oldDir) -and (
            [System.IO.File]::Exists([System.IO.Path]::Combine($oldDir, $exeName)) -or
            [System.IO.Directory]::Exists([System.IO.Path]::Combine($oldDir, '_internal')))
        if ((-not $ours) -and [System.IO.Directory]::Exists($oldDir)) {
            $others = @(Get-ChildItem -LiteralPath $oldDir -Force | Where-Object { $_.Name -ine 'README.md' })
            $ours = $others.Count -eq 0
        }
        if ($ours) {
            RemoveDir $oldDir
        }
        if (Test-Path -LiteralPath $oldDir) {
            Fail 'The previous update backup could not be removed. Nothing was changed.' $appDir
        }
    }
    foreach ($leftover in @($failedDir, $ready)) {
        RemoveDir $leftover
        if (Test-Path -LiteralPath $leftover) {
            Fail ('An update leftover could not be removed: ' + $leftover + '. Nothing was changed.') $appDir
        }
    }

    Log 'Probing the unpacked update'
    if (-not (MoveDir $newDir $ready)) {
        Fail 'The unpacked update folder is in use and could not be prepared. Nothing was changed.' $appDir
    }
    if (-not (MoveDir $appDir $oldDir)) {
        $probeRestored = MoveDir $ready $newDir $rollbackRetries
        Fail 'phosphor could not move its folder aside (a file in it is in use; close any windows showing that folder and try again). Nothing was changed.' $appDir
    }

    # Test-only fault injection, never supplied by environment().
    $testFailure = $env:PHOSPHOR_UPDATE_TEST_FAIL
    $swapped = $false
    if (($testFailure -ne 'swap') -and ($testFailure -ne 'rollback')) {
        $swapped = MoveDir $ready $appDir
    } else { Log ('Test-only swap failure: ' + $testFailure) }
    if (-not $swapped) {
        $restored = $false
        if ($testFailure -ne 'rollback') {
            $restored = MoveDir $oldDir $appDir $rollbackRetries
        } else { Log 'Test-only rollback failure' }
        if ($restored) {
            Fail 'The update could not be moved into place. Your previous version was restored.' $appDir
        }
        Fail ('The update could not be moved into place. Your previous version is in ' + $oldDir + '; rename that folder back to ' + [System.IO.Path]::GetFileName($appDir) + '.') $oldDir
    }

    $proc = & ${function:Start} $appDir
    if ($null -eq $proc) { RollbackStart ('phosphor ' + $version + ' did not start, so your previous version was restored.') }
    $timer = [System.Diagnostics.Stopwatch]::StartNew()
    Log 'Waiting for the startup marker'
    while ($true) {
        if ([System.IO.File]::Exists($marker)) {
            [System.IO.File]::Delete($marker)
            ClearPending
            RemoveDir $oldDir 3
            Log 'Update started successfully'
            exit 0
        }
        $proc.Refresh()
        if ($proc.HasExited) {
            # Check again after observing exit: startup may have just written it.
            if ([System.IO.File]::Exists($marker)) { continue }
            RollbackStart ('phosphor ' + $version + ' did not start, so your previous version was restored.')
        }
        if ($timer.Elapsed.TotalSeconds -ge $waitStart) {
            Log 'Startup wait timed out; stopping the new version and rolling back'
            if (($null -ne $proc) -and (-not $proc.HasExited)) {
                try { $closed = $proc.CloseMainWindow() }
                catch { Log ('Could not close the new app window: ' + $_.Exception.Message) }
                if (-not $proc.WaitForExit(5000)) {
                    try { $proc.Kill() }
                    catch { Log ('Could not stop the new app: ' + $_.Exception.Message) }
                    $stopped = $proc.WaitForExit(10000)
                }
            }
            if ([System.IO.File]::Exists($marker)) { continue }
            RollbackStart ('phosphor ' + $version + ' did not finish starting within ' + $waitStart + ' seconds, so your previous version was restored.')
        }
        Start-Sleep -Milliseconds 250
    }
} catch {
    $unexpectedMessage = 'The update helper encountered an unexpected error: ' + $_.Exception.Message
    Log $unexpectedMessage
    $recoveryDir = ''
    try {
        $appDir = $env:PHOSPHOR_UPDATE_APP_DIR
        $oldDir = $env:PHOSPHOR_UPDATE_OLD_DIR
        if ((-not [System.IO.Directory]::Exists($appDir)) -and [System.IO.Directory]::Exists($oldDir)) {
            $restored = MoveDir $oldDir $appDir (3 * [int]$env:PHOSPHOR_UPDATE_RETRIES)
            if ($restored) {
                $recoveryDir = $appDir
                $unexpectedMessage += ' Your previous version was restored.'
            } else {
                $recoveryDir = $oldDir
                $unexpectedMessage += ' Your previous version is in ' + $oldDir + '; rename that folder back to ' + [System.IO.Path]::GetFileName($appDir) + '.'
            }
        }
    } catch { Log ('Unexpected recovery error: ' + $_.Exception.Message) }
    Fail $unexpectedMessage $recoveryDir
}
'''


def script_text() -> str:
    return _SCRIPT


def write_script(state_dir) -> Path:
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / SCRIPT_NAME
    path.write_text(script_text(), encoding='utf-8-sig')
    return path


def environment(*, pid, app_dir, new_dir, old_dir, failed_dir, state_dir,
                token, version, exe_name='phosphor.exe', wait_exit=120,
                wait_start=180, retries=25, retry_ms=200, show='Normal',
                base=None) -> dict:
    if show not in ('Normal', 'Hidden'):
        raise ValueError("show must be 'Normal' or 'Hidden'")
    result = {key: value for key, value in (os.environ if base is None else base).items()
              if not key.upper().startswith(('_PYI_', '_MEIPASS'))}
    result['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    values = dict(PID=pid, APP_DIR=Path(app_dir), NEW_DIR=Path(new_dir),
                  OLD_DIR=Path(old_dir), FAILED_DIR=Path(failed_dir),
                  STATE_DIR=Path(state_dir), TOKEN=token, VERSION=version,
                  EXE=exe_name, WAIT_EXIT=wait_exit, WAIT_START=wait_start,
                  RETRIES=retries, RETRY_MS=retry_ms, SHOW=show)
    result.update((ENV_PREFIX + key, str(value)) for key, value in values.items())
    return result


def powershell_path() -> str:
    return os.path.join(os.environ.get('SystemRoot', r'C:\Windows'),
                        'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')


def command(script_path) -> list:
    return [powershell_path(), '-NoProfile', '-ExecutionPolicy', 'Bypass',
            '-WindowStyle', 'Hidden', '-File', str(script_path)]


def launch(script_path, env, cwd, popen=None):
    popen = popen or subprocess.Popen
    flags = 0
    breakaway = 0
    if sys.platform == 'win32':
        flags = (getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                 | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
        breakaway = getattr(subprocess, 'CREATE_BREAKAWAY_FROM_JOB', 0)
    options = dict(env=env, cwd=str(cwd), close_fds=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, creationflags=flags | breakaway)
    try:
        return popen(command(script_path), **options)
    except OSError:
        options['creationflags'] = flags
        return popen(command(script_path), **options)
