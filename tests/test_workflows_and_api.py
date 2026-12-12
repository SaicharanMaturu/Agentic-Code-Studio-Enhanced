import os
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from backend.agents.tester import TesterAgent
from backend.server import app
from backend.workflows.bug_detection import BugDetectionWorkflow
from backend.workflows.optimization import OptimizationWorkflow
from backend.workflows.security import SecurityWorkflow


def test_tester_python_success_and_isolation(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "dummy-secret-never-leak")
    tester = TesterAgent()

    ok = tester.run_test(
        "def add(a, b):\n    return a + b",
        "if __name__ == '__main__':\n    assert add(2, 3) == 5\n    print('OK')",
        "python",
    )
    assert ok["success"] is True
    assert "OK" in ok["output"]

    env_check = tester.run_test(
        "import os\nprint(os.environ.get('GOOGLE_API_KEY', 'STRIPPED'))",
        "",
        "python",
    )
    assert env_check["success"] is True
    assert env_check["output"].strip() == "STRIPPED"

    req_path = os.path.abspath("requirements.txt")
    read_check = tester.run_test(f"open({req_path!r}).read()", "", "python")
    assert read_check["success"] is False
    assert "Sandbox blocked" in read_check["error"]

    rel_check = tester.run_test("open('requirements.txt').read()", "", "python")
    assert rel_check["success"] is False
    assert "FileNotFoundError" in rel_check["error"]

    subprocess_check = tester.run_test("import subprocess; subprocess.run(['cmd', '/c', 'echo x'])", "", "python")
    assert subprocess_check["success"] is False
    assert "Sandbox blocked" in subprocess_check["error"]

    socket_check = tester.run_test("import socket; socket.socket()", "", "python")
    assert socket_check["success"] is False
    assert "Sandbox blocked" in socket_check["error"]


def test_tester_cpp_execution(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "dummy-secret-never-leak")
    tester = TesterAgent()
    res = tester.run_test(
        "#include <iostream>\n#include <cstdlib>\nint add(int a, int b) { return a + b; }",
        "int main() { const char* k = std::getenv(\"GOOGLE_API_KEY\"); std::cout << add(4, 5) << \" \" << (k ? k : \"STRIPPED\"); return 0; }",
        "cpp",
    )
    assert res["success"] is True
    assert res["output"].strip() == "9 STRIPPED"


def test_tester_java_multiclass_and_imports(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "dummy-secret-never-leak")
    tester = TesterAgent()
    res = tester.run_test(
        "public class Solution { public static int add(int a, int b) { return a + b; } }",
        "import java.util.*;\npublic class Main { public static void main(String[] args) { System.out.println(Arrays.asList(Solution.add(3, 4), System.getenv(\"GOOGLE_API_KEY\"))); } }",
        "java",
    )
    assert res["success"] is True
    assert "[7, null]" in res["output"]


def test_security_workflow_passes_language_and_feedback_and_loops():
    with patch("backend.workflows.security.DeveloperAgent") as MockDev, patch(
        "backend.workflows.security.CriticAgent"
    ) as MockCritic:
        dev_inst = MockDev.return_value
        critic_inst = MockCritic.return_value

        dev_inst.fix_security.side_effect = [
            {"thought": "First pass", "code": "SELECT * FROM users WHERE id = ?;", "error": None},
            {"thought": "Use $1 for PostgreSQL", "code": "SELECT * FROM users WHERE id = $1;", "error": None},
        ]
        critic_inst.review.side_effect = [
            {"approved": False, "feedback": "PostgreSQL requires $1 placeholder, not ?."},
            {"approved": True, "feedback": "Looks good."},
        ]

        wf = SecurityWorkflow()
        res = wf.app.invoke(
            {
                "code": "SELECT * FROM users WHERE id = ' + uid + ';",
                "language": "postgresql",
                "iterations": 0,
                "logs": [],
            }
        )

        assert res["status"] == "passed"
        assert res["current_code"] == "SELECT * FROM users WHERE id = $1;"
        assert dev_inst.fix_security.call_count == 2
        first_call = dev_inst.fix_security.call_args_list[0]
        assert first_call.kwargs["language"] == "postgresql"
        second_call = dev_inst.fix_security.call_args_list[1]
        assert "PostgreSQL requires $1" in second_call.kwargs["feedback"]


