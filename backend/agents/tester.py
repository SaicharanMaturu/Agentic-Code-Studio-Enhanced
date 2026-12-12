import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Dict, List, Optional, Set, Tuple


_PYTHON_RUNNER_TEMPLATE = r'''import os
import sys
import traceback

TEMP_DIR = os.path.realpath({temp_dir!r})
ALLOWED_READ_ROOTS = [os.path.realpath(p) for p in {allowed_roots!r} if p]
SCRIPT_PATH = os.path.realpath({script_path!r})

BLOCKED_EVENTS = {{
    "subprocess.Popen",
    "os.system",
    "os.exec",
    "os.spawn",
    "os.fork",
    "os.posix_spawn",
    "pty.spawn",
    "socket.connect",
    "socket.bind",
    "socket.listen",
    "socket.getaddrinfo",
    "socket.__new__",
    "urllib.Request",
    "http.client.connect",
    "ctypes.dlopen",
    "ctypes.dlsym",
    "winreg.OpenKey",
    "winreg.CreateKey",
    "winreg.SetValue",
    "winreg.DeleteKey",
    "winreg.DeleteValue",
}}

PATH_READ_EVENTS = {{
    "os.listdir",
    "os.scandir",
    "os.chdir",
}}

PATH_WRITE_EVENTS = {{
    "os.remove",
    "os.unlink",
    "os.rmdir",
    "os.mkdir",
    "os.rename",
    "os.replace",
    "os.chmod",
    "os.chown",
    "os.symlink",
    "os.link",
}}


def _is_within(path_str, root):
    try:
        real_path = os.path.realpath(path_str)
        return os.path.commonpath([root, real_path]) == root
    except (ValueError, OSError):
        return False


def _is_write_open(mode, flags):
    if mode and any(ch in mode for ch in ("w", "a", "x", "+")):
        return True
    if isinstance(flags, int):
        write_mask = (
            getattr(os, "O_WRONLY", 1)
            | getattr(os, "O_RDWR", 2)
            | getattr(os, "O_CREAT", 0)
            | getattr(os, "O_APPEND", 0)
            | getattr(os, "O_TRUNC", 0)
        )
        if flags & write_mask:
            return True
    return False


def _audit_hook(event, args):
    if event in BLOCKED_EVENTS:
        raise PermissionError(f"Sandbox blocked restricted operation: {{event}}")

    if event == "open" and args:
        target = args[0]
        mode = args[1] if len(args) > 1 else None
        flags = args[2] if len(args) > 2 else None
        if isinstance(target, int):
            return
        try:
            target_str = os.fspath(target)
        except TypeError:
            return
        if _is_within(target_str, TEMP_DIR):
            return
        if _is_write_open(mode, flags):
            raise PermissionError(f"Sandbox blocked write outside temp workspace: {{target_str}}")
        if any(_is_within(target_str, root) for root in ALLOWED_READ_ROOTS):
            return
        raise PermissionError(f"Sandbox blocked file read outside temp workspace: {{target_str}}")

    if event in PATH_READ_EVENTS and args:
        target = args[0]
        if isinstance(target, (str, bytes, os.PathLike)):
            target_str = os.fspath(target)
            if not _is_within(target_str, TEMP_DIR) and not any(
                _is_within(target_str, root) for root in ALLOWED_READ_ROOTS
            ):
                raise PermissionError(f"Sandbox blocked directory access ({{event}}): {{target_str}}")

    if event in PATH_WRITE_EVENTS:
        for arg in args:
            if isinstance(arg, (str, bytes, os.PathLike)):
                arg_str = os.fspath(arg)
                if not _is_within(arg_str, TEMP_DIR):
                    raise PermissionError(f"Sandbox blocked filesystem modification ({{event}}): {{arg_str}}")


with open(SCRIPT_PATH, "r", encoding="utf-8") as f:
    source = f.read()

sys.path = [TEMP_DIR] + [p for p in sys.path if any(_is_within(p, r) for r in ALLOWED_READ_ROOTS)]
sys.addaudithook(_audit_hook)

namespace = {{"__name__": "__main__", "__file__": SCRIPT_PATH}}
try:
    compiled = compile(source, SCRIPT_PATH, "exec")
    exec(compiled, namespace)
except SystemExit as exc:
    code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    if exc.code and not isinstance(exc.code, int):
        print(exc.code, file=sys.stderr)
    sys.exit(code)
except Exception:
    traceback.print_exc()
    sys.exit(1)
'''


