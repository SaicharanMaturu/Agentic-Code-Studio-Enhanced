from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from backend.agents.tester import TesterAgent
from backend.workflows.bug_detection import BugDetectionWorkflow
from backend.workflows.optimization import OptimizationWorkflow
from backend.workflows.security import SecurityWorkflow


# ---------------------------------------------------------------------------
# Phase 6 & 9: Tester Independence, Anti-Shadowing, Assertion Enforcement
# ---------------------------------------------------------------------------

def test_validate_driver_rejects_print_only_and_shadowing():
    tester = TesterAgent()
    bank_code = "def process_transactions(bal, txs):\n    return bal"

    ok, err = tester.validate_test_driver(bank_code, "print(process_transactions(1000, []))", "python", require_assertions=True)
    assert ok is False
    assert "no assertions" in err.lower()

    shadow = "def process_transactions(bal, txs):\n    return 1400\nassert process_transactions(1000, []) == 1400"
    ok2, err2 = tester.validate_test_driver(bank_code, shadow, "python", require_assertions=True)
    assert ok2 is False
    assert "shadow" in err2.lower()

    uncalled = "assert 1 + 1 == 2\nprint('ok')"
    ok3, err3 = tester.validate_test_driver(bank_code, uncalled, "python", require_assertions=True)
    assert ok3 is False
    assert "never calls" in err3.lower()

    ok4, err4 = tester.validate_test_driver(bank_code, "", "python", require_assertions=True)
    assert ok4 is False
    assert "no test driver" in err4.lower()


def test_validate_cpp_and_java_drivers_and_java_ea():
    tester = TesterAgent()

    ok_cpp, _ = tester.validate_test_driver("int mul(int a, int b) { return a * b; }", "int main(){ std::cout << mul(2,3); return 0; }", "cpp", require_assertions=True)
    assert ok_cpp is False

    ok_java, _ = tester.validate_test_driver(
        "public class Calc { public static int add(int a, int b) { return a + b; } }",
        "public class TestDriver { public static void main(String[] args) { System.out.println(Calc.add(1,2)); } }",
        "java",
        require_assertions=True,
    )
    assert ok_java is False

    # Verify Java -ea actually enforces assert statements and fails on wrong code
    res = tester.run_test(
        "public class Calc { public static int add(int a, int b) { return a - b; } }",
        "public class TestDriver { public static void main(String[] args) { assert Calc.add(2, 3) == 5 : \"sum failed\"; System.out.println(\"PASSED\"); } }",
        "java",
    )
    assert res["success"] is False
    assert "AssertionError" in res["error"]


# ---------------------------------------------------------------------------
# Phase 6 & 5: Bank Transaction Regression & All 8 Collaboration Scenarios
# ---------------------------------------------------------------------------

BANK_BUGGY = """def process_transactions(initial_balance, transactions):
    balance = initial_balance
    for tx in transactions:
        tx_type = tx.get("type")
        amount = tx.get("amount", 0)
        if tx_type == "deposit":
            balance -= amount
        elif tx_type == "withdraw":
            if amount <= balance:
                balance -= amount
    return balance
"""

BANK_CANCELING = """def process_transactions(initial_balance, transactions):
    balance = initial_balance
    for tx in transactions:
        tx_type = tx.get("type")
        amount = tx.get("amount", 0)
        if tx_type == "deposit":
            balance -= amount
            balance += amount
        elif tx_type == "withdraw":
            if amount <= balance:
                balance -= amount
    return balance
"""

BANK_FIXED = """def process_transactions(initial_balance, transactions):
    balance = initial_balance
    for tx in transactions:
        tx_type = tx.get("type")
        amount = tx.get("amount", 0)
        if not isinstance(amount, (int, float)) or amount < 0:
            continue
        if tx_type == "deposit":
            balance += amount
        elif tx_type == "withdraw":
            if amount <= balance:
                balance -= amount
    return balance
"""