def test_bug_detection_workflow_end_to_end_mocked_llm():
    with patch("backend.workflows.bug_detection.DeveloperAgent") as MockDev, patch(
        "backend.workflows.bug_detection.CriticAgent"
    ) as MockCritic:
        dev_inst = MockDev.return_value
        critic_inst = MockCritic.return_value

        dev_inst.generate_test_driver.return_value = {
            "thought": "Test add",
            "driver_code": "if __name__ == '__main__':\n    assert add(2, 3) == 5\n    print('PASS')",
        }
        dev_inst.fix_bug.return_value = {
            "thought": "Fixed subtraction to addition",
            "code": "def add(a, b):\n    return a + b",
            "error": None,
        }
        critic_inst.review.return_value = {"approved": True, "feedback": "Looks good."}

        wf = BugDetectionWorkflow()
        res = wf.app.invoke(
            {
                "code": "def add(a, b):\n    return a - b",
                "issue": "Should add instead of subtract",
                "test_code": "",
                "language": "python",
                "iterations": 0,
                "logs": [],
            }
        )

        assert res["status"] == "passed"
        assert "return a + b" in res["current_code"]
        assert any("Tester: PASSED" in log for log in res["logs"])
        assert dev_inst.generate_test_driver.call_args.kwargs["issue"] == "Should add instead of subtract"


def test_optimization_workflow_sets_status_and_complexity():
    with patch("backend.workflows.optimization.DeveloperAgent") as MockDev, patch(
        "backend.workflows.optimization.CriticAgent"
    ) as MockCritic:
        dev_inst = MockDev.return_value
        critic_inst = MockCritic.return_value

        dev_inst.generate_test_driver.return_value = {
            "thought": "Driver",
            "driver_code": "if __name__ == '__main__':\n    assert sum_to_n(5) == 15\n    print('OPT_PASS')",
        }
        dev_inst.optimize_code.return_value = {
            "thought": "Use arithmetic series formula",
            "code": "def sum_to_n(n):\n    return n * (n + 1) // 2",
            "original_time_complexity": "O(n)",
            "original_space_complexity": "O(1)",
            "optimized_time_complexity": "O(1)",
            "optimized_space_complexity": "O(1)",
            "error": None,
        }
        critic_inst.review.return_value = {"approved": True, "feedback": "Optimal O(1) solution."}

        wf = OptimizationWorkflow()
        res = wf.app.invoke(
            {
                "code": "def sum_to_n(n):\n    s=0\n    for i in range(1,n+1): s+=i\n    return s",
                "test_code": "",
                "language": "python",
                "iterations": 0,
                "logs": [],
            }
        )

        assert res["status"] == "passed"
        assert res["orig_time_complexity"] == "O(n)"
        assert res["opt_time_complexity"] == "O(1)"


def test_api_validation_and_health(monkeypatch):
    client = TestClient(app)

    with patch("backend.server._refresh_env"):
        monkeypatch.setenv("GOOGLE_API_KEY", "")
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["api_key_configured"] is False

        empty_res = client.post("/api/bug-fix", json={"code": "   ", "issue": "test", "language": "python"})
        assert empty_res.status_code == 400

        bad_lang_bug = client.post("/api/bug-fix", json={"code": "puts 'hi'", "issue": "test", "language": "ruby"})
        assert bad_lang_bug.status_code == 400
        assert "Unsupported language" in bad_lang_bug.json()["detail"]

        bad_lang_sec = client.post("/api/security", json={"code": "puts 'hi'", "language": "ruby"})
        assert bad_lang_sec.status_code == 400
        assert "Unsupported language" in bad_lang_sec.json()["detail"]

        no_key_res = client.post("/api/bug-fix", json={"code": "def f(): pass", "issue": "test", "language": "python"})
        assert no_key_res.status_code == 503
        assert "GOOGLE_API_KEY" in no_key_res.json()["detail"]


