"""Dependency-free local stdio MCP server for Project-Her.

Only JSON-RPC messages are written to stdout.  Render access is disabled by
default and requires three gates: server opt-in, project opt-in, and a true
``confirm`` argument on the individual tool call.
"""
from __future__ import annotations

import json
import argparse
import contextlib
import hashlib
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, Mapping, Optional

from .project_her import ProjectHerError, ProjectHerHarness, project_her_capabilities


PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = {PROTOCOL_VERSION, "2025-03-26"}


class RateLimiter:
    def __init__(self, maximum: int = 30, window_seconds: float = 60.0):
        self.maximum = maximum
        self.window_seconds = window_seconds
        self.calls: Deque[float] = deque()

    def allow(self) -> bool:
        now = time.monotonic()
        while self.calls and now - self.calls[0] >= self.window_seconds:
            self.calls.popleft()
        if len(self.calls) >= self.maximum:
            return False
        self.calls.append(now)
        return True


def _schema(properties: Optional[Dict[str, Any]] = None, required=None) -> Dict[str, Any]:
    return {
        "type": "object",
        "properties": properties or {},
        "required": list(required or []),
        "additionalProperties": False,
    }


def _output_schema() -> Dict[str, Any]:
    return {"type": "object", "additionalProperties": True}


class ProjectHerMcpServer:
    def __init__(self, config_path: Path, *, allow_render: bool = False):
        self.config_path = Path(config_path).resolve()
        self.allow_render = bool(allow_render)
        self.initialized = False
        self.rate_limiter = RateLimiter()
        # Reuse the harness (and its validation cache) while the config bytes
        # are unchanged, and keep one constructed backend across renders so
        # model weights load once per server lifetime, not once per call.
        self._harness_cache: Optional[tuple] = None
        self._backend_cache: Optional[tuple] = None

    def _harness(self) -> ProjectHerHarness:
        try:
            digest = hashlib.sha256(self.config_path.read_bytes()).hexdigest()
        except OSError as exc:
            raise ProjectHerError(f"cannot read project config: {exc}") from exc
        if self._harness_cache is not None and self._harness_cache[0] == digest:
            return self._harness_cache[1]
        harness = ProjectHerHarness.load(self.config_path)
        self._harness_cache = (digest, harness)
        return harness

    def _backend_for(self, harness: ProjectHerHarness):
        model = harness.config.get("model", {})
        options = model.get("options", {}) if isinstance(model, dict) else {}
        key = (harness.backend_name, json.dumps(options, sort_keys=True, default=str))
        if self._backend_cache is not None and self._backend_cache[0] == key:
            return self._backend_cache[1]
        backend = harness._make_backend()
        self._backend_cache = (key, backend)
        return backend

    def _render_enabled(self) -> bool:
        if not self.allow_render:
            return False
        try:
            harness = self._harness()
            return bool(harness.config.get("mcp", {}).get("allowRender", False))
        except ProjectHerError:
            return False

    def tools(self):
        tools = [
            {
                "name": "project_her_capabilities",
                "title": "Project-Her capabilities",
                "description": "List supported voice backends and the license boundary. No files are changed.",
                "inputSchema": _schema(),
                "outputSchema": _output_schema(),
                "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
            },
            {
                "name": "project_her_validate",
                "title": "Validate Project-Her",
                "description": "Validate the fixed server-side project configuration, licenses, consent, and paths.",
                "inputSchema": _schema(),
                "outputSchema": _output_schema(),
                "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
            },
            {
                "name": "project_her_plan",
                "title": "Plan Project-Her render",
                "description": "Resolve voices and outputs without loading a model or writing files.",
                "inputSchema": _schema(),
                "outputSchema": _output_schema(),
                "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
            },
            {
                "name": "project_her_voice_registry",
                "title": "List Project-Her voices",
                "description": "List configured voice revisions, provenance, and license records without exposing reference paths.",
                "inputSchema": _schema(),
                "outputSchema": _output_schema(),
                "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
            },
        ]
        if self._render_enabled():
            tools.append(
                {
                    "name": "project_her_render",
                    "title": "Render Project-Her project",
                    "description": (
                        "Render missing voice artifacts and write an evidence manifest. "
                        "Requires explicit confirm=true; never force-overwrites outputs."
                    ),
                    "inputSchema": _schema(
                        {"confirm": {"type": "boolean", "description": "Explicit approval for this render."}},
                        ["confirm"],
                    ),
                    "outputSchema": _output_schema(),
                    "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
                }
            )
        return tools

    @staticmethod
    def _response(request_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    @staticmethod
    def _error(request_id: Any, code: int, message: str) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}

    @staticmethod
    def _tool_result(value: Dict[str, Any], *, is_error: bool = False) -> Dict[str, Any]:
        return {
            "content": [{"type": "text", "text": json.dumps(value, sort_keys=True)}],
            "structuredContent": value,
            "isError": bool(is_error),
        }

    def _call_tool(self, name: str, arguments: Mapping[str, Any]) -> Dict[str, Any]:
        if not self.rate_limiter.allow():
            return self._tool_result({"error": "tool call rate limit exceeded"}, is_error=True)
        if name == "project_her_capabilities":
            if arguments:
                return self._tool_result({"error": "this tool accepts no arguments"}, is_error=True)
            return self._tool_result(project_her_capabilities())
        if name == "project_her_validate":
            if arguments:
                return self._tool_result({"error": "this tool accepts no arguments"}, is_error=True)
            harness = self._harness()
            problems = harness.validate()
            return self._tool_result({"valid": not problems, "problems": problems})
        if name == "project_her_plan":
            if arguments:
                return self._tool_result({"error": "this tool accepts no arguments"}, is_error=True)
            return self._tool_result(self._harness().plan())
        if name == "project_her_voice_registry":
            if arguments:
                return self._tool_result({"error": "this tool accepts no arguments"}, is_error=True)
            summary = self._harness().public_summary()
            return self._tool_result({"voices": summary["voices"], "intendedUse": summary["intendedUse"]})
        if name == "project_her_render":
            if not self._render_enabled():
                return self._tool_result({"error": "MCP rendering is disabled"}, is_error=True)
            if set(arguments) != {"confirm"} or arguments.get("confirm") is not True:
                return self._tool_result({"error": "render requires exactly confirm=true"}, is_error=True)
            harness = self._harness()
            if harness.config.get("output", {}).get("force", False):
                return self._tool_result(
                    {"error": "MCP refuses projects configured to force-overwrite outputs"},
                    is_error=True,
                )
            # Some third-party inference libraries print progress to stdout.
            # MCP reserves stdout exclusively for JSON-RPC, so redirect all
            # incidental model output to stderr for the duration of a render.
            with contextlib.redirect_stdout(sys.stderr):
                rendered = harness.render(force=False, backend=self._backend_for(harness))
            return self._tool_result(rendered)
        raise ProjectHerError(f"unknown tool: {name}")

    def handle(self, message: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        request_id = message.get("id")
        if message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            return self._error(request_id, -32600, "Invalid Request")
        method = message["method"]
        if method == "initialize":
            params = message.get("params", {})
            requested = params.get("protocolVersion") if isinstance(params, dict) else None
            negotiated = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
            return self._response(
                request_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "project-her", "title": "Project-Her VOForge", "version": "0.1.0"},
                    "instructions": "Rendering is disabled unless explicitly enabled by both server and project configuration.",
                },
            )
        if method == "notifications/initialized":
            self.initialized = True
            return None
        if method.startswith("notifications/"):
            return None
        if not self.initialized:
            return self._error(request_id, -32002, "Server is not initialized")
        if method == "ping":
            return self._response(request_id, {})
        if method == "tools/list":
            return self._response(request_id, {"tools": self.tools()})
        if method == "tools/call":
            params = message.get("params")
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return self._error(request_id, -32602, "tools/call needs a tool name")
            arguments = params.get("arguments", {})
            if not isinstance(arguments, dict):
                return self._error(request_id, -32602, "tool arguments must be an object")
            try:
                result = self._call_tool(params["name"], arguments)
            except ProjectHerError as exc:
                if str(exc).startswith("unknown tool:"):
                    return self._error(request_id, -32602, str(exc))
                result = self._tool_result({"error": str(exc)}, is_error=True)
            except Exception as exc:  # protocol boundary: never leak a traceback to stdout
                print(f"project-her-mcp: {type(exc).__name__}: {exc}", file=sys.stderr)
                result = self._tool_result({"error": "internal tool execution failure"}, is_error=True)
            return self._response(request_id, result)
        return self._error(request_id, -32601, f"Method not found: {method}")

    def run(self) -> int:
        for raw in sys.stdin.buffer:
            try:
                if len(raw) > 1_000_000:
                    response = self._error(None, -32600, "Message exceeds 1 MB")
                    sys.stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
                    sys.stdout.flush()
                    continue
                message = json.loads(raw.decode("utf-8"))
                if not isinstance(message, dict):
                    response = self._error(None, -32600, "Invalid Request")
                else:
                    response = self.handle(message)
            except (UnicodeDecodeError, json.JSONDecodeError):
                response = self._error(None, -32700, "Parse error")
            if response is not None:
                sys.stdout.write(json.dumps(response, separators=(",", ":"), ensure_ascii=False) + "\n")
                sys.stdout.flush()
        return 0


def run_stdio(config_path: Path, *, allow_render: bool = False) -> int:
    return ProjectHerMcpServer(config_path, allow_render=allow_render).run()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="project-her-mcp")
    parser.add_argument("--config", type=Path, default=Path("project-her.json"))
    parser.add_argument("--allow-render", action="store_true")
    args = parser.parse_args(argv)
    return run_stdio(args.config, allow_render=args.allow_render)


if __name__ == "__main__":
    raise SystemExit(main())
