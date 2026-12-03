import ast
import json
import logging
import subprocess
import sys
from typing import Any, Optional, Type
from pydantic import BaseModel, ValidationError

logger = logging.getLogger("contract_healer.sandbox")


ALLOWED_MODULES = {"json", "math", "datetime", "re", "copy", "difflib", "typing"}
FORBIDDEN_CALLS = {
    "eval", "exec", "open", "compile", "globals", "locals", "vars",
    "getattr", "setattr", "delattr", "help", "input", "breakpoint",
}
FORBIDDEN_ATTRIBUTES = {
    "__subclasses__", "__bases__", "__mro__", "__globals__",
    "__code__", "__builtins__", "__import__", "__class__",
}


class ASTSecurityScanner(ast.NodeVisitor):
    """Inspects AST nodes to block dangerous calls, dunder exploits, and unauthorized imports."""

    def __init__(self) -> None:
        self.violations: list[str] = []

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
            self.violations.append(f"Forbidden call to '{node.func.id}()'")
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr in FORBIDDEN_ATTRIBUTES:
            self.violations.append(f"Forbidden dunder attribute access '{node.attr}'")
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            root_mod = alias.name.split(".")[0]
            if root_mod not in ALLOWED_MODULES:
                self.violations.append(f"Unauthorized import module '{alias.name}'")
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module:
            root_mod = node.module.split(".")[0]
            if root_mod not in ALLOWED_MODULES:
                self.violations.append(f"Unauthorized import from '{node.module}'")
        self.generic_visit(node)


def validate_code_security(code: str) -> tuple[bool, Optional[str]]:
    """Verify that Python code contains no syntax errors, banned calls, or escape vectors."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return False, f"Syntax Error: {e}"

    scanner = ASTSecurityScanner()
    scanner.visit(tree)
    if scanner.violations:
        prefix = "ImportError: " if any("Unauthorized import" in v for v in scanner.violations) else ""
        return False, f"{prefix}Security Violation: {'; '.join(scanner.violations)}"

    return True, None


class SandboxExecutionResult:
    """Represents the outcome of executing code in the sandbox."""

    def __init__(
        self,
        success: bool,
        output_payload: Optional[dict[str, Any]] = None,
        error: Optional[str] = None,
        execution_time_ms: float = 0.0,
    ):
        self.success = success
        self.output_payload = output_payload
        self.error = error
        self.execution_time_ms = execution_time_ms

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "output_payload": self.output_payload,
            "error": self.error,
            "execution_time_ms": self.execution_time_ms,
        }


# Fully static runner script (no string substitution of code)
_SANDBOX_RUNNER_SCRIPT = """import sys
import json

# Apply OS Resource limits (CPU and File creation) on POSIX
try:
    import resource
    resource.setrlimit(resource.RLIMIT_CPU, (2, 3))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
except Exception:
    pass

raw_input = sys.stdin.read()
try:
    input_envelope = json.loads(raw_input)
    adapter_source = input_envelope["code"]
    payload_data = input_envelope["payload"]
except Exception as e:
    sys.stderr.write(f"Sandbox Input Envelope Parse Error: {e}")
    sys.exit(2)

# Safe import whitelist
ALLOWED_MODULES = {"json", "math", "datetime", "re", "copy", "difflib", "typing"}
_orig_import = __builtins__.__import__ if hasattr(__builtins__, '__import__') else __import__

def _guarded_import(name, *args, **kwargs):
    root_module = name.split('.')[0]
    if root_module in ALLOWED_MODULES:
        return _orig_import(name, *args, **kwargs)
    raise ImportError(f"Restricted Sandbox: import of '{name}' is not permitted.")

