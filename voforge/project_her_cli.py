"""Command-line entry point for the Project-Her VOForge harness."""
import argparse
import json
import sys
from pathlib import Path

from .project_her import (
    ProjectHerError,
    ProjectHerHarness,
    project_her_capabilities,
    scaffold_project,
)


def _print(value):
    print(json.dumps(value, indent=2, ensure_ascii=False))


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="project-her",
        description="Licensed, evidence-producing orchestration for VOForge.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    init_parser = commands.add_parser("init", help="create a conservative starter project")
    init_parser.add_argument("directory", type=Path)

    for name in ("validate", "plan", "render"):
        command = commands.add_parser(name)
        command.add_argument("--config", type=Path, default=Path("project-her.json"))
        if name == "render":
            command.add_argument(
                "--confirm",
                action="store_true",
                help="confirm model/service use and creation of output artifacts",
            )
            command.add_argument("--force", action="store_true", help="re-render existing outputs")

    commands.add_parser("capabilities", help="list backend and policy capabilities")
    mcp_parser = commands.add_parser("mcp", help="run a local stdio MCP server")
    mcp_parser.add_argument("--config", type=Path, default=Path("project-her.json"))
    mcp_parser.add_argument(
        "--allow-render",
        action="store_true",
        help="enable the render tool when mcp.allowRender is also true in the project",
    )
    args = parser.parse_args(argv)

    try:
        if args.command == "init":
            paths = scaffold_project(args.directory)
            _print({"created": [str(path) for path in paths]})
            return 0
        if args.command == "capabilities":
            _print(project_her_capabilities())
            return 0
        if args.command == "mcp":
            from .project_her_mcp import run_stdio
            return run_stdio(args.config, allow_render=args.allow_render)

        harness = ProjectHerHarness.load(args.config)
        if args.command == "validate":
            problems = harness.validate()
            _print({"valid": not problems, "problems": problems})
            return 0 if not problems else 2
        if args.command == "plan":
            _print(harness.plan())
            return 0
        if args.command == "render":
            if not args.confirm:
                print("project-her: render requires --confirm", file=sys.stderr)
                return 2
            result = harness.render(force=args.force)
            _print(result)
            return 1 if result["status"] == "failed" else 0
    except (ProjectHerError, OSError) as exc:
        print(f"project-her: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
