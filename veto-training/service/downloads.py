"""Persistent download jobs; partial Hub files belong to the model directory."""
import json
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

from assets import identity
import page_cursor
from paging import sql_page
from store import database


DOWNLOAD_LABELS = dict(discovering="读取模型信息", downloading="下载中", paused="已暂停",
                       failed="下载失败", completed="已下载")
ACTIVE = ("discovering", "downloading")
MENU_WHERE = """NOT archived AND status NOT IN ('discovering', 'downloading')
                AND NOT (status = 'completed' AND registered)"""


def search_text(row):
    return [str(value).casefold() for value in
                       (row["id"], row["repo"], row["status"], DOWNLOAD_LABELS.get(row["status"], ""))]


class Downloads:
    def __init__(self, root, state_dir, factory):
        self.root, self.state_dir, self.factory = root, state_dir, factory
        self.store = database(root)
        self.lock = threading.RLock()
        self.worker = None
        self.current = None
        self.retiring = False
        with self.store.transaction() as db:
            migrated = db.execute("""INSERT INTO job_migrations (name) VALUES ('downloads')
                                     ON CONFLICT DO NOTHING RETURNING name""").fetchone()
            if migrated:
                path = state_dir / "downloads.json"
                if path.exists():
                    for row in json.loads(path.read_text(encoding="utf-8")):
                        if row["status"] in ACTIVE:
                            row["status"] = "paused"
                        self.insert(db, row)
            interrupted = db.execute("""SELECT payload FROM download_jobs
                                      WHERE status IN ('discovering', 'downloading') FOR UPDATE""").fetchone()
            if interrupted:
                self.update(db, dict(interrupted["payload"], status="paused"))

    @staticmethod
    def insert(db, row):
        db.execute("""INSERT INTO download_jobs (payload, path_key, search_text)
                      VALUES (%s::jsonb, %s, %s)""",
                   (json.dumps(row, ensure_ascii=False), identity(Path(row["path"]).resolve()), search_text(row)))
        page_cursor.changed(db, "download_jobs")

    @staticmethod
    def update(db, row):
        db.execute("UPDATE download_jobs SET payload = %s::jsonb, search_text = %s WHERE id = %s",
                   (json.dumps(row, ensure_ascii=False), search_text(row), row["id"]))
        page_cursor.changed(db, "download_jobs")

    def active(self):
        with self.store.transaction() as db:
            row = db.execute("""SELECT payload FROM download_jobs
                                WHERE status IN ('discovering', 'downloading')""").fetchone()
            return row["payload"] if row else None

    def menu(self, params):
        with self.store.transaction() as db:
            return sql_page(db, params, source="download_jobs", key="id", search="search_text", search_array=True, order="position",
                            fields="payload", where=MENU_WHERE, project=lambda row: row["payload"])

    def start(self, payload, python, env, reserve, maximum, identifier=None):
        with self.lock:
            if self.worker:
                raise ValueError("请先暂停当前下载。")
            token = payload.get("token", "")
            if not isinstance(token, str) or len(token) > 512 or any(ord(c) < 32 for c in token):
                raise ValueError("访问令牌格式无效。")
            with self.store.transaction() as db:
                db.execute("LOCK TABLE download_jobs IN SHARE ROW EXCLUSIVE MODE")
                if db.execute("""SELECT 1 FROM download_jobs
                                 WHERE status IN ('discovering', 'downloading')""").fetchone():
                    raise ValueError("请先暂停当前下载。")
                if identifier:
                    resumed = db.execute("""SELECT payload FROM download_jobs
                                            WHERE id = %s AND status IN ('paused', 'failed')""",
                                         (identifier,)).fetchone()
                    if not resumed:
                        raise ValueError("此下载不能恢复。")
                    row = dict(resumed["payload"], status="discovering", message="")
                    self.update(db, row)
                else:
                    repo = str(payload.get("repo", "")).strip()
                    revision = str(payload.get("revisionName", "main")).strip()
                    if (not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
                            or not re.fullmatch(r"[A-Za-z0-9_./-]{1,128}", revision)):
                        raise ValueError("请输入有效的 Hugging Face 仓库和版本。")
                    if db.execute("""SELECT 1 FROM download_jobs
                                     WHERE repo = %s AND requested_revision = %s AND NOT archived""",
                                  (repo, revision)).fetchone():
                        raise ValueError("此模型已有下载记录，请从该记录继续。")
                    identifier = secrets.token_hex(8)
                    row = dict(id=identifier, repo=repo, requestedRevision=revision, status="discovering",
                               path=str(self.root / "veto-training/models/downloads" / identifier),
                               downloaded=0, total=0, message="")
                    self.insert(db, row)
                request = dict(repo=row["repo"], revision=row.get("revision", row["requestedRevision"]),
                               path=row["path"], reserveBytes=reserve, maxBytes=maximum)
                command_file = self.state_dir / (identifier + "-download.json")
                command_file.write_text(json.dumps(request), encoding="utf-8")
            env = dict(env, HF_HUB_OFFLINE="0", HF_HUB_DISABLE_XET="1", HF_HUB_DOWNLOAD_TIMEOUT="30",
                       HF_HUB_DISABLE_PROGRESS_BARS="0", OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
            if token:
                env["HF_TOKEN"] = token
            completed = threading.Event()
            self.current = (identifier, completed)
            try:
                self.maximum, self.reserve = maximum, reserve
                self.worker = self.factory([str(python), "-B", str(Path(__file__).with_name("download_worker.py")),
                                            str(command_file)], self.root, env,
                                           self.state_dir / (identifier + "-download.log"),
                                           backend=True, memory_limit=2 * 1024**3,
                                           on_line=lambda line: self.progress(identifier, completed, line))
                self.started = time.monotonic()
            except BaseException:
                self.current = None
                with self.store.transaction() as db:
                    self.update(db, dict(row, status="failed", message="无法启动模型下载。"))
                raise
            return row

    def progress(self, identifier, completed, line):
        try:
            data = json.loads(line)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        with self.lock:
            if self.current != (identifier, completed) or completed.is_set():
                return
            with self.store.transaction() as db:
                found = db.execute("SELECT payload FROM download_jobs WHERE id = %s FOR UPDATE",
                                   (identifier,)).fetchone()
                row = found["payload"]
                if row["status"] not in ACTIVE:
                    return
                for key in ("downloaded", "total"):
                    if isinstance(data.get(key), int) and data[key] >= 0:
                        row[key] = data[key]
                if isinstance(data.get("revision"), str) and re.fullmatch("[a-f0-9]{40}", data["revision"]):
                    row["revision"] = data["revision"]
                if data.get("status") in ("downloading", "failed"):
                    row["status"] = data["status"]
                if isinstance(data.get("message"), str):
                    row["message"] = data["message"][:300]
                self.update(db, row)
            # A completion frame alone does not establish successful worker exit.
            if data.get("status") == "completed":
                completed.set()

    def pause(self, identifier):
        with self.lock:
            if not self.worker or self.retiring or self.current[0] != identifier:
                raise ValueError("此下载未运行。")
            with self.store.transaction() as db:
                found = db.execute("SELECT payload FROM download_jobs WHERE id = %s FOR UPDATE",
                                   (identifier,)).fetchone()
                self.update(db, dict(found["payload"], status="paused"))
            worker = self.worker
            self.current = None
            self.retiring = True
        try:
            worker.close()
        finally:
            with self.lock:
                self.worker = None
                self.retiring = False

    def tick(self):
        with self.lock:
            if not self.worker or self.retiring:
                return
            identifier, completed = self.current
            worker = self.worker
            code = worker.poll()
            stop_message = None
            if code is None:
                with self.store.transaction() as db:
                    found = db.execute("SELECT payload FROM download_jobs WHERE id = %s", (identifier,)).fetchone()
                row = found["payload"]
                root = Path(row["path"])
                if root.exists():
                    size = 0
                    for path in root.rglob("*"):
                        try:
                            if path.is_file():
                                size += path.stat().st_size
                        except FileNotFoundError:
                            pass  # Hub may rename a completed partial file during the scan.
                    downloaded = min(row["total"], size)
                    if row["status"] in ACTIVE and downloaded != row["downloaded"]:
                        with self.store.transaction() as db:
                            self.update(db, dict(row, downloaded=downloaded))
                    if size > self.maximum + 8_000_000 or shutil.disk_usage(root).free < self.reserve:
                        stop_message = "下载达到存储上限，已停止，可稍后继续。"
            if code is None and not stop_message and time.monotonic() - self.started < 86400:
                return
            self.retiring = True
        # Closing drains the worker's final progress. Its callbacks may take this lock.
        try:
            worker.close()
        finally:
            with self.lock:
                try:
                    with self.store.transaction() as db:
                        found = db.execute("SELECT payload FROM download_jobs WHERE id = %s FOR UPDATE",
                                           (identifier,)).fetchone()
                        row = found["payload"]
                        if code == 0 and completed.is_set():
                            self.update(db, dict(row, status="completed"))
                        else:
                            self.update(db, dict(row, status="failed", message=stop_message or row.get("message")
                                                 or "下载中断，可继续下载。"))
                finally:
                    self.worker = self.current = None
                    self.retiring = False

    def pending_registration(self):
        with self.lock:
            if self.worker:
                return []
            with self.store.transaction() as db:
                rows = db.execute("""SELECT payload FROM download_jobs
                                     WHERE NOT archived AND status = 'completed' AND NOT registered
                                     ORDER BY position LIMIT 6""").fetchall()
                return [row["payload"] for row in rows]

    def mark_registered(self, identifier):
        with self.store.transaction() as db:
            db.execute("""UPDATE download_jobs SET payload = payload || '{"registered":true}'::jsonb
                          WHERE id = %s AND status = 'completed' AND NOT registered""", (identifier,))
            page_cursor.changed(db, "download_jobs")

    def remove(self, path):
        with self.lock:
            target = identity(Path(path).resolve())
            with self.store.transaction() as db:
                if self.current and db.execute("""SELECT 1 FROM download_jobs
                                                  WHERE id = %s AND path_key = %s""",
                                               (self.current[0], target)).fetchone():
                    raise ValueError("请先暂停当前下载。")
                db.execute("DELETE FROM download_jobs WHERE path_key = %s", (target,))
                page_cursor.changed(db, "download_jobs")

    def close(self):
        with self.lock:
            current = self.current
            retiring = self.retiring
        if current and not retiring:
            self.pause(current[0])