# Restricted built-in environment
safe_builtins = {
    'abs': abs, 'all': all, 'any': any, 'bool': bool, 'dict': dict,
    'enumerate': enumerate, 'filter': filter, 'float': float, 'int': int,
    'isinstance': isinstance, 'len': len, 'list': list, 'map': map,
    'max': max, 'min': min, 'range': range, 'round': round, 'set': set,
    'str': str, 'sum': sum, 'tuple': tuple, 'zip': zip,
    'KeyError': KeyError, 'ValueError': ValueError, 'TypeError': TypeError,
    'AttributeError': AttributeError, 'IndexError': IndexError,
    'Exception': Exception, 'True': True, 'False': False, 'None': None,
    '__import__': _guarded_import,
}

module_namespace = {"__builtins__": safe_builtins}

try:
    exec(adapter_source, module_namespace)
except Exception as e:
    sys.stderr.write(f"Syntax/Compilation Error in adapter code: {type(e).__name__}: {e}")
    sys.exit(3)

if "adapt_payload" not in module_namespace or not callable(module_namespace["adapt_payload"]):
    sys.stderr.write("Contract Violation: Generated code must define a callable 'adapt_payload(data: dict) -> dict'.")
    sys.exit(4)

try:
    result = module_namespace["adapt_payload"](payload_data)
    if not isinstance(result, dict):
        sys.stderr.write(f"Type Error: adapt_payload must return a dict, got {type(result).__name__}")
        sys.exit(5)
    
    # Ensure result is JSON serializable
    sys.stdout.write(json.dumps(result))
    sys.exit(0)
except Exception as e:
    sys.stderr.write(f"Runtime Error in adapt_payload: {type(e).__name__}: {e}")
    sys.exit(6)
"""


def execute_adapter_in_sandbox(
    adapter_code: str,
    raw_payload: dict[str, Any],
    timeout_seconds: float = 3.0,
) -> SandboxExecutionResult:
    """Execute generated Python adapter code safely inside an isolated Python subprocess.

    Performs pre-execution AST security screening, then executes inside an ephemeral
    subprocess with POSIX resource limits and restricted built-ins.
    """
    # 1. Fast Pre-Execution AST Security Verification
    is_safe, sec_err = validate_code_security(adapter_code)
    if not is_safe:
        logger.warning("Sandbox blocked dangerous code before execution: %s", sec_err)
        return SandboxExecutionResult(success=False, error=sec_err)

    envelope = json.dumps({"code": adapter_code, "payload": raw_payload})

    try:
        proc = subprocess.run(
            [sys.executable, "-c", _SANDBOX_RUNNER_SCRIPT],
            input=envelope,
            text=True,
            capture_output=True,
            timeout=timeout_seconds,
        )

        if proc.returncode == 0:
            try:
                adapted_dict = json.loads(proc.stdout)
                return SandboxExecutionResult(success=True, output_payload=adapted_dict)
            except json.JSONDecodeError as jde:
                return SandboxExecutionResult(
                    success=False,
                    error=f"Sandbox returned invalid JSON output: {jde}",
                )
        else:
            err_msg = proc.stderr.strip() or f"Process exited with non-zero code {proc.returncode}"
            return SandboxExecutionResult(success=False, error=err_msg)

    except subprocess.TimeoutExpired:
        logger.warning("Sandbox execution timed out after %s seconds", timeout_seconds)
        return SandboxExecutionResult(
            success=False,
            error=f"Execution timed out after {timeout_seconds}s (potential infinite loop or slow code)",
        )
    except Exception as exc:
        logger.error("Sandbox unexpected exception: %s", exc)
        return SandboxExecutionResult(
            success=False,
            error=f"Sandbox execution error: {type(exc).__name__}: {exc}",
        )


def validate_adapted_payload(
    adapted_payload: dict[str, Any],
    model_cls: Type[BaseModel],
) -> tuple[bool, Optional[BaseModel], Optional[str]]:
    """Validate the output of the sandbox against the target Pydantic v2 model.

    Returns:
        (is_valid, validated_model_instance, error_string)
    """
    try:
        instance = model_cls.model_validate(adapted_payload)
        return True, instance, None
    except ValidationError as val_err:
        return False, None, str(val_err)
    except Exception as exc:
        return False, None, f"Unexpected validation error: {exc}"
