"""Trainer PostgreSQL connections, isolated from the core application's tables."""
import atexit
import hashlib
import os
import threading
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout
import yaml


def connection_info(root):
    override = os.environ.get("VETO_TRAINER_DSN")
    if override:
        return override
    path = Path(root) / "veto-core/src/main/resources/application.yml"
    if not path.is_file():
        raise ValueError("请设置 VETO_TRAINER_DSN 连接训练服务的 PostgreSQL 数据库。")
    source = yaml.safe_load(path.read_text(encoding="utf-8"))["spring"]["datasource"]
    url = source["url"]
    if not url.startswith("jdbc:postgresql://"):
        raise ValueError("请通过 VETO_TRAINER_DSN 指定 PostgreSQL 数据库。")
    return make_conninfo(url.removeprefix("jdbc:"), user=source["username"], password=source["password"])


@lru_cache(maxsize=1)
def pool(dsn):
    connections = ConnectionPool(
        dsn, open=True, min_size=0, max_size=4, max_idle=60, timeout=6,
        kwargs=dict(row_factory=dict_row, connect_timeout=5, application_name="veto-trainer"),
        check=ConnectionPool.check_connection)
    atexit.register(connections.close)
    return connections


class Database:
    def __init__(self, root):
        identity = hashlib.sha256(os.path.normcase(str(root)).encode()).hexdigest()[:24]
        self.schema = "veto_trainer_" + identity
        self._dsn = connection_info(root)
        self._local = threading.local()
        self._ready = False

    @contextmanager
    def transaction(self):
        current = getattr(self._local, "connection", None)
        if current is not None:
            with current.transaction():
                yield current
            return
        try:
            with pool(self._dsn).connection() as conn:
                schema = sql.Identifier(self.schema)
                if not self._ready:
                    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (self.schema,))
                    conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(schema))
                conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(schema))
                if not self._ready:
                    for name in ("catalog", "dataset", "jobs", "report", "query"):
                        ddl = Path(__file__).with_name(name + "_schema.sql").read_text(encoding="utf-8")
                        conn.execute(ddl)
                self._local.connection = conn
                try:
                    yield conn
                finally:
                    self._local.connection = None
            self._ready = True
        except (psycopg.Error, PoolTimeout) as exc:
            raise ValueError("训练数据库操作失败，请检查 PostgreSQL 连接和权限。") from exc


@lru_cache(maxsize=64)
def database(root):
    return Database(Path(root).resolve())
