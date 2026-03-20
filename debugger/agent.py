"""
AutoScope Debug Agent
=====================
Command-driven binary-search debugger for Python projects.
"""

import ast
import contextlib
import io
import importlib.abc
import importlib.util
import json
import os
import runpy
import shlex
import subprocess
import sys
import traceback
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_ENV_FILE = Path(__file__).resolve().parent / ".env"


def clean_env_value(value: Optional[str]) -> str:
    return (value or "").strip().strip("'\"")


def load_local_env(env_file: Optional[Path] = None) -> None:
    env_paths = [env_file] if env_file else [Path.cwd() / ".env", DEFAULT_ENV_FILE]
    seen_paths = set()

    for env_path in env_paths:
        normalized = str(env_path.resolve()) if env_path.exists() else str(env_path)
        if normalized in seen_paths or not env_path.exists():
            continue
        seen_paths.add(normalized)

        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = clean_env_value(value)
            if key:
                # Shell-provided values keep priority over discovered .env files.
                os.environ.setdefault(key, value)


# Load the local .env early so every debugger entrypoint observes the same environment.
load_local_env()


class RuntimeProbe:
    def __init__(self):
        self.trace_entries: List[Dict] = []

    def _safe_repr(self, value: Any) -> str:
        try:
            text = repr(value)
            return text[:400] if len(text) > 400 else text
        except Exception:
            return "<unrepresentable>"

    def _safe_dump(self, value: Any, depth: int = 2) -> Any:
        if depth <= 0:
            return self._safe_repr(value)
        if isinstance(value, dict):
            return {
                self._safe_repr(key): self._safe_dump(item, depth - 1)
                for key, item in list(value.items())[:20]
            }
        if isinstance(value, (list, tuple, set)):
            return [self._safe_dump(item, depth - 1) for item in list(value)[:20]]
        return self._safe_repr(value)

    def _emit(
        self,
        probe_type: str,
        function_name: str,
        file_path: str,
        line: int,
        state: Optional[dict] = None,
        **kwargs,
    ):
        payload = {
            "type": probe_type,
            "function": function_name,
            "file": file_path,
            "line": line,
            "data": {},
        }
        if state is not None:
            payload["data"]["state"] = self._safe_dump(state)
        for key, value in kwargs.items():
            payload["data"][key] = self._safe_dump(value)
        self.trace_entries.append(payload)

    def entry(self, function_name: str, file_path: str, line: int, state=None, **kwargs):
        self._emit("entry", function_name, file_path, line, state=state, **kwargs)

    def exit(self, function_name: str, file_path: str, line: int, state=None, **kwargs):
        self._emit("exit", function_name, file_path, line, state=state, **kwargs)

    def exception(self, function_name: str, file_path: str, line: int, state=None, **kwargs):
        self._emit("exception", function_name, file_path, line, state=state, **kwargs)


@dataclass
class FunctionNode:
    node_id: str
    function_name: str
    file_path: str
    module_name: str
    line: int
    callees: List[str] = field(default_factory=list)


@dataclass
class CommandResult:
    command: str
    cwd: str
    returncode: int
    stdout: str
    stderr: str
    exception_type: str = ""
    exception_message: str = ""
    log_excerpt: str = ""

    def to_dict(self) -> dict:
        return {
            "command": self.command,
            "cwd": self.cwd,
            "returncode": self.returncode,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "exception_type": self.exception_type,
            "exception_message": self.exception_message,
            "log_excerpt": self.log_excerpt,
        }


@dataclass
class DecisionRecord:
    round_index: int
    search_range: Tuple[int, int]
    observed_node: str
    replay_command: str
    command_result: CommandResult
    trace_excerpt: List[Dict]
    trace_summary: Dict[str, Any]
    command_log_excerpt: str
    llm_decision: str
    reason: str
    confidence: float
    llm_raw_response: str = ""

    def to_dict(self) -> dict:
        return {
            "round": self.round_index,
            "search_range": list(self.search_range),
            "observed_node": self.observed_node,
            "replay_command": self.replay_command,
            "command_result": self.command_result.to_dict(),
            "trace_excerpt": self.trace_excerpt,
            "trace_summary": self.trace_summary,
            "command_log_excerpt": self.command_log_excerpt,
            "llm_decision": self.llm_decision,
            "reason": self.reason,
            "confidence": self.confidence,
            "llm_raw_response": self.llm_raw_response,
        }


@dataclass
class DebugSession:
    project_root: str
    failing_command: str
    error_description: str
    entry_file: str = ""
    entry_function: str = ""
    entry_source: str = "unresolved"
    chain_source: str = "static_bfs"
    call_graph: Dict[str, List[str]] = field(default_factory=dict)
    ordered_chain: List[str] = field(default_factory=list)
    nodes: Dict[str, FunctionNode] = field(default_factory=dict)
    original_command_result: Optional[CommandResult] = None
    decision_log: List[DecisionRecord] = field(default_factory=list)
    final_suspect: Optional[str] = None
    final_reason: str = ""


