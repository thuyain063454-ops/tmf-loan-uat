@echo off
cd /d D:\TMF_Loan_System
taskkill /F /IM streamlit.exe >nul 2>&1
:loop
python -m streamlit run app.py --server.address 0.0.0.0 --server.port 8501 --server.headless true
timeout /t 3 /nobreak >nul
goto loop
