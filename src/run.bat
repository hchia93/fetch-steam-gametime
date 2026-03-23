@echo off
echo === Steam Playtime Report Generator ===
echo.

set /p API_KEY="Steam API Key: "
set /p STEAM_ID="Steam64 ID: "

echo.
echo Fetching data (genre lookup may take a minute on first run) ...
python "%~dp0fetch_steam_gametime.py" %STEAM_ID% %API_KEY%

if %errorlevel% equ 0 (
    echo.
    echo Opening report ...
    start "" "%~dp0steam_report.html"
) else (
    echo.
    echo Failed. Check the error above.
)

pause
