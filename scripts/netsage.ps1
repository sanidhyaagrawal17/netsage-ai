<#
.SYNOPSIS
    NetSage AI Service Manager Script
#>

param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$CliArgs
)

$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path

# Clean PATH setup
$pathsToPrepend = @(
    (Join-Path $Root '.venv\Scripts'),
    'D:\nodejs',
    'D:\ollama',
    'D:\Git\cmd'
)
foreach ($p in $pathsToPrepend) {
    if (Test-Path $p) {
        if ($env:PATH -notlike "*$p*") {
            $env:PATH = "$p;$env:PATH"
        }
    }
}

function Show-Help {
    Write-Host "Usage: start_app.bat [start|stop|restart|status] [--no-browser] [--detached]"
    Write-Host ""
    Write-Host "Actions:"
    Write-Host "  start     Start backend (live logs in this window), frontend, and ollama (default)"
    Write-Host "  stop      Stop all running NetSage services and Ollama"
    Write-Host "  restart   Restart all services"
    Write-Host "  status    Show status of all services"
    Write-Host "  help      Show this help message"
    Write-Host ""
    Write-Host "Flags:"
    Write-Host "  --no-browser, -NoBrowser  Do not open browser on start"
    Write-Host "  --detached, -Detached     Run backend hidden in background and exit immediately"
}

# Strict CLI argument parsing
$action = 'start'
$openBrowser = $true
$detached = $false
$actionSet = $false

$i = 0
while ($i -lt $CliArgs.Count) {
    $arg = $CliArgs[$i]
    switch -Regex ($arg) {
        '^(help|--help|-h)$' {
            if ($actionSet -and $action -ne 'help') {
                Write-Host "[ERROR] Multiple actions specified."
                Write-Host "Usage: start_app.bat [start|stop|restart|status] [--no-browser] [--detached]"
                exit 2
            }
            $action = 'help'
            $actionSet = $true
        }
        '^(start|stop|restart|status)$' {
            if ($actionSet -and $action -ne $Matches[1]) {
                Write-Host "[ERROR] Multiple actions specified."
                Write-Host "Usage: start_app.bat [start|stop|restart|status] [--no-browser] [--detached]"
                exit 2
            }
            $action = $Matches[1]
            $actionSet = $true
        }
        '^(--no-browser|-NoBrowser)$' {
            $openBrowser = $false
        }
        '^(--detached|-Detached)$' {
            $detached = $true
        }
        default {
            Write-Host "[ERROR] Unknown argument: $arg"
            Write-Host "Usage: start_app.bat [start|stop|restart|status] [--no-browser] [--detached]"
            exit 2
        }
    }
    $i++
}

function Stop-WebServices {
    $conns = Get-NetTCPConnection -LocalPort 8001,5173 -State Listen -ErrorAction SilentlyContinue
    $pidsToKill = @()
    if ($conns) {
        foreach ($c in $conns) {
            if ($c.OwningProcess -and $c.OwningProcess -ne 0 -and $c.OwningProcess -ne $PID) {
                $pidsToKill += $c.OwningProcess
            }
        }
    }

    $rootEscaped = [regex]::Escape($Root)
    $procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue
    if ($procs) {
        foreach ($p in $procs) {
            if ($p.Name -match '^(python|node)') {
                $cmd = $p.CommandLine
                if ($cmd) {
                    $matchRoot = ($cmd -match $rootEscaped)
                    $matchScript = ($cmd -match '(server\.py|pt_listener\.py|vite)')
                    $matchPt = ($cmd -match '(^|[\s"\\/])pt_listener\.py([\s"]|$)')
                    if (($matchRoot -and $matchScript) -or $matchPt) {
                        if ($p.ProcessId -ne 0 -and $p.ProcessId -ne $PID) {
                            $pidsToKill += $p.ProcessId
                        }
                    }
                }
            }
        }
    }

    $uniquePids = $pidsToKill | Select-Object -Unique
    foreach ($pidVal in $uniquePids) {
        Stop-Process -Id $pidVal -Force -ErrorAction SilentlyContinue
    }
}

