"""Cross-platform local setup script (no Docker required).

Steps:
1. Ensure .env exists (copied from .env.example if missing).
2. Create .venv and install Python dependencies from requirements.txt (unless --skip-install).
3. Ensure DATABASE_URL and TEST_DATABASE_URL MySQL databases exist.
4. Run Alembic migrations (`upgrade head`) on DATABASE_URL.
5. Run idempotent seed script (scripts/seed.py).
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def venv_python_path() -> Path:
    if os.name == "nt":
        return PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
    return PROJECT_ROOT / ".venv" / "bin" / "python"


def ensure_env_file() -> None:
    env_file = PROJECT_ROOT / ".env"
    example_file = PROJECT_ROOT / ".env.example"
    if not env_file.exists():
        if not example_file.exists():
            raise FileNotFoundError(f"Missing {example_file}")
        shutil.copyfile(example_file, env_file)
        print("Created .env from .env.example.")
        print("Review DATABASE_URL and TEST_DATABASE_URL in .env if your MySQL credentials differ.")
    else:
        print(".env already exists.")


def ensure_venv_and_deps(skip_install: bool) -> Path:
    venv_dir = PROJECT_ROOT / ".venv"
    py = venv_python_path()
    if not py.exists():
        print(f"Creating virtual environment at {venv_dir}...")
        subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True)
    if not skip_install:
        print("Installing Python dependencies from requirements.txt...")
        subprocess.run(
            [str(py), "-m", "pip", "install", "-r", str(PROJECT_ROOT / "requirements.txt")],
            check=True,
        )
    return py


def ensure_databases(py: Path) -> None:
    code = (
        "from backend.app.core.config import get_settings; "
        "import pymysql; "
        "from urllib.parse import unquote, urlparse; "
        "s = get_settings(); "
        "\nfor raw in (s.database_url, s.test_database_url):\n"
        "    p = urlparse(raw.replace('mysql+pymysql://', 'mysql://', 1))\n"
        "    db = unquote(p.path.lstrip('/'))\n"
        "    user = unquote(p.username or 'root')\n"
        "    password = unquote(p.password or '')\n"
        "    conn = pymysql.connect(host=p.hostname or '127.0.0.1', port=p.port or 3306, "
        "user=user, password=password, connect_timeout=5, autocommit=True)\n"
        "    with conn.cursor() as cur:\n"
        "        cur.execute(f'CREATE DATABASE IF NOT EXISTS `{db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci')\n"
        "    conn.close()\n"
        "    print(f'Database ready: {db}')\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    subprocess.run([str(py), "-c", code], cwd=PROJECT_ROOT, env=env, check=True)


def run_migrations(py: Path) -> None:
    print("Running Alembic migrations (upgrade head)...")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    subprocess.run([str(py), "-m", "alembic", "upgrade", "head"], cwd=PROJECT_ROOT, env=env, check=True)


def run_seed(py: Path) -> None:
    print("Running idempotent seed script...")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    subprocess.run([str(py), str(PROJECT_ROOT / "scripts" / "seed.py")], cwd=PROJECT_ROOT, env=env, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Set up the local ops-platform environment.")
    parser.add_argument(
        "--skip-install",
        action="store_true",
        help="Skip pip install (useful when dependencies are already installed).",
    )
    parser.add_argument(
        "--skip-db",
        action="store_true",
        help="Only prepare .env and virtual environment without connecting to MySQL.",
    )
    args = parser.parse_args()

    ensure_env_file()
    py = ensure_venv_and_deps(skip_install=args.skip_install)

    if args.skip_db:
        print("Skipping MySQL setup (--skip-db).")
        return

    ensure_databases(py)
    run_migrations(py)
    run_seed(py)
    print("\nSetup complete.")


if __name__ == "__main__":
    main()
