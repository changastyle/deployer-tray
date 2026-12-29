// Interfaz web de DEPLOYER en el puerto 4848 (port de
// UTILS/web-manager-deployer.py) + arranque del daemon (service.js).
//
// Uso:  node --experimental-sqlite server.js        # web + daemon
//       node --experimental-sqlite server.js --once # un ciclo y sale
//
// Endpoints:
//   GET  /                  -> SPA (WEB/index.html)
//   GET  /api/state?q&local -> snapshot completo (repos+docker+progreso)
//   GET  /api/settings      -> settings + autostart + flags env
//   POST /api/settings      -> {user,token,poll,dir,full_repo,autostart}
//   POST /api/follow|clone|cancel|play|stop|open   {full_name}
//   POST /api/container     -> {name, action:"start"|"stop"}
//   POST /api/restart       -> {names:[...], on:bool}  (auto-start docker)
//   POST /api/allow-port    -> {port, action, password}
//   POST /api/sync          -> fuerza un ciclo del servicio
//
// Env: DEPLOYER_WEB_HOST (default 0.0.0.0) / DEPLOYER_WEB_PORT (4848).
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';

import * as config from './config.js';
import * as core from './core.js';
import * as dbm from './db.js';
import { GitHubClient } from './github.js';
import { log, serviceMain } from './service.js';
import { setSystemEnv } from './utils/variables-de-entorno/index.js';

function publicSettings() {
  const s = core.getSettingsSafe();
  return {
    user: s.user, token: s.token || '',
    poll_seconds: s.poll_seconds,
    download_dir: s.download_dir,
    download_full_repo: s.download_full_repo,
    autostart: core.autostartEnabled(),
    web_port: core.webPort(),
    web_ufw: core.webUfwEnabled(),
    env_user: !!config.envCreds().user,
    env_pat: !!config.envCreds().pat,
    deps: core.depsInfo(),
    os: config.OS_NAME,
  };
}

function saveSettings(body) {
  const cur = core.getSettingsSafe();
  let tok = (body.token || '').trim();
  if (tok === core.maskToken(cur.token)) {
    tok = cur.token; // no pisar el token real con su mascara
  }
  const err = core.saveSettings(body.user || '', tok, body.poll ?? '',
                                body.dir, body.full_repo);
  if (err) return { ok: false, error: err };
  if ('autostart' in body) core.setAutostart(!!body.autostart);
  if ('web_port' in body) {
    const e = core.setWebPort(body.web_port);
    if (e) return { ok: false, error: e };
  }
  if ('web_ufw' in body) {
    const e = core.setWebUfw(!!body.web_ufw);
    if (e) return { ok: false, error: e };
  }
  return { ok: true };
}

function needFullName(body) {
  const fn = (body.full_name || '').trim();
  if (!fn) throw new Error('full_name requerido');
  return fn;
}

function actContainer(body) {
  const name = (body.name || '').trim();
  if (!name) throw new Error('name requerido');
  (body.action === 'start' ? core.contStart : core.contStop)(name);
  return { ok: true };
}

function allowPort(body) {
  const [err, note] = core.ufwPort(body.port, body.action, body.password);
  const out = { ok: !err };
  if (err) out.error = err;
  if (note) out.note = note;
  return out;
}

