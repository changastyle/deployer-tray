// Daemon de DEPLOYER (port de UTILS/service.py).
//
// En cada ciclo:
//   1. Sincroniza la lista de repos a SQLite.
//   2. Por cada repo seguido (followed=1):
//      - si hay release nuevo -> descarga el asset (.jar preferido)
//      - si cambio pushed_at y hay package 'container' -> docker pull de GHCR
//   3. Registra cada descarga en la tabla `downloads`.
//
// Flags IPC via tabla `meta` (la web las escribe):
//   - refresh_requested=1 -> fuerza un ciclo inmediato
//   - stop_service=1      -> el servicio termina
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

import * as config from './config.js';
import * as dbm from './db.js';
import * as docker from './docker.js';
import { GitHubClient } from './github.js';

// ---------------- logging ----------------

fs.mkdirSync(config.BASE_DIR, { recursive: true });
const _logStream = fs.createWriteStream(config.LOG_FILE, { flags: 'a' });

function _stamp() {
  return new Date().toISOString().replace('T', ' ').slice(0, 19);
}

export const log = {
  info: (...a) => _write('INFO', a),
  warn: (...a) => _write('WARNING', a),
  error: (...a) => _write('ERROR', a),
};

function _write(level, args) {
  const line = `${_stamp()} ${level} ${args.join(' ')}`;
  _logStream.write(line + '\n');
  console.log(line);
}

// ---------------- errores ----------------

class Cancelled extends Error {
  // La UI pidio abortar la descarga/clonado (flag cancel_requested).
}

function _progCb(repoId, kind) {
  // Callback de progreso que aborta si la UI marco cancel_requested.
  return (p, d = null) => {
    if (dbm.isCancelRequested(repoId)) throw new Cancelled();
    dbm.setProgress(repoId, kind, p, d);
  };
}

// ---------------- releases ----------------

async function downloadRelease(client, repo) {
  // Si hay un release nuevo con assets, descarga el mejor asset (.jar primero).
  const rel = await client.latestRelease(repo.full_name);
  if (!rel) return;
  const tag = rel.tag_name;
  if (repo.last_seen_release === tag) return;
  const asset = GitHubClient.pickAsset(rel);
  if (!asset) {
    log.info(`${repo.name}: release ${tag} sin assets, se marca visto`);
    dbm.markReleaseSeen(repo.id, tag);
    return;
  }
  try {
    const dest = await client.downloadAsset(asset, dbm.repoDir(repo),
                                            _progCb(repo.id, 'release'));
    dbm.addDownload(repo.id, 'release', `${tag}/${asset.name}`,
                    { dest: String(dest), status: 'ok' });
    log.info(`${repo.name}: release ${tag} -> ${dest}`);
  } catch (e) {
    if (e instanceof Cancelled) {
      dbm.addDownload(repo.id, 'release', tag,
                      { status: 'cancel', detail: 'abortado por el usuario' });
      log.info(`${repo.name}: release ${tag} cancelado`);
    } else {
      dbm.addDownload(repo.id, 'release', tag,
                      { status: 'error', detail: String(e) });
      log.error(`${repo.name}: error bajando release ${tag}: ${e}`);
    }
    dbm.clearProgress(repo.id);
    dbm.clearCancelRequested(repo.id);
    return;
  }
  dbm.markReleaseSeen(repo.id, tag);
  dbm.clearProgress(repo.id);
  dbm.clearCancelRequested(repo.id);
}

// ---------- container packages (GHCR) ----------

function pkgsForRepo(pkgs, repo) {
  // Packages del repo: match por repository link; fallback por nombre.
  const full = repo.full_name.toLowerCase();
  const name = repo.name.toLowerCase();
  const linked = pkgs.filter(
    (p) => (p.repository?.full_name || '').toLowerCase() === full);
  if (linked.length) return linked;
  return pkgs.filter((p) => (p.name || '').toLowerCase() === name);
}

// ---------------- clone / pull del repo ----------------

