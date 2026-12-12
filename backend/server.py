import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

# Ensure project root is on sys.path whether run via `python -m backend.server` or `python server.py` inside backend/
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.workflows.bug_detection import BugDetectionWorkflow
from backend.workflows.optimization import OptimizationWorkflow
from backend.workflows.security import SecurityWorkflow

load_dotenv(dotenv_path=PROJECT_ROOT / ".env", override=True)


def _refresh_env() -> None:
    """Reload .env so updates to GOOGLE_API_KEY take effect without restarting."""
    load_dotenv(dotenv_path=PROJECT_ROOT / ".env", override=True)

app = FastAPI(
    title="Agentic Code Studio API",
    description="Multi-agent LangGraph backend for bug fixing, optimization, and security auditing.",
    version="2.0.4",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class RequestBody(BaseModel):
    code: str
    issue: str = ""
    test_code: str = ""
    language: str = "python"


EXECUTION_LANGUAGES = {"python", "cpp", "c++", "java"}
SECURITY_LANGUAGES = {"sql", "postgresql", "postgres", "python", "javascript", "js", "html", "java", "cpp", "c++"}


def _ensure_api_key_and_code(body: RequestBody, allowed_languages: set[str]) -> None:
    _refresh_env()
    if not body.code or not body.code.strip():
        raise HTTPException(status_code=400, detail="Source code cannot be empty.")

    lang = (body.language or "").strip().lower()
    if lang not in allowed_languages:
        supported = ", ".join(sorted(allowed_languages))
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported language '{body.language}'. Supported languages: {supported}.",
        )

    api_key = os.getenv("GOOGLE_API_KEY", "").strip()
    if not api_key or api_key == "your_api_key_here":
        raise HTTPException(
            status_code=503,
            detail="GOOGLE_API_KEY is not configured. Add a valid Gemini API key to .env in the project root.",
        )


def _format_workflow_error(exc: Exception) -> HTTPException:
    msg = str(exc)
    lower = msg.lower()
    if "api_key" in lower or "api key" in lower or "401" in lower or "403" in lower:
        return HTTPException(status_code=502, detail="Gemini API authentication failed. Verify GOOGLE_API_KEY in .env.")
    if "429" in lower or "resource_exhausted" in lower or "quota" in lower:
        return HTTPException(status_code=429, detail="Gemini API quota or rate limit exceeded. Please wait and retry.")
    if "404" in lower or "not_found" in lower:
        return HTTPException(status_code=502, detail=f"Configured Gemini model is unavailable. Update GEMINI_MODEL in .env. ({msg})")
    return HTTPException(status_code=500, detail=f"Workflow execution failed: {msg}")


@app.get("/")
def home():
    _refresh_env()
    api_key = os.getenv("GOOGLE_API_KEY", "").strip()
    return {
        "message": "Agent Backend Ready",
        "status": "ok",
        "api_key_configured": bool(api_key and api_key != "your_api_key_here"),
    }


@app.get("/health")
def health():
    return home()


@app.post("/api/bug-fix")
def analyze_bug(body: RequestBody):
    _ensure_api_key_and_code(body, EXECUTION_LANGUAGES)
    try:
        workflow = BugDetectionWorkflow()
        initial_state = {
            "code": body.code,
            "issue": body.issue,
            "test_code": body.test_code,
            "language": body.language,
            "iterations": 0,
            "logs": [],
        }
        result = workflow.app.invoke(initial_state)
        return {
            "final_code": result.get("current_code", ""),
            "logs": result.get("logs", []),
            "status": result.get("status", "unknown"),
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise _format_workflow_error(exc) from exc


@app.post("/api/optimize")
def optimize_code(body: RequestBody):
    _ensure_api_key_and_code(body, EXECUTION_LANGUAGES)
    try:
        workflow = OptimizationWorkflow()
        initial_state = {
            "code": body.code,
            "test_code": body.test_code,
            "language": body.language,
            "iterations": 0,
            "logs": [],
        }
        result = workflow.app.invoke(initial_state)
        return {
            "final_code": result.get("current_code", ""),
            "logs": result.get("logs", []),
            "status": result.get("status", "unknown"),
            "complexity": {
                "orig_time": result.get("orig_time_complexity"),
                "orig_space": result.get("orig_space_complexity"),
                "opt_time": result.get("opt_time_complexity"),
                "opt_space": result.get("opt_space_complexity"),
            },
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise _format_workflow_error(exc) from exc


@app.post("/api/security")
def analyze_security(body: RequestBody):
    _ensure_api_key_and_code(body, SECURITY_LANGUAGES)
    try:
        workflow = SecurityWorkflow()
        initial_state = {
            "code": body.code,
            "language": body.language,
            "iterations": 0,
            "logs": [],
        }
        result = workflow.app.invoke(initial_state)
        return {
            "final_code": result.get("current_code", ""),
            "logs": result.get("logs", []),
            "status": result.get("status", "unknown"),
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise _format_workflow_error(exc) from exc


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
