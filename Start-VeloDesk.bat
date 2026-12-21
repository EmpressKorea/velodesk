@echo off
title VeloDesk v2.1.0
cd /d "%~dp0"
echo Starting VeloDesk Rust + C++20 AVX2 Local Daemon...
start "" /B "%~dp0bin\velodesk.exe" daemon --port 47831
echo Launching VeloDesk Floating Command Bar (Alt+V = Live Voice, Ctrl+Alt+Space = Summon)...
where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw "%~dp0app\velodesk_app.pyw"
) else (
    python "%~dp0app\velodesk_app.pyw"
)
