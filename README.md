# Agentic Code Studio

![License](https://img.shields.io/badge/license-MIT-blue.svg)
![Python](https://img.shields.io/badge/python-3.12-blue)
![Frontend](https://img.shields.io/badge/next.js-14.1.0-black)
![AI](https://img.shields.io/badge/AI-LangGraph%20%7C%20Gemini-orange)

**Agentic Code Studio** is a full-stack multi-agent code engineering application built with **FastAPI**, **LangGraph**, **Google Gemini**, and **Next.js**. It orchestrates iterative AI workflows to **fix bugs**, **optimize algorithmic complexity**, and **audit/remediate security vulnerabilities** across multiple languages.

---

## Verified Features & Actual Architecture

### Multi-Agent LangGraph Workflows

1. **Bug Detection & Fixing (`POST /api/bug-fix`)**
   - Uses [`BugDetectionWorkflow`](backend/workflows/bug_detection.py): `test_gen` → `developer` → `critic` → `tester`.
   - `DeveloperAgent.generate_test_driver` creates an executable test driver using both the input code and the issue description (or reuses a user-supplied `main` driver).
   - `DeveloperAgent.fix_bug` proposes the fix (or aborts cleanly on language mismatch).
   - `CriticAgent.review` evaluates correctness and loops back to `DeveloperAgent` if rejected (up to iteration cap).
   - `TesterAgent` compiles/executes the fixed code + test driver locally and loops back to `DeveloperAgent` on failure (up to iteration cap).

2. **Code Optimization (`POST /api/optimize`)**
   - Uses [`OptimizationWorkflow`](backend/workflows/optimization.py): `test_gen` → `developer` → `critic` → `tester`.
   - `DeveloperAgent.optimize_code` refactors the algorithm and reports original vs. optimized Time and Space complexity.
   - `CriticAgent.review` verifies algorithmic improvement and semantic equivalence before `TesterAgent` runs the test driver.

3. **Security Auditing (`POST /api/security`)**
   - Uses [`SecurityWorkflow`](backend/workflows/security.py): `developer` → `critic` → `tester`.
   - `DeveloperAgent.fix_security` detects and patches vulnerabilities including **SQL Injection**, **XSS**, and unsafe system/command patterns (`?` placeholders for `sql`, `$1/$2` placeholders for `postgresql`, and parameterized queries / HTML escaping / safe DOM APIs for `python`, `javascript`, `java`, and `cpp`).
   - `CriticAgent.review` enforces strict remediation rules.
   - `TesterAgent` / static security verifier validates syntax (`ast.parse` for Python) and checks for common unsafe patterns. Note: **Live SQL/PostgreSQL database execution is not implemented**; SQL/PostgreSQL queries are verified statically.

### Architecture Overview

```mermaid
flowchart TD
    UI["Next.js Dashboard (localhost:3000)"] -->|POST /api/bug-fix, /api/optimize, /api/security| API["FastAPI Backend (localhost:8000)"]
    API --> WF["LangGraph StateGraph"]
    WF --> TG["Test Driver Generator (Bug Fix & Optimize)"]
    TG --> DEV["DeveloperAgent (Gemini)"]
    DEV -->|Error / Mismatch| ENDNODE["End"]
    DEV --> CRITIC["CriticAgent (Gemini)"]
    CRITIC -->|Rejected| DEV
    CRITIC -->|Approved| TEST["TesterAgent (Local Execution / Static Checks)"]
    TEST -->|Failed - Bug Fix & Security| DEV
    TEST -->|Passed or Cap Reached| ENDNODE
```

### Supported Languages

- **Bug Fix & Optimization (Compiled/Executed):** `python`, `cpp` (`g++`), `java` (`javac`/`java`)
- **Security Audit (Static + AI Remediation):** `sql`, `postgresql`, `python`, `javascript`, `java`, `cpp`

### Execution Isolation Notes

`TesterAgent` ([`backend/agents/tester.py`](backend/agents/tester.py)) runs code inside an isolated temporary directory (`cwd=temp_dir`) with host environment secrets (such as `GOOGLE_API_KEY`) stripped, compilation timeouts (`20s`), and execution timeouts (`10s`). Python execution runs via `python -I -B` with a `sys.addaudithook` guard blocking `subprocess`, `socket`, `ctypes`, `winreg`, and file reads/writes outside the temporary workspace. Native C++ binaries and JVM processes strip host env variables and isolate the working directory, though they are not containerized inside a VM/Docker sandbox.

---

## Project Structure

```text
Agentic-Code-Studio/
├── backend/
│   ├── agents/
│   │   ├── critic.py          # CriticAgent (Gemini review)
│   │   ├── developer.py       # DeveloperAgent (bug fix, optimize, security, test driver)
│   │   └── tester.py          # TesterAgent (Python, C++, Java execution)
│   ├── workflows/
│   │   ├── bug_detection.py   # LangGraph BugDetectionWorkflow
│   │   ├── optimization.py    # LangGraph OptimizationWorkflow
│   │   └── security.py        # LangGraph SecurityWorkflow
│   └── server.py              # FastAPI server & API routes
├── frontend_next/
│   ├── app/
│   │   ├── globals.css
│   │   ├── layout.tsx
│   │   └── page.tsx           # Dashboard state, mode handling, API client
│   ├── components/
│   │   ├── CodeBlock.tsx      # Diff viewer & syntax highlighter
│   │   ├── EventCard.tsx      # Timeline node card
│   │   ├── Header.tsx         # Mode selector & live /health badge
│   │   ├── Sidebar.tsx        # Source code, language selector, inputs
│   │   └── Timeline.tsx       # Agent log feed
│   ├── .env.local.example
│   └── package.json
├── tests/
│   ├── test_reliability_audit.py # Reliability, anti-shadowing, equivalence & bank regressions
│   └── test_workflows_and_api.py # Pytest unit, isolation, workflow & API tests
├── .env.example
├── .gitignore
├── LICENSE
├── pytest.ini
├── requirements.txt
├── start-backend.bat          # Windows helper script for backend
└── start-frontend.bat         # Windows helper script for frontend
```

---

## Prerequisites

- **Python 3.9+** (tested with **Python 3.12.5**)
- **Node.js 18+** and **npm** (tested with **Node v22.15.0** / **npm 11.1.0**)
- **Google Gemini API Key** from [Google AI Studio](https://aistudio.google.com/apikey)
- **Java JDK 17+** (`javac` and `java`) — required for Java code testing
- **G++ / MinGW** (`g++`) — required for C++ code testing

---

## How to Run the Project Locally

Run the following steps in order from the project root (`Agentic-Code-Studio`):

### 1. Create and Activate the Python Virtual Environment

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**Windows (Command Prompt):**
```cmd
python -m venv .venv
.venv\Scripts\activate.bat
pip install -r requirements.txt
```

**macOS / Linux:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure Environment Variables

Copy `.env.example` to `.env` in the project root and insert your real Google Gemini API key:

```powershell
copy .env.example .env
```

Edit `.env`:
```ini
GOOGLE_API_KEY=your_api_key_here
GEMINI_MODEL=gemini-3.5-flash-lite
GEMINI_RATE_LIMIT_DELAY=2
```

> **Security:** Never commit `.env` or share your `GOOGLE_API_KEY`. `.gitignore` excludes `.env` and `.env.*` automatically.

Optional frontend config (`frontend_next/.env.local`):
```ini
NEXT_PUBLIC_API_URL=http://localhost:8000
```

### 3. Install Frontend Dependencies

```powershell
cd frontend_next
npm install
cd ..
```

*(Windows note: If Next.js reports a missing native SWC binary during `npm run build`, run `npm install @next/swc-win32-x64-msvc@14.1.0 --no-save` inside `frontend_next`.)*

### 4. Start the Backend Server (Terminal 1)

From the project root:
```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.server:app --host 0.0.0.0 --port 8000
```
*(Or double-click / run `start-backend.bat` on Windows.)*

### 5. Start the Frontend UI (Terminal 2)

From `frontend_next`:
```powershell
cd frontend_next
npm run dev
```
*(Or double-click / run `start-frontend.bat` on Windows.)*

### 6. Open the Application

- **Frontend Dashboard:** http://localhost:3000
- **Backend API Root & Health:** http://localhost:8000 and http://localhost:8000/health
- **Backend Swagger API Docs:** http://localhost:8000/docs

---

## Running Automated Tests

Run the offline unit, sandbox isolation, mocked LangGraph workflow, and FastAPI validation suite from the project root:

```powershell
.\.venv\Scripts\pytest.exe -v
```

Verify frontend TypeScript compilation and production build inside `frontend_next`:

```powershell
cd frontend_next
npx tsc --noEmit
npm run build
```

---

## Troubleshooting

| Symptom | Likely Cause | Fix |
|---|---|---|
| Header badge shows **API Key Missing** or API returns HTTP `503` | `.env` missing or still uses placeholder `your_api_key_here` | Set a valid `GOOGLE_API_KEY` in root `.env` (no restart needed; `/` and `/api/*` reload `.env`). |
| Gemini returns `404 NOT_FOUND` (e.g., `gemini-2.5-flash`) | Older model retired for new API keys | Set `GEMINI_MODEL=gemini-3.5-flash-lite` in `.env` and restart the backend. |
| Gemini returns `429 RESOURCE_EXHAUSTED` | Free-tier RPM or RPD quota reached | Increase `GEMINI_RATE_LIMIT_DELAY` in `.env` (e.g. `5`), wait, or switch to `gemini-3.5-flash-lite`. |
| `ModuleNotFoundError: No module named 'backend'` | Running `python server.py` directly without root on path | Run `python -m uvicorn backend.server:app --port 8000` from repo root (fixed in `backend/server.py` as well). |
| Java test fails with `could not open ...\lib\jvm.cfg` | Windows `JAVA_HOME` points to an incomplete JDK folder | Set `JDK_HOME=C:\Program Files\Java\latest\jdk-17` (your complete JDK path) in `.env`. |
| `Failed to load SWC binary for win32/x64` | Optional Next.js Windows SWC binary skipped by npm | Inside `frontend_next`, run `npm install @next/swc-win32-x64-msvc@14.1.0 --no-save`. |

---

## Attribution & License

Originally published under **Kishore B** ([Kishore-1803/Agentic-Code-Studio](https://github.com/Kishore-1803/Agentic-Code-Studio)) and licensed under the **MIT License** — see the [LICENSE](LICENSE) file for full copyright notices and license terms.

**Enhanced Edition & Project Maintenance:** **Saicharan Maturu** ([SaicharanMaturu/Agentic-Code-Studio-Enhanced](https://github.com/SaicharanMaturu/Agentic-Code-Studio-Enhanced)) — implemented reliability fixes, deterministic test verification, execution isolation hardening, UI state accuracy improvements, automated test suites (`pytest`), and Windows local deployment setup.
