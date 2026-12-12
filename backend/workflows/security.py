import ast
import re
from typing import List, Tuple, TypedDict
from langgraph.graph import END, StateGraph

from backend.agents.critic import CriticAgent
from backend.agents.developer import DeveloperAgent
from backend.agents.tester import TesterAgent


class WorkflowState(TypedDict, total=False):
    code: str
    current_code: str
    feedback: str
    iterations: int
    status: str
    logs: list
    language: str


class SecurityWorkflow:
    """LangGraph workflow for security vulnerability remediation and static verification."""

    MAX_CRITIC_ITERATIONS = 3
    MAX_TOTAL_ITERATIONS = 5

    SUPPORTED_LANGUAGES = {
        "sql",
        "postgresql",
        "postgres",
        "python",
        "javascript",
        "js",
        "html",
        "java",
        "cpp",
        "c++",
    }

    def __init__(self):
        self.dev = DeveloperAgent()
        self.critic = CriticAgent()
        self.tester = TesterAgent()

        graph = StateGraph(WorkflowState)

        graph.add_node("developer", self.developer_step)
        graph.add_node("critic", self.critic_step)
        graph.add_node("fail_critic", self.fail_critic_step)
        graph.add_node("tester", self.tester_step)

        graph.set_entry_point("developer")

        graph.add_conditional_edges(
            "developer",
            self.check_developer,
            {"continue": "critic", "error": END},
        )
        graph.add_conditional_edges(
            "critic",
            self.check_critique,
            {
                "approved": "tester",
                "rejected": "developer",
                "fail_critic": "fail_critic",
                "error": END,
            },
        )
        graph.add_edge("fail_critic", END)
        graph.add_conditional_edges(
            "tester",
            self.check_test,
            {END: END, "developer": "developer"},
        )

        self.app = graph.compile()

    def developer_step(self, state: WorkflowState):
        language = state.get("language", "sql")
        feedback = state.get("feedback", "")
        prev_code = state.get("current_code", "")
        if feedback and prev_code:
            feedback = f"{feedback}\n\nPrevious Attempted Code:\n{prev_code}"

        result = self.dev.fix_security(
            state["code"],
            language=language,
            feedback=feedback,
        )
        logs = list(state.get("logs", []))

        if result.get("error"):
            return {
                "logs": logs + [f"Developer Error: {result['error']}"],
                "status": "error",
            }

        proposed_code = result.get("code", "")
        if not proposed_code.strip():
            return {
                "logs": logs + ["Developer Error: Developer returned empty security patch."],
                "status": "error",
            }

        log = f"Developer: Security patch proposed ({language}). Thought: {result.get('thought', '')}"
        return {
            "current_code": proposed_code,
            "logs": logs + [log],
            "iterations": state.get("iterations", 0) + 1,
            "status": "proposed",
        }

    def check_developer(self, state: WorkflowState):
        if state.get("status") == "error":
            return "error"
        return "continue"

    def critic_step(self, state: WorkflowState):
        language = state.get("language", "sql")
        code_to_review = state.get("current_code", "")
        result = self.critic.review(
            code_to_review,
            "security",
            language=language,
            original_code=state.get("code", ""),
        )
        status = "approved" if result.get("approved") else "rejected"
        feedback = result.get("feedback", "")
        log = f"Critic: {status.upper()}. {feedback}"
        return {
            "feedback": feedback,
            "status": status,
            "logs": state.get("logs", []) + [log],
        }

    def fail_critic_step(self, state: WorkflowState):
        logs = list(state.get("logs", []))
        logs.append("Tester: FAILED. Critic did not approve the security patch within the maximum retry limit.")
        return {
            "status": "failed",
            "logs": logs,
        }

    def _analyze_security_code(self, code: str, language: str) -> Tuple[List[str], List[str]]:
        """Run deterministic non-destructive static checks returning (errors, review_warnings)."""
        errors: List[str] = []
        warnings: List[str] = []
        lang = language.lower().strip()

        if not code.strip():
            return ["Generated security patch is empty."], []

        if lang in ("sql", "postgresql", "postgres"):
            if re.search(r"""['"]\s*\+\s*\w+|\w+\s*\+\s*['"]""", code):
                errors.append("Potential SQL string concatenation detected.")
            if re.search(r"""\bf['"].*(SELECT|INSERT|UPDATE|DELETE)""", code, re.IGNORECASE):
                errors.append("Python f-string SQL interpolation detected.")
            if ".format(" in code or re.search(r"\$\{[^}]+\}", code):
                errors.append("Unparameterized string formatting detected in SQL.")
            if re.search(r"""['"]%s['"]""", code):
                errors.append("Unparameterized '%s' string literal detected in SQL.")
            if "||" in code and "$" not in code and "?" not in code:
                errors.append("Unparameterized SQL '||' concatenation without placeholders detected.")
            if lang in ("postgresql", "postgres") and "?" in code and "$" not in code:
                errors.append("PostgreSQL query appears to use '?' instead of '$1/$2' placeholders.")
            if re.search(r"\bLIKE\b", code, re.IGNORECASE):
                warnings.append("Query contains LIKE pattern; verify wildcards are bound safely.")
            return errors, warnings

        if lang == "python":
            try:
                ast.parse(code)
            except SyntaxError as exc:
                errors.append(f"Python syntax error: {exc.msg} (line {exc.lineno})")
                return errors, warnings

            if re.search(r"\bos\.(?:system|popen)\s*\(", code):
                errors.append("Unsafe os.system()/os.popen() call remains in code.")
            if re.search(r"\bshell\s*=\s*True\b", code):
                errors.append("Unsafe subprocess shell=True remains in code.")
            if re.search(r"\b(?:eval|exec)\s*\(", code):
                errors.append("Unsafe eval()/exec() call remains in code.")
            if re.search(r"\bpickle\.loads?\s*\(", code):
                errors.append("Unsafe pickle deserialization remains in code.")
            if re.search(r"\byaml\.load\s*\(", code) and "SafeLoader" not in code:
                errors.append("Unsafe yaml.load() without SafeLoader remains in code.")
            if re.search(r"\.execute\s*\(\s*(?:f['\"]|['\"][^'\"]*['\"]\s*(?:[+%]|\.format\s*\())", code):
                errors.append("Potential unparameterized SQL execution remains in Python code.")
            has_html_interp = bool(
                re.search(r"f['\"][^'\"]*<[^>]+>[^'\"]*\{", code)
                or re.search(r"['\"][^'\"]*<[^>]+>[^'\"]*['\"]\s*(?:[+%]|\.format\s*\()", code)
            )
            if has_html_interp and "escape(" not in code:
                errors.append("Potential unescaped HTML interpolation (XSS) remains.")
            if re.search(
                r"""\b(?:API_KEY|SECRET_KEY|PASSWORD|DB_PASS)\s*=\s*['"][^'"]{4,}['"]""",
                code,
                re.IGNORECASE,
            ):
                errors.append("Potential hardcoded credential literal remains in Python code.")
            if re.search(r"\b(?:md5|sha1)\s*\(", code, re.IGNORECASE):
                warnings.append("Legacy weak hash (MD5/SHA1) detected; review cryptographic usage.")
            if re.search(r"\bsubprocess\.run\s*\(", code):
                warnings.append("Subprocess invocation present; review argument sanitization.")
            return errors, warnings

        if lang in ("javascript", "js", "html"):
            if re.search(r"\.(?:innerHTML|outerHTML)\s*=", code):
                errors.append("Direct .innerHTML/.outerHTML assignment remains (use textContent or sanitize).")
            if re.search(r"\binsertAdjacentHTML\s*\(", code):
                errors.append("Unsafe insertAdjacentHTML() call remains.")
            if re.search(r"\bdangerouslySetInnerHTML\b", code):
                errors.append("Unsafe dangerouslySetInnerHTML usage remains.")
            if re.search(r"\bdocument\.write\s*\(", code):
                errors.append("Unsafe document.write() call remains.")
            if re.search(r"\beval\s*\(", code):
                errors.append("Unsafe eval() call remains.")
            return errors, warnings

        if lang == "java":
            if re.search(r"\bexecute(?:Query|Update)?\s*\([^)]*\+", code):
                errors.append("Potential dynamic SQL string concatenation in Java Statement.")
            if re.search(r"Runtime\.getRuntime\(\)\.exec\s*\(", code):
                errors.append("Runtime.exec() command execution remains; verify argument safety.")
            return errors, warnings

        if lang in ("cpp", "c++"):
            if re.search(r"\bgets\s*\(", code):
                errors.append("Unsafe gets() call remains in C++ code.")
            if re.search(r"\bstrcpy\s*\(", code):
                errors.append("Unsafe unbounded strcpy() call remains in C++ code.")
            if re.search(r"\bsystem\s*\(", code):
                errors.append("Unsafe system() call remains in C++ code.")
            return errors, warnings

        return errors, warnings

    def _run_static_security_checks(self, code: str, language: str) -> List[str]:
        """Backward-compatible helper returning only blocking security findings."""
        errors, _ = self._analyze_security_code(code, language)
        return errors

    def tester_step(self, state: WorkflowState):
        language = state.get("language", "").lower().strip()
        logs = list(state.get("logs", []))

        if language not in self.SUPPORTED_LANGUAGES:
            log = f"Tester: Unsupported language '{language}' for security audit."
            return {
                "status": "failed",
                "feedback": f"Security Check Error: Unsupported language '{language}'.",
                "logs": logs + [log],
            }

        findings, warnings = self._analyze_security_code(state.get("current_code", ""), language)
        if warnings:
            logs.append(f"System Warning: Manual review recommended — {'; '.join(warnings)}")

        if findings:
            detail = "; ".join(findings)
            log = f"Tester: FAILED static security verification. {detail}"
            return {
                "status": "failed",
                "feedback": f"Static Security Verification Failed: {detail}",
                "logs": logs + [log],
            }

        if language in ("sql", "postgresql", "postgres"):
            log = "Tester: PASSED static parameterized-query check (live DB runtime execution skipped)."
        else:
            log = f"Tester: PASSED static security & syntax verification for {language}."

        return {
            "status": "passed",
            "feedback": "",
            "logs": logs + [log],
        }

    def check_critique(self, state: WorkflowState):
        if state.get("status") == "error":
            return "error"
        if state.get("status") == "approved":
            return "approved"
        if state.get("iterations", 0) >= self.MAX_CRITIC_ITERATIONS:
            return "fail_critic"
        return "rejected"

    def check_test(self, state: WorkflowState):
        if state.get("status") == "passed":
            return END
        if state.get("iterations", 0) >= self.MAX_TOTAL_ITERATIONS:
            return END
        return "developer"