def test_bug_detection_tester_failure_loops_to_developer():
    with patch("backend.workflows.bug_detection.DeveloperAgent") as MockDev, patch(
        "backend.workflows.bug_detection.CriticAgent"
    ) as MockCritic:
        dev_inst = MockDev.return_value
        critic_inst = MockCritic.return_value

        dev_inst.generate_test_driver.return_value = {
            "thought": "Verify add",
            "driver_code": "if __name__ == '__main__':\n    assert add(2, 3) == 5\n    print('RECOVERED')",
        }
        dev_inst.fix_bug.side_effect = [
            {"thought": "Wrong operator", "code": "def add(a, b):\n    return a * b", "error": None},
            {"thought": "Fixed to addition after test failure", "code": "def add(a, b):\n    return a + b", "error": None},
        ]
        critic_inst.review.return_value = {"approved": True, "feedback": "Looks good."}

        wf = BugDetectionWorkflow()
        res = wf.app.invoke(
            {
                "code": "def add(a, b):\n    return a - b",
                "issue": "Should add a and b",
                "test_code": "",
                "language": "python",
                "iterations": 0,
                "logs": [],
            }
        )

        assert res["status"] == "passed"
        assert dev_inst.fix_bug.call_count == 2
        assert any("Tester: FAILED" in log for log in res["logs"])
        assert any("Tester: PASSED" in log for log in res["logs"])
        assert "AssertionError" in dev_inst.fix_bug.call_args_list[1].args[3]


def test_security_static_checks_sqli_and_xss():
    with patch("backend.workflows.security.DeveloperAgent"), patch("backend.workflows.security.CriticAgent"):
        wf = SecurityWorkflow()
        assert wf._run_static_security_checks("SELECT * FROM users WHERE id = ' + uid + ';", "sql")
        assert wf._run_static_security_checks("SELECT * FROM users WHERE id = ?;", "postgresql")
        assert wf._run_static_security_checks("SELECT * FROM users WHERE id = $1;", "postgresql") == []
        assert wf._run_static_security_checks("el.innerHTML = userInput;", "javascript")
        assert wf._run_static_security_checks("el.textContent = userInput;", "javascript") == []
        assert wf._run_static_security_checks("return f'<p>{name}</p>'", "python")
        assert wf._run_static_security_checks("import html\nreturn f'<p>{html.escape(name)}</p>'", "python") == []


def test_api_endpoints_with_mocked_workflows(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "dummy-valid-format-key")
    client = TestClient(app)

    fake_wf = MagicMock()
    fake_wf.app.invoke.return_value = {
        "current_code": "def add(a, b): return a + b",
        "logs": ["Developer: Fix proposed.", "Critic: APPROVED. Looks good.", "Tester: PASSED."],
        "status": "passed",
        "orig_time_complexity": "O(n^2)",
        "orig_space_complexity": "O(1)",
        "opt_time_complexity": "O(n)",
        "opt_space_complexity": "O(n)",
    }

    with patch("backend.server._refresh_env"), patch("backend.server.BugDetectionWorkflow", return_value=fake_wf), patch(
        "backend.server.OptimizationWorkflow", return_value=fake_wf
    ), patch("backend.server.SecurityWorkflow", return_value=fake_wf):
        r1 = client.post("/api/bug-fix", json={"code": "def add(a,b): return a-b", "issue": "bug", "language": "python"})
        assert r1.status_code == 200
        assert r1.json()["status"] == "passed"

        r2 = client.post("/api/optimize", json={"code": "def f(): pass", "language": "python"})
        assert r2.status_code == 200
        assert r2.json()["complexity"]["opt_time"] == "O(n)"
        assert r2.json()["status"] == "passed"

        r3 = client.post("/api/security", json={"code": "SELECT * FROM users;", "language": "sql"})
        assert r3.status_code == 200
        assert r3.json()["status"] == "passed"