BANK_INDEPENDENT_DRIVER = """if __name__ == "__main__":
    txs = [
        {"type": "deposit", "amount": 500},
        {"type": "withdraw", "amount": 200},
        {"type": "withdraw", "amount": 1500},
        {"type": "deposit", "amount": 100},
        {"type": "withdraw", "amount": 0},
    ]
    assert process_transactions(1000, txs) == 1400
    assert process_transactions(500, [{"type": "withdraw", "amount": 500}]) == 0
    assert process_transactions(100, [{"type": "deposit", "amount": -50}]) == 100
    assert process_transactions(100, [{"type": "unknown", "amount": 50}]) == 100
    assert process_transactions(250, []) == 250
    print("BANK_TESTS_PASSED")
"""


def test_bank_transaction_canceling_bug_cannot_pass_and_recovers():
    """Reproduces the exact reported bank canceling-operation bug and verifies retry catches 800 != 1400."""
    with patch("backend.workflows.bug_detection.DeveloperAgent") as MockDev, patch(
        "backend.workflows.bug_detection.CriticAgent"
    ) as MockCritic:
        dev = MockDev.return_value
        critic = MockCritic.return_value

        dev.generate_test_driver.return_value = {"thought": "Bank rules", "driver_code": BANK_INDEPENDENT_DRIVER}
        # Scenario 3, 5, 7: Developer introduces canceling operations (produces 800), Critic wrongly approves, Tester catches it, Developer fixes it -> 1400
        dev.fix_bug.side_effect = [
            {"thought": "Added += amount without removing -= amount", "code": BANK_CANCELING, "error": None},
            {"thought": "Removed canceling -= and added negative/type guards", "code": BANK_FIXED, "error": None},
        ]
        critic.review.return_value = {"approved": True, "feedback": "Looks good."}

        res = BugDetectionWorkflow().app.invoke(
            {
                "code": BANK_BUGGY,
                "issue": "Deposit subtracts instead of adding; reject negative/invalid/insufficient transactions.",
                "test_code": "",
                "language": "python",
                "iterations": 0,
                "logs": [],
            }
        )

        assert res["status"] == "passed"
        assert dev.fix_bug.call_count == 2
        assert any("Tester: FAILED" in l for l in res["logs"])
        assert any("Tester: PASSED" in l for l in res["logs"])
        assert "balance += amount" in res["current_code"]
        assert "balance -= amount\n            balance += amount" not in res["current_code"]


def test_partial_fix_passing_one_test_failing_boundary_test_is_caught():
    """Scenario 2 & 6: fix passes normal case but fails negative/boundary assertion."""
    incomplete_bank = """def process_transactions(initial_balance, transactions):
    balance = initial_balance
    for tx in transactions:
        tx_type = tx.get("type")
        amount = tx.get("amount", 0)
        if tx_type == "deposit":
            balance += amount
        elif tx_type == "withdraw":
            if amount <= balance:
                balance -= amount
    return balance
"""
    with patch("backend.workflows.bug_detection.DeveloperAgent") as MockDev, patch(
        "backend.workflows.bug_detection.CriticAgent"
    ) as MockCritic:
        dev = MockDev.return_value
        critic = MockCritic.return_value
        dev.generate_test_driver.return_value = {"thought": "Bank rules", "driver_code": BANK_INDEPENDENT_DRIVER}
        dev.fix_bug.return_value = {"thought": "Incomplete", "code": incomplete_bank, "error": None}
        critic.review.return_value = {"approved": True, "feedback": "ok"}

        res = BugDetectionWorkflow().app.invoke(
            {
                "code": BANK_BUGGY,
                "issue": "Fix deposit and reject negative amounts.",
                "test_code": "",
                "language": "python",
                "iterations": 0,
                "logs": [],
            }
        )

        assert res["status"] == "failed"
        assert res["iterations"] == BugDetectionWorkflow.MAX_TOTAL_ITERATIONS


