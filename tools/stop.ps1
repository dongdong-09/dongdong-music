# MusicDL 停止后台服务 (被 停止 MusicDL.bat 调用)
$stopped = $false
foreach ($p in 8765..8784) {
    try {
        Invoke-RestMethod -Method Post -Uri ('http://127.0.0.1:' + $p + '/api/shutdown') -TimeoutSec 2 | Out-Null
        Write-Host ('已停止 MusicDL 后台服务 (127.0.0.1:' + $p + ')')
        $stopped = $true
        break
    } catch { }
}
if (-not $stopped) { Write-Host '没有发现正在运行的 MusicDL 服务。' }
