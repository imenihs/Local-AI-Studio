# First-time setup (safe to run again; finished steps are skipped):
#   1. Python environment: local-ai-studio\.venv with requirements.txt
#   2. Ollama: the official Windows zip from GitHub into ollama\bin (SHA-256 checked)
#   3. Models: every model in the config "models" that Ollama does not have yet
#   4. Connection keys for external access, only when remote.public_url is set
# Nothing is installed system-wide and PATH is not changed.
param(
    [string]$Python = '',              # base Python 3.11+ used to create .venv
    [string]$OllamaVersion = '0.40.21', # tested version; 'latest' for the newest release
    [switch]$SkipModels
)

$ErrorActionPreference = 'Stop'
$studio = Split-Path -Parent $PSScriptRoot
$root = Split-Path -Parent $studio
$venvPython = Join-Path $studio '.venv\Scripts\python.exe'
$ollamaDir = Join-Path $root 'ollama'
$ollamaExe = Join-Path $ollamaDir 'bin\ollama.exe'

function Step($text) { Write-Host ''; Write-Host "== $text" }

function Test-BasePython($command, $prefix) {
    try {
        # No double quotes: Windows PowerShell 5.1 drops them when calling native programs.
        $version = & $command @prefix -c 'import sys; print(sys.version_info[0]*100+sys.version_info[1])' 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $version) { return $false }
        $number = [int]("$version".Trim())
        return ($number -ge 311 -and $number -lt 400)
    } catch { return $false }
}

# 1. Python environment ---------------------------------------------------------------
Step 'Python environment (.venv)'
if (Test-Path -LiteralPath $venvPython -PathType Leaf) {
    Write-Host '.venv already exists.'
} else {
    $candidates = @()
    if ($Python) { $candidates += , @($Python, @()) }
    if (Get-Command py -ErrorAction SilentlyContinue) { $candidates += , @('py', @('-3')) }
    if (Get-Command python -ErrorAction SilentlyContinue) { $candidates += , @('python', @()) }
    $base = $null
    foreach ($candidate in $candidates) {
        if (Test-BasePython $candidate[0] $candidate[1]) { $base = $candidate; break }
    }
    if (-not $base) {
        throw 'Python 3.11 or later was not found. Install it from https://www.python.org/ or pass -Python <path to python.exe>.'
    }
    $command = $base[0]
    $prefix = @($base[1])
    Write-Host "Creating .venv with: $command $($prefix -join ' ')"
    & $command @prefix -m venv (Join-Path $studio '.venv')
    if ($LASTEXITCODE -ne 0) {
        # The embeddable Python has no venv module; virtualenv works if it is installed there.
        Write-Host 'venv failed; trying virtualenv.'
        & $command @prefix -m virtualenv (Join-Path $studio '.venv')
        if ($LASTEXITCODE -ne 0) { throw 'Could not create .venv (neither venv nor virtualenv worked).' }
    }
}
Write-Host 'Installing Python packages (requirements.txt)...'
& $venvPython -m pip install --disable-pip-version-check -q -r (Join-Path $studio 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'pip install failed.' }
Write-Host 'Python packages are ready.'