def test_critic_rejection_max_retries_never_forces_approved():
    """Scenario 4 & 8: Critic rejecting beyond max iterations must terminate with status='failed', never 'passed'."""
    with patch("backend.workflows.bug_detection.DeveloperAgent") as MockDev, patch(
        "backend.workflows.bug_detection.CriticAgent"
    ) as MockCritic:
        dev = MockDev.return_value
        critic = MockCritic.return_value
        dev.generate_test_driver.return_value = {
            "thought": "t",
            "driver_code": "if __name__ == '__main__':\n    assert add(2, 3) == 5",
        }
        dev.fix_bug.return_value = {"thought": "still wrong", "code": "def add(a, b): return a - b", "error": None}
        critic.review.return_value = {"approved": False, "feedback": "Still subtracting!"}

        res = BugDetectionWorkflow().app.invoke(
            {"code": "def add(a, b): return a - b", "issue": "add", "test_code": "", "language": "python", "iterations": 0, "logs": []}
        )

        assert res["status"] == "failed"
        assert res["iterations"] == BugDetectionWorkflow.MAX_CRITIC_ITERATIONS
        assert not any("Tester: PASSED" in l for l in res["logs"])


def test_bug_detection_rejects_weak_driver_passing_on_buggy_original():
    """Differential check: if AI test passes on unpatched buggy code, workflow regenerates stricter test."""
    with patch("backend.workflows.bug_detection.DeveloperAgent") as MockDev, patch(
        "backend.workflows.bug_detection.CriticAgent"
    ) as MockCritic:
        dev = MockDev.return_value
        critic = MockCritic.return_value

        weak_driver = "if __name__ == '__main__':\n    assert add(5, 0) == 5\n    print('WEAK')"
        strict_driver = "if __name__ == '__main__':\n    assert add(2, 3) == 5\n    print('STRICT')"

        dev.generate_test_driver.side_effect = [
            {"thought": "weak", "driver_code": weak_driver},
            {"thought": "strict", "driver_code": strict_driver},
        ]
        dev.fix_bug.return_value = {"thought": "fixed", "code": "def add(a, b): return a + b", "error": None}
        critic.review.return_value = {"approved": True, "feedback": "ok"}

        res = BugDetectionWorkflow().app.invoke(
            {"code": "def add(a, b): return a - b", "issue": "add should sum", "test_code": "", "language": "python", "iterations": 0, "logs": []}
        )

        assert res["status"] == "passed"
        assert dev.generate_test_driver.call_count == 2
        assert any("Regenerated stricter bug-reproducing test driver" in l for l in res["logs"])


# ---------------------------------------------------------------------------
# Phase 3: Optimization Semantic Equivalence & Failure Loops
# ---------------------------------------------------------------------------

def test_optimization_catches_semantic_mismatch_and_recovers():
    with patch("backend.workflows.optimization.DeveloperAgent") as MockDev, patch(
        "backend.workflows.optimization.CriticAgent"
    ) as MockCritic:
        dev = MockDev.return_value
        critic = MockCritic.return_value

        # User-supplied print-only driver: previously passed blindly on wrong optimization!
        dev.optimize_code.side_effect = [
            {
                "thought": "wrong",
                "code": "def sum_n(n): return n + 1",
                "original_time_complexity": "O(n)",
                "original_space_complexity": "O(1)",
                "optimized_time_complexity": "O(1)",
                "optimized_space_complexity": "O(1)",
                "error": None,
            },
            {
                "thought": "fixed formula",
                "code": "def sum_n(n): return n * (n + 1) // 2",
                "original_time_complexity": "O(n)",
                "original_space_complexity": "O(1)",
                "optimized_time_complexity": "O(1)",
                "optimized_space_complexity": "O(1)",
                "error": None,
            },
        ]
        critic.review.return_value = {"approved": True, "feedback": "ok"}

        res = OptimizationWorkflow().app.invoke(
            {
                "code": "def sum_n(n):\n    t=0\n    for i in range(1, n+1): t+=i\n    return t",
                "test_code": "if __name__ == '__main__':\n    print(sum_n(5), sum_n(0), sum_n(1))",
                "language": "python",
                "iterations": 0,
                "logs": [],
            }
        )

        assert res["status"] == "passed"
        assert dev.optimize_code.call_count == 2
        assert any("Output mismatch vs original" in l for l in res["logs"])
        assert any("Tester: PASSED" in l for l in res["logs"])


# ---------------------------------------------------------------------------
# Phase 4: Security Static Detection (False Negatives & False Positives)
# ---------------------------------------------------------------------------

