@echo off
REM DoomBox — Standalone TouchTunes-Style Local Hi-Fi Jukebox Launcher (Windows)
setlocal
set "APP_DIR=%~dp0"
if "%PORT%"=="" set "PORT=8770"
set "URL=http://127.0.0.1:%PORT%"

python -c "import socket; s=socket.socket(); s.settimeout(0.4); s.connect(('127.0.0.1', %PORT%))" >nul 2>&1
if errorlevel 1 (
    start "DoomBox Jukebox Server" /min python "%APP_DIR%run.py" --host 0.0.0.0 --port %PORT% %*
    timeout /t 2 /nobreak >nul
)

for %%B in (
    "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
    "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
    "%ProgramFiles%\Google\Chrome\Application\chrome.exe"
    "%LocalAppData%\Google\Chrome\Application\chrome.exe"
) do (
    if exist %%B (
        start "" %%B --app=%URL% --window-size=1280,840
        exit /b 0
    )
)
start "" %URL%
