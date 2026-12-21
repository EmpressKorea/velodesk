# VeloDesk 1-command build, test, and benchmark script (Windows)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

Write-Host "==> Building & testing Rust + C++20 AVX2 engine..." -ForegroundColor Cyan
Push-Location "$root\core"
try {
    cargo test --release
    cargo build --release
} finally {
    Pop-Location
}

New-Item -ItemType Directory -Force -Path "$root\bin" | Out-Null
Copy-Item "$root\core\target\release\velodesk.exe" "$root\bin\velodesk.exe" -Force

Write-Host "==> Running Python unit tests..." -ForegroundColor Cyan
python "$root\tests\test_velodesk.py"

Write-Host "==> Running live Rust + C++20 hardware benchmark..." -ForegroundColor Cyan
& "$root\bin\velodesk.exe" bench
Write-Host "`nDone! Launch UI with: .\bin\velodesk.exe ui" -ForegroundColor Green
