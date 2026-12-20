# Build the experimental Rust backend locally. ASCII-only for Windows PowerShell 5.
$ErrorActionPreference = 'Stop'
$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
Push-Location -LiteralPath $PSScriptRoot
try {
    if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
        throw 'cargo not found. Install Rust (rustup, x86_64-pc-windows-gnu) first.'
    }
    cargo build --release --locked --color never
    if ($LASTEXITCODE -ne 0) { throw "cargo build failed: $LASTEXITCODE" }
    $destDir = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\build\rust'))
    New-Item -ItemType Directory -Force -Path $destDir | Out-Null
    $src = Join-Path $PSScriptRoot 'target\release\dd-music-rs.exe'
    $dest = Join-Path $destDir 'dd-music-rs.exe'
    Copy-Item -LiteralPath $src -Destination $dest -Force
    $f = Get-Item -LiteralPath $dest
    $hash = (Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash
    Write-Host ("Built {0} ({1:N0} bytes)" -f $dest, $f.Length)
    Write-Host ("SHA256 {0}" -f $hash)
} finally {
    Pop-Location
}
