@echo off
REM Convert the python project into executable using pyinstaller (Windows)
setlocal
cd /d "%~dp0\.."

set "PLAYWRIGHT_BROWSERS_PATH=0"
.\.venv\Scripts\playwright.exe install chromium

REM Backup user runtime data inside dist before clean rebuild (preserves login, replays, settings, 3p lib)
set "BACKUP_DIR=temp\_backup_dist"
if exist "%BACKUP_DIR%" rmdir /s /q "%BACKUP_DIR%"
mkdir "%BACKUP_DIR%"
for %%D in (libriichi3p browser_data replays mitm_config chrome_ext log) do (
    if exist "dist\MahjongCopilot\%%D" (
        robocopy "dist\MahjongCopilot\%%D" "%BACKUP_DIR%\%%D" /E /NFL /NDL /NJH /NJS >nul
    )
)
if exist "dist\MahjongCopilot\settings.json" (
    copy /Y "dist\MahjongCopilot\settings.json" "%BACKUP_DIR%\settings.json" >nul
)

if exist dist rmdir /s /q dist

.\.venv\Scripts\pyinstaller.exe --windowed --noconfirm --name=MahjongCopilot --icon=resources/icon.ico main.py
if errorlevel 1 (
    echo PyInstaller encountered an error.
    exit /b 1
)

REM Copy runtime data/resources
robocopy resources dist\MahjongCopilot\resources /E /NFL /NDL /NJH /NJS
robocopy liqi_proto dist\MahjongCopilot\liqi_proto /E /NFL /NDL /NJH /NJS
robocopy proxinject dist\MahjongCopilot\proxinject /E /NFL /NDL /NJH /NJS
if exist libriichi3p robocopy libriichi3p dist\MahjongCopilot\libriichi3p /E /NFL /NDL /NJH /NJS
if exist "%BACKUP_DIR%\libriichi3p" (
    robocopy "%BACKUP_DIR%\libriichi3p" "dist\MahjongCopilot\libriichi3p" /E /XC /XN /XO /NFL /NDL /NJH /NJS >nul
)
if exist models (
    robocopy models dist\MahjongCopilot\models /E /NFL /NDL /NJH /NJS
) else (
    mkdir dist\MahjongCopilot\models
)
if not exist dist\MahjongCopilot\chrome_ext mkdir dist\MahjongCopilot\chrome_ext
if not exist dist\MahjongCopilot\replays mkdir dist\MahjongCopilot\replays
robocopy . dist\MahjongCopilot version /NFL /NDL /NJH /NJS
robocopy .venv\Lib\site-packages\playwright\driver\package\.local-browsers dist\MahjongCopilot\_internal\playwright\driver\package\.local-browsers /E /NFL /NDL /NJH /NJS

REM Optional 7z archive + SHA-256 checksum (created BEFORE restoring personal browser_data/settings/logs)
if exist "C:\Program Files\7-Zip\7z.exe" (
    cd dist
    "C:\Program Files\7-Zip\7z.exe" a -t7z MahjongCopilot.windows.7z MahjongCopilot
    certutil -hashfile MahjongCopilot.windows.7z SHA256 > MahjongCopilot.windows.7z.sha256
    cd ..
)

REM Restore personal local runtime data back into dist\MahjongCopilot
for %%D in (browser_data replays mitm_config chrome_ext log) do (
    if exist "%BACKUP_DIR%\%%D" (
        robocopy "%BACKUP_DIR%\%%D" "dist\MahjongCopilot\%%D" /E /XC /XN /XO /NFL /NDL /NJH /NJS >nul
    )
)
if exist "%BACKUP_DIR%\settings.json" (
    copy /Y "%BACKUP_DIR%\settings.json" "dist\MahjongCopilot\settings.json" >nul
)
if exist "%BACKUP_DIR%" rmdir /s /q "%BACKUP_DIR%"
endlocal
