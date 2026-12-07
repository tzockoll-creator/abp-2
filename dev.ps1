param(
    [switch]$NoReload
)

$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot

Write-Host "===============================================" -ForegroundColor Cyan
Write-Host "  signal-watch :: Local Dev Stack Launcher     " -ForegroundColor Cyan
Write-Host "===============================================" -ForegroundColor Cyan

$VenvPython = Join-Path $RepoRoot "backend\.venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Host "[setup] Creating Python virtual environment in backend\.venv..." -ForegroundColor Yellow
    python -m venv (Join-Path $RepoRoot "backend\.venv")
    & $VenvPython -m pip install -r (Join-Path $RepoRoot "backend\requirements.txt")
}

$NodeModules = Join-Path $RepoRoot "frontend\node_modules"
if (-not (Test-Path $NodeModules)) {
    Write-Host "[setup] Installing frontend dependencies..." -ForegroundColor Yellow
    npm --prefix (Join-Path $RepoRoot "frontend") install
}

$EnvFile = Join-Path $RepoRoot ".env"
$EnvExample = Join-Path $RepoRoot ".env.example"
if (-not (Test-Path $EnvFile) -and (Test-Path $EnvExample)) {
    Copy-Item $EnvExample $EnvFile
    Write-Host "[info] Created .env from .env.example (Mock Mode ready; add API keys for Live Mode)." -ForegroundColor Green
}

$BackendProc = $null
$FrontendProc = $null

try {
    Write-Host "[start] Launching FastAPI backend on http://localhost:8000 ..." -ForegroundColor Green
    if ($NoReload) {
        $BackendArgs = @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000")
    } else {
        # Launch Uvicorn reloader in an isolated hidden console so its Windows CTRL_C_EVENT
        # reload signal cannot terminate a shared parent terminal or CLI session.
        $BackendArgs = @("-u", "dev_launcher.py", "--host", "127.0.0.1", "--port", "8000")
    }
    $BackendProc = Start-Process `
        -FilePath $VenvPython `
        -ArgumentList $BackendArgs `
        -WorkingDirectory (Join-Path $RepoRoot "backend") `
        -NoNewWindow `
        -PassThru

    Write-Host "[start] Launching Vite frontend on http://localhost:5173 ..." -ForegroundColor Green
    $FrontendProc = Start-Process `
        -FilePath "npm.cmd" `
        -ArgumentList "run", "dev", "--", "--host", "127.0.0.1", "--port", "5173" `
        -WorkingDirectory (Join-Path $RepoRoot "frontend") `
        -NoNewWindow `
        -PassThru

    Write-Host ""
    Write-Host "  Dashboard : http://localhost:5173" -ForegroundColor White
    Write-Host "  API Docs  : http://localhost:8000/docs" -ForegroundColor DarkGray
    Write-Host "  Press Ctrl+C to stop both servers." -ForegroundColor Yellow
    Write-Host ""

    while (-not $BackendProc.HasExited -and -not $FrontendProc.HasExited) {
        Start-Sleep -Seconds 1
    }
}
finally {
    Write-Host "`n[stop] Shutting down signal-watch servers..." -ForegroundColor Yellow
    if ($BackendProc -and -not $BackendProc.HasExited) {
        & taskkill /PID $BackendProc.Id /T /F 2>$null | Out-Null
    }
    if ($FrontendProc -and -not $FrontendProc.HasExited) {
        & taskkill /PID $FrontendProc.Id /T /F 2>$null | Out-Null
    }
}
