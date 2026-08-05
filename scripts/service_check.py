"""Pre-flight service check — CD stage 1.

Verifies the machine can host a deploy before anything is changed: Postgres up,
Ollama up with the configured model pulled, the Streamlit port either free or
already owned by our own app, and enough disk headroom for a backup.

Exits non-zero on the first hard failure so the pipeline stops before it takes a
backup or touches the schema.
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass

import psycopg
import requests

from app.agent.llm import LLMUnavailable, OllamaClient
from app.config import get_settings

MIN_FREE_GB = 5.0


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    fatal: bool = True


def check_postgres(database_url: str) -> Check:
    try:
        with psycopg.connect(database_url, connect_timeout=5) as conn:
            version = conn.execute("SHOW server_version").fetchone()[0]
        return Check("Postgres", True, f"reachable, server_version {version}")
    except psycopg.OperationalError as exc:
        # The database itself may not exist yet on a first deploy; that is the
        # migration stage's job, so only an unreachable *server* is fatal here.
        settings = get_settings()
        try:
            with psycopg.connect(settings.admin_database_url, connect_timeout=5):
                pass
            return Check(
                "Postgres",
                True,
                f"server reachable; {settings.database_name} not created yet "
                "(the migration stage will create it)",
            )
        except psycopg.OperationalError:
            return Check("Postgres", False, f"unreachable: {str(exc).strip()}")


def check_ollama() -> Check:
    client = OllamaClient()
    try:
        models = client.available_models()
    except LLMUnavailable as exc:
        return Check("Ollama", False, str(exc))

    if not client.has_model():
        return Check(
            "Ollama model",
            False,
            f"{client.model} is not pulled. Available: {', '.join(sorted(models)) or 'none'}",
        )
    return Check("Ollama", True, f"reachable at {client.host}, {client.model} present")


def _port_owner(port: int) -> str | None:
    """The command line of whatever holds the port, via lsof. None if free."""
    try:
        result = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-F", "c"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    for line in result.stdout.splitlines():
        if line.startswith("c"):
            return line[1:]
    return None


def check_port() -> Check:
    """The port must be free, or already held by our own Streamlit.

    A redeploy legitimately finds the previous release still listening —
    deploy.sh stops it. Anything else holding the port would make the deploy
    fail after the database has already been migrated, which is the worst
    moment to find out.
    """
    settings = get_settings()
    port = settings.streamlit_port
    owner = _port_owner(port)

    if owner is None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(2)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return Check("Port", True, f"{port} is in use (owner not identifiable)", False)
        return Check("Port", True, f"{port} is free")

    if "streamlit" in owner.lower() or "python" in owner.lower():
        return Check("Port", True, f"{port} held by our own {owner}; deploy.sh will stop it")

    return Check("Port", False, f"{port} is held by an unrelated process ({owner})")


def check_disk_space(path: str = ".") -> Check:
    usage = shutil.disk_usage(path)
    free_gb = usage.free / 1024**3
    ok = free_gb >= MIN_FREE_GB
    return Check(
        "Disk", ok, f"{free_gb:.1f} GB free (need {MIN_FREE_GB:.0f} GB for backups and logs)"
    )


def check_docker_container() -> Check:
    """Backups run through `docker exec <container> pg_dump`, because the host
    pg_dump is older than the server and refuses to dump it. If the container name
    is wrong, the backup silently has nothing to run in."""
    container = get_settings().postgres_container
    try:
        result = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", container],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return Check("Docker", False, f"cannot run docker: {exc}")

    if result.returncode != 0:
        return Check("Docker", False, f"container {container!r} not found")
    if result.stdout.strip() != "true":
        return Check("Docker", False, f"container {container!r} is not running")
    return Check("Docker", True, f"container {container!r} is running")


def check_streamlit_health() -> Check:
    """Informational only — before the first deploy there is nothing to answer."""
    settings = get_settings()
    try:
        response = requests.get(settings.health_url, timeout=5)
        return Check("Streamlit", True, f"health {response.status_code}", False)
    except requests.RequestException:
        return Check("Streamlit", True, "not currently running (fine before a deploy)", False)


def run_all() -> list[Check]:
    settings = get_settings()
    return [
        check_docker_container(),
        check_postgres(settings.database_url),
        check_ollama(),
        check_port(),
        check_disk_space(),
        check_streamlit_health(),
    ]


def _write_summary(checks: list[Check]) -> None:
    """Append a table to the GitHub Actions step summary when running in CI."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = ["### Pre-flight service check", "", "| Check | Result | Detail |", "|---|---|---|"]
    lines += [f"| {c.name} | {'✅' if c.ok else '❌'} | {c.detail} |" for c in checks]
    with open(path, "a") as handle:
        handle.write("\n".join(lines) + "\n\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-port", action="store_true", help="do not check the Streamlit port")
    args = parser.parse_args(argv)

    checks = [c for c in run_all() if not (args.skip_port and c.name == "Port")]

    print("Pre-flight service check")
    print("-" * 72)
    for check in checks:
        marker = "PASS" if check.ok else "FAIL"
        print(f"  [{marker}] {check.name:<12} {check.detail}")
    print("-" * 72)

    _write_summary(checks)

    failures = [c for c in checks if not c.ok and c.fatal]
    if failures:
        print(f"{len(failures)} fatal check(s) failed — aborting before any change is made.")
        return 1
    print("All pre-flight checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
