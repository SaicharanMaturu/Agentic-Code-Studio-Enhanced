from typing import TypedDict
from langgraph.graph import END, StateGraph

from backend.agents.critic import CriticAgent
from backend.agents.developer import DeveloperAgent
from backend.agents.tester import TesterAgent


class WorkflowState(TypedDict, total=False):
    code: str
    issue: str
    test_code: str
    test_code_is_user_supplied: bool
    test_gen_error: str
    test_regenerated: bool
    language: str
    current_code: str
    feedback: str
    iterations: int
    status: str
    logs: list


class BugDetectionWorkflow:
    """LangGraph workflow for automated bug fixing, review, and independent test execution."""

    MAX_CRITIC_ITERATIONS = 3
    MAX_TOTAL_ITERATIONS = 5

    def __init__(self):
        self.dev = DeveloperAgent()
        self.critic = CriticAgent()
        self.tester = TesterAgent()

        graph = StateGraph(WorkflowState)

        graph.add_node("test_gen", self.generate_test_driver)
        graph.add_node("developer", self.developer_step)
        graph.add_node("critic", self.critic_step)
        graph.add_node("fail_critic", self.fail_critic_step)
        graph.add_node("tester", self.tester_step)

        graph.set_entry_point("test_gen")
        graph.add_edge("test_gen", "developer")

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

    def _generate_valid_driver(
        self,
        code: str,
        test_input: str,
        language: str,
        issue: str,
        initial_feedback: str = "",
    ) -> tuple[str, str]:
        """Generate an AI test driver and validate anti-shadowing + assertion requirements."""
        feedback = initial_feedback
        for attempt in range(2):
            result = self.dev.generate_test_driver(
                code,
                test_input,
                language,
                issue=issue,
                driver_feedback=feedback,
            )
            driver = result.get("driver_code", "")
            ok, reason = self.tester.validate_test_driver(code, driver, language, require_assertions=True)
            if ok:
                return driver, ""
            feedback = reason
            if attempt == 0:
                continue
            return "", reason
        return "", "Unable to generate valid test driver."

    def generate_test_driver(self, state: WorkflowState):
        logs = list(state.get("logs", []))
        test_input = state.get("test_code", "").strip()
        code = state.get("code", "")
        language = state.get("language", "python")
        issue = state.get("issue", "")

        if test_input and any(marker in test_input for marker in ("__main__", "int main", "static void main")):
            ok, reason = self.tester.validate_test_driver(code, test_input, language, require_assertions=False)
            if ok:
                logs.append(f"System: Using user-supplied test driver for {language}.")
                return {
                    "test_code": test_input,
                    "test_code_is_user_supplied": True,
                    "test_gen_error": "",
                    "logs": logs,
                }
            logs.append(f"System Warning: User-supplied driver invalid ({reason}).")
            return {
                "test_code": "",
                "test_code_is_user_supplied": True,
                "test_gen_error": reason,
                "logs": logs,
            }

        if not test_input:
            logs.append("System: No test input provided. AI will generate an asserting test driver.")

        try:
            driver, err = self._generate_valid_driver(code, test_input, language, issue)
            if err:
                return {
                    "test_code": "",
                    "test_code_is_user_supplied": False,
                    "test_gen_error": err,
                    "logs": logs + [f"System Warning: Invalid generated test driver: {err}"],
                }
            return {
                "test_code": driver,
                "test_code_is_user_supplied": False,
                "test_gen_error": "",
                "logs": logs + [f"System: Generated asserting test driver for {language}."],
            }
        except Exception as exc:
            return {
                "test_code": "",
                "test_code_is_user_supplied": False,
                "test_gen_error": str(exc),
                "logs": logs + [f"System Warning: Failed to generate test driver: {str(exc)}"],
            }

    def check_developer(self, state: WorkflowState):
        if state.get("status") == "error":
            return "error"
        return "continue"

    def developer_step(self, state: WorkflowState):
        language = state.get("language", "python")
        feedback = state.get("feedback", "")
        prev_code = state.get("current_code", "")
        if feedback and prev_code:
            feedback = f"{feedback}\n\nPrevious Attempted Code:\n{prev_code}"

        result = self.dev.fix_bug(
            state["code"],
            state.get("issue", ""),
            language,
            feedback,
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
                "logs": logs + ["Developer Error: Developer returned empty code."],
                "status": "error",
            }

        log = f"Developer: Fix proposed. Thought: {result.get('thought', '')}"
        return {
            "current_code": proposed_code,
            "logs": logs + [log],
            "iterations": state.get("iterations", 0) + 1,
            "status": "proposed",
        }

    def critic_step(self, state: WorkflowState):
        language = state.get("language", "python")
        result = self.critic.review(
            state.get("current_code", ""),
            "bug_fix",
            language=language,
            original_code=state.get("code", ""),
            issue=state.get("issue", ""),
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
        logs.append("Tester: FAILED. Critic did not approve the proposed fix within the maximum retry limit.")
        return {
            "status": "failed",
            "logs": logs,
        }

    def tester_step(self, state: WorkflowState):
        logs = list(state.get("logs", []))
        language = state.get("language", "python")
        current_code = state.get("current_code", "")
        original_code = state.get("code", "")
        test_driver = state.get("test_code", "")
        user_supplied = bool(state.get("test_code_is_user_supplied", False))
        regenerated = bool(state.get("test_regenerated", False))

        if state.get("test_gen_error") and not test_driver.strip():
            reason = state["test_gen_error"]
            return {
                "status": "failed",
                "feedback": f"Test validation error: {reason}",
                "logs": logs + [f"Tester: FAILED. No valid independent test driver ({reason})."],
            }

        ok_driver, driver_err = self.tester.validate_test_driver(
            current_code,
            test_driver,
            language,
            require_assertions=not user_supplied,
        )
        if not ok_driver:
            if not user_supplied and not regenerated:
                try:
                    new_driver, new_err = self._generate_valid_driver(
                        current_code,
                        "",
                        language,
                        state.get("issue", ""),
                        initial_feedback=driver_err,
                    )
                    if not new_err:
                        test_driver = new_driver
                        regenerated = True
                        ok_driver = True
                        logs.append("System: Regenerated valid asserting test driver.")
                    else:
                        driver_err = new_err
                except Exception as exc:
                    driver_err = str(exc)

            if not ok_driver:
                return {
                    "status": "failed",
                    "test_regenerated": regenerated,
                    "feedback": f"Invalid test driver: {driver_err}",
                    "logs": logs + [f"Tester: FAILED. {driver_err}"],
                }

        res_fix = self.tester.run_test(current_code, test_driver, language=language)
        success = res_fix["success"]
        output = (
            res_fix.get("output", "").strip()
            if success
            else (res_fix.get("error", "").strip() or res_fix.get("output", "").strip())
        )

        # Differential check: an AI-generated regression test for a reported bug should fail on the broken original code
        if success and not user_supplied and current_code.strip() != original_code.strip():
            res_orig = self.tester.run_test(original_code, test_driver, language=language)
            if res_orig["success"]:
                if not regenerated:
                    try:
                        stricter_feedback = (
                            "Your previous test driver PASSED even on the unpatched original buggy code. "
                            "Write strict assertions that specifically expose the reported bug so it FAILS on the "
                            "original code and PASSES only on the fixed code."
                        )
                        new_driver, new_err = self._generate_valid_driver(
                            current_code,
                            "",
                            language,
                            state.get("issue", ""),
                            initial_feedback=stricter_feedback,
                        )
                        regenerated = True
                        if not new_err:
                            test_driver = new_driver
                            logs.append("System: Regenerated stricter bug-reproducing test driver.")
                            res_fix = self.tester.run_test(current_code, test_driver, language=language)
                            success = res_fix["success"]
                            output = (
                                res_fix.get("output", "").strip()
                                if success
                                else (res_fix.get("error", "").strip() or res_fix.get("output", "").strip())
                            )
                            if success:
                                res_orig = self.tester.run_test(original_code, test_driver, language=language)
                    except Exception:
                        pass

                if success and res_orig["success"] and state.get("issue", "").strip():
                    msg = (
                        "Generated test driver passed on both the unpatched original code and proposed code; "
                        "cannot confirm the reported bug was caught."
                    )
                    return {
                        "status": "failed",
                        "test_code": test_driver,
                        "test_regenerated": regenerated,
                        "feedback": msg,
                        "logs": logs + [f"Tester: FAILED. {msg}"],
                    }

        summary = output[:200] if success else output[-220:]
        log = f"Tester: {'PASSED' if success else 'FAILED'}. Output: {summary}"
        feedback = f"Test Output:\n{output}"
        logs = logs + [log]
        if not success and output:
            logs.append(f"Error Details: {output[-500:]}")

        return {
            "status": "passed" if success else "failed",
            "test_code": test_driver,
            "test_regenerated": regenerated,
            "feedback": feedback,
            "logs": logs,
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
