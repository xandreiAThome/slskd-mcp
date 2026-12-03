"""`slskd-mcp`: the stdio MCP server, or `slskd-mcp setup`."""

from __future__ import annotations

import argparse
import os
import sys
from functools import partial
from pathlib import Path

import anyio

from slskd_mcp.config import default_config_path
from slskd_mcp.errors import StateTooNew
from slskd_mcp.server import build_server, create_app
from slskd_mcp.setup import run_setup, write_template

_TEMPLATE_USE_DEFAULT = object()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="slskd-mcp", description=__doc__)
    parser.add_argument(
        "--config", help="config file (default: SLSKD_MCP_CONFIG, then the platform default)"
    )
    subparsers = parser.add_subparsers(dest="command")
    setup_parser = subparsers.add_parser("setup", help="interactive setup")
    setup_parser.add_argument(
        "--template",
        nargs="?",
        const=_TEMPLATE_USE_DEFAULT,
        default=None,
        metavar="PATH",
        help="write the commented config template without prompts",
    )
    args = parser.parse_args(argv)

    if args.command == "setup":
        config_path = default_config_path(args.config)
        if args.template is not None:
            target = config_path if args.template is _TEMPLATE_USE_DEFAULT else Path(args.template)
            write_template(target)
            return 0
        is_default = args.config is None and not os.environ.get("SLSKD_MCP_CONFIG")
        return anyio.run(partial(run_setup, config_path, is_default_config=is_default))

    if sys.stdin.isatty():
        print(
            "slskd-mcp is an MCP server that talks over stdio; an MCP client starts it. "
            "Run `slskd-mcp setup` to configure it.",
            file=sys.stderr,
        )

    app = create_app(default_config_path(args.config))
    try:
        app.start()
    except StateTooNew as e:
        print(f"slskd-mcp: {e}", file=sys.stderr)
        return 1
    try:
        build_server(app).run("stdio")
    finally:
        app.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