function Stop-AllServices {
    Stop-WebServices
    $ollamaConns = Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue
    $pidsToKill = @()
    if ($ollamaConns) {
        foreach ($c in $ollamaConns) {
            if ($c.OwningProcess -and $c.OwningProcess -ne 0 -and $c.OwningProcess -ne $PID) {
                $pidsToKill += $c.OwningProcess
            }
        }
    }
    $ollamaProcs = Get-Process -Name 'ollama*' -ErrorAction SilentlyContinue
    if ($ollamaProcs) {
        foreach ($p in $ollamaProcs) {
            if ($p.Id -ne 0 -and $p.Id -ne $PID) {
                $pidsToKill += $p.Id
            }
        }
    }
    $uniquePids = $pidsToKill | Select-Object -Unique
    foreach ($pidVal in $uniquePids) {
        Stop-Process -Id $pidVal -Force -ErrorAction SilentlyContinue
    }

    Start-Sleep -Milliseconds 400

    $checkConns = Get-NetTCPConnection -LocalPort 8001,5173,11434 -State Listen -ErrorAction SilentlyContinue
    $activePorts = @()
    if ($checkConns) {
        foreach ($c in $checkConns) {
            if ($c.OwningProcess -and $c.OwningProcess -ne 0 -and $c.OwningProcess -ne $PID) {
                $activePorts += $c.LocalPort
            }
        }
    }
    $activePorts = $activePorts | Select-Object -Unique
    if ($activePorts.Count -gt 0) {
        Write-Host "[WARNING] Ports still listening: $($activePorts -join ', ')"
        exit 1
    } else {
        Write-Host "All services stopped (8001, 5173, 11434 free; GPU VRAM released)."
    }
}

function Test-HttpEndpoint {
    param([string]$Url)
    try {
        $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
        return $true
    } catch {
        return $false
    }
}

function Show-Status {
    $ports = @(8001, 5173, 11434)
    $conns = Get-NetTCPConnection -LocalPort $ports -State Listen -ErrorAction SilentlyContinue

    # Backend
    $bePid = $null
    foreach ($c in $conns) {
        if ($c.LocalPort -eq 8001) { $bePid = $c.OwningProcess }
    }
    $beHttp = Test-HttpEndpoint 'http://127.0.0.1:8001/api/health'
    if ($bePid) {
        if ($beHttp) {
            Write-Host "Backend (Port 8001): RUNNING (PID $bePid, HTTP OK)"
        } else {
            Write-Host "Backend (Port 8001): RUNNING (PID $bePid, HTTP UNREACHABLE)"
        }
    } else {
        Write-Host "Backend (Port 8001): STOPPED"
    }

    # Frontend
    $fePid = $null
    foreach ($c in $conns) {
        if ($c.LocalPort -eq 5173) { $fePid = $c.OwningProcess }
    }
    $feHttp = (Test-HttpEndpoint 'http://localhost:5173/') -or (Test-HttpEndpoint 'http://127.0.0.1:5173/')
    if ($fePid) {
        if ($feHttp) {
            Write-Host "Frontend (Port 5173): RUNNING (PID $fePid, HTTP OK)"
        } else {
            Write-Host "Frontend (Port 5173): RUNNING (PID $fePid, HTTP UNREACHABLE)"
        }
    } else {
        Write-Host "Frontend (Port 5173): STOPPED"
    }

    # Ollama
    $olPid = $null
    foreach ($c in $conns) {
        if ($c.LocalPort -eq 11434) { $olPid = $c.OwningProcess }
    }
    $olHttp = Test-HttpEndpoint 'http://127.0.0.1:11434/api/tags'
    if ($olPid) {
        $modelCount = 0
        if ($olHttp) {
            try {
                $tagsResp = Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 2 -ErrorAction Stop
                if ($tagsResp -and $tagsResp.models) {
                    $modelCount = $tagsResp.models.Count
                }
            } catch {}
            Write-Host "Ollama (Port 11434): RUNNING (PID $olPid, HTTP OK, Models: $modelCount)"
        } else {
            Write-Host "Ollama (Port 11434): RUNNING (PID $olPid, HTTP UNREACHABLE)"
        }
    } else {
        Write-Host "Ollama (Port 11434): STOPPED"
    }
}

