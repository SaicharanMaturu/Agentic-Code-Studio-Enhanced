@echo off
setlocal
cd /d "%~dp0frontend_next"

if not exist "node_modules" (
    echo Installing frontend dependencies...
    call npm install
)

echo Starting Agentic Code Studio Frontend on http://localhost:3000
call npm run dev
pause
