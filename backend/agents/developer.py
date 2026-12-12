import os
import time
from typing import Optional

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel, Field


class DeveloperOutput(BaseModel):
    thought: str = Field(description="Reasoning behind the changes.")
    code: str = Field(description="The complete modified code.")
    error: Optional[str] = Field(
        description="Error message if the code doesn't match the language or cannot be processed.",
        default=None,
    )


class OptimizationOutput(BaseModel):
    thought: str = Field(description="Reasoning behind the optimization.")
    code: str = Field(description="The complete optimized code.")
    original_time_complexity: str = Field(description="Time complexity of original code (e.g. O(n))")
    original_space_complexity: str = Field(description="Space complexity of original code")
    optimized_time_complexity: str = Field(description="Time complexity of optimized code")
    optimized_space_complexity: str = Field(description="Space complexity of optimized code")
    error: Optional[str] = Field(description="Error message if language mismatch.", default=None)


class TestDriverOutput(BaseModel):
    thought: str = Field(description="How you constructed the driver.")
    driver_code: str = Field(description="The executable test driver code.")


class DeveloperAgent:
    """AI Developer agent powered by Gemini for bug fixing, optimization, security patching, and test driver generation."""

    def __init__(self, model_name: Optional[str] = None):
        resolved_model = model_name or os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
        llm_kwargs = {"model": resolved_model}
        if "flash-lite" not in resolved_model and "3.8-flash" not in resolved_model:
            llm_kwargs["temperature"] = 0.1
        self.llm = ChatGoogleGenerativeAI(**llm_kwargs)
        self.parser = JsonOutputParser(pydantic_object=DeveloperOutput)
        self.opt_parser = JsonOutputParser(pydantic_object=OptimizationOutput)
        self.driver_parser = JsonOutputParser(pydantic_object=TestDriverOutput)

    def _rate_limit_pause(self) -> None:
        raw_delay = os.getenv("GEMINI_RATE_LIMIT_DELAY", "2").strip()
        try:
            delay = float(raw_delay)
        except ValueError:
            delay = 2.0
        if delay > 0:
            time.sleep(delay)

    def _invoke_with_retry(self, chain, payload: dict, max_attempts: int = 2) -> dict:
        last_exc = None
        for attempt in range(max_attempts):
            self._rate_limit_pause()
            try:
                parsed = chain.invoke(payload)
                if not isinstance(parsed, dict):
                    raise ValueError(f"Expected JSON object from Gemini, got {type(parsed).__name__}.")
                return parsed
            except Exception as exc:
                last_exc = exc
                msg = str(exc).lower()
                is_rate_limit = "429" in msg or "resource_exhausted" in msg or "rate" in msg
                is_parse_err = isinstance(exc, ValueError) or "outputparser" in msg or "json" in msg
                is_transient = "500" in msg or "503" in msg or "unavailable" in msg or "timeout" in msg
                if attempt + 1 < max_attempts and (is_rate_limit or is_parse_err or is_transient):
                    if is_rate_limit:
                        time.sleep(15)
                    elif is_transient:
                        time.sleep(3)
                    continue
                raise
        raise last_exc

    def fix_bug(self, code: str, issue: str, language: str, feedback: str = "") -> dict:
        prompt = ChatPromptTemplate.from_template(
            """You are an expert {language} Developer.
            Task: Fix the reported bug in the code.

            First, CHECK if the code provided is actually {language}.
            If it is clearly NOT {language} (e.g., C++ code provided when Python is expected),
            return valid JSON with "error": "Language mismatch: Expected {language}" and empty code.

            Code:
            {code}

            Issue Description:
            {issue}

            Previous Feedback (if any):
            {feedback}

            Important: Inspect your final code line-by-line to confirm no statements cancel each other out, syntax is valid, and all requirements/edge cases in the issue description are handled.

            Return strictly valid JSON with 'thought', 'code', and optional 'error'.
            {format_instructions}
            """
        )
        chain = prompt | self.llm | self.parser
        return self._invoke_with_retry(
            chain,
            {
                "code": code,
                "issue": issue,
                "language": language,
                "feedback": feedback,
                "format_instructions": self.parser.get_format_instructions(),
            },
        )

    def optimize_code(self, code: str, language: str, feedback: str = "") -> dict:
        prompt = ChatPromptTemplate.from_template(
            """You are an expert {language} Developer.
            Task: Optimize the following code for time and space complexity.
            Keep functionality and function signatures exactly the same.

            First, CHECK if the code provided is actually {language}.
            If not, return valid JSON with "error": "Language mismatch: Expected {language}" and empty code.

            Also analyze the complexity of BOTH the original and optimized code.

            Code:
            {code}

            Previous Feedback (if any):
            {feedback}

            Return valid JSON with 'thought', 'code', 'original_time_complexity', 'original_space_complexity',
            'optimized_time_complexity', 'optimized_space_complexity', and optional 'error'.
            Ensure the response is strictly valid JSON with properly escaped newlines (\\n) inside string values so code formatting and indentation are preserved.
            {format_instructions}
            """
        )
        chain = prompt | self.llm | self.opt_parser
        return self._invoke_with_retry(
            chain,
            {
                "code": code,
                "language": language,
                "feedback": feedback,
                "format_instructions": self.opt_parser.get_format_instructions(),
            },
        )

    def fix_security(self, code: str, language: str = "sql", feedback: str = "") -> dict:
        prompt = ChatPromptTemplate.from_template(
            """You are an expert Application & Database Security Engineer.
            Task: Identify and fix security vulnerabilities in the provided {language} code.
            Language: {language}

            First, CHECK if the provided code roughly matches {language} (allow general SQL for 'sql'/'postgresql').
            If it is clearly a completely different language, return valid JSON with "error": "Language mismatch: Expected {language}" and empty code.

            Criteria:
            - Audit for: SQL Injection, XSS (Cross-Site Scripting), Command Injection, Path Traversal, Hardcoded Secrets, Insecure Deserialization, Buffer Overflows, etc.
            - If language is 'sql': rewrite dynamic/concatenated SQL queries into parameterized SQL using '?' placeholders.
            - If language is 'postgresql' or 'postgres': rewrite dynamic/concatenated SQL queries into parameterized PostgreSQL queries using '$1', '$2', ... placeholders.
            - If language is 'python', 'javascript', 'java', or 'cpp': fix SQL injection (use parameterized queries / PreparedStatement), XSS (use proper escaping like html.escape / textContent instead of raw HTML interpolation or innerHTML), command injection (avoid shell=True / os.system), and unsafe APIs while preserving functionality.
            - Keep the output clean, valid {language}, and focused on the secure fix.

            Code:
            {code}

            Previous Feedback (if any):
            {feedback}

            Return strictly valid JSON with 'thought', secure 'code', and optional 'error'.
            {format_instructions}
            """
        )
        chain = prompt | self.llm | self.parser
        return self._invoke_with_retry(
            chain,
            {
                "code": code,
                "language": language,
                "feedback": feedback,
                "format_instructions": self.parser.get_format_instructions(),
            },
        )

    def generate_test_driver(
        self,
        code: str,
        test_input: str,
        language: str,
        issue: str = "",
        driver_feedback: str = "",
    ) -> dict:
        prompt = ChatPromptTemplate.from_template(
            """You are an expert {language} QA Engineer.
            Task: Create an independent, strict test driver script to verify the provided code.

            Code to test:
            {code}

            Intended Behavior / Issue Context (if fixing a bug):
            {issue}

            Previous Driver Rejection Reason (if regenerating):
            {driver_feedback}

            Test Input (could be raw data like JSON, array, or a partial script):
            {test_input}

            Goal:
            Generate a TEST DRIVER (the 'main' execution part) that:
            1. Imports necessary libraries (e.g. `cassert` for C++, `sys` if needed).
               - Note for Java: define `public class TestDriver {{ public static void main(String[] args) {{ ... }} }}` and invoke the subject class statically or via instance. NEVER copy or redefine the subject class.
               - Note for C++: write `int main()` with `assert(...)` checks calling the subject functions. NEVER copy or redefine the subject functions.
               - Note for Python: write `if __name__ == "__main__":` with strict `assert` statements calling the subject functions. NEVER copy, redefine, or shadow any function or class from 'Code to test'.
            2. Tests explicit, hand-calculated expected outputs AND boundary/edge cases (e.g., zero, negative values, empty inputs, duplicates, invalid/rejected cases implied by the issue).
            3. Fails loudly with a non-zero exit code / AssertionError whenever actual output differs from expected output!
               - NEVER write a print-only driver (e.g. only `print(...)` or `cout << ...`). Every test case MUST use an assertion (`assert` in Python, `assert(...)` in C++, `assert` or `if (...) throw new AssertionError(...)` in Java).
            4. Prints concise summary output ONLY AFTER all assertions pass.

            IMPORTANT:
            - Do NOT re-write or include the original 'Code' in your response. Assume it will be combined with your driver automatically.
            - When 'Intended Behavior / Issue Context' is provided, your assertions MUST fail on the broken original logic and pass ONLY on the fixed intended logic.

            IF 'Test Input' is provided:
            - If it is a complete driver script with assertions, adapt it cleanly without duplicating the original function definition.
            - If it is just data, wrap it in assertions comparing against expected output.

            IF 'Test Input' IS EMPTY or NULL:
            - ANALYZE the 'Code' and 'Intended Behavior / Issue Context' to determine exact function signatures and business rules.
            - GENERATE independent, hand-calculated assertions covering both normal cases and edge cases.

            Return strictly valid JSON with 'thought' and 'driver_code'.
            {format_instructions}
            """
        )
        chain = prompt | self.llm | self.driver_parser
        return self._invoke_with_retry(
            chain,
            {
                "code": code,
                "issue": issue or "None (verify normal intended behavior)",
                "driver_feedback": driver_feedback or "None",
                "test_input": test_input,
                "language": language,
                "format_instructions": self.driver_parser.get_format_instructions(),
            },
        )