# 2. Ollama -----------------------------------------------------------------------------
Step 'Ollama (project-local copy)'
if (Test-Path -LiteralPath $ollamaExe -PathType Leaf) {
    Write-Host "ollama.exe already exists: $ollamaExe"
} else {
    if ($OllamaVersion -eq 'latest') {
        $release = 'https://github.com/ollama/ollama/releases/latest/download'
    } else {
        $release = "https://github.com/ollama/ollama/releases/download/v$OllamaVersion"
    }
    $download = Join-Path $ollamaDir 'download'
    New-Item -ItemType Directory -Path $download -Force | Out-Null
    $zip = Join-Path $download 'ollama-windows-amd64.zip'
    $sums = Join-Path $download 'sha256sum.txt'
    Write-Host "Downloading Ollama $OllamaVersion (about 1.7 GB)..."
    curl.exe --fail --location --output $sums "$release/sha256sum.txt"
    if ($LASTEXITCODE -ne 0) { throw "Could not download $release/sha256sum.txt" }
    curl.exe --fail --location --output $zip "$release/ollama-windows-amd64.zip"
    if ($LASTEXITCODE -ne 0) { throw "Could not download $release/ollama-windows-amd64.zip" }
    $line = Get-Content -LiteralPath $sums | Where-Object { $_ -match '\s\.?/?ollama-windows-amd64\.zip$' } | Select-Object -First 1
    if (-not $line) { throw 'sha256sum.txt has no entry for ollama-windows-amd64.zip' }
    $expected = ($line -split '\s+')[0].ToLowerInvariant()
    $actual = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $expected) {
        Remove-Item -LiteralPath $zip
        throw "Checksum mismatch for the Ollama zip (expected $expected, got $actual); the file was deleted."
    }
    Write-Host 'Checksum OK. Extracting...'
    $bin = Join-Path $ollamaDir 'bin'
    New-Item -ItemType Directory -Path $bin -Force | Out-Null
    if (Get-Command tar.exe -ErrorAction SilentlyContinue) {
        tar.exe -xf $zip -C $bin
        if ($LASTEXITCODE -ne 0) { throw 'Extracting the Ollama zip failed.' }
    } else {
        Expand-Archive -LiteralPath $zip -DestinationPath $bin -Force
    }
    if (-not (Test-Path -LiteralPath $ollamaExe -PathType Leaf)) { throw "ollama.exe not found after extracting into $bin" }
    Write-Host "Installed: $ollamaExe"
    Write-Host "The zip stays in $download; delete it to free space."
}

# 3. Models -----------------------------------------------------------------------------
Step 'Models'
$models = (& $venvPython -B (Join-Path $studio 'local_config.py') models) | ConvertFrom-Json
$servers = @(((& $venvPython -B (Join-Path $studio 'local_config.py') ollama_servers) | ConvertFrom-Json))
$url = if ($servers.Count -and $servers[0].url) { $servers[0].url.TrimEnd('/') } else { 'http://127.0.0.1:11434' }
if ($SkipModels) {
    Write-Host 'Skipped (-SkipModels).'
} else {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'start-ollama.ps1')
    if ($LASTEXITCODE -ne 0) { throw 'Could not start Ollama.' }
    $have = @((Invoke-RestMethod -Uri "$url/api/tags" -TimeoutSec 10).models | ForEach-Object { $_.name.ToLowerInvariant() })
    $env:OLLAMA_HOST = ([Uri]$url).Authority
    foreach ($entry in $models.PSObject.Properties) {
        $name = $entry.Value
        $full = if ($name -match ':[^/]+$') { $name } else { "${name}:latest" }
        if ($have -contains $full.ToLowerInvariant()) { Write-Host "$($entry.Name): $name (already downloaded)"; continue }
        Write-Host "$($entry.Name): downloading $name ..."
        & $ollamaExe pull $name
        if ($LASTEXITCODE -ne 0) { throw "ollama pull $name failed." }
    }
    Write-Host 'Ollama keeps running; start.bat reuses it (stop.bat stops it).'
}

# 4. Connection keys for external access -----------------------------------------------
Step 'Connection keys for external access'
$public = (& $venvPython -B (Join-Path $studio 'local_config.py') remote.public_url) | ConvertFrom-Json
if (-not $public) {
    Write-Host 'Skipped: remote.public_url is not set (local use only). See docs/MCP_REMOTE.md.'
} else {
    $files = @(
        (Join-Path $root 'runtime\keys\web-ui-connection-key.txt'),
        (Join-Path $root 'runtime\keys\mcp-connection-key.txt'),
        (Join-Path $root 'runtime\keys\ide-connection-key.txt'),
        (Join-Path $root 'runtime\mcp-gateway\studio-upstream-key.txt')
    )
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    foreach ($file in $files) {
        if (Test-Path -LiteralPath $file) { Write-Host "Exists: $file"; continue }
        New-Item -ItemType Directory -Path (Split-Path -Parent $file) -Force | Out-Null
        $bytes = New-Object byte[] 32
        $rng.GetBytes($bytes)
        $key = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
        [IO.File]::WriteAllText($file, $key, [Text.Encoding]::ASCII)
        Write-Host "Created: $file"
    }
    Write-Host 'The relay also needs a TLS certificate in runtime\mcp-gateway\tls\ (see docs/MCP_REMOTE.md).'
}

Write-Host ''
Write-Host 'Setup finished. Start with start.bat.'
