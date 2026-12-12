import os
import time
from typing import Optional

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel, Field


class CriticOutput(BaseModel):
    approved: bool = Field(description="True if the code is good enough, False otherwise.")
    feedback: str = Field(description="Constructive feedback or 'Looks good'.")


class CriticAgent:
    """AI Critic agent that reviews generated patches, optimizations, and security fixes."""

    def __init__(self, model_name: Optional[str] = None):
        resolved_model = model_name or os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
        llm_kwargs = {"model": resolved_model}
        if "flash-lite" not in resolved_model and "3.8-flash" not in resolved_model:
            llm_kwargs["temperature"] = 0.1
        self.llm = ChatGoogleGenerativeAI(**llm_kwargs)
        self.parser = JsonOutputParser(pydantic_object=CriticOutput)

    def _rate_limit_pause(self) -> None:
        raw_delay = os.getenv("GEMINI_RATE_LIMIT_DELAY", "2").strip()
        try:
            delay = float(raw_delay)
        except ValueError:
            delay = 2.0
        if delay > 0:
            time.sleep(delay)

    def review(
        self,
        code: str,
        task: str,
        language: str = "python",
        original_code: str = "",
        issue: str = "",
    ) -> dict:
        prompt = ChatPromptTemplate.from_template(
            """You are a Senior Code & Security Reviewer.
            Task: Independently review the Proposed {language} Code for {task}.
            Do NOT assume comments or claims are true — verify the actual code line-by-line.

            Original Code (for comparison):
            {original_code}

            Issue / Goal Context:
            {issue}

            Proposed Code to Review:
            {code}

            Criteria:
            - If task is 'bug_fix':
              * Compare Original Code vs Proposed Code against the Issue Description.
              * Verify the bug is genuinely fixed, syntax is valid, no canceling operations remain (e.g. `+=` and `-=` canceling out), and edge cases are handled.
              * Reject incomplete fixes or regressions.
            - If task is 'optimization':
              * Compare Original Code vs Proposed Code to verify identical semantics and return values across edge cases (empty, single element, duplicates, negatives).
              * Verify time/space complexity is genuinely improved. Reject wrong optimizations.
            - If task is 'security':
              * Strictly verify that vulnerabilities in Original Code are remediated in Proposed Code:
                - SQL Injection: Reject string concatenation, f-strings, .format(), or %-formatting in SQL queries. Require '?' for SQL, '$1/$2' for PostgreSQL, or parameterized queries / PreparedStatement in application code.
                - XSS: Reject unescaped HTML interpolation, innerHTML/outerHTML/insertAdjacentHTML assignments, document.write, or unescaped template strings. Require html.escape() / textContent / safe encoding.
                - Command Injection / Hardcoded Secrets / Unsafe Deserialization / Path Traversal: Reject unsafe os.system, shell=True, eval/exec, pickle.loads, or embedded secrets.

            Return strictly valid JSON with 'approved' (boolean) and 'feedback' (string).
            {format_instructions}
            """
        )
        chain = prompt | self.llm | self.parser
        payload = {
            "code": code,
            "task": task,
            "language": language,
            "original_code": original_code or "Not provided",
            "issue": issue or "Not provided",
            "format_instructions": self.parser.get_format_instructions(),
        }
        for attempt in range(2):
            self._rate_limit_pause()
            try:
                parsed = chain.invoke(payload)
                if not isinstance(parsed, dict):
                    raise ValueError(f"Expected JSON object from Gemini Critic, got {type(parsed).__name__}.")
                return parsed
            except Exception as exc:
                msg = str(exc).lower()
                is_rate_limit = "429" in msg or "resource_exhausted" in msg or "rate" in msg
                is_parse_err = isinstance(exc, ValueError) or "outputparser" in msg or "json" in msg
                is_transient = "500" in msg or "503" in msg or "unavailable" in msg or "timeout" in msg
                if attempt == 0 and (is_rate_limit or is_parse_err or is_transient):
                    if is_rate_limit:
                        time.sleep(15)
                    elif is_transient:
                        time.sleep(3)
                    continue
                raise
