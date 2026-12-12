# Stops only this application's uvicorn and the sibling project-local Ollama.
# Forced termination aborts inference; queued/running tasks become interrupted on restart.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'process_tree.ps1')
$studio = Split-Path -Parent $PSScriptRoot
$appRoot = $studio.TrimEnd('\') + '\'
$ollamaPath = [IO.Path]::GetFullPath((Join-Path $studio '..\ollama\bin\ollama.exe'))
function Get-ProjectProcess {
    # 本体 (uvicorn / ollama.exe) に加え、run_logged.py ラッパーも対象にする。
    # 本体だけ止めるとラッパーが残り、本体だけ止め損ねると孤児がlistenし続ける。
    Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='ollama.exe'" |
        Where-Object { $_.ExecutablePath -and $_.CommandLine -and (
            ($_.Name -eq 'python.exe' -and $_.ExecutablePath.StartsWith($appRoot, [StringComparison]::OrdinalIgnoreCase) -and (
                ($_.CommandLine -match 'uvicorn' -and $_.CommandLine -match 'app:app') -or
                ($_.CommandLine -match 'run_logged\.py' -and $_.CommandLine -match '--name (studio|ollama-)'))) -or
            ($_.Name -eq 'ollama.exe' -and [string]::Equals($_.ExecutablePath,$ollamaPath,[StringComparison]::OrdinalIgnoreCase))) }
}
function Stop-Target([string]$label, [object[]]$targets) {
    if (-not $targets) { Write-Host "${label}: not running"; return }
    foreach ($p in $targets) {
        Write-Host "${label}: stopping PID $($p.ProcessId)"
        # ラッパー経由でも子ごと止める (孤児を残さない)。
        Stop-ProcessTree ([int]$p.ProcessId)
    }
}
$app = Get-ProjectProcess | Where-Object { $_.Name -eq 'python.exe' }
Stop-Target 'Local AI Studio' $app
$ollama = Get-ProjectProcess | Where-Object { $_.Name -eq 'ollama.exe' }
Stop-Target 'Ollama' $ollama
$ids = @($app) + @($ollama) | Where-Object { $_ } | ForEach-Object { $_.ProcessId }
for ($i = 0; $i -lt 20 -and $ids; $i++) {
    $ids = $ids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue }
    if ($ids) { Start-Sleep -Milliseconds 500 }
}
if ($ids) { Write-Host "[WARN] still running: PID $($ids -join ', ')"; exit 1 }
if (Get-NetTCPConnection -State Listen -LocalPort 8765 -ErrorAction SilentlyContinue) {
    Write-Host '[WARN] A process is still listening on Studio port 8765.'
    exit 1
}
Write-Host 'Stopped.'
