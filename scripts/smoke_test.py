"""Smoke test entry point — CD stages 3 and 5.

A thin wrapper around `pytest -m smoke` so the workflow has one command to call
and one place to write its step summary from. The assertions themselves live in
test/test_smoke.py.

Usage:
    python -m scripts.smoke_test              # all smoke checks
    python -m scripts.smoke_test --pre-deploy # skip the checks that need a running app
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_summary(title: str, passed: bool, output: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    tail = "\n".join(output.strip().splitlines()[-25:])
    with open(path, "a") as handle:
        handle.write(f"### {title}\n\n{'✅ passed' if passed else '❌ failed'}\n\n")
        handle.write(f"```\n{tail}\n```\n\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pre-deploy",
        action="store_true",
        help="run before the app is swapped: database and Ollama only",
    )
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    selection = "smoke"
    if args.pre_deploy:
        # The Streamlit checks skip themselves when nothing is listening, but being
        # explicit keeps the pre-deploy stage honest about what it verified.
        selection = "smoke and not streamlit"

    command = [
        sys.executable,
        "-m",
        "pytest",
        "-m",
        selection,
        "-p",
        "no:cacheprovider",
        "-q" if args.quiet else "-v",
    ]

    print(f"$ {' '.join(command)}")
    result = subprocess.run(command, cwd=REPO_ROOT, capture_output=True, text=True, check=False)
    output = result.stdout + result.stderr
    print(output)

    title = "Smoke test (pre-deploy)" if args.pre_deploy else "Smoke test"
    _write_summary(title, result.returncode == 0, output)
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
