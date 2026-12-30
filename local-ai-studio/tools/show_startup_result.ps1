# 起動結果を記録し、隠し起動でも完了が分かるよう通知する。
# - runtime\logs\startup.log へ日時付きで追記する（後から確認できる）。
# - デスクトップ通知（バルーン）を試みる。通知に失敗しても起動結果は変えない。
param(
    [Parameter(Mandatory = $true)][ValidateSet('ok', 'fail', 'running')][string]$Status,
    [Parameter(Mandatory = $true)][string]$Message
)
$ErrorActionPreference = 'Continue'
$studio = Split-Path -Parent $PSScriptRoot
$root = Split-Path -Parent $studio
$logs = Join-Path $root 'runtime\logs'
# バージョンは studio/version.py の APP_VERSION が唯一の定義。起動通知と
# startup.log に付記して、どの版が起動したか後から追えるようにする。
# 読めない場合は付記だけ省略し、記録・通知自体は止めない。
# 起動済みで何もしなかったとき（running）は付けない。ファイルの版と、動いて
# いる版が違うことがあり、更新できたと読み違えるため。
if ($Status -ne 'running') { try {
    $versionText = Get-Content -LiteralPath (Join-Path $studio 'studio\version.py') -Raw -ErrorAction Stop
    if ($versionText -match 'APP_VERSION\s*=\s*["\x27]([^"\x27]+)["\x27]') {
        $Message = "$Message (version $($Matches[1]))"
    }
} catch { } }
try {
    New-Item -ItemType Directory -Path $logs -Force | Out-Null
    $stamp = Get-Date -Format 'yyyy-MM-ddTHH:mm:ssK'
    Add-Content -LiteralPath (Join-Path $logs 'startup.log') `
        -Value "$stamp [$Status] $Message" -Encoding UTF8
} catch {
    Write-Host "[WARN] startup log write failed: $($_.Exception.Message)"
}
Write-Host $Message
try {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    $notify = New-Object System.Windows.Forms.NotifyIcon
    $notify.Icon = [System.Drawing.SystemIcons]::Information
    $notify.BalloonTipTitle = 'Local AI Studio'
    $notify.BalloonTipText = $Message
    $notify.Visible = $true
    $notify.ShowBalloonTip(5000)
    Start-Sleep -Seconds 6
    $notify.Dispose()
} catch {
    # 通知できない環境（非対話セッション等）でもログと表示で足りる。
}
exit 0
