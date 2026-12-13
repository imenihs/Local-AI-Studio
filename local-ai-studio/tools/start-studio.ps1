# Starts Local AI Studio (uvicorn) hidden, with output redirected to log files.
# Called from start.bat; environment variables set there are inherited.
# On failure this script exits non-zero and prints the log locations so the
# caller can show them. Stop with tools\stop.ps1 (it finds the process by
# executable path and command line, so hidden windows do not matter).
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'process_tree.ps1')
$studio = Split-Path -Parent $PSScriptRoot
$root = Split-Path -Parent $studio
$logs = Join-Path $root 'runtime\logs'
$python = Join-Path $studio '.venv\Scripts\python.exe'
# 日次ログ (studio-YYYY-MM-DD.log)。日時付き・追記・14日保持は run_logged.py が担う。
$todayLog = Join-Path $logs ("studio-{0}.log" -f (Get-Date -Format 'yyyy-MM-dd'))

function Test-Studio {
    try {
        Invoke-WebRequest -Uri 'http://127.0.0.1:8765/dev' -TimeoutSec 2 -UseBasicParsing | Out-Null
        return $true
    } catch { return $false }
}

# 二重起動防止: 既に応答していれば何もしない (start.bat側のチェックの保険)。
if (Test-Studio) {
    Write-Host '[OK] Local AI Studio is already running. Web UI: http://127.0.0.1:8765/'
    exit 0
}
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    Write-Host "[ERROR] .venv not found: $python (run setup.bat in the project root first)"
    exit 1
}

New-Item -ItemType Directory -Path $logs -Force | Out-Null
# uvicorn must run with a single worker (see README).
# 出力は run_logged.py 経由で日時付き日次ログへ追記する (上書きしない)。
$wrapper = Join-Path $PSScriptRoot 'run_logged.py'
$arguments = @('-B', ('"' + $wrapper + '"'), '--log-dir', ('"' + $logs + '"'),
    '--name', 'studio', '--cwd', ('"' + $studio + '"'), '--',
    ('"' + $python + '"'), '-m', 'uvicorn', 'app:app',
    '--host', '127.0.0.1', '--port', '8765', '--workers', '1')
$process = Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $studio `
    -WindowStyle Hidden -PassThru

# 起動確認: 応答するか、プロセスが落ちるか、60秒経つまで待つ。
for ($i = 0; $i -lt 60; $i++) {
    if (Test-Studio) {
        Write-Host "[OK] Local AI Studio started (PID $($process.Id)). Web UI: http://127.0.0.1:8765/ Logs: $logs"
        exit 0
    }
    if ($process.HasExited) { break }
    Start-Sleep -Seconds 1
}
if (-not $process.HasExited) {
    # 応答しないまま残すと次回起動と競合するので止める。
    # ラッパーだけ止めると uvicorn が孤児として残るためツリーで止める。
    Stop-ProcessTree $process.Id
    Write-Host '[ERROR] Local AI Studio did not respond within 60 seconds; stopped it.'
} else {
    Write-Host "[ERROR] Local AI Studio exited during startup (exit code $($process.ExitCode))."
}
Write-Host "[ERROR] Check the log: $todayLog"
exit 1
