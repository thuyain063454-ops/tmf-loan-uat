@echo off
setlocal enabledelayedexpansion

REM === Configuration ===
set "SRC_DIR=D:\TMF_Loan_System"
set "DB_FILE=%SRC_DIR%\data\tmf_database.db"
set "APP_FILE=%SRC_DIR%\app.py"
set "LOGO_FILE=%SRC_DIR%\data\tmf_logo.webp"

REM === OneDrive Backup Root ===
set "ONEDRIVE_ROOT=%OneDrive%"
if "%ONEDRIVE_ROOT%"=="" set "ONEDRIVE_ROOT=%USERPROFILE%\OneDrive"
set "BACKUP_ROOT=%ONEDRIVE_ROOT%\TMF_Backups"

for /f "delims=" %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd_HHmm"') do set "STAMP=%%i"
set "DEST_DIR=%BACKUP_ROOT%\%STAMP%"
set "DEST_DATA=%DEST_DIR%\data"

if not exist "%DEST_DATA%" mkdir "%DEST_DATA%"

echo [1/4] Backing up SQLite database safely...
python -c "import sqlite3; src=sqlite3.connect(r'%DB_FILE%'); dst=sqlite3.connect(r'%DEST_DATA%\tmf_database.db'); src.backup(dst); dst.close(); src.close()"
if errorlevel 1 (
    echo [WARN] Python sqlite backup failed! Falling back to file copy...
    copy /Y "%DB_FILE%" "%DEST_DATA%\tmf_database.db" >nul
)

echo [2/4] Copying app.py and logo...
if exist "%APP_FILE%" copy /Y "%APP_FILE%" "%DEST_DIR%\app.py" >nul
if exist "%LOGO_FILE%" copy /Y "%LOGO_FILE%" "%DEST_DATA%\tmf_logo.webp" >nul

echo [3/4] Saving requirements.txt...
(
    echo streamlit
    echo pandas
    echo python-dateutil
) > "%DEST_DIR%\requirements.txt"

echo [4/4] Creating start_tmf.bat (one-click run)...
(
    echo @echo off
    echo cd /d "%%~dp0"
    echo pip install -r requirements.txt --quiet
    echo streamlit run app.py
) > "%DEST_DIR%\start_tmf.bat"

echo.
echo ============================================
echo Ready-to-Run Backup completed!
echo Saved to: %DEST_DIR%
echo ============================================
