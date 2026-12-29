// Capa comun de DEPLOYER: estado y acciones compartidas por la web.
// (Port de UTILS/core.py — mismo shape de JSON que build_snapshot.)
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import * as config from './config.js';
import * as dbm from './db.js';
import * as procesos from './utils/procesos/index.js';
import * as autostart from './utils/autostart/index.js';
import * as firewall from './utils/firewall/index.js';
import * as abrir from './utils/abrir/index.js';
import * as deps from './utils/deps/index.js';

const KIND_LABEL = { repo: 'repo completo', image: 'imagen docker',
                     release: 'release' };

const DOCKER_TTL = 10;        // segundos de cache del snapshot de docker
const PENDING = {};           // clave (full_name o contenedor) -> texto en curso
const _CLONING = new Set();   // full_names con clone/update en curso

function _run(cmd, timeout = 10) {
  const r = spawnSync(cmd[0], cmd.slice(1), {
    encoding: 'utf-8', timeout: timeout * 1000,
  });
  return r.stdout || '';
}

function _spawnErr(cmd, e) {
  // ENOENT = binario ausente: mensaje legible para el popup de error.
  return e && e.code === 'ENOENT'
    ? `${cmd}: comando no encontrado (no instalado o fuera de PATH)`
    : String(e && e.message || e);
}

const _LOGS = {};       // full_name -> [{t, line}] ring buffer de salida
const _PROCS = {};      // full_name -> child process en curso (para abortar)
const _ABORT = {};      // full_name -> true si el usuario pidio parar
const _LOG_MAX = 600;

function _log(fn, line) {
  const a = _LOGS[fn] || (_LOGS[fn] = []);
  a.push({ t: Date.now() / 1000, line: String(line) });
  if (a.length > _LOG_MAX) a.splice(0, a.length - _LOG_MAX);
}

function _logChunk(fn, state, d) {
  // acumula parciales y vuelca lineas completas al log del repo
  state.buf += d;
  const i = state.buf.lastIndexOf('\n');
  if (i < 0) return;
  const list = state.buf.slice(0, i).split('\n');
  state.buf = state.buf.slice(i + 1);
  for (const l of list) _log(fn, l);
}

export function repoLog(fn, since = 0) {
  // lineas del log del repo desde el indice `since` (polling incremental)
  const a = _LOGS[fn] || [];
  return { lines: a.slice(since), next: a.length,
           active: !!PENDING[fn] || !!_PROCS[fn] };
}

export async function contLogs(name, since = '') {
  // stdout+stderr del contenedor via docker logs; `since` = ts (RFC3339Nano
  // que ya traen las lineas con --timestamps) para polling incremental.
  const args = ['logs', '--timestamps'];
  if (since) args.push('--since', since);
  else args.push('--tail', '300');
  args.push(name);
  const r = await runAsync('docker', args, { timeout: 20 });
  if (r.code !== 0) {
    return { lines: [], next: since, active: false,
             err: r.stderr || r.stdout || 'docker logs fallo' };
  }
  // stdout y stderr llegan por separado: intercalar por el ts de cada linea
  const all = [...r.stdout.split('\n'), ...r.stderr.split('\n')]
    .map((l) => l.trimEnd()).filter(Boolean)
    .sort();
  const lines = all.filter((l) => {
    const ts = l.slice(0, l.indexOf(' '));
    return !since || ts > since;
  });
  const last = lines[lines.length - 1];
  return { lines, next: last ? last.slice(0, last.indexOf(' ')) : since,
           active: true };
}

function runAsync(cmd, args, { cwd = null, timeout = 0, tag = null } = {}) {
  // spawn -> Promise<{code, stdout, stderr}> (para ops largas: compose up)
  // tag: vuelca stdout+stderr al log del repo en vivo y permite abortarlo
  return new Promise((resolve) => {
    const p = spawn(cmd, args, { cwd: cwd || undefined });
    let out = '', err = '';
    const st = { buf: '' };
    if (tag) { _PROCS[tag] = p; _log(tag, `$ ${cmd} ${args.join(' ')}`); }
    p.stdout.on('data', (d) => { out += d; if (tag) _logChunk(tag, st, d); });
    p.stderr.on('data', (d) => { err += d; if (tag) _logChunk(tag, st, d); });
    const to = timeout && setTimeout(() => p.kill(), timeout * 1000);
    const done = (r) => {
      if (to) clearTimeout(to);
      if (tag) {
        if (st.buf) _log(tag, st.buf);
        delete _PROCS[tag];
      }
      resolve(r);
    };
    p.on('error', (e) => done({ code: -1, stdout: out,
      stderr: err || _spawnErr(cmd, e) }));
    p.on('close', (code) => done({ code, stdout: out, stderr: err }));
  });
}

export function abortPlay(fullName) {
  // Para una operacion en curso (play/stop): mata el proceso actual; play()
  // lo detecta por _ABORT y hace la limpieza de lo que haya quedado a medias.
  _ABORT[fullName] = true;
  const p = _PROCS[fullName];
  if (p) {
    _log(fullName, '[deployer] cancelando operacion…');
    try { p.kill('SIGKILL'); } catch { /* noop */ }
  }
}

// ---------------- formato ----------------

export function fmtPortsList(s) {
  const out = [];
  for (const part of s.split(',')) {
    const t = part.trim();
    const m = t.includes('->') ? /:(\d+)->\d+/.exec(t)
                               : /^(\d+)\//.exec(t);
    if (m && !out.includes(m[1])) out.push(m[1]);
  }
  return out;
}