class ProjectAnalyzer(ast.NodeVisitor):
    def __init__(self, module_name: str, file_path: str):
        self.module_name = module_name
        self.file_path = file_path
        self.function_lines: Dict[str, int] = {}
        self.calls_by_function: Dict[str, List[Tuple[str, Optional[str]]]] = {}
        self.imported_functions: Dict[str, str] = {}
        self.imported_modules: Dict[str, str] = {}
        self.main_calls: List[Tuple[str, Optional[str]]] = []
        self.top_level_calls: List[Tuple[str, Optional[str]]] = []
        self._current_function: Optional[str] = None
        self._in_main_guard = False

    def visit_Import(self, node: ast.Import):
        for alias in node.names:
            local_name = alias.asname or alias.name.split(".")[-1]
            self.imported_modules[local_name] = alias.name

    def visit_ImportFrom(self, node: ast.ImportFrom):
        module_name = self._resolve_from_module(node.module, node.level)
        if not module_name:
            return
        for alias in node.names:
            local_name = alias.asname or alias.name
            self.imported_functions[local_name] = f"{module_name}:{alias.name}"
            # `from pkg import mod` later appears as `mod.func(...)`, so keep the module form too.
            self.imported_modules[local_name] = f"{module_name}.{alias.name}"

    def visit_FunctionDef(self, node: ast.FunctionDef):
        self.function_lines[node.name] = node.lineno
        self.calls_by_function.setdefault(node.name, [])
        previous = self._current_function
        self._current_function = node.name
        self.generic_visit(node)
        self._current_function = previous

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_If(self, node: ast.If):
        if self._is_main_guard(node.test):
            # Main-guard calls are our best low-cost hint for the runtime entry function.
            previous = self._in_main_guard
            self._in_main_guard = True
            for stmt in node.body:
                self.visit(stmt)
            self._in_main_guard = previous
            for stmt in node.orelse:
                self.visit(stmt)
            return
        self.generic_visit(node)

    def visit_Expr(self, node: ast.Expr):
        if self._current_function is None and isinstance(node.value, ast.Call):
            self._record_entry_call(node.value)
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign):
        if self._current_function is None and isinstance(node.value, ast.Call):
            self._record_entry_call(node.value)
        self.generic_visit(node)

    def visit_Raise(self, node: ast.Raise):
        exc = node.exc
        if self._current_function is None and isinstance(exc, ast.Call):
            self._record_entry_call(self._unwrap_entry_call(exc))
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call):
        if self._current_function is not None:
            target_name, module_hint = self._extract_call_target(node)
            if target_name:
                self.calls_by_function.setdefault(self._current_function, []).append(
                    (target_name, module_hint)
                )
        self.generic_visit(node)

    def _record_entry_call(self, call: ast.Call):
        target_name, module_hint = self._extract_call_target(call)
        if not target_name:
            return
        if self._in_main_guard:
            self.main_calls.append((target_name, module_hint))
            return
        self.top_level_calls.append((target_name, module_hint))

    def _extract_call_target(self, call: ast.Call) -> Tuple[Optional[str], Optional[str]]:
        target_name = None
        module_hint = None
        if isinstance(call.func, ast.Name):
            target_name = call.func.id
            module_hint = self.imported_functions.get(target_name)
        elif isinstance(call.func, ast.Attribute):
            target_name = call.func.attr
            base_name = self._attribute_root_name(call.func.value)
            module_name = self.imported_modules.get(base_name) if base_name else None
            if module_name:
                module_hint = f"{module_name}:{target_name}"
        return target_name, module_hint

    def _resolve_from_module(self, module: Optional[str], level: int) -> Optional[str]:
        if level <= 0:
            return module
        parts = self.module_name.split(".")
        base = parts[:-level]
        if module:
            base.append(module)
        return ".".join(part for part in base if part)

    @staticmethod
    def _is_main_guard(test: ast.AST) -> bool:
        if not isinstance(test, ast.Compare):
            return False
        if not isinstance(test.left, ast.Name) or test.left.id != "__name__":
            return False
        if not test.comparators:
            return False
        comparator = test.comparators[0]
        return isinstance(comparator, ast.Constant) and comparator.value == "__main__"

    @staticmethod
    def _extract_called_name(call: ast.Call) -> Optional[str]:
        if isinstance(call.func, ast.Name):
            return call.func.id
        if isinstance(call.func, ast.Attribute):
            return call.func.attr
        return None

    @staticmethod
    def _attribute_root_name(node: ast.AST) -> Optional[str]:
        current = node
        while isinstance(current, ast.Attribute):
            current = current.value
        if isinstance(current, ast.Name):
            return current.id
        return None

    @staticmethod
    def _unwrap_entry_call(call: ast.Call) -> ast.Call:
        direct = ProjectAnalyzer._extract_called_name(call)
        if direct == "SystemExit" and call.args and isinstance(call.args[0], ast.Call):
            return call.args[0]
        return call


class FunctionInstrumentor(ast.NodeTransformer):
    def __init__(self, target_functions: List[Tuple[str, str]], relative_file: str):
        self.target_functions = {name: line for name, line in target_functions}
        self.relative_file = relative_file
        self._current_fn: Optional[str] = None
        self._return_counter = 0

    def visit_Module(self, node: ast.Module):
        self.generic_visit(node)
        if self.target_functions:
            import_node = ast.ImportFrom(
                module="_autoscope_runtime",
                names=[ast.alias(name="__autoscope_probe__", asname=None)],
                level=0,
            )
            node.body.insert(0, import_node)
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef):
        if node.name not in self.target_functions:
            return self.generic_visit(node)

        previous = self._current_fn
        self._current_fn = node.name
        self.generic_visit(node)

        entry = self._probe_expr(
            "entry",
            function_name=node.name,
            line=node.lineno,
            state_expr=ast.Call(func=ast.Name(id="locals", ctx=ast.Load()), args=[], keywords=[]),
        )
        wrapped_body = node.body[:]
        # Wrap the original function body so we can log exceptions without changing business logic.
        exception_probe = self._probe_expr(
            "exception",
            function_name=node.name,
            line=node.lineno,
            state_expr=ast.Call(func=ast.Name(id="locals", ctx=ast.Load()), args=[], keywords=[]),
            exception=ast.Name(id="exc", ctx=ast.Load()),
        )
        node.body = [
            entry,
            ast.Try(
                body=wrapped_body,
                handlers=[
                    ast.ExceptHandler(
                        type=ast.Name(id="Exception", ctx=ast.Load()),
                        name="exc",
                        body=[exception_probe, ast.Raise(exc=None, cause=None)],
                    )
                ],
                orelse=[],
                finalbody=[],
            ),
        ]
        self._current_fn = previous
        return node

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Return(self, node: ast.Return):
        if self._current_fn is None:
            return node

        line = getattr(node, "lineno", 0)
        if node.value is None:
            return [
                self._probe_expr(
                    "exit",
                    function_name=self._current_fn,
                    line=line,
                    state_expr=ast.Call(
                        func=ast.Name(id="locals", ctx=ast.Load()),
                        args=[],
                        keywords=[],
                    ),
                    return_value=None,
                ),
                node,
            ]

        temp_name = f"__autoscope_retval_{self._return_counter}"
        self._return_counter += 1
        temp_assign = ast.Assign(
            targets=[ast.Name(id=temp_name, ctx=ast.Store())],
            value=node.value,
        )
        exit_probe = self._probe_expr(
            "exit",
            function_name=self._current_fn,
            line=line,
            state_expr=ast.Call(func=ast.Name(id="locals", ctx=ast.Load()), args=[], keywords=[]),
            return_value=ast.Name(id=temp_name, ctx=ast.Load()),
        )
        return [temp_assign, exit_probe, ast.Return(value=ast.Name(id=temp_name, ctx=ast.Load()))]

    def _probe_expr(
        self,
        probe_type: str,
        function_name: str,
        line: int,
        state_expr: Optional[ast.AST] = None,
        **kwargs,
    ) -> ast.Expr:
        keywords = [
            ast.keyword(arg="function_name", value=ast.Constant(value=function_name)),
            ast.keyword(arg="file_path", value=ast.Constant(value=self.relative_file)),
            ast.keyword(arg="line", value=ast.Constant(value=line)),
        ]
        if state_expr is not None:
            keywords.append(ast.keyword(arg="state", value=state_expr))
        for key, value in kwargs.items():
            keywords.append(
                ast.keyword(
                    arg=key,
                    value=value if isinstance(value, ast.AST) else ast.Constant(value=value),
                )
            )
        return ast.Expr(
            value=ast.Call(
                func=ast.Attribute(
                    value=ast.Name(id="__autoscope_probe__", ctx=ast.Load()),
                    attr=probe_type,
                    ctx=ast.Load(),
                ),
                args=[],
                keywords=keywords,
            )
        )


