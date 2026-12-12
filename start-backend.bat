@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python virtual environment...
    python -m venv .venv
    ".venv\Scripts\pip.exe" install -r requirements.txt
)

if not exist ".env" (
    if exist ".env.example" (
        copy ".env.example" ".env" >nul
        echo Created .env from .env.example. Please add your GOOGLE_API_KEY to .env.
    )
)

echo Starting Agentic Code Studio Backend on http://localhost:8000
echo Swagger API Docs: http://localhost:8000/docs
".venv\Scripts\python.exe" -m uvicorn backend.server:app --host 0.0.0.0 --port 8000 --reload
pause
