@echo off
REM Convert the python project into executable using pyinstaller (Windows)
setlocal
cd /d "%~dp0\.."

set "PLAYWRIGHT_BROWSERS_PATH=0"
.\.venv\Scripts\playwright.exe install chromium

REM Backup user-placed models / libriichi3p inside dist before clean rebuild
if exist "dist\MahjongCopilot\libriichi3p" (
    robocopy "dist\MahjongCopilot\libriichi3p" "temp\_backup_libriichi3p" /E >nul
)

if exist dist rmdir /s /q dist

.\.venv\Scripts\pyinstaller.exe --windowed --noconfirm --name=MahjongCopilot --icon=resources/icon.ico main.py
if errorlevel 1 (
    echo PyInstaller encountered an error.
    exit /b 1
)

REM Copy runtime data/resources
robocopy resources dist\MahjongCopilot\resources /E
robocopy liqi_proto dist\MahjongCopilot\liqi_proto /E
robocopy proxinject dist\MahjongCopilot\proxinject /E
robocopy libriichi3p dist\MahjongCopilot\libriichi3p /E
if exist "temp\_backup_libriichi3p" (
    robocopy "temp\_backup_libriichi3p" dist\MahjongCopilot\libriichi3p /E /XC /XN /XO >nul
    rmdir /s /q "temp\_backup_libriichi3p"
)
if exist models (
    robocopy models dist\MahjongCopilot\models /E
) else (
    mkdir dist\MahjongCopilot\models
)
mkdir dist\MahjongCopilot\chrome_ext
mkdir dist\MahjongCopilot\replays
robocopy . dist\MahjongCopilot version
robocopy .venv\Lib\site-packages\playwright\driver\package\.local-browsers dist\MahjongCopilot\_internal\playwright\driver\package\.local-browsers /E

REM Optional 7z archive + SHA-256 checksum
if exist "C:\Program Files\7-Zip\7z.exe" (
    cd dist
    "C:\Program Files\7-Zip\7z.exe" a -t7z MahjongCopilot.windows.7z MahjongCopilot
    certutil -hashfile MahjongCopilot.windows.7z SHA256 > MahjongCopilot.windows.7z.sha256
    cd ..
)
endlocal
