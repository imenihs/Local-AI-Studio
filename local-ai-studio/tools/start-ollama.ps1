# Starts every Ollama server listed in the config "ollama_servers" (project-local binary and
# model store). A server with "kv_cache_type" runs with flash attention and that KV cache type;
# the others keep the default f16 cache. Servers already answering are left alone.
# See studio07/ollama_servers.py for why Qwen has its own server. Stop with tools\stop.ps1.
# Servers run hidden; output goes to ..\runtime\logs\ollama-<port>-YYYY-MM-DD.log
# (日時付き・追記・14日保持。tools\run_logged.py 経由)。
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'process_tree.ps1')
$studio = Split-Path -Parent $PSScriptRoot
$root = [IO.Path]::GetFullPath((Join-Path $studio '..\ollama'))
$exe = Join-Path $root 'bin\ollama.exe'
$logs = [IO.Path]::GetFullPath((Join-Path $studio '..\runtime\logs'))
# config.json merged with config.local.json (local_config.py).
$json = & (Join-Path $studio '.venv\Scripts\python.exe') -B (Join-Path $studio 'local_config.py') ollama_servers
if ($LASTEXITCODE -ne 0) { Write-Host '[ERROR] Cannot read ollama_servers from the config.'; exit 1 }
$servers = @(($json | ConvertFrom-Json))  # parentheses enumerate the array in Windows PowerShell 5.1
if ($servers.Count -eq 0 -or $null -eq $servers[0]) { $servers = @([pscustomobject]@{ url = 'http://127.0.0.1:11434' }) }

function Test-Ollama($url) {
    try { Invoke-RestMethod -Uri "$url/api/version" -TimeoutSec 2 | Out-Null; return $true } catch { return $false }
}

foreach ($server in $servers) {
    $url = $server.url.TrimEnd('/')
    $uri = [Uri]$url
    $hostPort = "$($uri.Host):$($uri.Port)"
    if (Test-Ollama $url) { Write-Host "Ollama is already running on $hostPort."; continue }
    $env:OLLAMA_HOST = $hostPort
    $env:OLLAMA_MODELS = Join-Path $root 'models'
    if ($server.kv_cache_type) {
        $env:OLLAMA_FLASH_ATTENTION = '1'
        $env:OLLAMA_KV_CACHE_TYPE = $server.kv_cache_type
        $kv = $server.kv_cache_type
    } else {
        Remove-Item Env:OLLAMA_FLASH_ATTENTION, Env:OLLAMA_KV_CACHE_TYPE -ErrorAction SilentlyContinue
        $kv = 'f16'
    }
    Write-Host "Starting project-local Ollama on $hostPort (KV cache $kv)..."
    New-Item -ItemType Directory -Path $logs -Force | Out-Null
    $todayLog = Join-Path $logs ("ollama-{0}-{1}.log" -f $uri.Port, (Get-Date -Format 'yyyy-MM-dd'))
    $wrapper = Join-Path $PSScriptRoot 'run_logged.py'
    $python = Join-Path $studio '.venv\Scripts\python.exe'
    $arguments = @('-B', ('"' + $wrapper + '"'), '--log-dir', ('"' + $logs + '"'),
        '--name', "ollama-$($uri.Port)", '--', ('"' + $exe + '"'), 'serve')
    $process = Start-Process -FilePath $python -ArgumentList $arguments -WindowStyle Hidden -PassThru
    $ready = $false
    for ($i = 0; $i -lt 30 -and -not $ready; $i++) {
        if ($process.HasExited) { break }
        Start-Sleep -Seconds 1; $ready = Test-Ollama $url
    }
    if (-not $ready) {
        # ラッパーだけ止めると ollama 本体が孤児として残るためツリーで止める。
        if (-not $process.HasExited) { Stop-ProcessTree $process.Id }
        Write-Host "[ERROR] Ollama on $hostPort did not respond within 30 seconds. Check the log: $todayLog"
        exit 1
    }
}
exit 0
