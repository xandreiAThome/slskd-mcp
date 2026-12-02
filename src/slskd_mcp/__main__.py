"""`slskd-mcp`: the stdio MCP server, or `slskd-mcp setup`."""

from __future__ import annotations

import argparse
import sys

from slskd_mcp.config import default_config_path
from slskd_mcp.errors import StateTooNew
from slskd_mcp.server import build_server, create_app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="slskd-mcp", description=__doc__)
    parser.add_argument(
        "--config", help="config file (default: SLSKD_MCP_CONFIG, then the platform default)"
    )
    parser.add_argument("command", nargs="?", choices=["setup"], help="interactive setup")
    args = parser.parse_args(argv)

    if args.command == "setup":
        print("`slskd-mcp setup` isn't available yet; write the config by hand.", file=sys.stderr)
        return 2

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