const POST_ROUTES = {
  '/api/allow-port': allowPort,
  '/api/follow': (b) => (core.toggleFollow(needFullName(b)), { ok: true }),
  '/api/clone': (b) => (core.requestClone(needFullName(b)), { ok: true }),
  '/api/cancel': (b) => (core.cancel(needFullName(b)), { ok: true }),
  '/api/play': (b) => (core.play(needFullName(b)), { ok: true }),
  '/api/update': (b) => (core.forceUpdate(needFullName(b)), { ok: true }),
  '/api/stop': (b) => (core.stop(needFullName(b)), { ok: true }),
  '/api/repo-abort': (b) => (core.abortPlay(needFullName(b)),
                             { ok: true }),
  '/api/open': (b) => (core.openFolder(needFullName(b)), { ok: true }),
  '/api/container': actContainer,
  '/api/restart': (b) => (core.setRestart(b.names || [], !!b.on),
                          { ok: true }),
  '/api/sync': (b) => (core.requestSync(), { ok: true }),
  '/api/install-dep': (b) => {
    // Instala una dependencia (apt en Linux, winget en Windows).
    // Corre en background; la UI pollea /api/install-status.
    const [err] = core.installDep(b.dep || '',
                                  b.step ?? null, b.password || null);
    return err ? { ok: false, error: err } : { ok: true };
  },
  '/api/gh-repo': (b) => {
    // Recibe el objeto repo de GitHub (de /api/github/repos): lo trackea,
    // lo marca seguido y opcionalmente dispara el clone inmediato.
    const r = b.repo;
    if (!r || !r.full_name) return { ok: false, error: 'repo requerido' };
    dbm.upsertRepo(r);
    if (b.action === 'follow' || b.action === 'clone')
      dbm.setFollowed(r.full_name, true);
    if (b.action === 'unfollow')
      dbm.setFollowed(r.full_name, false);
    if (b.action === 'clone') core.requestClone(r.full_name);
    return { ok: true };
  },
  '/api/env': (b) => {
    const [err, note] = setSystemEnv(b.user || '', b.pat || '');
    const out = { ok: !err };
    if (err) out.error = err;
    if (note) out.note = note;
    return out;
  },
};

// Rutas de pagina que sirven la SPA (la vista la decide el JS por path)
const SPA_PATHS = new Set([
  '/', '/index.html', '/repos', '/repos-clonados', '/settings',
  '/configuracion', '/github', '/actualizaciones', '/updates',
]);

function send(res, code, body = Buffer.alloc(0),
            ctype = 'application/json; charset=utf-8') {
  res.writeHead(code, {
    'Content-Type': ctype,
    'Content-Length': body.length,
    'Cache-Control': 'no-store',
  });
  res.end(body);
}

function sendJson(res, obj, code = 200) {
  send(res, code, Buffer.from(JSON.stringify(obj), 'utf-8'));
}

function readBody(req) {
  return new Promise((resolve) => {
    let data = '';
    req.on('data', (c) => { data += c; });
    req.on('end', () => {
      try {
        resolve(JSON.parse(data || '{}'));
      } catch {
        resolve({});
      }
    });
    req.on('error', () => resolve({}));
  });
}

