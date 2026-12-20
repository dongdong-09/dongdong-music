# Stop the running DongDong Music Rust instance through its local shutdown API.
# ASCII-only for Windows PowerShell 5.1.
$found = $false
foreach ($p in 8765..8784) {
    try {
        $h = Invoke-RestMethod -Uri ("http://127.0.0.1:$p/api/health") -TimeoutSec 2
        if ($h.ok -and $h.engine -eq 'rust') {
            Invoke-RestMethod -Method Post -Uri ("http://127.0.0.1:$p/api/shutdown") -TimeoutSec 3 | Out-Null
            Write-Host ("Stopped DongDong Music Rust backend on 127.0.0.1:$p")
            $found = $true
            break
        }
    } catch { }
}
if (-not $found) { Write-Host 'DongDong Music is not running.' }
