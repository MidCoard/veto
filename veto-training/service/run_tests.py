"""Run Trainer service tests in a database owned by this invocation."""
import os
from pathlib import Path
from secrets import token_hex
import subprocess
import sys
from tempfile import TemporaryDirectory

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from store import connection_info


SERVICE = Path(__file__).resolve().parent
ROOT = SERVICE.parents[1]


def main():
    scratch = Path(os.environ.get("VETO_TEST_TMP", ROOT / "work/tmp/trainer-postgresql-tests")).absolute()
    if scratch.resolve() != scratch:
        raise ValueError("Trainer test scratch directory must be inside the repository.")
    scratch.mkdir(parents=True, exist_ok=True)
    admin = connection_info(ROOT)
    name = "veto_trainer_test_" + token_hex(12)
    identifier = sql.Identifier(name)
    dsn = make_conninfo(admin, dbname=name, connect_timeout=5)
    with TemporaryDirectory(prefix="run-", dir=scratch) as tmp:
        env = dict(os.environ, VETO_TRAINER_DSN=dsn, VETO_TEST_TMP=tmp, TEMP=tmp, TMP=tmp, TMPDIR=tmp)
        with psycopg.connect(admin, autocommit=True, connect_timeout=5) as connection:
            connection.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(identifier))
        try:
            command = [sys.executable, "-B", "-m", "unittest", "discover", "-s", str(SERVICE)]
            return subprocess.run([*command, *sys.argv[1:]], cwd=ROOT, env=env, check=False).returncode
        finally:
            try:
                with psycopg.connect(admin, autocommit=True, connect_timeout=5) as connection:
                    connection.execute(sql.SQL("DROP DATABASE {}").format(identifier))
            except psycopg.Error:
                raise RuntimeError(f"Could not remove temporary Trainer test database {name}.") from None


if __name__ == "__main__":
    try:
        sys.exit(main())
    except psycopg.Error:
        sys.exit("Could not create the Trainer test database. Check the PostgreSQL connection and CREATEDB permission.")