export async function syncRepoClone(client, repo, settings, force = false) {
  // Si settings.download_full_repo (o force, pedido desde la UI) y hay
  // push nuevo: git clone/pull (o tarball si no hay git) en la carpeta.
  // Un clone .git ya presente en disco tambien se mantiene al dia aunque
  // download_full_repo este off (el relanzado compose --build lo usa).
  if (!force && !settings.download_full_repo
      && !fs.existsSync(path.join(dbm.repoDir(repo), '.git'))) return;
  if (!force && repo.pushed_at === repo.last_seen_clone) return;
  const dest = dbm.repoDir(repo);
  const url = repo.html_url || `https://github.com/${repo.full_name}`;
  const token = settings.token;
  const cb = _progCb(repo.id, 'repo');
  let status, ref, detail = '';
  try {
    if (fs.existsSync(path.join(dest, '.git'))) {
      const [ok, d2] = await _git(['-C', dest, 'pull', '--ff-only',
                                   '--progress'], token, cb);
      status = ok ? 'ok' : 'error';
      ref = `pull ${url}`;
      detail = d2;
    } else if (fs.existsSync(dest) && fs.readdirSync(dest).length) {
      log.info(`${repo.name}: ${dest} existe (no-git), skip clone`);
      dbm.markCloneSeen(repo.id, repo.pushed_at);
      dbm.clearCancelRequested(repo.id);
      return;
    } else if (_hasGit()) {
      const [ok, d2] = await _git(['clone', '--progress', url, dest],
                                  token, cb);
      status = ok ? 'ok' : 'error';
      ref = `clone ${url}`;
      detail = d2;
    } else {
      const out = await client.downloadZipball(repo.full_name,
                                               path.dirname(dest), cb);
      status = 'ok';
      ref = `tarball ${url}`;
      detail = String(out);
    }
    dbm.addDownload(repo.id, 'repo', ref,
                    { dest: String(dest), status, detail });
    log.info(`${repo.name}: repo ${ref} -> ${dest}`);
  } catch (e) {
    if (e instanceof Cancelled) {
      dbm.addDownload(repo.id, 'repo', url, { status: 'cancel' });
      log.info(`${repo.name}: ${url} cancelado por el usuario`);
    } else {
      dbm.addDownload(repo.id, 'repo', url,
                      { status: 'error', detail: String(e) });
      log.error(`${repo.name}: error clonando ${url}: ${e}`);
    }
    dbm.clearProgress(repo.id);
    dbm.clearCancelRequested(repo.id);
    return;
  }
  dbm.markCloneSeen(repo.id, repo.pushed_at);
  dbm.clearProgress(repo.id);
  dbm.clearCancelRequested(repo.id);
}

function _hasGit() {
  return spawnSync('git', ['--version'], { encoding: 'utf-8' }).status === 0;
}

