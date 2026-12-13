# Starts (or with -Stop, stops) the Web / MCP / IDE relay (mcp_gateway.py).
# The proxy address, port and public URL come from config.json + config.local.json
# ("remote" section); -ProxyAddress overrides remote.proxy_ip.
param(
    [string]$ProxyAddress = '',
    [switch]$Stop
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'process_tree.ps1')
$studio = Split-Path -Parent $PSScriptRoot
$root = Split-Path -Parent $studio
$runtime = Join-Path $root 'runtime'
$gateway = Join-Path $runtime 'mcp-gateway'
$keys = Join-Path $runtime 'keys'
$logs = Join-Path $gateway 'logs'
$python = Join-Path $studio '.venv\Scripts\python.exe'
$script = Join-Path $studio 'mcp_gateway.py'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw "Python environment missing: $python (run setup.bat)" }

function Get-Setting($name) {
    $json = & $python -B (Join-Path $studio 'local_config.py') $name
    if ($LASTEXITCODE -ne 0) { throw "Cannot read setting $name" }
    return ($json | ConvertFrom-Json)
}
$port = Get-Setting 'remote.gateway_port'
if (-not $port) { $port = 18766 }

$listeners = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
if ($listeners.Count) {
    $listener = $listeners[0]
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
    if ($listeners.Count -ne 1 -or -not $process.CommandLine -or
        -not $process.CommandLine.Contains($script)) {
        throw "Port $port is in use by a different process."
    }
    if ($Stop) {
        # listenしているのはラッパーの子。親 (ラッパー) ごとツリーで止める。
        # 子だけ止めてもラッパーは終了するが、逆にラッパーだけ止めると
        # 子が孤児としてlistenし続けるため、必ずツリー単位で止める。
        $parentId = [int]$process.ParentProcessId
        $parent = if ($parentId) {
            Get-CimInstance Win32_Process -Filter "ProcessId=$parentId" -ErrorAction SilentlyContinue
        }
        if ($parent -and $parent.CommandLine -and $parent.CommandLine.Contains('run_logged.py')) {
            Stop-ProcessTree $parentId
        } else {
            Stop-ProcessTree ([int]$process.ProcessId)
        }
        for ($i = 0; $i -lt 20; $i++) {
            if (-not (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)) { break }
            Start-Sleep -Milliseconds 500
        }
        if (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) {
            throw 'Web and MCP gateway did not exit.'
        }
        Write-Host "[OK] Web and MCP gateway stopped. Port $port released. Logs: $logs"
    } else {
        Write-Host "[OK] Web and MCP gateway is already running on port $port."
    }
    exit 0
}
if ($Stop) {
    Write-Host "[OK] Web and MCP gateway is not running. Port $port. Logs: $logs"
    exit 0
}
if (-not $ProxyAddress) { $ProxyAddress = Get-Setting 'remote.proxy_ip' }
if (-not $ProxyAddress -or -not (Get-Setting 'remote.public_url')) {
    Write-Host '[OK] Web and MCP gateway not started: external access is not configured (remote.public_url / remote.proxy_ip in config.local.json).'
    exit 0
}

$localAddress = (Find-NetRoute -RemoteIPAddress $ProxyAddress |
    Where-Object { $_.IPAddress } | Select-Object -First 1).IPAddress
if (-not $localAddress) {
    throw "No LAN route to the Apache proxy at $ProxyAddress"
}

$fileArguments = [ordered]@{
    '--remote-key-file' = Join-Path $keys 'mcp-connection-key.txt'
    '--studio-key-file' = Join-Path $gateway 'studio-upstream-key.txt'
    '--web-key-file' = Join-Path $keys 'web-ui-connection-key.txt'
    '--studio-web-key-file' = Join-Path $studio 'api-key.txt'
    '--cert' = Join-Path $gateway 'tls/gateway.pem'
    '--private-key' = Join-Path $gateway 'tls/gateway-key.pem'
}
$arguments = @('-B', ('"' + $script + '"'), '--bind', $localAddress, '--port', $port, '--proxy-ip', $ProxyAddress)
foreach ($entry in $fileArguments.GetEnumerator()) {
    if (-not (Test-Path -LiteralPath $entry.Value -PathType Leaf)) {
        throw "Required gateway file missing: $($entry.Value)"
    }
    $arguments += @($entry.Key, ('"' + $entry.Value + '"'))
}
# Optional: the IDE (OpenAI-compatible) relay is enabled only when its key exists.
$ideKey = Join-Path $keys 'ide-connection-key.txt'
if (Test-Path -LiteralPath $ideKey -PathType Leaf) {
    $arguments += @('--ide-key-file', ('"' + $ideKey + '"'))
} else {
    Write-Host "[OK] IDE relay disabled: $ideKey not found."
}
# OAuth for ChatGPT connectors. The relay creates the signing key on first start;
# replace (delete) it and restart the relay to revoke every OAuth token at once.
$arguments += @('--oauth-signing-key-file', ('"' + (Join-Path $gateway 'oauth-signing-key.txt') + '"'))
New-Item -ItemType Directory -Path $logs -Force | Out-Null
# 日時付き日次ログ (gateway-YYYY-MM-DD.log、追記・14日保持) へ run_logged.py 経由で出す。
$wrapper = Join-Path $PSScriptRoot 'run_logged.py'
$wrapped = @('-B', ('"' + $wrapper + '"'), '--log-dir', ('"' + $logs + '"'),
    '--name', 'gateway', '--cwd', ('"' + $studio + '"'), '--',
    ('"' + $python + '"')) + $arguments
$process = Start-Process -FilePath $python -ArgumentList $wrapped -WorkingDirectory $studio `
    -WindowStyle Hidden -PassThru
# 起動確認: listenしているのはラッパーの子 (uvicorn) なので、
# ラッパーPIDとの一致ではなく「ツリー内の誰かがlistenしているか」で判定する。
for ($attempt = 0; $attempt -lt 40; $attempt++) {
    if (Test-ListenerInTree $process.Id $port) {
        Write-Host "[OK] Web and MCP gateway is listening on port $port. Logs: $logs"
        exit 0
    }
    if ($process.HasExited) { break }
    Start-Sleep -Milliseconds 250
}
# 失敗時は子ごと止める。ラッパーだけ止めると子が孤児として残る。
if (-not $process.HasExited) { Stop-ProcessTree $process.Id }
throw "Web and MCP gateway failed to start. Check the log: $logs"