class ProjectImportHook(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(
        self,
        project_root: Path,
        module_to_file: Dict[str, Path],
        targets_by_file: Dict[str, List[Tuple[str, int]]],
    ):
        self.project_root = project_root
        self.module_to_file = module_to_file
        self.targets_by_file = targets_by_file

    def find_spec(self, fullname, path=None, target=None):
        file_path = self.module_to_file.get(fullname)
        if file_path is None:
            return None
        is_package = file_path.name == "__init__.py"
        return importlib.util.spec_from_loader(fullname, self, is_package=is_package)

    def create_module(self, spec):
        return None

    def get_filename(self, fullname):
        return str(self.module_to_file[fullname])

    def get_source(self, fullname):
        file_path = self.module_to_file[fullname]
        return file_path.read_text(encoding="utf-8")

    def get_code(self, fullname):
        file_path = self.module_to_file[fullname]
        relative_file = str(file_path.relative_to(self.project_root))
        source = self.get_source(fullname)
        tree = ast.parse(source, filename=str(file_path))
        targets = self.targets_by_file.get(relative_file, [])
        if targets:
            # Only the current binary-search node is instrumented for this replay round.
            tree = FunctionInstrumentor(targets, relative_file).visit(tree)
            ast.fix_missing_locations(tree)
            return compile(tree, str(file_path), "exec")
        return compile(source, str(file_path), "exec")

    def exec_module(self, module):
        file_path = self.module_to_file[module.__name__]
        code = self.get_code(module.__name__)
        module.__file__ = str(file_path)
        module.__loader__ = self
        if file_path.name == "__init__.py":
            module.__package__ = module.__name__
            module.__path__ = [str(file_path.parent)]
        else:
            module.__package__ = module.__name__.rpartition(".")[0]
        exec(code, module.__dict__)


class LLMInterface:
    def __init__(self, client):
        self._client = client

    def complete(self, messages: List[Dict]) -> str:
        return self._client.complete(messages)


class AutoScopeAgent:
    MAX_ITERATIONS = 8

    def __init__(self, llm_client=None):
        self._llm = LLMInterface(llm_client) if llm_client else None
        self._llm_disabled_reason = ""

    def run(
        self,
        project_root: str,
        failing_command: str,
        error_description: str,
        command_cwd: Optional[str] = None,
        command_env_overrides: Optional[Dict[str, str]] = None,
        entry_file: Optional[str] = None,
        entry_function: Optional[str] = None,
        emit_progress: bool = True,
    ) -> "DebugReport":
        self._llm_disabled_reason = ""
        project_root_path = Path(project_root).resolve()
        if not project_root_path.exists():
            raise FileNotFoundError(f"Project root not found: {project_root}")

        session = DebugSession(
            project_root=str(project_root_path),
            failing_command=failing_command,
            error_description=error_description,
        )
        # Keep the original failing command output as the baseline evidence for every later round.
        session.original_command_result = self._run_command(
            failing_command,
            command_cwd or str(project_root_path),
            command_env_overrides,
        )

        entry_file_path = self._infer_entry_file(
            failing_command, project_root_path, command_cwd or str(project_root_path), entry_file
        )
        session.entry_file = str(entry_file_path.relative_to(project_root_path))

        analysis = self._analyze_project(project_root_path)
        session.nodes = analysis["nodes"]
        session.call_graph = analysis["call_graph"]
        module_to_file = analysis["module_to_file"]
        runtime_trace = self._capture_runtime_trace(
            project_root_path=project_root_path,
            command=session.failing_command,
            command_cwd=command_cwd or str(project_root_path),
            command_env_overrides=command_env_overrides or {},
            nodes=session.nodes,
            module_to_file=module_to_file,
        )

        static_entry_name, static_entry_hint, static_entry_source = self._infer_entry_candidate(
            entry_file_path=entry_file_path,
            entry_file=session.entry_file,
            main_calls=analysis["main_calls"],
            top_level_calls=analysis["top_level_calls"],
        )
        entry_node_id, session.entry_function, session.entry_source = self._select_entry_node(
            nodes=session.nodes,
            entry_file=session.entry_file,
            explicit_entry_function=entry_function,
            static_entry_name=static_entry_name,
            static_entry_hint=static_entry_hint,
            static_entry_source=static_entry_source,
            main_calls=analysis["main_calls"],
            top_level_calls=analysis["top_level_calls"],
            runtime_trace=runtime_trace,
        )
        session.ordered_chain = self._build_search_chain(
            session=session,
            project_root_path=project_root_path,
            command_cwd=command_cwd or str(project_root_path),
            command_env_overrides=command_env_overrides or {},
            module_to_file=module_to_file,
            entry_node_id=entry_node_id,
            runtime_trace=runtime_trace,
        )

        if not session.ordered_chain:
            raise RuntimeError("No user-code call chain could be derived from the failing command.")

        if emit_progress:
            print(f"\n{'=' * 72}")
            print("AutoScope Binary Debugger")
            print(f"{'=' * 72}")
            print(f"Project root : {session.project_root}")
            print(f"Command      : {session.failing_command}")
            print(f"Entry file   : {session.entry_file}")
            print(f"Entry func   : {session.entry_function}")
            print(f"Entry source : {session.entry_source}")
            print(f"Chain source : {session.chain_source}")
            print(f"Chain size   : {len(session.ordered_chain)}")
            print(f"{'=' * 72}\n")

        left = 0
        right = len(session.ordered_chain) - 1

        for round_index in range(1, self.MAX_ITERATIONS + 1):
            if left > right:
                break

            # Phase 1 uses a classic binary-search pivot: observe one middle user-code node per round.
            mid = (left + right) // 2
            observed_node_id = session.ordered_chain[mid]
            trace_entries, command_result = self._replay_with_instrumentation(
                project_root_path=project_root_path,
                command=session.failing_command,
                command_cwd=command_cwd or str(project_root_path),
                command_env_overrides=command_env_overrides or {},
                nodes=session.nodes,
                module_to_file=module_to_file,
                observed_node_ids=[observed_node_id],
            )
            trace_summary = self._summarize_trace(observed_node_id, trace_entries)

            decision, reason, confidence, raw_response = self._decide_direction(
                session=session,
                search_range=(left, right),
                observed_node_id=observed_node_id,
                trace_entries=trace_entries,
                trace_summary=trace_summary,
                command_result=command_result,
                emit_progress=emit_progress,
            )
            record = DecisionRecord(
                round_index=round_index,
                search_range=(left, right),
                observed_node=observed_node_id,
                replay_command=session.failing_command,
                command_result=command_result,
                trace_excerpt=trace_entries[:8],
                trace_summary=trace_summary,
                command_log_excerpt=command_result.log_excerpt,
                llm_decision=decision,
                reason=reason,
                confidence=confidence,
                llm_raw_response=raw_response,
            )
            session.decision_log.append(record)

            if decision == "FOUND":
                session.final_suspect = observed_node_id
                session.final_reason = reason
                break
            if decision == "GO_LEFT":
                right = mid - 1
                continue
            if decision == "GO_RIGHT":
                left = mid + 1
                continue

            session.final_suspect = observed_node_id
            session.final_reason = reason
            break

        if session.final_suspect is None:
            fallback_index = min(max(left, 0), len(session.ordered_chain) - 1)
            session.final_suspect = session.ordered_chain[fallback_index]
            session.final_reason = "Reached the binary-search boundary without a stronger conclusion."

        return DebugReport(session)

    def _analyze_project(self, project_root: Path) -> Dict[str, Any]:
        python_files = sorted(
            path for path in project_root.rglob("*.py") if "__pycache__" not in path.parts
        )
        analyzers = {}
        module_to_file = {}
        for file_path in python_files:
            module_name = self._module_name_from_path(project_root, file_path)
            analyzer = ProjectAnalyzer(module_name=module_name, file_path=str(file_path))
            analyzer.visit(ast.parse(file_path.read_text(encoding="utf-8")))
            analyzers[file_path] = analyzer
            module_to_file[module_name] = file_path

        nodes: Dict[str, FunctionNode] = {}
        name_index: Dict[str, List[str]] = {}
        module_function_index: Dict[Tuple[str, str], str] = {}
        main_calls: Dict[str, List[Tuple[str, Optional[str]]]] = {}
        top_level_calls: Dict[str, List[Tuple[str, Optional[str]]]] = {}
        for file_path, analyzer in analyzers.items():
            relative_file = str(file_path.relative_to(project_root))
            main_calls[relative_file] = analyzer.main_calls
            top_level_calls[relative_file] = analyzer.top_level_calls
            for function_name, line in analyzer.function_lines.items():
                node_id = f"{relative_file}:{function_name}"
                nodes[node_id] = FunctionNode(
                    node_id=node_id,
                    function_name=function_name,
                    file_path=relative_file,
                    module_name=analyzer.module_name,
                    line=line,
                )
                name_index.setdefault(function_name, []).append(node_id)
                module_function_index[(analyzer.module_name, function_name)] = node_id

        call_graph = {node_id: [] for node_id in nodes}
        for file_path, analyzer in analyzers.items():
            relative_file = str(file_path.relative_to(project_root))
            for function_name, calls in analyzer.calls_by_function.items():
                caller_id = f"{relative_file}:{function_name}"
                if caller_id not in call_graph:
                    continue
                for target_name, module_hint in calls:
                    target_node = self._resolve_call_target(
                        target_name=target_name,
                        module_hint=module_hint,
                        caller_id=caller_id,
                        nodes=nodes,
                        name_index=name_index,
                        module_function_index=module_function_index,
                    )
                    if target_node and target_node not in call_graph[caller_id]:
                        # We keep only user-code-to-user-code edges; stdlib/third-party calls are ignored.
                        call_graph[caller_id].append(target_node)
                        nodes[caller_id].callees.append(target_node)

        return {
            "nodes": nodes,
            "call_graph": call_graph,
            "main_calls": main_calls,
            "top_level_calls": top_level_calls,
            "module_to_file": module_to_file,
        }

    def _resolve_call_target(
        self,
        target_name: str,
        module_hint: Optional[str],
        caller_id: str,
        nodes: Dict[str, FunctionNode],
        name_index: Dict[str, List[str]],
        module_function_index: Dict[Tuple[str, str], str],
    ) -> Optional[str]:
        if module_hint:
            module_name, _, function_name = module_hint.partition(":")
            hinted = module_function_index.get((module_name, function_name))
            if hinted:
                return hinted

        caller_node = nodes.get(caller_id)
        if caller_node is not None:
            local_target = module_function_index.get((caller_node.module_name, target_name))
            if local_target:
                return local_target

        candidates = name_index.get(target_name, [])
        if caller_node is not None and candidates:
            same_package = [
                node_id
                for node_id in candidates
                if self._module_package(nodes[node_id].module_name)
                == self._module_package(caller_node.module_name)
            ]
            if len(same_package) == 1:
                return same_package[0]
            if same_package:
                same_file = [
                    node_id for node_id in same_package if nodes[node_id].file_path == caller_node.file_path
                ]
                if len(same_file) == 1:
                    return same_file[0]
        if len(candidates) == 1:
            return candidates[0]
        return None

    @staticmethod
    def _module_package(module_name: str) -> str:
        return module_name.rpartition(".")[0]

    def _infer_entry_file(
        self,
        command: str,
        project_root: Path,
        command_cwd: str,
        explicit_entry_file: Optional[str],
    ) -> Path:
        if explicit_entry_file:
            return (project_root / explicit_entry_file).resolve()

        tokens = shlex.split(command)
        if not tokens:
            raise RuntimeError("The failing command is empty.")

        python_index = next((i for i, token in enumerate(tokens) if token.startswith("python")), None)
        if python_index is None:
            raise RuntimeError("Only python-based failing commands are supported in phase 1.")

        if python_index + 2 < len(tokens) and tokens[python_index + 1] == "-m":
            # Phase 1 focuses on python entrypoints we can map back to project files cheaply.
            module_name = tokens[python_index + 2]
            module_file = project_root / (module_name.replace(".", "/") + ".py")
            if module_file.exists():
                return module_file.resolve()
            package_main = project_root / module_name.replace(".", "/") / "__main__.py"
            if package_main.exists():
                return package_main.resolve()
        elif python_index + 1 < len(tokens):
            script_path = Path(tokens[python_index + 1])
            base_cwd = Path(command_cwd).resolve()
            resolved = (base_cwd / script_path).resolve() if not script_path.is_absolute() else script_path
            if resolved.exists():
                return resolved

        raise RuntimeError("Failed to infer entry file from the failing command.")

    def _infer_entry_candidate(
        self,
        entry_file_path: Path,
        entry_file: str,
        main_calls: Dict[str, List[Tuple[str, Optional[str]]]],
        top_level_calls: Dict[str, List[Tuple[str, Optional[str]]]],
    ) -> Tuple[Optional[str], Optional[str], str]:
        if main_calls.get(entry_file):
            target_name, module_hint = main_calls[entry_file][0]
            return target_name, module_hint, "static_main_guard"
        if top_level_calls.get(entry_file):
            target_name, module_hint = top_level_calls[entry_file][0]
            return target_name, module_hint, "static_top_level"

        tree = ast.parse(entry_file_path.read_text(encoding="utf-8"))
        function_names = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]
        if "main" in function_names:
            return "main", None, "static_main_name"
        if function_names:
            return function_names[0], None, "static_first_function"
        return None, None, "unresolved"

    def _select_entry_node(
        self,
        nodes: Dict[str, FunctionNode],
        entry_file: str,
        explicit_entry_function: Optional[str],
        static_entry_name: Optional[str],
        static_entry_hint: Optional[str],
        static_entry_source: str,
        main_calls: Dict[str, List[Tuple[str, Optional[str]]]],
        top_level_calls: Dict[str, List[Tuple[str, Optional[str]]]],
        runtime_trace: List[Dict],
    ) -> Tuple[str, str, str]:
        if explicit_entry_function:
            node_id = self._resolve_entry_node(nodes, entry_file, explicit_entry_function)
            return node_id, nodes[node_id].function_name, "explicit"

        runtime_order = self._trace_entry_order(runtime_trace)
        for source_label, calls in (
            ("runtime_main_guard", main_calls.get(entry_file, [])),
            ("runtime_top_level", top_level_calls.get(entry_file, [])),
        ):
            for target_name, module_hint in calls:
                node_id = self._resolve_entry_candidate_node(
                    nodes=nodes,
                    entry_file=entry_file,
                    target_name=target_name,
                    module_hint=module_hint,
                )
                if node_id and node_id in runtime_order:
                    return node_id, nodes[node_id].function_name, source_label

        if static_entry_name:
            node_id = self._resolve_entry_candidate_node(
                nodes=nodes,
                entry_file=entry_file,
                target_name=static_entry_name,
                module_hint=static_entry_hint,
            )
            if node_id and node_id in runtime_order:
                return node_id, nodes[node_id].function_name, f"runtime_confirmed_{static_entry_source}"

        runtime_entry_file_nodes = [
            node_id for node_id in runtime_order if nodes.get(node_id) and nodes[node_id].file_path == entry_file
        ]
        if runtime_entry_file_nodes:
            node_id = runtime_entry_file_nodes[0]
            return node_id, nodes[node_id].function_name, "runtime_first_entry_file"

        if runtime_order:
            # Script-style entrypoints sometimes dispatch immediately at module scope.
            node_id = runtime_order[0]
            return node_id, nodes[node_id].function_name, "runtime_first_project_function"

        if static_entry_name:
            node_id = self._resolve_entry_candidate_node(
                nodes=nodes,
                entry_file=entry_file,
                target_name=static_entry_name,
                module_hint=static_entry_hint,
            )
            if node_id:
                return node_id, nodes[node_id].function_name, static_entry_source

        raise RuntimeError(f"Failed to infer entry function from {entry_file}")

    def _resolve_entry_candidate_node(
        self,
        nodes: Dict[str, FunctionNode],
        entry_file: str,
        target_name: str,
        module_hint: Optional[str],
    ) -> Optional[str]:
        if module_hint:
            module_name, _, function_name = module_hint.partition(":")
            for node_id, node in nodes.items():
                if node.module_name == module_name and node.function_name == function_name:
                    return node_id

        entry_local_id = f"{entry_file}:{target_name}"
        if entry_local_id in nodes:
            return entry_local_id

        same_file_candidates = [
            node_id
            for node_id, node in nodes.items()
            if node.file_path == entry_file and node.function_name == target_name
        ]
        if len(same_file_candidates) == 1:
            return same_file_candidates[0]

        global_candidates = [
            node_id for node_id, node in nodes.items() if node.function_name == target_name
        ]
        if len(global_candidates) == 1:
            return global_candidates[0]
        return None

    def _resolve_entry_node(
        self,
        nodes: Dict[str, FunctionNode],
        entry_file: str,
        entry_function: str,
    ) -> str:
        entry_id = f"{entry_file}:{entry_function}"
        if entry_id in nodes:
            return entry_id
        for node_id, node in nodes.items():
            if node.function_name == entry_function and node.file_path.endswith(entry_file):
                return node_id
        raise RuntimeError(f"Entry node not found for {entry_file}:{entry_function}")

    def _order_chain(self, graph: Dict[str, List[str]], entry_node_id: str) -> List[str]:
        visited = set()
        queue = [entry_node_id]
        ordered: List[str] = []
        while queue:
            node_id = queue.pop(0)
            if node_id in visited or node_id not in graph:
                continue
            visited.add(node_id)
            ordered.append(node_id)
            # BFS order is the phase-1 approximation for a searchable user-code execution chain.
            queue.extend(graph.get(node_id, []))
        return ordered

    def _build_search_chain(
        self,
        session: DebugSession,
        project_root_path: Path,
        command_cwd: str,
        command_env_overrides: Dict[str, str],
        module_to_file: Dict[str, Path],
        entry_node_id: str,
        runtime_trace: List[Dict],
    ) -> List[str]:
        static_chain = self._order_chain(session.call_graph, entry_node_id)
        if not static_chain:
            session.chain_source = "static_bfs"
            return []

        runtime_chain = self._derive_runtime_chain(
            entry_node_id=entry_node_id,
            trace_entries=runtime_trace,
            fallback_chain=static_chain,
        )
        if runtime_chain:
            session.chain_source = "runtime_trace_pruned"
            return runtime_chain

        try:
            # If the full-project trace was unavailable, retry with the smaller static subgraph.
            narrowed_trace, _ = self._replay_with_instrumentation(
                project_root_path=project_root_path,
                command=session.failing_command,
                command_cwd=command_cwd,
                command_env_overrides=command_env_overrides,
                nodes=session.nodes,
                module_to_file=module_to_file,
                observed_node_ids=static_chain,
            )
            runtime_chain = self._derive_runtime_chain(
                entry_node_id=entry_node_id,
                trace_entries=narrowed_trace,
                fallback_chain=static_chain,
            )
            if runtime_chain:
                session.chain_source = "runtime_trace_pruned"
                return runtime_chain
        except Exception:
            # Ordering is an optimization; fall back to the static graph when runtime ordering fails.
            pass

        session.chain_source = "static_bfs"
        return static_chain

    def _derive_runtime_chain(
        self,
        entry_node_id: str,
        trace_entries: List[Dict],
        fallback_chain: List[str],
    ) -> List[str]:
        valid_node_ids = set(fallback_chain)
        runtime_order = [
            node_id for node_id in self._trace_entry_order(trace_entries) if node_id in valid_node_ids
        ]
        if not runtime_order or entry_node_id not in runtime_order:
            return []

        # Drop import-time work and unrelated setup that happens before the chosen entry node.
        return runtime_order[runtime_order.index(entry_node_id) :]

    def _capture_runtime_trace(
        self,
        project_root_path: Path,
        command: str,
        command_cwd: str,
        command_env_overrides: Dict[str, str],
        nodes: Dict[str, FunctionNode],
        module_to_file: Dict[str, Path],
    ) -> List[Dict]:
        if not nodes:
            return []

        try:
            trace_entries, _ = self._replay_with_instrumentation(
                project_root_path=project_root_path,
                command=command,
                command_cwd=command_cwd,
                command_env_overrides=command_env_overrides,
                nodes=nodes,
                module_to_file=module_to_file,
                observed_node_ids=list(nodes.keys()),
            )
            return trace_entries
        except Exception:
            return []

    def _trace_entry_order(self, trace_entries: List[Dict]) -> List[str]:
        ordered: List[str] = []
        seen = set()
        for row in trace_entries:
            if row.get("type") != "entry":
                continue
            node_id = self._node_id_for_row(row)
            if node_id in seen:
                continue
            ordered.append(node_id)
            seen.add(node_id)
        return ordered

    def _replay_with_instrumentation(
        self,
        project_root_path: Path,
        command: str,
        command_cwd: str,
        command_env_overrides: Dict[str, str],
        nodes: Dict[str, FunctionNode],
        module_to_file: Dict[str, Path],
        observed_node_ids: List[str],
    ) -> Tuple[List[Dict], CommandResult]:
        targets_by_file: Dict[str, List[Tuple[str, int]]] = {}
        for node_id in observed_node_ids:
            node = nodes[node_id]
            targets_by_file.setdefault(node.file_path, []).append((node.function_name, node.line))

        # Replays happen against the real project files via an import hook, so we avoid
        # rewriting user code on disk while still injecting probes for this round.
        return self._run_python_command_with_import_hook(
            command=command,
            project_root_path=project_root_path,
            command_cwd=command_cwd,
            command_env_overrides=command_env_overrides,
            module_to_file=module_to_file,
            targets_by_file=targets_by_file,
        )

    def _run_command(
        self,
        command: str,
        cwd: str,
        env_overrides: Optional[Dict[str, str]],
        already_complete_env: bool = False,
    ) -> CommandResult:
        env = env_overrides if already_complete_env else {**os.environ, **(env_overrides or {})}
        completed = subprocess.run(
            command,
            shell=True,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
        )
        return self._build_command_result(
            command=command,
            cwd=cwd,
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )

    def _run_python_command_with_import_hook(
        self,
        command: str,
        project_root_path: Path,
        command_cwd: str,
        command_env_overrides: Dict[str, str],
        module_to_file: Dict[str, Path],
        targets_by_file: Dict[str, List[Tuple[str, int]]],
    ) -> Tuple[List[Dict], CommandResult]:
        tokens = shlex.split(command)
        if not tokens:
            raise RuntimeError("The failing command is empty.")

        python_index = next((i for i, token in enumerate(tokens) if token.startswith("python")), None)
        if python_index is None:
            raise RuntimeError("Only python-based failing commands are supported in phase 1.")

        runtime_probe = RuntimeProbe()
        runtime_module = types.ModuleType("_autoscope_runtime")
        runtime_module.__autoscope_probe__ = runtime_probe

        import_hook = ProjectImportHook(
            project_root=project_root_path,
            module_to_file=module_to_file,
            targets_by_file=targets_by_file,
        )

        stdout_buffer = io.StringIO()
        stderr_buffer = io.StringIO()
        return_code = 0
        old_argv = sys.argv[:]
        old_meta_path = list(sys.meta_path)
        old_modules = sys.modules.copy()
        old_cwd = Path.cwd()

        env_backup = {}
        try:
            for key, value in command_env_overrides.items():
                env_backup[key] = os.environ.get(key)
                os.environ[key] = value

            sys.modules["_autoscope_runtime"] = runtime_module
            # Inject our loader ahead of the default import machinery so project modules are compiled
            # with temporary probes for the current round only.
            sys.meta_path.insert(0, import_hook)
            os.chdir(command_cwd)

            if python_index + 2 < len(tokens) and tokens[python_index + 1] == "-m":
                module_name = tokens[python_index + 2]
                sys.argv = [module_name] + tokens[python_index + 3 :]
                with contextlib.redirect_stdout(stdout_buffer), contextlib.redirect_stderr(stderr_buffer):
                    try:
                        # `alter_sys=True` keeps the replay close to real `python -m ...` behavior.
                        runpy.run_module(module_name, run_name="__main__", alter_sys=True)
                    except SystemExit as exc:
                        return_code = self._system_exit_code(exc)
                    except Exception as exc:
                        return_code = 1
                        stderr_buffer.write(self._format_replay_exception(exc, project_root_path))
            else:
                script_path = Path(tokens[python_index + 1]).resolve()
                sys.argv = [str(script_path)] + tokens[python_index + 2 :]
                with contextlib.redirect_stdout(stdout_buffer), contextlib.redirect_stderr(stderr_buffer):
                    try:
                        runpy.run_path(str(script_path), run_name="__main__")
                    except SystemExit as exc:
                        return_code = self._system_exit_code(exc)
                    except Exception as exc:
                        return_code = 1
                        stderr_buffer.write(self._format_replay_exception(exc, project_root_path))
        finally:
            sys.argv = old_argv
            sys.meta_path[:] = old_meta_path
            os.chdir(old_cwd)
            for key, old_value in env_backup.items():
                if old_value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old_value
            removable_modules = [name for name in sys.modules if name not in old_modules]
            for name in removable_modules:
                sys.modules.pop(name, None)
            for name, module in old_modules.items():
                sys.modules[name] = module

        result = self._build_command_result(
            command=command,
            cwd=command_cwd,
            returncode=return_code,
            stdout=stdout_buffer.getvalue(),
            stderr=stderr_buffer.getvalue(),
        )
        return runtime_probe.trace_entries, result

    def _build_command_result(
        self,
        command: str,
        cwd: str,
        returncode: int,
        stdout: str,
        stderr: str,
    ) -> CommandResult:
        exception_type, exception_message = self._extract_exception_details(stderr)
        return CommandResult(
            command=command,
            cwd=cwd,
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            exception_type=exception_type,
            exception_message=exception_message,
            log_excerpt=self._build_log_excerpt(stdout, stderr),
        )

    def _extract_exception_details(self, stderr: str) -> Tuple[str, str]:
        lines = [line.strip() for line in stderr.splitlines() if line.strip()]
        if not lines:
            return "", ""
        last_line = lines[-1]
        if ": " in last_line:
            exc_type, message = last_line.split(": ", 1)
            return exc_type, message
        return last_line, ""

    def _build_log_excerpt(self, stdout: str, stderr: str, max_lines: int = 6) -> str:
        stderr_lines = [line for line in stderr.splitlines() if line.strip()]
        stdout_lines = [line for line in stdout.splitlines() if line.strip()]
        if stderr_lines:
            return "\n".join(stderr_lines[-max_lines:])
        if stdout_lines:
            return "\n".join(stdout_lines[-max_lines:])
        return ""

    def _format_replay_exception(self, exc: Exception, project_root: Path) -> str:
        trace = traceback.TracebackException.from_exception(exc)
        project_frames = []
        for frame in trace.stack:
            filename = Path(frame.filename).resolve()
            try:
                relative = filename.relative_to(project_root)
                project_frames.append((str(relative), frame.lineno, frame.name, frame.line))
            except ValueError:
                continue

        if not project_frames:
            filtered_frames = []
            for frame in trace.stack:
                filename = frame.filename
                if filename.endswith("/agent.py") or filename.endswith("\\agent.py"):
                    continue
                if "runpy.py" in filename:
                    continue
                filtered_frames.append((filename, frame.lineno, frame.name, frame.line))
            project_frames = filtered_frames[-6:]

        lines = ["Traceback (most recent call last):"]
        for filename, lineno, name, source_line in project_frames[-8:]:
            lines.append(f'  File "{filename}", line {lineno}, in {name}')
            if source_line:
                lines.append(f"    {source_line.strip()}")
        lines.append(f"{type(exc).__name__}: {exc}")
        return "\n".join(lines) + "\n"

    @staticmethod
    def _system_exit_code(exc: SystemExit) -> int:
        if exc.code is None:
            return 0
        if isinstance(exc.code, int):
            return exc.code
        return 1

    def _summarize_trace(self, observed_node_id: str, trace_entries: List[Dict]) -> Dict[str, Any]:
        node_rows = [row for row in trace_entries if self._node_id_for_row(row) == observed_node_id]
        entry_row = next((row for row in node_rows if row["type"] == "entry"), None)
        exit_row = next((row for row in node_rows if row["type"] == "exit"), None)
        exception_row = next((row for row in node_rows if row["type"] == "exception"), None)

        state_changes = []
        if entry_row and exit_row:
            before_state = entry_row.get("data", {}).get("state", {})
            after_state = exit_row.get("data", {}).get("state", {})
            for key, before_value in before_state.items():
                after_value = after_state.get(key)
                if before_value != after_value:
                    state_changes.append(
                        {
                            "variable": key.strip("'\"") if isinstance(key, str) else str(key),
                            "before": before_value,
                            "after": after_value,
                        }
                    )
                if len(state_changes) >= 5:
                    break

        summary = {
            "observed_node": observed_node_id,
            "reached": bool(node_rows),
            "event_types": [row["type"] for row in node_rows],
            "exception_seen": exception_row is not None,
            "entry_state_keys": sorted((entry_row or {}).get("data", {}).get("state", {}).keys())[:8],
            "return_value": None if exit_row is None else exit_row.get("data", {}).get("return_value"),
            "exception_value": None if exception_row is None else exception_row.get("data", {}).get("exception"),
            "state_changes": state_changes,
        }
        return summary

    def _decide_direction(
        self,
        session: DebugSession,
        search_range: Tuple[int, int],
        observed_node_id: str,
        trace_entries: List[Dict],
        trace_summary: Dict[str, Any],
        command_result: CommandResult,
        emit_progress: bool = False,
    ) -> Tuple[str, str, float, str]:
        if self._llm and not self._llm_disabled_reason:
            try:
                analysis = self._llm_analyse(
                    session,
                    search_range,
                    observed_node_id,
                    trace_entries,
                    trace_summary,
                    command_result,
                )
                decision, reason, confidence = self._parse_llm_decision(analysis)
                return decision, reason, confidence, analysis
            except Exception as exc:
                self._llm_disabled_reason = str(exc)
                if emit_progress:
                    print(
                        f"LLM analysis failed for {observed_node_id}: {exc}. "
                        "Falling back to heuristic analysis for the rest of this run.",
                        flush=True,
                    )
                decision, reason, confidence = self._heuristic_decision(
                    observed_node_id, trace_entries, trace_summary, command_result
                )
                return (
                    decision,
                    f"LLM fallback after error: {exc}. {reason}",
                    confidence,
                    f"LLM_ERROR: {exc}",
                )
        decision, reason, confidence = self._heuristic_decision(
            observed_node_id, trace_entries, trace_summary, command_result
        )
        return decision, reason, confidence, ""

    def _heuristic_decision(
        self,
        observed_node_id: str,
        trace_entries: List[Dict],
        trace_summary: Dict[str, Any],
        command_result: CommandResult,
    ) -> Tuple[str, str, float]:
        node_rows = [row for row in trace_entries if self._node_id_for_row(row) == observed_node_id]
        if not node_rows:
            # If the pivot was never reached, the failing path likely diverges earlier in the chain.
            return "GO_LEFT", "Observed node was never reached during replay.", 0.65

        if trace_summary.get("exception_seen"):
            exception_value = trace_summary.get("exception_value")
            return "FOUND", f"Observed node raised an exception during replay: {exception_value}.", 0.9

        if self._trace_shows_mutation(node_rows):
            state_changes = trace_summary.get("state_changes") or []
            signal = state_changes[0] if state_changes else {}
            variable = signal.get("variable", "state")
            return (
                "FOUND",
                f"Observed node mutates '{variable}' between entry and exit.",
                0.88,
            )

        if command_result.returncode == 0:
            return "GO_RIGHT", "Observed node completed cleanly; issue likely lies deeper.", 0.6

        return "GO_RIGHT", "Observed node was reached and exited; issue likely lies after this node.", 0.55

    def _trace_shows_mutation(self, node_rows: List[Dict]) -> bool:
        entry_row = next((row for row in node_rows if row["type"] == "entry"), None)
        exit_row = next((row for row in node_rows if row["type"] == "exit"), None)
        if not entry_row or not exit_row:
            return False
        before = entry_row.get("data", {}).get("state", {})
        after = exit_row.get("data", {}).get("state", {})
        for key, before_value in before.items():
            after_value = after.get(key)
            if isinstance(before_value, dict) and isinstance(after_value, dict) and before_value != after_value:
                return True
        return False

    def _llm_analyse(
        self,
        session: DebugSession,
        search_range: Tuple[int, int],
        observed_node_id: str,
        trace_entries: List[Dict],
        trace_summary: Dict[str, Any],
        command_result: CommandResult,
    ) -> str:
        prompt = f"""You are AutoScope, a binary-search debugging agent.

Task:
Use the observed node output to decide whether the bug is at the current node, earlier in the chain, or later.

Bug description:
{session.error_description}

Original failing command:
{session.failing_command}

Original command stderr:
{session.original_command_result.stderr if session.original_command_result else ""}

Current search range:
{search_range}

Observed node:
{observed_node_id}

Observed trace summary:
```json
{json.dumps(trace_summary, ensure_ascii=False, indent=2)}
```

Observed trace excerpt:
```json
{json.dumps(trace_entries[:8], ensure_ascii=False, indent=2)}
```

Replay command result summary:
```json
{json.dumps({
    "returncode": command_result.returncode,
    "exception_type": command_result.exception_type,
    "exception_message": command_result.exception_message,
    "log_excerpt": command_result.log_excerpt,
}, ensure_ascii=False, indent=2)}
```

Respond using this exact schema:
DECISION: FOUND | GO_LEFT | GO_RIGHT | UNSURE
FUNCTION: <node id or empty>
CONFIDENCE: <0-1>
SIGNAL: <short reference to the key state/return/exception signal>
REASON: <brief explanation>

Rules:
- Use FOUND only if the current node is the most likely source of the bug.
- Use GO_LEFT only if the bug is more likely before the current node.
- Use GO_RIGHT only if the bug is more likely after the current node.
- Use UNSURE if the evidence is insufficient.
- Do not add markdown, code fences, or extra commentary.
"""
        return self._llm.complete([{"role": "user", "content": prompt}])

    def _parse_llm_decision(self, text: str) -> Tuple[str, str, float]:
        if not text.strip():
            return "UNSURE", "LLM returned an empty decision.", 0.0

        data = {}
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            data[key.strip().upper()] = value.strip()

        decision = data.get("DECISION", "").upper()
        if decision not in {"FOUND", "GO_LEFT", "GO_RIGHT", "UNSURE"}:
            first_line = next((line.strip().upper() for line in text.splitlines() if line.strip()), "")
            if first_line in {"FOUND", "GO_LEFT", "GO_RIGHT", "UNSURE"}:
                decision = first_line
            else:
                decision = "UNSURE"

        reason_parts = []
        if data.get("SIGNAL"):
            reason_parts.append(f"signal={data['SIGNAL']}")
        if data.get("REASON"):
            reason_parts.append(data["REASON"])
        reason = " | ".join(reason_parts) if reason_parts else text[:200]

        try:
            confidence = float(data.get("CONFIDENCE", "0.0"))
        except ValueError:
            confidence = 0.0
        return decision, reason, confidence

    def _node_id_for_row(self, row: Dict) -> str:
        return f"{row.get('file')}:{row.get('function')}"

    def _module_name_from_path(self, project_root: Path, file_path: Path) -> str:
        relative = file_path.relative_to(project_root)
        parts = list(relative.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        return ".".join(parts)


class DebugReport:
    def __init__(self, session: DebugSession):
        self.session = session

    def summary(self) -> str:
        s = self.session
        suspect = s.nodes.get(s.final_suspect) if s.final_suspect else None
        lines = [
            f"Project root : {s.project_root}",
            f"Command      : {s.failing_command}",
            f"Entry        : {s.entry_file}:{s.entry_function}",
            f"Entry source : {s.entry_source}",
            f"Chain source : {s.chain_source}",
            f"Chain size   : {len(s.ordered_chain)}",
            f"Rounds       : {len(s.decision_log)}",
        ]
        if s.original_command_result is not None:
            lines.append(f"Exit code    : {s.original_command_result.returncode}")
            if s.original_command_result.exception_type:
                lines.append(
                    f"Error        : {s.original_command_result.exception_type}: "
                    f"{s.original_command_result.exception_message}"
                )
        if suspect:
            lines.extend(
                [
                    "",
                    "Final suspect",
                    f"  Function : {suspect.function_name}",
                    f"  File     : {suspect.file_path}",
                    f"  Line     : {suspect.line}",
                    f"  Reason   : {s.final_reason}",
                ]
            )
        if s.decision_log:
            lines.append("")
            lines.append("Decision log")
            for item in s.decision_log:
                lines.append(
                    f"  Round {item.round_index}: {item.observed_node} -> "
                    f"{item.llm_decision} ({item.reason})"
                )
                if item.command_log_excerpt:
                    lines.append(f"    Log: {item.command_log_excerpt.splitlines()[-1]}")
        return "\n".join(lines)

    def to_dict(self) -> dict:
        s = self.session
        suspect = s.nodes.get(s.final_suspect) if s.final_suspect else None
        return {
            "project_root": s.project_root,
            "failing_command": s.failing_command,
            "command_result": s.original_command_result.to_dict() if s.original_command_result else None,
            "command_logs": [
                {
                    "round": 0,
                    "type": "original_failure",
                    "log_excerpt": s.original_command_result.log_excerpt,
                }
            ]
            + [
                {
                    "round": item.round_index,
                    "type": "binary_search_replay",
                    "node": item.observed_node,
                    "log_excerpt": item.command_log_excerpt,
                }
                for item in s.decision_log
            ],
            "entry_function": s.entry_function,
            "entry_file": s.entry_file,
            "entry_source": s.entry_source,
            "chain_source": s.chain_source,
            "error_description": s.error_description,
            "call_chain": [
                {
                    "node_id": node_id,
                    "function": s.nodes[node_id].function_name,
                    "file": s.nodes[node_id].file_path,
                    "line": s.nodes[node_id].line,
                }
                for node_id in s.ordered_chain
            ],
            "decision_log": [item.to_dict() for item in s.decision_log],
            "final_suspect": None
            if suspect is None
            else {
                "node_id": suspect.node_id,
                "function": suspect.function_name,
                "file": suspect.file_path,
                "line": suspect.line,
                "reason": s.final_reason,
            },
        }