async function handle(req, res) {
  const u = new URL(req.url, 'http://x');
  if (req.method === 'GET') {
    // la SPA tiene una "pagina" por ruta: /repos, /configuracion, /settings
    if (SPA_PATHS.has(u.pathname)) {
      try {
        send(res, 200, fs.readFileSync(config.INDEX_HTML),
             'text/html; charset=utf-8');
      } catch {
        send(res, 404, Buffer.from('WEB/index.html no encontrado'),
             'text/plain; charset=utf-8');
      }
    } else if (u.pathname === '/api/state') {
      const q = u.searchParams.get('q') || '';
      const local = (u.searchParams.get('local') || '1') !== '0';
      sendJson(res, core.buildSnapshot(q, local));
    } else if (u.pathname === '/api/settings') {
      sendJson(res, publicSettings());
    } else if (u.pathname === '/api/install-status') {
      sendJson(res, core.installDepStatus());
    } else if (u.pathname === '/api/github/repos') {
      // Todos los repos de la cuenta, marcados si ya estan trackeados.
      try {
        const s = core.getSettingsSafe();
        const client = new GitHubClient(s.token);
        const gh = await client.listRepos();
        const mine = new Map(dbm.listRepos()
          .map((r) => [r.full_name, r]));
        sendJson(res, gh.map((r) => ({
          id: r.id, name: r.name, full_name: r.full_name,
          private: !!r.private, html_url: r.html_url,
          pushed_at: r.pushed_at, size: r.size,
          language: r.language || '',
          description: r.description || '',
          followed: !!mine.get(r.full_name)?.followed,
          tracked: mine.has(r.full_name),
        })));
      } catch (e) {
        sendJson(res, { error: String(e.message || e) }, 500);
      }
    } else if (u.pathname === '/api/github/repo-activity') {
      // Commits por dia de UN repo (para su mini-heatmap). La UI lo pide
      // lazy por fila visible.
      try {
        const fn = u.searchParams.get('full_name') || '';
        if (!/^[^/]+\/[^/]+$/.test(fn))
          return sendJson(res, { error: 'full_name invalido' }, 400);
        const s = core.getSettingsSafe();
        const client = new GitHubClient(s.token);
        // author= filtra: en forks solo cuentan los commits propios,
        // no toda la historia upstream.
        const params = { per_page: 100 };
        if (s.user) params.author = s.user;
        const cs = await client._get(`/repos/${fn}/commits`, params) || [];
        const days = {};
        for (const c of cs) {
          const d = ((c.commit && c.commit.author
                      && c.commit.author.date) || '').slice(0, 10);
          if (!d) continue;
          const day = days[d] = days[d] || { n: 0, titles: [] };
          day.n++;
          const msg = (c.commit && c.commit.message || '')
            .split('\n')[0].trim();
          if (msg && day.titles.length < 6) {
            day.titles.push(`${(c.sha || '').slice(0, 7)} ${msg}`);
          }
        }
        sendJson(res, days);
      } catch (e) {
        sendJson(res, { error: String(e.message || e) }, 500);
      }
    } else if (u.pathname === '/api/readme') {
      // README.* del clone local de un repo trackeado.
      const fn = u.searchParams.get('fn') || '';
      const repo = dbm.listRepos().find((x) => x.full_name === fn);
      if (!repo) return sendJson(res, { error: 'repo desconocido' }, 404);
      const d = dbm.repoDir(repo);
      let f = null;
      try {
        f = fs.existsSync(d) && fs.readdirSync(d, { withFileTypes: true })
          .find((e) => e.isFile() && /^readme(\.[a-z]+)?$/i.test(e.name))
          ?.name;
      } catch { /* noop */ }
      if (!f) return sendJson(res, { error: 'sin README' }, 404);
      sendJson(res, { ok: true, name: f,
        text: fs.readFileSync(path.join(d, f), 'utf8').slice(0, 400000) });
    } else if (u.pathname === '/api/error') {
      // Log completo del ultimo error de play/stop del repo (popup
      // de la UI; el badge inline solo muestra la ultima linea).
      const fn = u.searchParams.get('full_name') || '';
      const d = core.errDetail(fn);
      sendJson(res, d ? { ok: true, ...d }
                      : { ok: false, error: 'sin error reciente' });
    } else if (u.pathname === '/api/logs') {
      // Log en vivo de play/stop del repo (stdout+stderr streameado);
      // `since` = indice para polling incremental desde el frontend.
      const fn = u.searchParams.get('full_name') || '';
      const since = parseInt(u.searchParams.get('since') || '0', 10) || 0;
      sendJson(res, { ok: true, ...core.repoLog(fn, since) });
    } else if (u.pathname === '/api/clogs') {
      // stdout+stderr del contenedor (docker logs --timestamps);
      // `since` = ts de la ultima linea vista (polling incremental).
      const name = u.searchParams.get('name') || '';
      const since = u.searchParams.get('since') || '';
      sendJson(res, { ok: true, ...await core.contLogs(name, since) });
    } else if (u.pathname === '/api/updates') {
      // Historial por repo: ultimo push en GitHub, flags de sync local
      // y ultima descarga registrada. El ultimo commit lo pide la UI
      // lazy por fila (/api/github/last-commit).
      const dls = dbm.lastDownloads(300);
      const lastDl = {};
      for (const d of dls) {
        if (!lastDl[d.repo_id]) {
          lastDl[d.repo_id] = { kind: d.kind, ref: d.ref,
                                status: d.status, created_at: d.created_at };
        }
      }
      sendJson(res, dbm.listRepos(false, 100).map((r) => ({
        full_name: r.full_name, name: r.name,
        html_url: r.html_url, followed: !!r.followed,
        pushed_at: r.pushed_at,
        clone_seen: !!r.pushed_at && r.last_seen_clone === r.pushed_at,
        image_seen: !!r.pushed_at && r.last_seen_pushed === r.pushed_at,
        last_download: lastDl[r.id] || null,
      })));
    } else if (u.pathname === '/api/github/last-commit') {
      // Ultimo commit de UN repo (para la vista Actualizaciones; la UI
      // lo pide lazy por fila visible).
      try {
        const fn = u.searchParams.get('full_name') || '';
        if (!/^[^/]+\/[^/]+$/.test(fn))
          return sendJson(res, { error: 'full_name invalido' }, 400);
        const s = core.getSettingsSafe();
        const client = new GitHubClient(s.token);
        const cs = await client._get(`/repos/${fn}/commits`,
                                     { per_page: 1 }) || [];
        const c = cs[0];
        sendJson(res, c ? {
          sha: (c.sha || '').slice(0, 7),
          msg: ((c.commit && c.commit.message) || '')
            .split('\n')[0].trim(),
          date: (c.commit && c.commit.author
                 && c.commit.author.date) || '',
          url: c.html_url || '',
        } : { error: 'sin commits' });
      } catch (e) {
        sendJson(res, { error: String(e.message || e) }, 500);
      }
    } else if (u.pathname === '/api/github/activity') {
      // Eventos recientes de la cuenta (pushes, PRs, creates) para el
      // cuadro de actividad por dia/repo.
      try {
        const s = core.getSettingsSafe();
        const client = new GitHubClient(s.token);
        sendJson(res, await client.listEvents(
          s.user || config.USER));
      } catch (e) {
        sendJson(res, { error: String(e.message || e) }, 500);
      }
    } else {
      sendJson(res, { error: 'not found' }, 404);
    }
    return;
  }
  if (req.method === 'POST') {
    const body = await readBody(req);
    try {
      if (u.pathname === '/api/settings') {
        sendJson(res, saveSettings(body));
        return;
      }
      const fn = POST_ROUTES[u.pathname];
      if (fn) {
        sendJson(res, fn(body));
      } else {
        sendJson(res, { error: 'not found' }, 404);
      }
    } catch (e) {
      sendJson(res, { ok: false, error: String(e && e.message || e) }, 500);
    }
    return;
  }
  sendJson(res, { error: 'not found' }, 404);
}

