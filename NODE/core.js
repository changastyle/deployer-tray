// Capa comun de DEPLOYER: estado y acciones compartidas por la web.
// (Port de UTILS/core.py — mismo shape de JSON que build_snapshot.)
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import * as config from './config.js';
import * as dbm from './db.js';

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

function runAsync(cmd, args, { cwd = null, timeout = 0 } = {}) {
  // spawn -> Promise<{code, stdout, stderr}> (para ops largas: compose up)
  return new Promise((resolve) => {
    const p = spawn(cmd, args, { cwd: cwd || undefined });
    let out = '', err = '';
    p.stdout.on('data', (d) => { out += d; });
    p.stderr.on('data', (d) => { err += d; });
    const to = timeout && setTimeout(() => p.kill(), timeout * 1000);
    p.on('error', () => resolve({ code: -1, stdout: out, stderr: err }));
    p.on('close', (code) => {
      if (to) clearTimeout(to);
      resolve({ code, stdout: out, stderr: err });
    });
  });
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

// ---------------- variables de entorno del sistema ----------------

const _ENV_BLOCK_RX =
  /\n?# >>> deployer env >>>[\s\S]*?# <<< deployer env <<<\n?/g;
const _shq = (s) => `'${String(s).replace(/'/g, `'\\''`)}'`;

export function setSystemEnv(user, pat) {
  /* Persiste GITHUB_USER/GITHUB_PAT como variables del sistema (a nivel
     usuario): Windows -> setx (HKCU\Environment); POSIX -> bloque
     export idempotente en ~/.profile. Ademas las aplica a ESTE proceso
     para efecto inmediato. Devuelve [error|null, nota]. */
  if (user) process.env.GITHUB_USER = user;
  if (pat) process.env.GITHUB_PAT = pat;
  if (process.platform === 'win32') {
    for (const [k, v] of [['GITHUB_USER', user], ['GITHUB_PAT', pat]]) {
      if (!v) continue;
      const r = spawnSync('setx', [k, v],
                          { encoding: 'utf-8', timeout: 10000 });
      if (r.status !== 0) {
        return [`setx ${k} fallo: ${(r.stderr || r.stdout || '').trim()}`,
                null];
      }
    }
    return [null,
            'Windows: variables de usuario persistentes (setx); '
            + 'las sesiones nuevas las ven'];
  }
  try {
    const p = path.join(os.homedir(), '.profile');
    let cur = '';
    try { cur = fs.readFileSync(p, 'utf8'); } catch { /* no existe */ }
    cur = cur.replace(_ENV_BLOCK_RX, '');
    const lines = ['# >>> deployer env >>>'];
    if (user) lines.push(`export GITHUB_USER=${_shq(user)}`);
    if (pat) lines.push(`export GITHUB_PAT=${_shq(pat)}`);
    lines.push('# <<< deployer env <<<');
    if (cur && !cur.endsWith('\n')) cur += '\n';
    fs.writeFileSync(p, cur + lines.join('\n') + '\n');
    return [null, 'Linux: export agregado a ~/.profile (nuevos logins)'];
  } catch (e) {
    return [`escribir ~/.profile fallo: ${e.message || e}`, null];
  }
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
  // [(pid, args)] de `ps -eo pid= -o args=`; [] si falla (p.ej. Windows).
  try {
    const out = _run(['ps', '-eo', 'pid=', '-o', 'args='], 5);
    const res = [];
    for (const l of out.split('\n')) {
      const t = l.trim().split(/\s+/, 2);
      if (t.length === 2) {
        res.push([t[0], l.trim().slice(t[0].length).trim()]);
      }
    }
    return res;
  } catch {
    return [];
  }
}

function matchRepo(repo, low) {
  // Matchea el repo contra texto libre ya en minuscula.
  const slug = repo.name.toLowerCase();
  const toks = slug.split('-').filter((t) => t.length > 3);
  return low.includes(slug) || toks.some((k) => low.includes(k));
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
    can_play: runHits.length === 0 && (
      stopped.length > 0 || hasCompose ||
      (jars.length > 0 && procHits.length === 0)),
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
           repos, last_sync: lastSync, downloads,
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
                  msg: (lines[lines.length - 1] || 'error').slice(0, 140) };
}

function _err(fn) {
  const e = _ERRORS[fn];
  if (!e) return null;
  if (Date.now() / 1000 - e.ts > 120) {
    delete _ERRORS[fn];
    return null;
  }
  return e.msg;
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

export function play(fullName) {
  // Arranca el contenedor parado del repo, o su .jar con java.
  _pend(fullName, 'iniciando…');
  (async () => {
    try {
      const [repo, d] = _repoAndDir(fullName);
      if (!repo) return;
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
            const r = await runAsync('docker', ['start', cname.trim()],
                                     { timeout: 60 });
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
        for (const cmd of [['docker', 'compose'], ['docker-compose']]) {
          try {
            let r = await runAsync(cmd[0],
              [...cmd.slice(1), '-f', f, 'up', '-d', '--build'],
              { cwd: d, timeout: 900 });
            if ((r.stderr || '').toLowerCase()
                .includes('not a docker command')) {
              continue;
            }
            if (r.code === 0) return;
            // pull fallo (GHCR privado): si hay Dockerfile, buildear
            // local con el tag que el compose espera y reintentar
            if (fs.existsSync(path.join(d, 'Dockerfile'))) {
              for (const img of await _composeImages(cmd, f, d)) {
                await runAsync('docker', ['build', '-t', img, '.'],
                               { cwd: d, timeout: 900 });
              }
              const r2 = await runAsync(cmd[0],
                [...cmd.slice(1), '-f', f, 'up', '-d'],
                { cwd: d, timeout: 900 });
              if (r2.code === 0) return;
              r = r2;
            }
            _fail(fullName, r.stderr || r.stdout);
            return;
          } catch {
            return;
          }
        }
        return;
      }
      for (const j of fs.readdirSync(d).filter((x) => x.endsWith('.jar'))
           .sort()) {
        const p = spawn('java', ['-jar', path.join(d, j)],
                        { cwd: d, detached: true, stdio: 'ignore' });
        p.unref();
        return;
      }
    } catch { /* noop */ } finally {
      _unpend(fullName);
    }
  })();
}

export function stop(fullName) {
  // Para el contenedor del repo y mata sus procesos (jar/propios).
  _pend(fullName, 'deteniendo…');
  (async () => {
    try {
      const [repo, d] = _repoAndDir(fullName);
      if (!repo) return;
      try {
        const out = _run(['docker', 'ps', '--format',
          '{{.Image}}|{{.Names}}'], 5);
        for (const l of out.split('\n')) {
          const i = l.indexOf('|');
          const img = l.slice(0, i), cname = l.slice(i + 1);
          if (cname && matchRepo(repo, `${img} ${cname}`.toLowerCase())) {
            await runAsync('docker', ['stop', cname.trim()],
                           { timeout: 60 });
          }
        }
      } catch { /* noop */ }
      try {
        for (const [pid, args] of listProcs()) {
          if (args.includes(d) && !_isOpener(args)) {
            await runAsync('kill', [pid], { timeout: 5 });
          }
        }
      } catch { /* noop */ }
    } finally {
      _unpend(fullName);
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
    const cmd = process.platform === 'win32' ? 'explorer'
      : process.platform === 'darwin' ? 'open' : 'xdg-open';
    const p = spawn(cmd, [dest], { detached: true, stdio: 'ignore' });
    p.unref();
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

const _AUTOSTART = path.join(os.homedir(), '.config', 'autostart',
                             'deployer.desktop');
const _SERVER_JS = path.join(config.APP_DIR, 'server.js');

export function autostartEnabled() {
  return fs.existsSync(_AUTOSTART);
}

export function setAutostart(on) {
  if (on) {
    fs.mkdirSync(path.dirname(_AUTOSTART), { recursive: true });
    fs.writeFileSync(_AUTOSTART,
      '[Desktop Entry]\n'
      + 'Type=Application\n'
      + 'Name=Deployer\n'
      + `Exec=${process.execPath} ${_SERVER_JS}\n`
      + 'Terminal=false\n'
      + 'X-GNOME-Autostart-enabled=true\n');
  } else {
    fs.rmSync(_AUTOSTART, { force: true });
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

function _which(cmd) {
  const r = spawnSync(
    process.platform === 'win32' ? 'where' : 'which', [cmd],
    { encoding: 'utf-8' });
  return r.status === 0;
}

export function setWebUfw(on) {
  // Aplica `ufw allow <port>/tcp` (o lo borra). Necesita root: prueba
  // sudo -n, pkexec y ejecucion directa. Devuelve error o null.
  if (!_which('ufw')) return 'ufw no esta instalado';
  const port = webPort();
  const cmd = ['ufw', ...(on ? [] : ['delete']), 'allow', `${port}/tcp`];
  let last = '';
  for (const prefix of [['sudo', '-n'], ['pkexec'], []]) {
    const [exe, args] = prefix.length
      ? [prefix[0], [...prefix.slice(1), ...cmd]]
      : [cmd[0], cmd.slice(1)];
    try {
      const r = spawnSync(exe, args, { encoding: 'utf-8', timeout: 60000 });
      if (r.status === 0) {
        dbm.setMeta('web_ufw', on ? '1' : '0');
        return null;
      }
      last = (r.stderr || r.stdout || '').trim();
    } catch {
      continue;
    }
  }
  return last || 'ufw requiere permisos de root';
}

function _markUfw(p, on) {
  // Recuerda el estado ufw del puerto (meta ufw_open / ufw_denied).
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

function _ufwVerify(p, password) {
  // Tras `ufw allow`: chequea con `ufw status` que la regla quedo.
  if (!password) return null;
  try {
    const r = spawnSync('sudo', ['-S', '-k', '-p', '', 'ufw', 'status'], {
      input: password + '\n', encoding: 'utf-8', timeout: 30000,
    });
    if (r.status !== 0) return null;
    const out = r.stdout || '';
    if (out.includes('Status: inactive')) {
      return 'ufw esta INACTIVO: la regla quedo pero no se aplica';
    }
    if (out.includes(`${p}/tcp`)) {
      return 'verificado: la regla figura activa en ufw status';
    }
    return 'la regla no aparece en ufw status';
  } catch {
    return null;
  }
}

export function ufwPort(port, action = 'allow', password = null) {
  // `ufw <allow|deny> <port>/tcp`. Devuelve [error|null, nota|null].
  if (!_which('ufw')) return ['ufw no esta instalado', null];
  const p = String(port || '').trim();
  action = String(action).toLowerCase() === 'deny' ? 'deny' : 'allow';
  if (!/^\d+$/.test(p) || !(parseInt(p, 10) > 0 && parseInt(p, 10) < 65536)) {
    return [`puerto invalido: ${p}`, null];
  }
  const rule = ['ufw', action, `${p}/tcp`];
  if (password) {
    try {
      const r = spawnSync('sudo', ['-S', '-k', '-p', '', ...rule], {
        input: password + '\n', encoding: 'utf-8', timeout: 60000,
      });
      if (r.status === 0) {
        _markUfw(p, action === 'allow');
        return [null, _ufwVerify(p, password)];
      }
      return [(r.stderr || r.stdout || 'sudo fallo').trim(), null];
    } catch (e) {
      return [String(e), null];
    }
  }
  let last = '';
  for (const prefix of [['sudo', '-n'], ['pkexec'], []]) {
    try {
      const [cmd, args] = prefix.length
        ? [prefix[0], [...prefix.slice(1), ...rule]]
        : [rule[0], rule.slice(1)];
      const r = spawnSync(cmd, args,
        { encoding: 'utf-8', timeout: 60000 });
      if (r.status === 0) {
        _markUfw(p, action === 'allow');
        return [null, null];
      }
      last = (r.stderr || r.stdout || '').trim();
    } catch {
      continue;
    }
  }
  return [last || 'ufw requiere permisos de root', null];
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
