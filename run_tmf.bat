@echo off
cd /d D:\TMF_Loan_System
if not exist logs mkdir logs
:loop
set "LOGFILE=logs\streamlit_%date:~-4,4%%date:~-10,2%%date:~-7,2%.log"
echo [%date% %time%] Starting Streamlit... >> "%LOGFILE%"
python -m streamlit run app.py --server.address 0.0.0.0 --server.port 8501 --server.headless true >> "%LOGFILE%" 2>&1
echo [%date% %time%] Exited. Restarting in 3s... >> "%LOGFILE%"
timeout /t 3 /nobreak >nul
goto loop