function desiredPort(fallback = config.WEB_PORT) {
  try {
    return core.webPort();
  } catch {
    return fallback;
  }
}

let _httpd = null;

function serveOnce(host) {
  return new Promise((resolve, reject) => {
    const p = desiredPort();
    const srv = http.createServer((req, res) => {
      handle(req, res).catch((e) => {
        try {
          sendJson(res, { ok: false, error: String(e) }, 500);
        } catch { /* socket ya cerrado */ }
      });
    });
    srv.on('error', reject);
    srv.listen(p, host, () => {
      _httpd = srv;
      console.error(`deployer web: http://${host}:${p}`);
      srv.on('close', resolve);
    });
  });
}

export async function startWeb(host = config.WEB_HOST, retryS = 15) {
  // Sirve para siempre. Si el puerto esta ocupado reintenta cada retryS.
  // Un watchdog rebindea solo si cambia el puerto en settings (meta).
  const watchdog = setInterval(() => {
    try {
      if (_httpd && _httpd.address().port !== desiredPort()) {
        _httpd.close();
      }
    } catch { /* noop */ }
  }, 5000);
  watchdog.unref();
  for (;;) {
    try {
      await serveOnce(host);   // vuelve al cerrarse (rebind por watchdog)
    } catch {
      await new Promise((r) => setTimeout(r, retryS * 1000));
    } finally {
      _httpd = null;
    }
  }
}

// ---------------- main ----------------

import { pathToFileURL } from 'node:url';

if (process.argv[1] &&
    import.meta.url === pathToFileURL(process.argv[1]).href) {
  startWeb();
  serviceMain().catch((e) => {
    log.error(`servicio termino con error: ${e}`);
    process.exit(1);
  });
}
