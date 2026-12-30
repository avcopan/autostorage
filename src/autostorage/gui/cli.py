"""The `autostorage` command."""

import argparse
import os
from collections.abc import Sequence
from pathlib import Path

from .database import DB_ENV

APP = Path(__file__).with_name("app.py")
TEAL = {"theme.light.primaryColor": "#0f766e", "theme.dark.primaryColor": "#2bb3a3"}


def main(argv: Sequence[str] | None = None) -> None:
    """Run the `autostorage` command."""
    parser = argparse.ArgumentParser(prog="autostorage")
    commands = parser.add_subparsers(dest="command", required=True)
    view = commands.add_parser("view", help="Browse a database in the browser.")
    view.add_argument("path", type=Path, help="Path to the SQLite database file.")
    view.add_argument("--port", type=int, default=8501)
    view.add_argument("--no-browser", action="store_true", help="Don't open a browser.")
    args = parser.parse_args(argv)

    try:
        import streamlit as st  # noqa: PLC0415  (only with the `gui` extra)
    except ModuleNotFoundError as err:
        if err.name != "streamlit":
            raise
        parser.exit(
            1, "autostorage view needs the `gui` extra: install autostorage[gui]\n"
        )
    if not args.path.is_file():
        parser.error(f"no database file at {args.path}")
    os.environ[DB_ENV] = str(args.path.resolve())
    st.App(APP).run(
        config={
            "server.port": args.port,
            "server.address": "127.0.0.1",  # forward the port to view it over SSH
            "server.headless": args.no_browser,
            "client.toolbarMode": "viewer",  # no Deploy button
            **TEAL,
        }
    )
