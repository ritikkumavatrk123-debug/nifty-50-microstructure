@echo off
rem Kautilya Always-On Watchdog with Single-Instance Lock (prevents duplicate copies!)
cd /d "%~dp0"
if not exist logs mkdir logs

rem Reliable single-instance check via TCP connect on 127.0.0.1:8080
python -c "import socket,sys; s=socket.socket(); s.settimeout(1); ok=(s.connect_ex(('127.0.0.1',8080))==0); s.close(); sys.exit(0 if ok else 1)"
if %errorlevel%==0 (
  echo [%date% %time%] Kautilya hub already running on 127.0.0.1:8080 - aborting duplicate launch.
  echo [%date% %time%] duplicate launch prevented >> logs\watchdog.log
  exit /b 0
)

:loop
echo [%date% %time%] starting hub >> logs\watchdog.log
python app_server.py >> logs\hub.log 2>&1
echo [%date% %time%] hub stopped (exit %errorlevel%), restarting in 10s >> logs\watchdog.log
ping -n 11 127.0.0.1 >nul
python -c "import socket,sys; s=socket.socket(); s.settimeout(1); ok=(s.connect_ex(('127.0.0.1',8080))==0); s.close(); sys.exit(0 if ok else 1)"
if %errorlevel%==0 goto loop_wait
goto loop

:loop_wait
echo [%date% %time%] port 8080 already listening, sleeping 30s >> logs\watchdog.log
ping -n 31 127.0.0.1 >nul
goto loop