export function portBinds(s) {
  // Clasifica cada puerto del host por bind IP: pub | local | int.
  const rank = { pub: 2, local: 1, int: 0 };
  const out = {};
  for (const part of s.split(',')) {
    const t = part.trim();
    if (t.includes('->')) {
      const host = t.split('->')[0];
      const m = /:(\d+)$/.exec(host);
      if (!m) continue;
      const ip = host.slice(0, host.lastIndexOf(':'))
        .replace(/^\[|\]$/g, '').trim();
      const st = ip.startsWith('127.') ? 'local' : 'pub';
      const p = m[1];
      if (!(p in out) || rank[st] > rank[out[p]]) out[p] = st;
    } else {
      const m = /^(\d+)\//.exec(t);
      if (m && !(m[1] in out)) out[m[1]] = 'int';
    }
  }
  return out;
}

export function fmtPorts(s) {
  return fmtPortsList(s).join(' · ');
}

export function startedAgo(status) {
  const s = status || '';
  if (!s.toLowerCase().startsWith('up')) return '';
  let ago = s.slice(3).trim();
  if (ago.toLowerCase().includes('less than')) return 'hace <1 s';
  ago = ago.replace(/about an hour/i, '1 hours')
    .replace(/about/i, '~')
    .replace(/seconds?/g, 's').replace(/minutes?/g, 'min')
    .replace(/hours?/g, 'h').replace(/days?/g, 'd')
    .replace(/weeks?/g, 'sem').replace(/months?/g, 'mes');
  return `hace ${ago.trim()}`;
}