async function _git(args, token, onProgress = null) {
  // git con auth por header (sin token en la URL/remote).
  // onProgress(pct, linea) parsea los '... N%' que git emite por stderr
  // (separados por \r; timeout 600s; kill si se cancela).
  const b64 = Buffer.from(`x-access-token:${token}`).toString('base64');
  const cmd = ['git', '-c',
               `http.extraHeader=Authorization: Basic ${b64}`, ...args];
  const proc = spawn(cmd[0], cmd.slice(1));
  let last = '';
  const handleLine = (line) => {
    const t = String(line).trim();
    if (!t) return;
    last = t;
    if (onProgress) {
      const m = /(\d+)%/.exec(t);
      if (m) onProgress(parseInt(m[1], 10), t);
    }
  };
  const pump = (stream) => {
    let buf = '';
    stream.on('data', (d) => {
      buf += d;
      const parts = buf.split(/[\r\n]+/);
      buf = parts.pop();
      parts.forEach(handleLine);
    });
    stream.on('end', () => { if (buf.trim()) handleLine(buf); });
  };
  pump(proc.stdout);
  pump(proc.stderr);
  const timer = setTimeout(() => proc.kill(), 600000);
  try {
    const code = await new Promise((res) => proc.on('close', res));
    return [code === 0, last];
  } catch (e) {
    proc.kill();
    await new Promise((res) => proc.on('close', res));
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

// ---------------- pull de imagen GHCR ----------------

async function pullPackage(client, repo, pkgs, env) {
  // Si el repo tiene package container en GHCR y hubo push -> docker pull.
  if (repo.pushed_at === repo.last_seen_pushed) return;
  const owner = repo.full_name.split('/')[0];
  const mine = pkgsForRepo(pkgs, repo);
  if (!mine.length) {
    log.info(`${repo.name}: push nuevo pero sin package container, skip`);
    dbm.markPushedSeen(repo.id, repo.pushed_at);
    return;
  }
  for (const pkg of mine) {
    const tag = await client.latestPackageTag(owner, pkg.name);
    const image = `${config.REGISTRY}/${owner}/${pkg.name}:${tag}`;
    const cb = _progCb(repo.id, 'image');
    try {
      const [ok, detail] = await docker.pull(image, env, cb);
      dbm.addDownload(repo.id, 'image', image,
                      { status: ok ? 'ok' : 'error',
                        detail: String(detail) });
      log.info(`${repo.name}: pull ${image} -> `
               + `${ok ? 'ok' : 'error'} (${String(detail).slice(0, 120)})`);
      if (ok) {
        try {
          const relaunched = docker.relaunch(image, env);
          if (relaunched.length) {
            log.info(`${repo.name}: relanzados ${relaunched.join(', ')}`);
          }
        } catch (e) {
          log.error(`${repo.name}: fallo relanzando ${image}: ${e}`);
        }
      }
    } catch (e) {
      if (e instanceof Cancelled) {
        dbm.addDownload(repo.id, 'image', image, { status: 'cancel' });
        log.info(`${repo.name}: pull ${image} cancelado`);
        dbm.clearProgress(repo.id);
        dbm.clearCancelRequested(repo.id);
        return; // sin mark_pushed_seen: reintenta en el proximo ciclo
      }
      throw e;
    }
    dbm.clearProgress(repo.id);
  }
  dbm.markPushedSeen(repo.id, repo.pushed_at);
}

// ---------------- ciclo ----------------

async function runCycle(env) {
  const settings = dbm.getSettings();  // hot-reload por ciclo
  const client = new GitHubClient(settings.token);

  // 1) sync repos
  const repos = await client.listRepos();
  for (const r of repos) dbm.upsertRepo(r);
  dbm.setMeta('last_sync_at', _stamp());
  log.info(`sync: ${repos.length} repos`);

  // 2) login docker una sola vez si hay algo que procesar
  const followed = dbm.listRepos(true);
  const pendingPush = followed.filter(
    (r) => r.pushed_at !== r.last_seen_pushed);
  let envReady = false;
  let pkgs = [];
  if (pendingPush.length) {
    pkgs = await client.listContainerPackages();
    const [ok, detail] = docker.login(config.REGISTRY, settings.user,
                                      settings.token, env);
    envReady = ok;
    if (!ok) log.error(`docker login fallo: ${detail}`);
  }

  // 3) por cada repo seguido: release nuevo y/o imagen nueva
  for (const repo of followed) {
    try {
      await downloadRelease(client, repo);
      await syncRepoClone(client, repo, settings);
      if (envReady) {
        await pullPackage(client, repo, pkgs, env);
      } else if (repo.pushed_at !== repo.last_seen_pushed) {
        dbm.markPushedSeen(repo.id, repo.pushed_at);
      }
    } catch (e) {  // un repo no frena al resto
      log.error(`${repo.name}: error procesando: ${e}`);
    }
  }
}

function _sleep(s) {
  return new Promise((res) => setTimeout(res, s * 1000));
}

async function waitTick() {
  // Espera hasta el proximo ciclo. true = ciclo ya (flag o fin de espera).
  const poll = dbm.getSettings().poll_seconds;
  const ticks = Math.max(1, Math.floor(poll / config.TICK_SECONDS));
  for (let i = 0; i < ticks; i++) {
    await _sleep(config.TICK_SECONDS);
    if (dbm.getMeta('stop_service') === '1') return false;
    if (dbm.getMeta('refresh_requested') === '1') {
      dbm.setMeta('refresh_requested', '0');
      return true;
    }
  }
  return true;
}

// ---------------- main ----------------

export async function serviceMain() {
  const once = process.argv.includes('--once');
  const env = docker.dockerEnv();
  dbm.setMeta('stop_service', '0');
  dbm.clearProgress();  // limpiar restos de una corrida anterior
  log.info(`servicio iniciado (intervalo `
           + `${dbm.getSettings().poll_seconds}s) pid=${process.pid}`);
  while (true) {
    try {
      await runCycle(env);
    } catch (e) {  // el daemon no debe morir
      log.error(`ciclo fallo: ${e && e.stack ? e.stack : e}`);
    }
    if (once) break;
    if (!(await waitTick())) {
      log.info('stop_service=1 -> saliendo');
      break;
    }
  }
}