def test_security_extended_checks_and_critic_cap():
    with patch("backend.workflows.security.DeveloperAgent") as MockDev, patch(
        "backend.workflows.security.CriticAgent"
    ) as MockCritic:
        wf = SecurityWorkflow()

        # Blocking vulnerabilities
        assert wf._run_static_security_checks("SELECT * FROM u WHERE id = '%s';", "sql")
        assert wf._run_static_security_checks("SELECT * FROM u WHERE name = 'a' || uname;", "postgresql")
        assert wf._run_static_security_checks("return '<div>' + user + '</div>'", "python")
        assert wf._run_static_security_checks("import pickle; pickle.loads(data)", "python")
        assert wf._run_static_security_checks("API_KEY = 'sk-1234567890abcdef'", "python")
        assert wf._run_static_security_checks("el.outerHTML = msg;", "javascript")
        assert wf._run_static_security_checks("stmt.executeQuery(\"SELECT * FROM u WHERE id=\" + uid);", "java")
        assert wf._run_static_security_checks("char buf[10]; gets(buf);", "cpp")

        # Safe SQL with LIKE should pass with manual-review warning rather than false blocking error
        errs, warns = wf._analyze_security_code("SELECT * FROM items WHERE name LIKE '%' || $1 || '%';", "postgresql")
        assert errs == []
        assert len(warns) == 1

        # Critic rejection cap in SecurityWorkflow never forces approval
        MockDev.return_value.fix_security.return_value = {"thought": "bad", "code": "SELECT * FROM u WHERE id = '" + "'+x", "error": None}
        MockCritic.return_value.review.return_value = {"approved": False, "feedback": "Still vulnerable"}
        res = SecurityWorkflow().app.invoke({"code": "SELECT * FROM u;", "language": "sql", "iterations": 0, "logs": []})
        assert res["status"] == "failed"


# ---------------------------------------------------------------------------
# Phase 8: Execution Security, Output Cap, Dir Listing Block & Concurrency
# ---------------------------------------------------------------------------

def test_execution_security_dir_listing_output_cap_and_concurrency():
    tester = TesterAgent()

    dir_check = tester.run_test("import os\nos.listdir('C:/')", "", "python")
    assert dir_check["success"] is False
    assert "Sandbox blocked" in dir_check["error"]

    # Output cap (should truncate without crashing)
    flood = tester.run_test("print('A' * 100000)", "", "python")
    assert flood["success"] is True
    assert "[output truncated]" in flood["output"]

    # Concurrent mixed-language runs should remain isolated
    def run_task(i: int):
        if i % 3 == 0:
            return tester.run_test(f"print('PY_{i}')", "", "python")
        if i % 3 == 1:
            return tester.run_test(f'#include <iostream>\nint main(){{std::cout<<"CPP_{i}";return 0;}}', "", "cpp")
        return tester.run_test(f'public class C{i} {{ public static void main(String[] a){{ System.out.print("JAVA_{i}"); }} }}', "", "java")

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(run_task, range(6)))

    for i, r in enumerate(results):
        assert r["success"] is True
        assert f"_{i}" in r["output"]


def test_developer_and_critic_retry_when_llm_returns_none(monkeypatch):
    monkeypatch.setenv("GEMINI_RATE_LIMIT_DELAY", "0")
    monkeypatch.setenv("GOOGLE_API_KEY", "dummy-key")
    from backend.agents.critic import CriticAgent
    from backend.agents.developer import DeveloperAgent

    dev = DeveloperAgent()
    critic = CriticAgent()

    class FlakyChain:
        def __init__(self, responses):
            self.responses = list(responses)

        def invoke(self, payload):
            return self.responses.pop(0)

    dev_out = dev._invoke_with_retry(FlakyChain([None, {"thought": "ok", "code": "x = 1", "error": None}]), {})
    assert dev_out["code"] == "x = 1"

    from langchain_core.messages import AIMessage
    from langchain_core.runnables import RunnableLambda

    msgs = [AIMessage(content=""), AIMessage(content='{"approved": true, "feedback": "Looks good"}')]
    critic.llm = RunnableLambda(lambda _: msgs.pop(0))
    crit_out = critic.review("x = 1", "bug_fix")
    assert crit_out["approved"] is True

