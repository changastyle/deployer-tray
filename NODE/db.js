// Capa de acceso a SQLite (port de UTILS/ghrepo/db.py).
// Una sola conexion por proceso; WAL permite lecturas/escrituras
// concurrentes si convive con el servicio Python (misma DB).
import { DatabaseSync } from 'node:sqlite';
import fs from 'node:fs';
import path from 'node:path';

import * as config from './config.js';

export function utcToLocal(ts) {
  // 'YYYY-MM-DD HH:MM:SS' guardado en UTC (datetime('now')) -> hora local
  const m = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})$/.exec(ts || '');
  if (!m) return ts;
  const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]));
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ` +
         `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

let _db = null;

export function db() {
  // Conexion unica lazy (equivalente al context-manager `with DB()`).
  if (_db) return _db;
  fs.mkdirSync(config.DB_DIR, { recursive: true });
  const conn = new DatabaseSync(config.DB_PATH);
  conn.exec(fs.readFileSync(config.DB_SCHEMA, 'utf-8'));
  _migrate(conn);
  _db = conn;
  return conn;
}

function _migrate(conn) {
  // ALTERs idempotentes para DBs creadas con schemas viejos.
  const cols = new Set(
    conn.prepare('PRAGMA table_info(repos)').all().map((r) => r.name));
  const add = (name, ddl) => {
    if (!cols.has(name)) conn.exec(ddl);
  };
  add('download_dir', 'ALTER TABLE repos ADD COLUMN download_dir TEXT');
  add('last_seen_clone', 'ALTER TABLE repos ADD COLUMN last_seen_clone TEXT');
  add('clone_requested',
      'ALTER TABLE repos ADD COLUMN clone_requested INTEGER NOT NULL DEFAULT 0');
  add('cancel_requested',
      'ALTER TABLE repos ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0');
}

// ---------- repos ----------

export function upsertRepo(r) {
  db().prepare(
    `INSERT INTO repos (id, name, full_name, private, html_url, pushed_at, updated_at)
     VALUES (?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(id) DO UPDATE SET
         name=excluded.name, full_name=excluded.full_name,
         private=excluded.private, html_url=excluded.html_url,
         pushed_at=excluded.pushed_at, updated_at=excluded.updated_at`)
    .run(r.id, r.name, r.full_name, r.private ? 1 : 0,
         r.html_url, r.pushed_at ?? null, r.updated_at ?? null);
}

export function listRepos(followedOnly = false, limit = 0) {
  let sql = 'SELECT * FROM repos';
  if (followedOnly) sql += ' WHERE followed=1';
  sql += ' ORDER BY pushed_at DESC';
  if (limit) sql += ` LIMIT ${Math.trunc(limit)}`;
  return db().prepare(sql).all();
}

export function setFollowed(fullName, followed) {
  db().prepare('UPDATE repos SET followed=? WHERE full_name=?')
    .run(followed ? 1 : 0, fullName);
}

export function followedIds() {
  return new Set(
    db().prepare('SELECT id FROM repos WHERE followed=1').all()
      .map((r) => r.id));
}

export function markPushedSeen(repoId, pushedAt) {
  db().prepare('UPDATE repos SET last_seen_pushed=? WHERE id=?')
    .run(pushedAt, repoId);
}

export function markReleaseSeen(repoId, tag) {
  db().prepare('UPDATE repos SET last_seen_release=? WHERE id=?')
    .run(tag, repoId);
}

export function markCloneSeen(repoId, pushedAt) {
  db().prepare('UPDATE repos SET last_seen_clone=? WHERE id=?')
    .run(pushedAt, repoId);
}

// ---------- downloads ----------

export function addDownload(repoId, kind, ref,
                            { dest = null, status = 'ok', detail = null } = {}) {
  db().prepare(
    `INSERT INTO downloads (repo_id, kind, ref, dest, status, detail)
     VALUES (?, ?, ?, ?, ?, ?)`)
    .run(repoId, kind, ref, dest, status, detail);
}

export function lastDownloadsMap() {
  const out = {};
  for (const r of db().prepare(
    `SELECT repo_id, MAX(created_at) AS created_at FROM downloads
     WHERE status='ok' GROUP BY repo_id`).all()) {
    out[r.repo_id] = utcToLocal(r.created_at);
  }
  return out;
}

