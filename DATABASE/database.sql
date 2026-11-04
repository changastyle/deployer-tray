-- Schema de DEPLOYER (SQLite)
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS repos (
    id                INTEGER PRIMARY KEY,          -- id de GitHub
    name              TEXT NOT NULL,
    full_name         TEXT NOT NULL UNIQUE,          -- owner/name
    private           INTEGER NOT NULL DEFAULT 0,
    html_url          TEXT,
    pushed_at         TEXT,
    updated_at        TEXT,
    followed          INTEGER NOT NULL DEFAULT 0,    -- 1 = "estrella" local
    download_dir      TEXT,                          -- destino propio (NULL = carpeta comun)
    clone_requested   INTEGER NOT NULL DEFAULT 0,    -- la UI pidio clonar este repo
    last_seen_pushed  TEXT,                          -- ultimo pushed_at procesado (imagen)
    last_seen_release TEXT,                          -- ultimo tag de release procesado
    last_seen_clone   TEXT                           -- ultimo pushed_at clonado (repo full)
);

CREATE TABLE IF NOT EXISTS downloads (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id    INTEGER NOT NULL REFERENCES repos(id),
    kind       TEXT NOT NULL,                        -- 'release' | 'image'
    ref        TEXT NOT NULL,                        -- tag / imagen
    dest       TEXT,                                 -- path local (releases)
    status     TEXT NOT NULL DEFAULT 'ok',           -- 'ok' | 'error'
    detail     TEXT,
    notified   INTEGER NOT NULL DEFAULT 0,           -- la tray ya aviso?
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS progress (
    repo_id    INTEGER PRIMARY KEY REFERENCES repos(id),
    kind       TEXT NOT NULL,                        -- 'repo' | 'image' | 'release'
    pct        INTEGER NOT NULL DEFAULT 0,
    detail     TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