export function dirMtime(p) {
  try {
    const d = fs.statSync(p).mtime;
    const f = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${f(d.getMonth() + 1)}-${f(d.getDate())} ` +
           `${f(d.getHours())}:${f(d.getMinutes())}:${f(d.getSeconds())}`;
  } catch {
    return null;
  }
}

const _SZ_UNIT = { B: 1, KB: 1e3, MB: 1e6, GB: 1e9, TB: 1e12 };

function _sizeBytes(s) {
  const m = /^([\d.]+)\s*([KMGT]?i?B|kB)/i.exec((s || '').trim());
  if (!m) return 0;
  const u = m[2].toUpperCase().replace('IB', 'B');
  return Math.trunc(parseFloat(m[1]) * (_SZ_UNIT[u] || 1));
}

function _fmtSizeTotal(b) {
  if (b >= 1e9) return `${(b / 1e9).toFixed(1)}`.replace(/\.0$/, '') + 'GB';
  if (b >= 1e6) return `${Math.trunc(b / 1e6)}MB`;
  if (b >= 1e3) return `${Math.trunc(b / 1e3)}kB`;
  return `${b}B`;
}

function _upSecs(st) {
  const s = (st || '').toLowerCase();
  if (!s.startsWith('up')) return null;
  if (s.includes('less than')) return 0.5;
  if (s.includes('about an hour')) return 3600;
  const m = /up (?:about )?(\d+) (\w+)/.exec(s);
  if (!m) return null;
  const n = parseInt(m[1], 10), u = m[2];
  const factor = [['week', 604800], ['day', 86400], ['hour', 3600],
                  ['minute', 60], ['second', 1]]
    .find(([k]) => u.startsWith(k));
  return n * (factor ? factor[1] : 1);
}

function _agoSecs(s) {
  const t = (s || '').toLowerCase();
  if (t.includes('less than')) return 0.5;
  if (t.includes('about an hour')) return 3600;
  const m = /(\d+)\s+(\w+)s?\s+ago/.exec(t);
  if (!m) return null;
  const n = parseInt(m[1], 10), u = m[2];
  const factor = [['year', 31536000], ['month', 2592000], ['week', 604800],
                  ['day', 86400], ['hour', 3600], ['minute', 60],
                  ['second', 1]].find(([k]) => u.startsWith(k));
  return factor ? n * factor[1] : null;
}

function commonPrefix(names) {
  if (!names.length) return '';
  let p = names[0];
  for (const n of names.slice(1)) {
    while (!n.startsWith(p)) p = p.slice(0, -1);
  }
  return p.replace(/[-_.]+$/, '');
}

export function maskToken(token) {
  if (!token) return '(vacio)';
  return token.length > 15
    ? `${token.slice(0, 7)}...${token.slice(-4)}` : '***';
}

// ---------------- docker ----------------

class DockerState {
  // Cache de `docker ps -a` + `docker images` (TTL DOCKER_TTL).
  constructor() {
    this.t = 0;
    this.containers = [];
    this.images = new Set();
    this.imginfo = {};
    this.restart = {};
  }

  invalidate() { this.t = 0; }

  refresh() {
    if (Date.now() / 1000 - this.t < DOCKER_TTL) return;
    this.t = Date.now() / 1000;
    try {
      const out = _run(['docker', 'ps', '-a', '--format',
        '{{.ID}}|{{.Image}}|{{.Names}}|{{.Status}}|{{.Ports}}'], 5);
      const conts = [];
      for (const l of out.split('\n')) {
        const p = l.split('|');
        if (p.length !== 5) continue;
        const [cid, img, name, st, ports] = p.map((x) => x.trim());
        if (!cid) continue;
        const binds = portBinds(ports);
        const tail = img.split('/').pop();
        conts.push({
          id: cid, img, name, st,
          ports: fmtPorts(ports),
          ports_l: fmtPortsList(ports),
          ports_pub: Object.entries(binds)
            .filter(([, s]) => s === 'pub').map(([p2]) => p2),
          ports_local: Object.entries(binds)
            .filter(([, s]) => s === 'local').map(([p2]) => p2),
          up: st.toLowerCase().startsWith('up'),
          ago: startedAgo(st),
          tag: tail.includes(':') ? tail.split(':').slice(1).join(':')
                                  : 'latest',
          low: `${img} ${name}`.toLowerCase(),
        });
      }
      this.containers = conts;
      this.restart = {};
      try {
        const out2 = _run(['docker', 'inspect', '-f',
          '{{.Name}}|{{.HostConfig.RestartPolicy.Name}}',
          ...conts.map((c) => c.name)], 10);
        for (const l of out2.split('\n')) {
          const i = l.indexOf('|');
          if (i < 0) continue;
          this.restart[l.slice(0, i).replace(/^\//, '')] = l.slice(i + 1);
        }
      } catch { /* inspect opcional */ }
      const imgs = _run(['docker', 'images', '--format',
        '{{.ID}}|{{.Repository}}:{{.Tag}}|{{.CreatedSince}}|{{.Size}}'], 5);
      this.images = new Set();
      this.imginfo = {};
      for (const l of imgs.split('\n')) {
        const p = l.split('|');
        if (p.length !== 4) continue;
        const [iid, rt, cs, sz] = p.map((x) => x.trim());
        if (!rt) continue;
        this.imginfo[rt] = [cs, sz];
        if (iid) this.imginfo[iid] = this.imginfo[iid] || [cs, sz];
        const repo = rt.slice(0, rt.lastIndexOf(':'));
        this.images.add(repo.toLowerCase());
        if (repo !== '<none>') {
          this.imginfo[repo] = this.imginfo[repo] || [cs, sz];
        }
      }
      for (const c of this.containers) {
        [c.created, c.size] = this.imginfo[c.img] || ['—', '—'];
      }
    } catch {
      this.containers = [];
      this.images = new Set();
      this.imginfo = {};
    }
  }
}

const DOCKER = new DockerState();

function repoDirExists(d) {
  try {
    return fs.existsSync(d) && fs.readdirSync(d).length > 0;
  } catch {
    return false;
  }
}

// exes que NO cuentan como 'app corriendo' (gestores / editores)
const _OPENER_EXES = new Set([
  'xdg-open', 'gio', 'kde-open', 'kde-open5', 'exo-open', 'nautilus',
  'nemo', 'caja', 'thunar', 'dolphin', 'konqueror', 'pcmanfm',
  'pcmanfm-qt', 'krusader', 'doublecmd', 'peony', 'dde-file-manager',
  'code', 'codium', 'explorer.exe', 'explorer',
]);

function _isOpener(args) {
  try {
    return _OPENER_EXES.has(path.basename(args.split(/\s+/)[0]));
  } catch {
    return false;
  }
}

export function listProcs() {
  // [(pid, args)] — implementacion por OS en utils/procesos.
  return procesos.listar();
}

function matchRepo(repo, low) {
  // Matchea el repo contra texto libre ya en minuscula.
  const slug = repo.name.toLowerCase();
  const toks = slug.split('-').filter((t) => t.length > 3);
  return low.includes(slug) || toks.some((k) => low.includes(k));
}

function _launchSpec(d) {
  // Como correr el repo local si no hay docker ni jar:
  // npm start/dev (package.json), node <main>, python <entry>.
  // Los args llevan la ruta absoluta del dir: asi listProcs() los
  // detecta como procesos del repo (running) y stop() los mata.
  try {
    const pj = path.join(d, 'package.json');
    if (fs.existsSync(pj)) {
      const p = JSON.parse(fs.readFileSync(pj, 'utf8'));
      const sc = (p && p.scripts) || {};
      const name = sc.start ? 'start' : sc.dev ? 'dev' : '';
      if (name) {
        const npm = process.platform === 'win32' ? 'npm.cmd' : 'npm';
        return { cmd: npm, args: ['--prefix', d, 'run', name],
                 label: `npm run ${name}` };
      }
      const mains = [p.main, 'index.js', 'server.js', 'app.js',
                     'main.js'].filter(Boolean);
      const main = mains.find((f) => fs.existsSync(path.join(d, f)));
      if (main) return { cmd: process.execPath, args: [path.join(d, main)],
                         label: `node ${main}` };
    }
    if (fs.existsSync(path.join(d, '__main__.py'))) {
      return { cmd: 'python', args: [d], label: 'python __main__.py' };
    }
    for (const f of ['main.py', 'app.py', 'run.py', 'deployer.py',
                     'start.py']) {
      if (fs.existsSync(path.join(d, f))) {
        return { cmd: 'python', args: [path.join(d, f)],
                 label: `python ${f}` };
      }
    }
    if (fs.existsSync(path.join(d, 'manage.py'))) {
      return { cmd: 'python', args: [path.join(d, 'manage.py'),
               'runserver'], label: 'python manage.py runserver' };
    }
  } catch { /* noop */ }
  return null;
}

// ---------------- snapshot ----------------

function _repoItem(r, d, exists, prog, lasts, procs,
                   ufw = new Set(), ufwD = new Set()) {
  let jars = [];
  try {
    if (exists) {
      jars = fs.readdirSync(d).filter((f) => f.endsWith('.jar'));
    }
  } catch { /* sin acceso */ }
  const conts = [];
  for (const c of DOCKER.containers) {
    if (matchRepo(r, c.low)) {
      const { low, ...c2 } = c;
      c2.pend = PENDING[c.name];
      c2.ports_ufw = (c2.ports_l || []).filter((p) => ufw.has(String(p)));
      c2.ports_denied = (c2.ports_l || [])
        .filter((p) => ufwD.has(String(p)));
      conts.push(c2);
    }
  }
  const runHits = conts.filter((c) => c.up);
  const stopped = conts.filter((c) => !c.up);
  let sumSize = '', minAgo = '', minCreated = '', runState = '';
  let nPorts = 0;
  if (conts.length > 1) {
    nPorts = new Set(conts.flatMap((c) => c.ports_l)).size;
    const tot = conts.reduce((a, c) => a + _sizeBytes(c.size || ''), 0);
    sumSize = tot ? _fmtSizeTotal(tot) : '—';
    const crs = conts.map((c) => [_agoSecs(c.created || ''), c.created])
      .filter(([t]) => t !== null);
    minCreated = crs.length
      ? crs.reduce((a, b) => (a[0] < b[0] ? a : b))[1] : '—';
    const ups = runHits.map((c) => [_upSecs(c.st), c.ago])
      .filter(([t]) => t !== null);
    minAgo = ups.length
      ? ups.reduce((a, b) => (a[0] < b[0] ? a : b))[1]
      : (runHits.length ? runHits[0].ago : '');
    runState = runHits.length === conts.length ? 'all'
      : runHits.length ? 'partial' : 'none';
  }
  const hasImg = conts.length > 0
    || [...DOCKER.images].some((i) => matchRepo(r, i));
  const dstr = d;
  const hasCompose = exists && ['compose.yaml', 'compose.yml',
    'docker-compose.yaml', 'docker-compose.yml']
    .some((f) => fs.existsSync(path.join(d, f)));
  const procHits = procs
    .filter(([, args]) => args.includes(dstr) && !_isOpener(args))
    .map(([pid]) => pid);
  const running = runHits.length > 0 || procHits.length > 0;
  const launch = exists ? _launchSpec(d) : null;
  let readme = null;
  try {
    if (exists) {
      // solo archivos: un dir llamado README/ romperia la lectura.
      readme = fs.readdirSync(d, { withFileTypes: true })
        .find((e) => e.isFile() && /^readme(\.[a-z]+)?$/i.test(e.name))
        ?.name || null;
    }
  } catch { /* noop */ }
  const runKind = runHits.length ? 'running'
    : procHits.length ? (jars.length ? 'jar_proc' : 'proc')
    : stopped.length ? 'stopped'
    : hasImg ? 'image'
    : jars.length ? 'jar'
    : exists && fs.existsSync(path.join(d, '.git')) ? 'clone'
    : 'none';
  const p = prog[r.id];
  return {
    id: r.id, name: r.name, full_name: r.full_name,
    followed: !!r.followed, html_url: r.html_url, private: !!r.private,
    dir: dstr, exists,
    last: lasts[r.id] || (exists ? dirMtime(d) : null) || null,
    last_dl: lasts[r.id] || null,
    conts,
    prefix: conts.length > 1
      ? commonPrefix(conts.map((c) => c.name)) : '',
    allauto: conts.length > 0 && conts.every(
      (c) => ['always', 'unless-stopped']
        .includes(DOCKER.restart[c.name] || '')),
    running, run_kind: runKind,
    sum_size: sumSize, min_ago: minAgo, min_created: minCreated,
    n_ports: nPorts, run_state: runState,
    procs: procHits,
    launch: launch ? launch.label : null,
    readme,
    can_play: runHits.length === 0 && (
      stopped.length > 0 || hasCompose ||
      (jars.length > 0 && procHits.length === 0) ||
      (!!launch && procHits.length === 0)),
    pend: PENDING[r.full_name],
    error: _err(r.full_name),
    cloning: _CLONING.has(r.full_name),
    prog: p ? { kind: p.kind, pct: p.pct, detail: p.detail,
                label: KIND_LABEL[p.kind] || p.kind } : null,
  };
}

export function buildSnapshot(q = '', localOnly = true) {
  // Estado completo para la UI (JSON-safe): repos filtrados, contenedores/
  // imagenes docker, procesos, progreso, ultimas descargas y ultima sync.
  q = (q || '').trim().toLowerCase();
  DOCKER.refresh();
  const allr = dbm.listRepos();
  const prog = {};
  for (const p of dbm.allProgress()) prog[p.repo_id] = p;
  const lasts = dbm.lastDownloadsMap();
  const lastSync = dbm.getMeta('last_sync_at', '');
  const ufwOpen = new Set((dbm.getMeta('ufw_open', '') || '')
    .split(',').map((s) => s.trim()).filter(Boolean));
  const ufwDenied = new Set((dbm.getMeta('ufw_denied', '') || '')
    .split(',').map((s) => s.trim()).filter(Boolean));
  const downloads = dbm.lastDownloads(10);
  const dirs = {};
  for (const r of allr) dirs[r.full_name] = dbm.repoDir(r);
  const procs = listProcs();
  const repos = [];
  let nrun = 0;
  for (const r of allr) {
    const d = dirs[r.full_name];
    const exists = repoDirExists(d);
    if (!r.full_name.toLowerCase().includes(q)) continue;
    if (localOnly && !exists) continue;
    const item = _repoItem(r, d, exists, prog, lasts, procs,
                           ufwOpen, ufwDenied);
    repos.push(item);
    if (item.running) nrun++;
  }
  return { total: repos.length, total_all: allr.length, running: nrun,
           repos, last_sync: lastSync, downloads, os: config.OS_NAME,
           poll_seconds: dbm.getSettings().poll_seconds,
           ts: Math.trunc(Date.now() / 1000) };
}

// ---------------- acciones ----------------

const _ERRORS = {};   // full_name -> {ts, msg} — visible ~120s en la UI

function _pend(key, txt) {
  delete _ERRORS[key];
  PENDING[key] = txt;
  DOCKER.invalidate();
}

function _unpend(key) {
  delete PENDING[key];
  DOCKER.invalidate();
}

function _fail(fn, raw) {
  const txt = String(raw || '');
  const lines = txt.split('\n').map((l) => l.trim()).filter(Boolean);
  _ERRORS[fn] = { ts: Date.now() / 1000,
                  msg: (lines[lines.length - 1] || 'error').slice(0, 140),
                  full: txt.slice(-20000) };
}

function _err(fn) {
  const e = errDetail(fn);
  return e ? e.msg : null;
}

export function errDetail(fn) {
  // {msg (ultima linea), full (salida completa), ts} del ultimo error
  // de play/stop; vive ~120s igual que el badge inline.
  const e = _ERRORS[fn];
  if (!e) return null;
  if (Date.now() / 1000 - e.ts > 120) {
    delete _ERRORS[fn];
    return null;
  }
  return { msg: e.msg, full: e.full || e.msg, ts: e.ts };
}

export function toggleFollow(fullName) {
  // Alterna la estrella. Devuelve el nuevo estado (null si no existe).
  const rows = dbm.listRepos().filter((r) => r.full_name === fullName);
  if (!rows.length) return null;
  const nw = !rows[0].followed;
  dbm.setFollowed(fullName, nw);
  return nw;
}

export function requestSync() {
  dbm.setMeta('refresh_requested', '1');
}

export function stopService() {
  dbm.setMeta('stop_service', '1');
}

export function requestClone(fullName) {
  // Clona/actualiza el repo directamente (thread-less: async).
  if (_CLONING.has(fullName)) return;
  _CLONING.add(fullName);
  (async () => {
    try {
      const { syncRepoClone } = await import('./service.js');
      const { GitHubClient } = await import('./github.js');
      const rows = dbm.listRepos()
        .filter((x) => x.full_name === fullName);
      if (!rows.length) return;
      const repo = rows[0];
      const settings = dbm.getSettings();
      dbm.clearCancelRequested(repo.id);
      const client = new GitHubClient(settings.token);
      await syncRepoClone(client, repo, settings, true);
      dbm.clearProgress(repo.id);
      dbm.clearCancelRequested(repo.id);
    } catch (e) {
      _fail(fullName, e && e.message ? e.message : e);
    } finally {
      _CLONING.delete(fullName);
    }
  })();
}

export function cancel(fullName) {
  dbm.requestCancel(fullName, true);
}

function _repoAndDir(fullName) {
  const rws = dbm.listRepos().filter((r) => r.full_name === fullName);
  if (!rws.length) return [null, null];
  return [rws[0], dbm.repoDir(rws[0])];
}

async function _composeImages(cmd, f, d) {
  // Tags `image:` del compose (config --images; fallback: regex).
  try {
    const r = await runAsync(cmd[0], [...cmd.slice(1), '-f', f,
                                     'config', '--images'],
                             { cwd: d, timeout: 30 });
    if (r.code === 0) {
      const imgs = r.stdout.split('\n').map((l) => l.trim())
        .filter(Boolean);
      if (imgs.length) return imgs;
    }
  } catch { /* fallback regex */ }
  try {
    const txt = fs.readFileSync(f, 'utf-8');
    return [...txt.matchAll(/^\s*image:\s*(\S+)/gm)]
      .map((m) => m[1].replace(/^["']|["']$/g, ''));
  } catch {
    return [];
  }
}

function _precreateBindSources(f, d) {
  // Crea los bind sources relativos (./x) que faltan en el compose.
  // Si no existen docker los crea como DIRECTORIOS y rompe los mounts
  // de archivos. Con extension -> archivo; sin extension -> directorio.
  let txt;
  try {
    txt = fs.readFileSync(f, 'utf-8');
  } catch {
    return;
  }
  for (const m of txt.matchAll(/^\s*-\s*["']?(\.{1,2}\/[^:"'\n]+):/gm)) {
    try {
      const src = path.resolve(d, m[1]);
      if (!src.startsWith(path.resolve(d) + path.sep)) continue;
      const isFile = path.basename(src).includes('.');
      if (fs.existsSync(src)) {
        // docker pudo crearlo como DIR vacio -> sanear solo si archivo
        if (isFile && fs.statSync(src).isDirectory()
            && fs.readdirSync(src).length === 0) {
          fs.rmdirSync(src);
        } else {
          continue;
        }
      }
      if (isFile) {
        fs.mkdirSync(path.dirname(src), { recursive: true });
        fs.closeSync(fs.openSync(src, 'a'));
      } else {
        fs.mkdirSync(src, { recursive: true });
      }
    } catch { /* seguir con el resto */ }
  }
}

function _ensureEnvFiles(f, d) {
  // env_file: que falta -> crearlo (sembrado desde su .example si hay)
  // para que compose no aborte; el usuario completa los valores despues.
  let txt;
  try {
    txt = fs.readFileSync(f, 'utf-8');
  } catch {
    return;
  }
  const names = new Set();
  for (const m of txt.matchAll(/env_file:\s*([^\n]*)/g)) {
    // inline: "env_file: .env  # comentario" o "[a.env, b.env]"
    for (let n of m[1].replace(/[\[\]",']/g, ' ').split(/\s+/)) {
      if (!n || n.startsWith('#')) break;
      if (n.includes('.') || n.includes('/')) names.add(n);
    }
  }
  for (const m of txt.matchAll(/env_file:\s*\n((?:\s*-\s*[^\n]+\n?)+)/g)) {
    // lista:  env_file:\n  - a.env\n  - b.env
    for (const it of m[1].matchAll(/-\s*["']?([^\s"']+)/g)) names.add(it[1]);
  }
  const root = path.resolve(d) + path.sep;
  for (const n of names) {
    const p = path.resolve(d, n);
    if (!p.startsWith(root) || fs.existsSync(p)) continue;
    try {
      const ex = [p + '.example', p + '.sample',
                  path.join(path.dirname(p), '.env.example')]
        .find((x) => fs.existsSync(x));
      fs.writeFileSync(p, ex ? fs.readFileSync(ex)
        : '# creado por deployer - completar valores\n');
    } catch { /* noop */ }
  }
}

async function _killRun(repo, d, tag = null) {
  // Limpieza post-stop/abort: para contenedores del repo y mata procesos
  // cuya cmdline referencie el directorio clonado.
  try {
    const out = _run(['docker', 'ps', '--format',
      '{{.Image}}|{{.Names}}'], 5);
    for (const l of out.split('\n')) {
      const i = l.indexOf('|');
      const img = l.slice(0, i), cname = l.slice(i + 1);
      if (cname && matchRepo(repo, `${img} ${cname}`.toLowerCase())) {
        await runAsync('docker', ['stop', cname.trim()],
                       { timeout: 60, tag });
      }
    }
  } catch { /* noop */ }
  try {
    for (const [pid, args] of listProcs()) {
      if (args.includes(d) && !_isOpener(args)) {
        procesos.matar(pid);
      }
    }
  } catch { /* noop */ }
}

export function play(fullName) {
  // Arranca el contenedor parado del repo, o su .jar con java.
  _pend(fullName, 'iniciando…');
  _log(fullName, `[deployer] iniciando ${fullName}`);
  (async () => {
    const aborted = () => {
      if (!_ABORT[fullName]) return false;
      _fail(fullName, 'operacion cancelada por el usuario');
      return true;
    };
    try {
      const [repo, d] = _repoAndDir(fullName);
      if (!repo) return;
      // Hook del repo: deployer-prep.sh prepara artefactos gitignored que
      // el build necesita (p.ej. BUILD-INFO.json, modelos descargados por CI).
      const prep = path.join(d, 'deployer-prep.sh');
      if (fs.existsSync(prep)) {
        _log(fullName, '[deployer] corriendo deployer-prep.sh');
        const pr = await runAsync('bash', [prep],
                                  { cwd: d, timeout: 300, tag: fullName });
        if (aborted()) { await _killRun(repo, d, fullName); return; }
        if (pr.code !== 0) {
          _fail(fullName, pr.stderr || pr.stdout ||
                'deployer-prep.sh fallo');
          return;
        }
      }
      try {
        const out = _run(['docker', 'ps', '-a', '--format',
          '{{.Image}}|{{.Names}}|{{.Status}}'], 5);
        for (const l of out.split('\n')) {
          const i1 = l.indexOf('|'), i2 = l.indexOf('|', i1 + 1);
          if (i1 < 0 || i2 < 0) continue;
          const img2 = l.slice(0, i1);
          const cname = l.slice(i1 + 1, i2);
          const st = l.slice(i2 + 1);
          if (cname && matchRepo(repo, `${img2} ${cname}`.toLowerCase())
              && !st.trim().toLowerCase().startsWith('up')) {
            _log(fullName, `[deployer] arrancando contenedor ${cname}`);
            const r = await runAsync('docker', ['start', cname.trim()],
                                     { timeout: 60, tag: fullName });
            if (aborted()) { await _killRun(repo, d, fullName); return; }
            if (r.code !== 0) _fail(fullName, r.stderr || r.stdout);
            return;
          }
        }
      } catch { /* docker no disponible */ }
      // compose: crear y arrancar contenedores desde cero
      for (const fname of ['compose.yaml', 'compose.yml',
                           'docker-compose.yaml', 'docker-compose.yml']) {
        const f = path.join(d, fname);
        if (!fs.existsSync(f)) continue;
        _precreateBindSources(f, d);
        _ensureEnvFiles(f, d);
        let lastErr = '';
        for (const cmd of [['docker', 'compose'], ['docker-compose']]) {
          try {
            _log(fullName, `[deployer] compose up (${fname})`);
            let r = await runAsync(cmd[0],
              [...cmd.slice(1), '-f', f, 'up', '-d', '--build'],
              { cwd: d, timeout: 900, tag: fullName });
            if (aborted()) { await _killRun(repo, d, fullName); return; }
            if ((r.stderr || '').toLowerCase()
                .includes('not a docker command') || r.code === -1) {
              // binario ausente/plugin faltante: probar el otro candidato
              lastErr = r.stderr || r.stdout || `${cmd[0]} fallo`;
              continue;
            }
            if (r.code === 0) {
              _log(fullName, '[deployer] contenedores arriba');
              return;
            }
            // pull fallo (GHCR privado): si hay Dockerfile, buildear
            // local con el tag que el compose espera y reintentar
            if (fs.existsSync(path.join(d, 'Dockerfile'))) {
              for (const img of await _composeImages(cmd, f, d)) {
                _log(fullName, `[deployer] build local ${img}`);
                await runAsync('docker', ['build', '-t', img, '.'],
                               { cwd: d, timeout: 900, tag: fullName });
                if (aborted()) { await _killRun(repo, d, fullName); return; }
              }
              const r2 = await runAsync(cmd[0],
                [...cmd.slice(1), '-f', f, 'up', '-d'],
                { cwd: d, timeout: 900, tag: fullName });
              if (aborted()) { await _killRun(repo, d, fullName); return; }
              if (r2.code === 0) {
                _log(fullName, '[deployer] contenedores arriba');
                return;
              }
              r = r2;
            }
            _fail(fullName, r.stderr || r.stdout);
            return;
          } catch {
            return;
          }
        }
        // ningun candidato de compose funciono: reportar el ultimo error
        _fail(fullName, lastErr || 'docker compose no disponible');
        return;
      }
      for (const j of fs.readdirSync(d).filter((x) => x.endsWith('.jar'))
           .sort()) {
        _log(fullName, `[deployer] java -jar ${j}`);
        const p = spawn('java', ['-jar', path.join(d, j)],
                        { cwd: d, detached: true, stdio: 'ignore' });
        // sin handler: un ENOENT (java ausente) seria uncaughtException.
        p.on('error', (e) => _fail(fullName, _spawnErr('java', e)));
        p.unref();
        return;
      }
      const spec = _launchSpec(d);
      if (spec) {
        _log(fullName, `[deployer] ${spec.cmd} ${spec.args.join(' ')}`);
        const p = spawn(spec.cmd, spec.args,
                        { cwd: d, detached: true, stdio: 'ignore' });
        p.on('error', (e) => _fail(fullName, _spawnErr(spec.cmd, e)));
        p.unref();
        return;
      }
      _fail(fullName, 'nada para arrancar: sin contenedores docker, ' +
                      'compose, .jar ni launcher npm/python detectado');
    } catch (e) {
      _log(fullName, `[deployer] excepcion: ${e && e.message || e}`);
      _fail(fullName, `error interno: ${e && e.message || e}`);
    } finally {
      delete _ABORT[fullName];
      _unpend(fullName);
    }
  })();
}

export function stop(fullName) {
  // Para el contenedor del repo y mata sus procesos (jar/propios).
  _pend(fullName, 'deteniendo…');
  _log(fullName, `[deployer] deteniendo ${fullName}`);
  (async () => {
    try {
      const [repo, d] = _repoAndDir(fullName);
      if (!repo) return;
      await _killRun(repo, d, fullName);
      _log(fullName, '[deployer] detenido');
    } finally {
      _unpend(fullName);
    }
  })();
}

export function forceUpdate(fullName) {
  // Boton "forzar update": para lo que corra del repo, trae el codigo
  // nuevo (git pull/clone) y relanza con rebuild (compose pull +
  // up -d --build; si el repo no tiene compose -> play()).
  if (PENDING[fullName] || _CLONING.has(fullName)) return;
  _pend(fullName, 'actualizando…');
  _log(fullName, `[deployer] force-update ${fullName}`);
  let delegated = false;
  (async () => {
    const aborted = () => {
      if (!_ABORT[fullName]) return false;
      _fail(fullName, 'operacion cancelada por el usuario');
      return true;
    };
    try {
      const [repo, d] = _repoAndDir(fullName);
      if (!repo) return;
      _log(fullName, '[deployer] deteniendo lo que corre…');
      await _killRun(repo, d, fullName);
      if (aborted()) return;
      _log(fullName, '[deployer] bajando cambios (git)…');
      const { syncRepoClone } = await import('./service.js');
      const { GitHubClient } = await import('./github.js');
      const settings = dbm.getSettings();
      dbm.clearCancelRequested(repo.id);
      const client = new GitHubClient(settings.token);
      await syncRepoClone(client, repo, settings, true);
      if (aborted()) { await _killRun(repo, d, fullName); return; }
      const cfile = ['compose.yaml', 'compose.yml',
                     'docker-compose.yaml', 'docker-compose.yml']
        .map((f) => path.join(d, f)).find((f) => fs.existsSync(f));
      if (!cfile) {
        // sin compose: relanzar con la logica normal (jar/npm/python)
        delegated = true;
        play(fullName);
        return;
      }
      _precreateBindSources(cfile, d);
      _ensureEnvFiles(cfile, d);
      let lastErr = '';
      for (const cmd of [['docker', 'compose'], ['docker-compose']]) {
        _log(fullName, '[deployer] compose pull + up --build');
        const rp = await runAsync(cmd[0],
          [...cmd.slice(1), '-f', cfile, 'pull', '--ignore-pull-failures'],
          { cwd: d, timeout: 600, tag: fullName });
        if ((rp.stderr || '').toLowerCase()
              .includes('not a docker command') || rp.code === -1) {
          // binario ausente/plugin faltante: probar el otro candidato
          lastErr = rp.stderr || rp.stdout || `${cmd[0]} fallo`;
          continue;
        }
        const r = await runAsync(cmd[0],
          [...cmd.slice(1), '-f', cfile, 'up', '-d', '--build'],
          { cwd: d, timeout: 900, tag: fullName });
        if (aborted()) { await _killRun(repo, d, fullName); return; }
        if (r.code === 0) {
          _log(fullName, '[deployer] update completo: contenedores arriba');
          return;
        }
        _fail(fullName, r.stderr || r.stdout);
        return;
      }
      _fail(fullName, lastErr || 'docker compose no disponible');
    } catch (e) {
      _log(fullName, `[deployer] excepcion: ${e && e.message || e}`);
      _fail(fullName, `error interno: ${e && e.message || e}`);
    } finally {
      delete _ABORT[fullName];
      // si delegamos a play(), su pend/iniciando queda — no pisarlo
      if (!delegated) _unpend(fullName);
    }
  })();
}

export function contStart(cname) { _contOp(cname, 'start', 'iniciando…'); }
export function contStop(cname) { _contOp(cname, 'stop', 'deteniendo…'); }

function _contOp(cname, op, txt) {
  _pend(cname, txt);
  (async () => {
    try {
      await runAsync('docker', [op, cname], { timeout: 60 });
    } finally {
      _unpend(cname);
    }
  })();
}

export function setRestart(names, on) {
  // Check 'auto-start': docker update --restart a los contenedores dados.
  const pol = on ? 'always' : 'no';
  (async () => {
    try {
      await runAsync('docker', ['update', '--restart', pol, ...names],
                     { timeout: 30 });
    } finally {
      DOCKER.invalidate();
    }
  })();
}

export function openFolder(fullName) {
  // Abre la carpeta del repo en el gestor de archivos (o la comun).
  try {
    const rws = dbm.listRepos().filter((r) => r.full_name === fullName);
    let dest = rws.length ? dbm.repoDir(rws[0])
                          : dbm.getSettings().download_dir;
    if (!fs.existsSync(dest)) dest = dbm.getSettings().download_dir;
    abrir.carpeta(String(dest));
  } catch { /* noop */ }
}

// ---------------- settings / sistema ----------------

export function getSettingsSafe() {
  // getSettings sin reventar (la web lo usa aun sin DB lista).
  try {
    return dbm.getSettings();
  } catch {
    return { user: '', token: '', poll_seconds: 60,
             download_dir: config.DOWNLOADS_DIR,
             download_full_repo: false };
  }
}

export function saveSettings(user, token, poll,
                             downloadDir = null, fullRepo = null) {
  // Valida y guarda settings; devuelve mensaje de error o null.
  const pollTxt = String(poll ?? '').trim();
  const n = /^\d+$/.test(pollTxt) ? parseInt(pollTxt, 10) : 0;
  if (pollTxt && n < 10) return 'Polling minimo: 10s';
  dbm.saveSettings((user || '').trim(), (token || '').trim(),
                   n || '', downloadDir, fullRepo);
  dbm.setMeta('refresh_requested', '1');
  return null;
}

const _SERVER_JS = path.join(config.APP_DIR, 'server.js');

export function autostartEnabled() {
  return autostart.enabled();
}

export function setAutostart(on) {
  // Windows: valor en HKCU\...\Run; Linux: .desktop en autostart.
  // La tray python exporta DEPLOYER_AUTOSTART_EXE (su propio launcher)
  // para que al arrancar la sesion se vea el icono + el servicio. Si el
  // servicio corre standalone, busca el wrapper de la tray al lado del
  // repo; y si no hay tray, autostartea solo el daemon (headless).
  const self = (process.env.DEPLOYER_AUTOSTART_EXE || '').trim();
  const tray = path.join(config.APP_DIR, '..', 'UI-python-tray-icon',
                         'TRAY-DEPLOYER-REAL.py');
  if (self) {
    const sp = self.indexOf(' ');
    autostart.set(on, sp < 0 ? self : self.slice(0, sp),
                  sp < 0 ? '' : self.slice(sp + 1));
  } else if (fs.existsSync(tray)) {
    autostart.set(on, process.platform === 'win32' ? 'python' : 'python3',
                  tray);
  } else {
    autostart.set(on, process.execPath, _SERVER_JS);
  }
}

// ---------------- interfaz web ----------------

const WEB_PORT_DEFAULT = 4848;

export function webPort() {
  // Puerto configurado: meta.web_port > DEPLOYER_WEB_PORT > 4848.
  try {
    const v = (dbm.getMeta('web_port', '') || '').trim();
    if (/^\d+$/.test(v)) return parseInt(v, 10);
  } catch { /* noop */ }
  const env = process.env.DEPLOYER_WEB_PORT || '';
  return /^\d+$/.test(env) ? parseInt(env, 10) : WEB_PORT_DEFAULT;
}

export function setWebPort(port) {
  // Guarda el puerto web en meta; ''/4848 vuelve al default.
  const txt = String(port ?? '').trim();
  const p = /^\d+$/.test(txt) ? parseInt(txt, 10) : 0;
  if (txt && !(p >= 1024 && p <= 65535)) {
    return 'Puerto invalido (1024-65535)';
  }
  dbm.setMeta('web_port', (p === 0 || p === WEB_PORT_DEFAULT) ? '' : String(p));
  return null;
}

export function webUfwEnabled() {
  try {
    return dbm.getMeta('web_ufw', '0') === '1';
  } catch {
    return false;
  }
}

export function setWebUfw(on) {
  // Abre (o limpia) el puerto web en el firewall del OS
  // (ufw en Linux, netsh en Windows). Devuelve error o null.
  if (!firewall.soportado()) return 'firewall no soportado en este OS';
  const [err] = firewall.portRule(webPort(), on ? 'allow' : 'none', null);
  if (err) return err;
  dbm.setMeta('web_ufw', on ? '1' : '0');
  return null;
}

function _markUfw(p, on) {
  // Recuerda el estado del puerto (meta ufw_open / ufw_denied).
  try {
    const _s = (key) => new Set((dbm.getMeta(key, '') || '')
      .split(',').map((x) => x.trim()).filter(Boolean));
    const op = _s('ufw_open'), de = _s('ufw_denied');
    (on ? op : de).add(p);
    (on ? de : op).delete(p);
    dbm.setMeta('ufw_open', [...op].sort((a, b) => a - b).join(','));
    dbm.setMeta('ufw_denied', [...de].sort((a, b) => a - b).join(','));
  } catch { /* noop */ }
}

export function ufwPort(port, action = 'allow', password = null) {
  // Regla allow/deny de un puerto TCP en el firewall del OS.
  // Devuelve [error|null, nota|null].
  if (!firewall.soportado()) {
    return ['firewall no soportado en este OS', null];
  }
  const p = String(port || '').trim();
  action = String(action).toLowerCase() === 'deny' ? 'deny' : 'allow';
  if (!/^\d+$/.test(p) || !(parseInt(p, 10) > 0 && parseInt(p, 10) < 65536)) {
    return [`puerto invalido: ${p}`, null];
  }
  const [err, note] = firewall.portRule(p, action, password);
  if (!err) _markUfw(p, action === 'allow');
  return [err, note];
}

// ---------------- dependencias (docker, git, java, python) ----------------

export function depsInfo() {
  // Estado de cada dependencia conocida (binarios que responden).
  return deps.deps();
}

export function installDep(dep, step, password) {
  // Arranca la instalacion de una dependencia (o un paso suyo) en
  // background -> [error|null]. El progreso queda en installDepStatus().
  return deps.install(dep, step ?? null, password || null);
}

export function installDepStatus() {
  return deps.status();
}

export function webUrl(port = null) {
  // URL principal de la web: IP LAN + puerto configurado (o el dado).
  let ip = '127.0.0.1';
  try {
    const ifaces = os.networkInterfaces();
    outer: for (const list of Object.values(ifaces)) {
      for (const i of list || []) {
        if (i.family === 'IPv4' && !i.internal) {
          ip = i.address;
          break outer;
        }
      }
    }
  } catch { /* noop */ }
  const p = /^\d+$/.test(String(port || '')) ? parseInt(port, 10)
                                           : webPort();
  return `http://${ip}:${p}`;
}
