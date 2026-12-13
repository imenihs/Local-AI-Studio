# プロセスツリー操作の共通ヘルパー (start-*.ps1 から dot-source する)。
#
# 背景: サーバ本体は run_logged.py ラッパーの子プロセスとして動くため、
# 「ラッパーのPID」と「ポートをlistenしているPID」は一致しない。
# 起動確認・停止は必ずツリー (ラッパー＋子孫) 単位で行うこと。
# ラッパーだけ止めると子が孤児としてlistenし続け、次回起動と競合する。

function Get-DescendantProcessId([int]$RootId) {
    # Win32_Process のスナップショットから子孫PIDを幅優先で集める。
    # 親が先に死ぬと子は親PIDを失うため、止める前に必ず集めること。
    $all = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
    $found = @()
    $frontier = @($RootId)
    while ($frontier.Count) {
        $next = @()
        foreach ($proc in $all) {
            if ($frontier -contains [int]$proc.ParentProcessId -and
                $found -notcontains [int]$proc.ProcessId) {
                $found += [int]$proc.ProcessId
                $next += [int]$proc.ProcessId
            }
        }
        $frontier = $next
    }
    return $found
}

function Stop-ProcessTree([int]$RootId) {
    # 子孫を先に止め、最後にルート (ラッパー) を止める。
    # 既に死んでいるPIDは無視する。
    $ids = @(Get-DescendantProcessId $RootId) + @($RootId)
    foreach ($id in $ids) {
        Stop-Process -Id $id -Force -ErrorAction SilentlyContinue
    }
}

function Test-ListenerInTree([int]$RootId, [int]$Port) {
    # ポートをlistenしているプロセスが、ルート自身かその子孫なら真。
    # 他人のプロセスが掴んでいる場合は真にしない (誤って起動成功扱いしない)。
    $listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    if (-not $listeners.Count) { return $false }
    $tree = @($RootId) + @(Get-DescendantProcessId $RootId)
    foreach ($listener in $listeners) {
        if ($tree -contains [int]$listener.OwningProcess) { return $true }
    }
    return $false
}