function Start-AllServices {
    Stop-WebServices

    $venvPy = Join-Path $Root '.venv\Scripts\python.exe'
    $py = $null
    if (Test-Path $venvPy) {
        $py = $venvPy
    } else {
        $cmdPy = Get-Command python -ErrorAction SilentlyContinue
        if ($cmdPy) { $py = $cmdPy.Source }
    }

    if (-not $py) {
        Write-Host "[ERROR] Python interpreter not found."
        exit 1
    }

    $serverPy = Join-Path $Root 'server.py'
    $beLog = Join-Path $Root 'backend.log'
    $beErrLog = Join-Path $Root 'backend.err.log'
    $feLog = Join-Path $Root 'frontend.log'
    $feErrLog = Join-Path $Root 'frontend.err.log'
    $frontendDir = Join-Path $Root 'frontend'

    $nodeCmd = Get-Command node -ErrorAction SilentlyContinue
    $viteJs = Join-Path $Root 'frontend\node_modules\vite\bin\vite.js'
    $fe = $null

    if ($nodeCmd -and (Test-Path $viteJs)) {
        try {
            $fe = Start-Process -FilePath $nodeCmd.Source -ArgumentList ('"' + $viteJs + '"') -WorkingDirectory $frontendDir -WindowStyle Hidden -RedirectStandardOutput $feLog -RedirectStandardError $feErrLog -PassThru
        } catch {
            Write-Host "[ERROR] Failed to start frontend via vite.js: $_"
        }
    }

    if (-not $fe) {
        $npmCmd = Get-Command npm -ErrorAction SilentlyContinue
        if ($npmCmd) {
            try {
                $fe = Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', 'npm run dev' -WorkingDirectory $frontendDir -WindowStyle Hidden -RedirectStandardOutput $feLog -RedirectStandardError $feErrLog -PassThru
            } catch {
                Write-Host "[ERROR] Failed to start frontend via npm: $_"
            }
        }
    }

    if (-not $fe) {
        Write-Host "[ERROR] Frontend could not be started (neither node/vite.js nor npm available/working)."
        Stop-WebServices
        exit 1
    }

    if (-not $detached) {
        # Wait briefly for Frontend before attaching live Backend in this terminal
        $feOk = $false
        for ($a = 0; $a -lt 35; $a++) {
            if ($fe.HasExited) {
                Write-Host "[ERROR] Frontend exited early (code $($fe.ExitCode))"
                if (Test-Path $feErrLog) { Get-Content $feErrLog -Tail 10 }
                Stop-WebServices
                exit 1
            }
            $feOk = (Test-HttpEndpoint 'http://localhost:5173/') -or (Test-HttpEndpoint 'http://127.0.0.1:5173/')
            if ($feOk) { break }
            Start-Sleep -Milliseconds 300
        }
        if (-not $feOk) {
            Write-Host "[ERROR] Frontend failed to start on port 5173."
            Stop-WebServices
            exit 1
        }

        if ($openBrowser) {
            # Open browser automatically once Backend /api/health responds
            $openerCmd = '$d=(Get-Date).AddSeconds(25); while((Get-Date)-lt $d){ try{ if((Invoke-WebRequest "http://127.0.0.1:8001/api/health" -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200){ Start-Process "http://localhost:5173"; break } }catch{} Start-Sleep -Milliseconds 400 }'
            Start-Process -FilePath 'powershell.exe' -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', $openerCmd -WindowStyle Hidden | Out-Null
        }

function Disable-ConsoleQuickEdit {
    try {
        if (-not ('NetSageConsoleHelper' -as [type])) {
            Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class NetSageConsoleHelper {
    private const int STD_INPUT_HANDLE = -10;
    private const uint ENABLE_QUICK_EDIT_MODE = 0x0040;
    private const uint ENABLE_EXTENDED_FLAGS = 0x0080;
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr GetStdHandle(int nStdHandle);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetConsoleMode(IntPtr hConsoleHandle, out uint lpMode);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetConsoleMode(IntPtr hConsoleHandle, uint dwMode);
    public static void DisableQuickEdit() {
        IntPtr handle = GetStdHandle(STD_INPUT_HANDLE);
        if (handle == IntPtr.Zero || handle == new IntPtr(-1)) return;
        uint mode;
        if (GetConsoleMode(handle, out mode)) {
            mode = (mode & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS;
            SetConsoleMode(handle, mode);
        }
    }
}
'@
        }
        [NetSageConsoleHelper]::DisableQuickEdit()
    } catch {}
}

        Write-Host ""
        Write-Host "=== NetSage AI Running (Live Backend Output) ==="
        Write-Host "Frontend: http://localhost:5173 (PID $($fe.Id), hidden)"
        Write-Host "Backend:  http://127.0.0.1:8001 (streaming below)"
        Write-Host "Ollama:   http://127.0.0.1:11434 (auto-started by backend)"
        Write-Host "Press Ctrl+C to stop Backend, Frontend, and Ollama."
        Write-Host "================================================"
        Write-Host ""

        Disable-ConsoleQuickEdit

        try {
            Set-Location $Root
            & $py -u $serverPy
        } finally {
            Write-Host ""
            Write-Host "Shutting down NetSage AI services..."
            Stop-AllServices
        }
        exit 0
    }

    try {
        $be = Start-Process -FilePath $py -ArgumentList @('-u', ('"' + $serverPy + '"')) -WorkingDirectory $Root -WindowStyle Hidden -RedirectStandardOutput $beLog -RedirectStandardError $beErrLog -PassThru
    } catch {
        Write-Host "[ERROR] Failed to start backend: $_"
        Stop-WebServices
        exit 1
    }

    # Readiness polling loop (up to 30 seconds, 400ms sleep)
    $maxAttempts = 75 # 75 * 400ms = 30 seconds
    $attempt = 0
    $beOk = $false
    $feOk = $false
    $olOk = $false

    while ($attempt -lt $maxAttempts) {
        # Fail fast checks
        if (-not $beOk -and $be.HasExited) {
            Write-Host "[ERROR] Backend exited early (code $($be.ExitCode))"
            if (Test-Path $beErrLog) {
                Get-Content $beErrLog -Tail 10
            }
            Stop-WebServices
            exit 1
        }
        if (-not $feOk -and $fe.HasExited) {
            Write-Host "[ERROR] Frontend exited early (code $($fe.ExitCode))"
            if (Test-Path $feErrLog) {
                Get-Content $feErrLog -Tail 10
            }
            Stop-WebServices
            exit 1
        }

        if (-not $beOk) {
            $beOk = Test-HttpEndpoint 'http://127.0.0.1:8001/api/health'
        }
        if (-not $feOk) {
            $feOk = (Test-HttpEndpoint 'http://localhost:5173/') -or (Test-HttpEndpoint 'http://127.0.0.1:5173/')
        }
        if (-not $olOk) {
            $olOk = Test-HttpEndpoint 'http://127.0.0.1:11434/api/tags'
        }

        if ($beOk -and $feOk -and $olOk) {
            break
        }

        Start-Sleep -Milliseconds 400
        $attempt++
    }

    Write-Host ""
    Write-Host "=== NetSage AI Service Status ==="
    Write-Host "Backend (8001):  $(if ($beOk) { 'RUNNING (PID ' + $be.Id + ', HTTP OK)' } else { 'UNREACHABLE / FAILED' })"
    Write-Host "Frontend (5173): $(if ($feOk) { 'RUNNING (PID ' + $fe.Id + ', HTTP OK)' } else { 'UNREACHABLE / FAILED' })"
    Write-Host "Ollama (11434):  $(if ($olOk) { 'RUNNING (HTTP OK)' } else { 'UNREACHABLE / NOT RUNNING' })"
    Write-Host "Logs:            $beLog, $feLog"
    Write-Host "To stop:         start_app.bat stop"
    Write-Host "================================"

    if (-not $beOk -or (-not $feOk)) {
        Write-Host "[ERROR] Services failed to pass readiness check within 30 seconds."
        Stop-WebServices
        exit 1
    }

    if ($openBrowser) {
        Start-Process 'http://localhost:5173'
    }

    exit 0
}

switch ($action) {
    'start' {
        Start-AllServices
    }
    'stop' {
        Stop-AllServices
    }
    'restart' {
        Stop-AllServices
        Start-AllServices
    }
    'status' {
        Show-Status
    }
    'help' {
        Show-Help
    }
}
