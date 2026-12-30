"""Standalone local sandbox administration without an Arvex server dependency."""

import argparse
import sys

from ..errors import ArvexError
from .cli import register_commands, run


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--client", action="store_true", help="Use this directory's .arvexclient policy")
    register_commands(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args()
    try:
        run(args, client=args.client)
    except (ArvexError, OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
