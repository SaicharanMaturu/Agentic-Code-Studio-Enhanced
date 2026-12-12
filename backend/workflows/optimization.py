from typing import TypedDict
from langgraph.graph import END, StateGraph

from backend.agents.critic import CriticAgent
from backend.agents.developer import DeveloperAgent
from backend.agents.tester import TesterAgent


class WorkflowState(TypedDict, total=False):
    code: str
    current_code: str
    test_code: str
    test_code_is_user_supplied: bool
    test_gen_error: str
    language: str
    feedback: str
    iterations: int
    status: str
    logs: list
    orig_time_complexity: str
    orig_space_complexity: str
    opt_time_complexity: str
    opt_space_complexity: str


class OptimizationWorkflow:
    """LangGraph workflow for algorithmic code optimization and equivalence verification."""

    MAX_CRITIC_ITERATIONS = 3
    MAX_TOTAL_ITERATIONS = 4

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

    def generate_test_driver(self, state: WorkflowState):
        logs = list(state.get("logs", []))
        test_input = state.get("test_code", "").strip()
        code = state.get("code", "")
        language = state.get("language", "python")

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
            return {
                "test_code": "",
                "test_code_is_user_supplied": True,
                "test_gen_error": reason,
                "logs": logs + [f"System Warning: Invalid user test driver: {reason}"],
            }

        if not test_input:
            logs.append("System: No test input provided. AI will generate an asserting test driver.")

        try:
            feedback = ""
            for attempt in range(2):
                result = self.dev.generate_test_driver(code, test_input, language, driver_feedback=feedback)
                driver = result.get("driver_code", "")
                ok, reason = self.tester.validate_test_driver(code, driver, language, require_assertions=True)
                if ok:
                    return {
                        "test_code": driver,
                        "test_code_is_user_supplied": False,
                        "test_gen_error": "",
                        "logs": logs + [f"System: Generated asserting test driver for {language}."],
                    }
                feedback = reason
            return {
                "test_code": "",
                "test_code_is_user_supplied": False,
                "test_gen_error": feedback,
                "logs": logs + [f"System Warning: Invalid generated test driver: {feedback}"],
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
            feedback = f"{feedback}\n\nPrevious Attempted Optimization:\n{prev_code}"

        result = self.dev.optimize_code(
            state["code"],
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
                "logs": logs + ["Developer Error: Developer returned empty optimization code."],
                "status": "error",
            }

        log = f"Developer: Optimization proposed. Thought: {result.get('thought', '')}"
        return {
            "current_code": proposed_code,
            "logs": logs + [log],
            "iterations": state.get("iterations", 0) + 1,
            "status": "proposed",
            "orig_time_complexity": result.get("original_time_complexity", ""),
            "orig_space_complexity": result.get("original_space_complexity", ""),
            "opt_time_complexity": result.get("optimized_time_complexity", ""),
            "opt_space_complexity": result.get("optimized_space_complexity", ""),
        }

    def critic_step(self, state: WorkflowState):
        language = state.get("language", "python")
        result = self.critic.review(
            state.get("current_code", ""),
            "optimization",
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
        logs.append("Tester: FAILED. Critic did not approve the proposed optimization within the maximum retry limit.")
        return {
            "status": "failed",
            "logs": logs,
        }

    def tester_step(self, state: WorkflowState):
        logs = list(state.get("logs", []))
        test_driver = state.get("test_code", "")
        language = state.get("language", "python")
        current_code = state.get("current_code", "")
        original_code = state.get("code", "")
        user_supplied = bool(state.get("test_code_is_user_supplied", False))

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
            return {
                "status": "failed",
                "feedback": f"Invalid test driver: {driver_err}",
                "logs": logs + [f"Tester: FAILED. {driver_err}"],
            }

        res_orig = self.tester.measure_run_test(original_code, test_driver, language)
        res_opt = self.tester.measure_run_test(current_code, test_driver, language)
        success = res_opt["success"]

        output = res_opt.get("output", "").strip()
        error_msg = res_opt.get("error", "").strip()

        if success and res_orig["success"]:
            orig_out = res_orig.get("output", "").strip()
            if orig_out != output:
                success = False
                error_msg = (
                    f"Output mismatch vs original implementation. "
                    f"Original output: {orig_out!r} | Optimized output: {output!r}"
                )

        timing_note = f" (Orig: {res_orig.get('elapsed_ms')}ms, Opt: {res_opt.get('elapsed_ms')}ms)"
        summary = (output or "OK") if success else (error_msg or output)
        display_summary = summary[:200] if success else summary[-220:]
        log = f"Tester: {'PASSED' if success else 'FAILED'}. Output: {display_summary}{timing_note}"
        new_logs = logs + [log]

        if not success and summary:
            new_logs.append(f"Error Details: {summary[-500:]}")

        return {
            "status": "passed" if success else "failed",
            "feedback": f"Optimization verification failed: {summary}" if not success else "",
            "logs": new_logs,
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