export function lastDownloads(limit = 10) {
  return db().prepare(
    `SELECT d.*, r.full_name FROM downloads d
     JOIN repos r ON r.id = d.repo_id
     ORDER BY d.id DESC LIMIT ?`).all(limit)
    .map((r) => ({ ...r, created_at: utcToLocal(r.created_at) }));
}

// ---------- meta (IPC UI <-> servicio) ----------

export function getMeta(key, def = null) {
  const row = db().prepare('SELECT value FROM meta WHERE key=?').get(key);
  return row ? row.value : def;
}

export function setMeta(key, value) {
  db().prepare(
    `INSERT INTO meta (key, value) VALUES (?, ?)
     ON CONFLICT(key) DO UPDATE SET value=excluded.value`)
    .run(key, String(value));
}

// ---------- settings ----------

export function getSettings() {
  let poll;
  try {
    poll = parseInt(getMeta('poll_seconds') || config.POLL_INTERVAL, 10);
  } catch {
    poll = config.POLL_INTERVAL;
  }
  if (Number.isNaN(poll)) poll = config.POLL_INTERVAL;
  return {
    user: getMeta('gh_user') || config.envCreds().user,
    token: getMeta('gh_token') || config.envCreds().pat,
    poll_seconds: Math.max(10, poll),
    download_dir: getMeta('download_dir') || config.DOWNLOADS_DIR,
    download_full_repo: getMeta('download_full_repo') === '1',
  };
}

export function saveSettings(user, token, pollSeconds,
                             downloadDir = null, downloadFullRepo = null) {
  setMeta('gh_user', (user || '').trim());
  setMeta('gh_token', (token || '').trim());
  setMeta('poll_seconds', String(pollSeconds));
  if (downloadDir !== null && downloadDir !== undefined) {
    setMeta('download_dir', String(downloadDir).trim());
  }
  if (downloadFullRepo !== null && downloadFullRepo !== undefined) {
    setMeta('download_full_repo', downloadFullRepo ? '1' : '0');
  }
}

// ---------- destino por repo ----------

export function repoDir(repo) {
  // Carpeta efectiva del repo: la suya propia o <comun>/<name>.
  const custom = repo.download_dir;
  const base = custom || getSettings().download_dir;
  return custom ? path.resolve(base) : path.join(path.resolve(base), repo.name);
}

export function setRepoDir(fullName, p) {
  db().prepare('UPDATE repos SET download_dir=? WHERE full_name=?')
    .run(p || null, fullName);
}

// ---------- clone / cancel flags ----------

export function setCloneRequested(fullName, on = true) {
  db().prepare('UPDATE repos SET clone_requested=? WHERE full_name=?')
    .run(on ? 1 : 0, fullName);
}

export function clearCloneRequested(repoId) {
  db().prepare('UPDATE repos SET clone_requested=0 WHERE id=?').run(repoId);
}

export function requestCancel(fullName, on = true) {
  db().prepare('UPDATE repos SET cancel_requested=? WHERE full_name=?')
    .run(on ? 1 : 0, fullName);
}

export function isCancelRequested(repoId) {
  const row = db().prepare(
    'SELECT cancel_requested FROM repos WHERE id=?').get(repoId);
  return !!(row && row.cancel_requested);
}

export function clearCancelRequested(repoId) {
  db().prepare('UPDATE repos SET cancel_requested=0 WHERE id=?').run(repoId);
}

// ---------- progreso en vivo ----------

export function setProgress(repoId, kind, pct, detail = null) {
  db().prepare(
    `INSERT INTO progress (repo_id, kind, pct, detail)
     VALUES (?, ?, ?, ?)
     ON CONFLICT(repo_id) DO UPDATE SET
         kind=excluded.kind, pct=excluded.pct,
         detail=excluded.detail, updated_at=datetime('now')`)
    .run(repoId, kind, Math.trunc(pct), detail);
}

export function clearProgress(repoId = null) {
  if (repoId === null || repoId === undefined) {
    db().exec('DELETE FROM progress');
  } else {
    db().prepare('DELETE FROM progress WHERE repo_id=?').run(repoId);
  }
}

export function allProgress() {
  return db().prepare('SELECT * FROM progress').all();
}