class TesterAgent:
    """Executes and validates code tests for Python, C++, and Java."""

    __test__ = False
    COMPILE_TIMEOUT_SECONDS = 20
    RUN_TIMEOUT_SECONDS = 10
    MAX_OUTPUT_CHARS = 65_536

    def __init__(self):
        self._creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    def run_test(self, code: str, test_code: str = "", language: str = "python") -> dict:
        """Execute provided code and optional test driver for Python, C++, or Java."""
        lang = (language or "python").strip().lower()
        if lang in ("c++", "cpp"):
            return self._run_cpp(code, test_code)
        if lang == "java":
            return self._run_java(code, test_code)
        return self._run_python(code, test_code)

    def measure_run_test(self, code: str, test_code: str = "", language: str = "python") -> dict:
        """Run tests and record elapsed wall-clock milliseconds."""
        t0 = time.perf_counter()
        result = self.run_test(code, test_code, language)
        result["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        return result

    def validate_test_driver(
        self,
        code: str,
        test_code: str,
        language: str = "python",
        require_assertions: bool = True,
    ) -> Tuple[bool, str]:
        """Verify that a test driver cannot shadow subject code and performs real assertions."""
        lang = (language or "python").strip().lower()
        if lang in ("c++", "cpp"):
            return self._validate_cpp_driver(code, test_code, require_assertions)
        if lang == "java":
            return self._validate_java_driver(code, test_code, require_assertions)
        return self._validate_python_driver(code, test_code, require_assertions)

    def _validate_python_driver(
        self,
        code: str,
        test_code: str,
        require_assertions: bool,
    ) -> Tuple[bool, str]:
        try:
            code_tree = ast.parse(code or "")
        except SyntaxError as exc:
            return False, f"Subject Python code has syntax error: {exc.msg} (line {exc.lineno})."

        subject_symbols: Set[str] = {
            node.name
            for node in code_tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }

        if not (test_code or "").strip():
            has_main_exec = any(
                not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom))
                for n in code_tree.body
            )
            if subject_symbols and not has_main_exec:
                return False, "No test driver provided for library function/class code."
            if require_assertions and not self._python_has_assertions(code_tree):
                return False, "Standalone Python code contains no assertions or checks."
            return True, ""

        try:
            driver_tree = ast.parse(test_code)
        except SyntaxError as exc:
            return False, f"Test driver has Python syntax error: {exc.msg} (line {exc.lineno})."

        driver_defs: Set[str] = {
            node.name
            for node in driver_tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        shadowed = sorted(subject_symbols & driver_defs)
        if shadowed:
            return (
                False,
                f"Test driver redefines subject symbol(s) {', '.join(shadowed)}, which would shadow the code under test.",
            )

        if subject_symbols:
            referenced = {node.id for node in ast.walk(driver_tree) if isinstance(node, ast.Name)}
            if not (subject_symbols & referenced):
                return (
                    False,
                    f"Test driver never calls or references subject symbol(s): {', '.join(sorted(subject_symbols))}.",
                )

        if require_assertions and not self._python_has_assertions(driver_tree):
            return False, "Test driver contains no assertions or failure checks (print-only tests are rejected)."

        return True, ""

    def _python_has_assertions(self, tree: ast.AST) -> bool:
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assert, ast.Raise)):
                return True
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr.startswith("assert"):
                    return True
                if isinstance(func, ast.Attribute) and func.attr in ("raises", "exit", "main"):
                    return True
                if isinstance(func, ast.Name) and func.id in ("exit", "quit"):
                    return True
        return False

    def _validate_cpp_driver(
        self,
        code: str,
        test_code: str,
        require_assertions: bool,
    ) -> Tuple[bool, str]:
        combined = f"{code}\n{test_code}"
        if not re.search(r"\bint\s+main\s*\(", combined):
            return False, "No C++ main() entry point found to execute tests."

        target = test_code if (test_code or "").strip() else code
        if require_assertions:
            has_check = bool(
                re.search(r"\b(assert|abort|exit)\s*\(", target)
                or re.search(r"\bthrow\b", target)
                or re.search(r"\breturn\s+[1-9-]\d*\s*;", target)
            )
            if not has_check:
                return False, "C++ test driver contains no assert(), throw, or non-zero failure return."
        return True, ""

    def _validate_java_driver(
        self,
        code: str,
        test_code: str,
        require_assertions: bool,
    ) -> Tuple[bool, str]:
        combined = f"{code}\n{test_code}"
        if not re.search(r"static\s+void\s+main\s*\(", combined):
            return False, "No Java main() method found to execute tests."

        if (test_code or "").strip():
            code_class = self._extract_java_class_name(code, default="Solution")
            if re.search(rf"\bclass\s+{re.escape(code_class)}\b", test_code):
                return (
                    False,
                    f"Java test driver redefines subject class '{code_class}' instead of invoking it from TestDriver.",
                )

        target = test_code if (test_code or "").strip() else code
        if require_assertions:
            has_check = bool(
                re.search(r"\bassert\b", target)
                or re.search(r"\bthrow\b", target)
                or re.search(r"System\.exit\s*\(", target)
            )
            if not has_check:
                return False, "Java test driver contains no assert, throw, or System.exit failure check."
        return True, ""

    def _truncate_output(self, text: str) -> str:
        if len(text) <= self.MAX_OUTPUT_CHARS:
            return text
        return text[: self.MAX_OUTPUT_CHARS] + "\n...[output truncated]"

    def _safe_env(self, temp_dir: str, extra_path: Optional[str] = None) -> Dict[str, str]:
        """Build a minimal environment dict with host secrets stripped."""
        env: Dict[str, str] = {}
        for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL"):
            if key in os.environ:
                env[key] = os.environ[key]

        path_parts: List[str] = []
        if extra_path:
            path_parts.append(extra_path)
        if os.environ.get("PATH"):
            path_parts.append(os.environ["PATH"])
        if path_parts:
            env["PATH"] = os.pathsep.join(path_parts)

        env["TEMP"] = temp_dir
        env["TMP"] = temp_dir
        env["TMPDIR"] = temp_dir
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env

    def _resolve_java_tools(self) -> Tuple[str, str, Optional[str]]:
        """Resolve working javac and java binaries, checking JDK_HOME/JAVA_HOME and known Windows JDK paths."""
        candidates: List[str] = []
        for env_key in ("JDK_HOME", "JAVA_HOME"):
            val = os.environ.get(env_key, "").strip()
            if val:
                candidates.append(val)

        if os.name == "nt":
            candidates.extend([
                r"C:\Program Files\Java\latest\jdk-17",
                r"C:\Program Files\Java\jdk-17",
            ])

        for home in candidates:
            bin_dir = os.path.join(home, "bin")
            exe_suffix = ".exe" if os.name == "nt" else ""
            javac_path = os.path.join(bin_dir, f"javac{exe_suffix}")
            java_path = os.path.join(bin_dir, f"java{exe_suffix}")
            jvm_cfg = os.path.join(home, "lib", "jvm.cfg")
            if os.path.isfile(javac_path) and os.path.isfile(java_path) and os.path.exists(jvm_cfg):
                return javac_path, java_path, bin_dir

        return shutil.which("javac") or "javac", shutil.which("java") or "java", None

    def _combine_python_sources(self, code: str, test_code: str) -> str:
        """Combine subject code and test code while hoisting any __future__ imports cleanly."""
        if not (test_code or "").strip():
            return code
        combined_lines = (code + "\n\n" + test_code).splitlines()
        future_lines: List[str] = []
        other_lines: List[str] = []
        for line in combined_lines:
            if line.strip().startswith("from __future__ import "):
                if line not in future_lines:
                    future_lines.append(line)
            else:
                other_lines.append(line)
        return "\n".join(future_lines + other_lines)

    def _run_python(self, code: str, test_code: str) -> dict:
        with tempfile.TemporaryDirectory(prefix="acs_py_", ignore_cleanup_errors=True) as temp_dir:
            script_path = os.path.join(temp_dir, "solution.py")
            runner_path = os.path.join(temp_dir, "_runner.py")

            combined = self._combine_python_sources(code, test_code)
            with open(script_path, "w", encoding="utf-8") as f:
                f.write(combined)

            allowed_roots = [
                sys.prefix,
                sys.base_prefix,
                sys.exec_prefix,
                os.path.dirname(os.__file__),
            ]
            runner_code = _PYTHON_RUNNER_TEMPLATE.format(
                temp_dir=temp_dir,
                allowed_roots=allowed_roots,
                script_path=script_path,
            )
            with open(runner_path, "w", encoding="utf-8") as f:
                f.write(runner_code)

            try:
                result = subprocess.run(
                    [sys.executable, "-I", "-B", runner_path],
                    cwd=temp_dir,
                    env=self._safe_env(temp_dir),
                    capture_output=True,
                    text=True,
                    timeout=self.RUN_TIMEOUT_SECONDS,
                    creationflags=self._creation_flags,
                )
                return {
                    "success": result.returncode == 0,
                    "output": self._truncate_output(result.stdout),
                    "error": self._truncate_output(result.stderr),
                }
            except subprocess.TimeoutExpired:
                return {
                    "success": False,
                    "output": "",
                    "error": f"Execution timed out after {self.RUN_TIMEOUT_SECONDS}s.",
                }
            except Exception as exc:
                return {"success": False, "output": "", "error": str(exc)}

    def _run_cpp(self, code: str, test_code: str) -> dict:
        with tempfile.TemporaryDirectory(prefix="acs_cpp_", ignore_cleanup_errors=True) as temp_dir:
            src_path = os.path.join(temp_dir, "main.cpp")
            exe_name = "main.exe" if os.name == "nt" else "main"
            exe_path = os.path.join(temp_dir, exe_name)

            cpp_code = code
            if test_code.strip() and re.search(r"\bint\s+main\s*\(", cpp_code) and re.search(r"\bint\s+main\s*\(", test_code):
                cpp_code = re.sub(r"\bint\s+main\s*\(", "int _user_orig_main(", cpp_code, count=1)

            combined = cpp_code if not test_code else f"{cpp_code}\n\n{test_code}"
            with open(src_path, "w", encoding="utf-8") as f:
                f.write(combined)

            gpp = shutil.which("g++") or "g++"
            safe_env = self._safe_env(temp_dir, os.path.dirname(gpp) if os.path.isabs(gpp) else None)

            try:
                compile_res = subprocess.run(
                    [gpp, src_path, "-o", exe_path],
                    cwd=temp_dir,
                    env=safe_env,
                    capture_output=True,
                    text=True,
                    timeout=self.COMPILE_TIMEOUT_SECONDS,
                    creationflags=self._creation_flags,
                )
                if compile_res.returncode != 0:
                    return {
                        "success": False,
                        "output": "",
                        "error": f"Compilation Error:\n{self._truncate_output(compile_res.stderr)}",
                    }

                run_res = subprocess.run(
                    [exe_path],
                    cwd=temp_dir,
                    env=self._safe_env(temp_dir),
                    capture_output=True,
                    text=True,
                    timeout=self.RUN_TIMEOUT_SECONDS,
                    creationflags=self._creation_flags,
                )
                return {
                    "success": run_res.returncode == 0,
                    "output": self._truncate_output(run_res.stdout),
                    "error": self._truncate_output(run_res.stderr),
                }
            except FileNotFoundError:
                return {
                    "success": False,
                    "output": "",
                    "error": "g++ compiler not found. Please install MinGW or GCC and ensure g++ is in PATH.",
                }
            except subprocess.TimeoutExpired:
                return {
                    "success": False,
                    "output": "",
                    "error": f"Execution timed out after {self.RUN_TIMEOUT_SECONDS}s.",
                }
            except Exception as exc:
                return {"success": False, "output": "", "error": str(exc)}

    def _extract_java_class_name(self, source: str, default: str = "Main") -> str:
        match = re.search(r"\bpublic\s+class\s+(\w+)", source)
        if match:
            return match.group(1)
        match = re.search(r"\bclass\s+(\w+)", source)
        if match:
            return match.group(1)
        return default

    def _prepare_java_sources(self, temp_dir: str, code: str, test_code: str) -> Tuple[List[str], str]:
        """Write one or more Java source files into temp_dir and return (source_paths, main_class)."""
        code_class = self._extract_java_class_name(code, default="Solution")
        if not test_code.strip():
            src_path = os.path.join(temp_dir, f"{code_class}.java")
            with open(src_path, "w", encoding="utf-8") as f:
                f.write(code)
            return [src_path], code_class

        has_class_in_test = bool(re.search(r"\bclass\s+\w+", test_code))
        if has_class_in_test:
            test_class = self._extract_java_class_name(test_code, default="TestDriver")
            if test_class == code_class:
                test_class = "TestDriver"
                test_code = re.sub(
                    rf"\b(public\s+)?class\s+{re.escape(code_class)}\b",
                    "class TestDriver",
                    test_code,
                    count=1,
                )

            code_path = os.path.join(temp_dir, f"{code_class}.java")
            test_path = os.path.join(temp_dir, f"{test_class}.java")
            with open(code_path, "w", encoding="utf-8") as f:
                f.write(code)
            with open(test_path, "w", encoding="utf-8") as f:
                f.write(test_code)

            main_class = test_class if re.search(r"static\s+void\s+main\s*\(", test_code) else code_class
            return [code_path, test_path], main_class

        # test_code has no class wrapper (e.g., raw main method); hoist imports and inject inside code_class
        import_lines: List[str] = []
        body_lines: List[str] = []
        for line in test_code.splitlines():
            if line.strip().startswith("import "):
                import_lines.append(line)
            else:
                body_lines.append(line)

        imports_prefix = "\n".join(import_lines) + ("\n" if import_lines else "")
        method_body = "\n".join(body_lines)
        last_brace = code.rfind("}")
        if last_brace != -1 and "static void main" not in code:
            merged = imports_prefix + code[:last_brace] + "\n\n" + method_body + "\n}\n"
        else:
            merged = imports_prefix + code + "\n\n" + method_body

        src_path = os.path.join(temp_dir, f"{code_class}.java")
        with open(src_path, "w", encoding="utf-8") as f:
            f.write(merged)
        return [src_path], code_class

    def _run_java(self, code: str, test_code: str) -> dict:
        javac_cmd, java_cmd, java_bin_dir = self._resolve_java_tools()

        with tempfile.TemporaryDirectory(prefix="acs_java_", ignore_cleanup_errors=True) as temp_dir:
            src_paths, main_class = self._prepare_java_sources(temp_dir, code, test_code)
            safe_env = self._safe_env(temp_dir, java_bin_dir)

            try:
                compile_res = subprocess.run(
                    [javac_cmd, *src_paths],
                    cwd=temp_dir,
                    env=safe_env,
                    capture_output=True,
                    text=True,
                    timeout=self.COMPILE_TIMEOUT_SECONDS,
                    creationflags=self._creation_flags,
                )
                if compile_res.returncode != 0:
                    return {
                        "success": False,
                        "output": "",
                        "error": f"Compilation Error:\n{self._truncate_output(compile_res.stderr)}",
                    }

                run_res = subprocess.run(
                    [java_cmd, "-ea", "-cp", temp_dir, main_class],
                    cwd=temp_dir,
                    env=safe_env,
                    capture_output=True,
                    text=True,
                    timeout=self.RUN_TIMEOUT_SECONDS,
                    creationflags=self._creation_flags,
                )
                return {
                    "success": run_res.returncode == 0,
                    "output": self._truncate_output(run_res.stdout),
                    "error": self._truncate_output(run_res.stderr),
                }
            except FileNotFoundError:
                return {
                    "success": False,
                    "output": "",
                    "error": "Java compiler (javac) not found. Please ensure a working JDK is installed and in PATH or JDK_HOME.",
                }
            except subprocess.TimeoutExpired:
                return {
                    "success": False,
                    "output": "",
                    "error": f"Execution timed out after {self.RUN_TIMEOUT_SECONDS}s.",
                }
            except Exception as exc:
                return {"success": False, "output": "", "error": str(exc)}
