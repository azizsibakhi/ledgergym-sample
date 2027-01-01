"""Start the ERP, load the company once, and hand out fresh copies of it.

`docker compose` runs Odoo and Postgres. The loaded company is kept as a
Postgres template database, so a fresh copy takes a second or two.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .odoo import Odoo, OdooConfig

PKG = Path(__file__).resolve().parent
URL = os.environ.get("LEDGERGYM_ODOO_URL", "http://localhost:8069")
BASE_DB, TEMPLATE_DB = "ledger_base", "ledger_small_s7"
ODOO_ARGS = ["--db_host=db", "--db_user=odoo", "--db_password=odoo"]
CONTAINER_SRC = "/tmp/ledgergym_src"

_COMPANY_SETUP = """
ca = env.ref('base.ca')
cad = env.ref('base.CAD')
cad.active = True
env.company.write({'country_id': ca.id, 'state_id': env.ref('base.state_ca_on').id,
                   'currency_id': cad.id})
env.cr.commit()
print('LEDGER_OK', env.company.country_id.code, env.company.currency_id.name)
"""
_LOAD = f"""
import sys
sys.path.insert(0, {CONTAINER_SRC!r})
from ledgergym_sample.world import read_world
from ledgergym_sample.loader import load_world
load_world(env, read_world())
print('LEDGER_LOADED')
"""


def compose(*args: str, stdin: str | None = None) -> str:
    cmd = ["docker", "compose", "-f", str(PKG / "docker-compose.yml"), *args]
    res = subprocess.run(cmd, input=stdin, text=True, capture_output=True)
    if res.returncode != 0:
        raise RuntimeError(f"command failed: {' '.join(cmd)}\n{res.stderr[-2000:]}")
    return res.stdout


def psql(sql: str) -> str:
    return compose("exec", "-T", "db", "psql", "-U", "odoo", "-d", "postgres",
                   "-v", "ON_ERROR_STOP=1", "-q", "-t", "-A", "-c", sql)


def _wait_for_postgres(timeout: float = 90) -> None:
    # Ask over TCP: on first boot the image runs a temporary socket-only server.
    deadline = time.time() + timeout
    while True:
        try:
            compose("exec", "-T", "db", "pg_isready", "-h", "127.0.0.1", "-U", "odoo")
            return
        except RuntimeError:
            if time.time() > deadline:
                raise
            time.sleep(2)


def _odoo_shell(db: str, script: str, expect: str) -> None:
    out = compose("exec", "-T", "odoo", "odoo", "shell", *ODOO_ARGS, "-d", db,
                  "--log-level=warn", "--no-http", stdin=script)
    if expect not in out:
        sys.exit(f"Odoo setup failed:\n{out[-3000:]}")


def _install(*modules: str) -> None:
    compose("exec", "-T", "odoo", "odoo", *ODOO_ARGS, "-d", BASE_DB, "--without-demo=all",
            "--stop-after-init", "--log-level=warn", "-i", ",".join(modules))


def _disconnect(name: str) -> None:
    """Postgres can't copy or rename a database that has open connections, and
    Odoo keeps idle ones."""
    psql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
         f"WHERE datname = '{name}' AND pid <> pg_backend_pid();")


def copy_db(source: str, target: str) -> None:
    drop_db(target)
    _disconnect(source)
    psql(f'CREATE DATABASE "{target}" TEMPLATE "{source}";')


def drop_db(name: str) -> None:
    psql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE);')


def fresh_company(target: str) -> Odoo:
    """A new copy of the company, untouched since 30 November 2026."""
    copy_db(TEMPLATE_DB, target)
    return connect(target)


def connect(db: str) -> Odoo:
    return Odoo(OdooConfig(url=URL, db=db))


def is_ready() -> bool:
    try:
        return psql(f"SELECT 1 FROM pg_database WHERE datname = '{TEMPLATE_DB}';").strip() == "1"
    except RuntimeError:
        return False


def setup(log=print) -> None:
    """Start the ERP and load the company. Safe to run again."""
    if is_ready():
        log("Already set up.")
        return
    log("Starting Odoo and Postgres...")
    compose("up", "-d")
    _wait_for_postgres()
    log("Installing the accounting, purchasing and inventory apps (about 2 minutes)...")
    drop_db(BASE_DB)
    _install("base")
    _odoo_shell(BASE_DB, _COMPANY_SETUP, "LEDGER_OK CA CAD")
    # Installed after the country is set, accounting picks the Canadian chart of accounts.
    _install("purchase", "stock", "account")
    log("Loading six months of company history (about 1 minute)...")
    loading = f"{TEMPLATE_DB}_loading"
    copy_db(BASE_DB, loading)
    compose("exec", "-T", "-u", "root", "odoo", "rm", "-rf", CONTAINER_SRC)
    with tempfile.TemporaryDirectory() as tmp:
        os.chmod(tmp, 0o755)  # the container's odoo user must be able to read it
        pkg = Path(tmp) / "ledgergym_sample"
        (pkg / "data").mkdir(parents=True)
        for name in ("world.py", "loader.py", "data/world.json"):
            shutil.copy(PKG / name, pkg / name)
        (pkg / "__init__.py").touch()
        compose("cp", tmp, f"odoo:{CONTAINER_SRC}")
    _odoo_shell(loading, _LOAD, "LEDGER_LOADED")
    _disconnect(loading)
    psql(f'ALTER DATABASE "{loading}" RENAME TO "{TEMPLATE_DB}";')
    compose("restart", "odoo")  # the web server must not serve stale caches
    connect(TEMPLATE_DB)
    # Odoo's scheduler reconnects to every database it knows, which could block a
    # copy at the wrong moment. Nobody needs to log in to the template, so lock it.
    psql(f'ALTER DATABASE "{TEMPLATE_DB}" WITH ALLOW_CONNECTIONS false;')
    log("Ready.")
