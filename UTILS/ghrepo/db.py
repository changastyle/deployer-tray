"""Capa de acceso a SQLite.

La DB es la unica via de comunicacion entre el servicio y la tray:
la tray escribe `repos.followed` y flags en `meta`; el servicio las lee
en cada ciclo. WAL permite lecturas/escrituras concurrentes.
"""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import config


def _utc_to_local(ts: str) -> str:
    """'YYYY-MM-DD HH:MM:SS' guardado en UTC (datetime('now')) -> hora local.
    Devuelve el mismo string si no se puede parsear."""
    try:
        dt = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        dt = dt.replace(tzinfo=timezone.utc).astimezone()
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return ts


class DB:
    def __init__(self, path: Path = config.DB_PATH):
        config.DB_DIR.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(config.DB_SCHEMA.read_text(encoding="utf-8"))
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        """ALTERs idempotentes para DBs creadas con schemas viejos."""
        cols = {r["name"] for r in
                self.conn.execute("PRAGMA table_info(repos)")}
        if "download_dir" not in cols:
            self.conn.execute("ALTER TABLE repos ADD COLUMN download_dir TEXT")
        if "last_seen_clone" not in cols:
            self.conn.execute("ALTER TABLE repos ADD COLUMN last_seen_clone TEXT")
        if "clone_requested" not in cols:
            self.conn.execute(
                "ALTER TABLE repos ADD COLUMN clone_requested "
                "INTEGER NOT NULL DEFAULT 0")
        if "cancel_requested" not in cols:
            self.conn.execute(
                "ALTER TABLE repos ADD COLUMN cancel_requested "
                "INTEGER NOT NULL DEFAULT 0")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---------- repos ----------

    def upsert_repo(self, r: dict) -> None:
        self.conn.execute(
            """INSERT INTO repos (id, name, full_name, private, html_url, pushed_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                   name=excluded.name, full_name=excluded.full_name,
                   private=excluded.private, html_url=excluded.html_url,
                   pushed_at=excluded.pushed_at, updated_at=excluded.updated_at""",
            (r["id"], r["name"], r["full_name"], int(r["private"]),
             r["html_url"], r.get("pushed_at"), r.get("updated_at")),
        )

    def list_repos(self, followed_only: bool = False, limit: int = 0) -> list:
        sql = "SELECT * FROM repos"
        if followed_only:
            sql += " WHERE followed=1"
        sql += " ORDER BY pushed_at DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.conn.execute(sql).fetchall()

    def set_followed(self, full_name: str, followed: bool) -> None:
        self.conn.execute("UPDATE repos SET followed=? WHERE full_name=?",
                          (int(followed), full_name))
        self.conn.commit()

    def followed_ids(self) -> set:
        rows = self.conn.execute("SELECT id FROM repos WHERE followed=1").fetchall()
        return {r["id"] for r in rows}

    def repos_to_process(self) -> list:
        """Repos seguidos donde cambio pushed_at o nunca se proceso."""
        return self.conn.execute(
            """SELECT * FROM repos WHERE followed=1 AND
               (last_seen_pushed IS NULL OR pushed_at != last_seen_pushed)"""
        ).fetchall()

    def mark_pushed_seen(self, repo_id: int, pushed_at: str) -> None:
        self.conn.execute("UPDATE repos SET last_seen_pushed=? WHERE id=?",
                          (pushed_at, repo_id))
        self.conn.commit()

    def unseen_release(self, repo: sqlite3.Row, tag: str) -> bool:
        return repo["last_seen_release"] != tag

    def mark_release_seen(self, repo_id: int, tag: str) -> None:
        self.conn.execute("UPDATE repos SET last_seen_release=? WHERE id=?",
                          (tag, repo_id))
        self.conn.commit()

    # ---------- downloads ----------

    def add_download(self, repo_id: int, kind: str, ref: str,
                     dest: str = None, status: str = "ok", detail: str = None) -> None:
        self.conn.execute(
            """INSERT INTO downloads (repo_id, kind, ref, dest, status, detail)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (repo_id, kind, ref, dest, status, detail),
        )
        self.conn.commit()

    def unnotified(self) -> list:
        rows = self.conn.execute(
            """SELECT d.*, r.full_name FROM downloads d
               JOIN repos r ON r.id = d.repo_id
               WHERE d.notified=0 ORDER BY d.id"""
        ).fetchall()
        return [dict(r, created_at=_utc_to_local(r["created_at"]))
                for r in rows]

    def mark_notified(self, ids: list) -> None:
        self.conn.executemany("UPDATE downloads SET notified=1 WHERE id=?",
                              [(i,) for i in ids])
        self.conn.commit()

    def last_downloads_map(self) -> dict:
        """repo_id -> created_at de la ultima descarga 'ok' de ese repo
        (convertido a hora local; se guarda en UTC)."""
        return {r["repo_id"]: _utc_to_local(r["created_at"])
                for r in self.conn.execute(
            "SELECT repo_id, MAX(created_at) AS created_at FROM downloads "
            "WHERE status='ok' GROUP BY repo_id")}

    def last_downloads(self, limit: int = 10) -> list:
        rows = self.conn.execute(
            """SELECT d.*, r.full_name FROM downloads d
               JOIN repos r ON r.id = d.repo_id
               ORDER BY d.id DESC LIMIT ?""", (limit,)).fetchall()
        return [dict(r, created_at=_utc_to_local(r["created_at"]))
                for r in rows]

    # ---------- meta (IPC tray <-> servicio) ----------

    def get_meta(self, key: str, default=None):
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)))
        self.conn.commit()

    # ---------- settings (editables desde la tray) ----------

    def get_settings(self) -> dict:
        """Config efectiva: valores de `meta` si existen; si no, config.py.
        Un valor vacio en meta equivale a 'usar default'."""
        try:
            poll = int(self.get_meta("poll_seconds") or config.POLL_INTERVAL)
        except (TypeError, ValueError):
            poll = config.POLL_INTERVAL
        return {
            "user": self.get_meta("gh_user") or config.USER,
            "token": self.get_meta("gh_token") or config.TOKEN,
            "poll_seconds": max(10, poll),
            "download_dir": self.get_meta("download_dir") or str(config.DOWNLOADS_DIR),
            "download_full_repo": self.get_meta("download_full_repo") == "1",
        }

    def save_settings(self, user: str, token: str, poll_seconds,
                      download_dir: str = None,
                      download_full_repo: bool = None) -> None:
        self.set_meta("gh_user", (user or "").strip())
        self.set_meta("gh_token", (token or "").strip())
        self.set_meta("poll_seconds", str(poll_seconds))
        if download_dir is not None:
            self.set_meta("download_dir", download_dir.strip())
        if download_full_repo is not None:
            self.set_meta("download_full_repo", "1" if download_full_repo else "0")

    # ---------- destino por repo ----------

    def repo_dir(self, repo) -> Path:
        """Carpeta efectiva del repo: la suya propia o <comun>/<name>."""
        custom = repo["download_dir"] if "download_dir" in repo.keys() else None
        base = Path(custom) if custom else Path(self.get_settings()["download_dir"])
        return base if custom else base / repo["name"]

    def set_repo_dir(self, full_name: str, path: str | None) -> None:
        """path=None -> vuelve a la carpeta comun."""
        self.conn.execute("UPDATE repos SET download_dir=? WHERE full_name=?",
                          (path or None, full_name))
        self.conn.commit()

    def mark_clone_seen(self, repo_id: int, pushed_at: str) -> None:
        self.conn.execute("UPDATE repos SET last_seen_clone=? WHERE id=?",
                          (pushed_at, repo_id))
        self.conn.commit()

    def set_clone_requested(self, full_name: str, on: bool = True) -> None:
        """La UI pide clonar un repo (aunque no este seguido)."""
        self.conn.execute("UPDATE repos SET clone_requested=? WHERE full_name=?",
                          (int(on), full_name))
        self.conn.commit()

    def clone_requests(self) -> list:
        return self.conn.execute(
            "SELECT * FROM repos WHERE clone_requested=1").fetchall()

    def clear_clone_requested(self, repo_id: int) -> None:
        self.conn.execute("UPDATE repos SET clone_requested=0 WHERE id=?",
                          (repo_id,))
        self.conn.commit()

    def request_cancel(self, full_name: str, on: bool = True) -> None:
        """La UI pide abortar la descarga/clonado de un repo."""
        self.conn.execute("UPDATE repos SET cancel_requested=? WHERE full_name=?",
                          (int(on), full_name))
        self.conn.commit()

    def is_cancel_requested(self, repo_id: int) -> bool:
        row = self.conn.execute(
            "SELECT cancel_requested FROM repos WHERE id=?",
            (repo_id,)).fetchone()
        return bool(row and row["cancel_requested"])

    def clear_cancel_requested(self, repo_id: int) -> None:
        self.conn.execute("UPDATE repos SET cancel_requested=0 WHERE id=?",
                          (repo_id,))
        self.conn.commit()

    # ---------- progreso en vivo (escribe el servicio, lee la tray) ----------

    def set_progress(self, repo_id: int, kind: str, pct: int,
                     detail: str = None) -> None:
        self.conn.execute(
            """INSERT INTO progress (repo_id, kind, pct, detail)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(repo_id) DO UPDATE SET
                   kind=excluded.kind, pct=excluded.pct,
                   detail=excluded.detail, updated_at=datetime('now')""",
            (repo_id, kind, int(pct), detail))
        self.conn.commit()

    def clear_progress(self, repo_id: int = None) -> None:
        if repo_id is None:
            self.conn.execute("DELETE FROM progress")
        else:
            self.conn.execute("DELETE FROM progress WHERE repo_id=?",
                              (repo_id,))
        self.conn.commit()

    def all_progress(self) -> list:
        return self.conn.execute("SELECT * FROM progress").fetchall()
