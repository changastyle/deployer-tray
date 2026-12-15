// Interfaz web de DEPLOYER en el puerto 4848 (port de
// UTILS/web-manager-deployer.py) + arranque del daemon (service.js).
//
// Uso:  node --experimental-sqlite server.js        # web + daemon
//       node --experimental-sqlite server.js --once # un ciclo y sale
//
// Endpoints:
//   GET  /                  -> SPA (WEB/index.html)
//   GET  /api/state?q&local -> snapshot completo (repos+docker+progreso)
//   GET  /api/settings      -> settings (token enmascarado) + autostart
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

import * as config from './config.js';
import * as core from './core.js';
import { log, serviceMain } from './service.js';
import { setSystemEnv } from './utils/variables-de-entorno/index.js';

function publicSettings() {
  const s = core.getSettingsSafe();
  return {
    user: s.user, token: core.maskToken(s.token),
    poll_seconds: s.poll_seconds,
    download_dir: s.download_dir,
    download_full_repo: s.download_full_repo,
    autostart: core.autostartEnabled(),
    web_port: core.webPort(),
    web_ufw: core.webUfwEnabled(),
    env_user: !!config.envCreds().user,
    env_pat: !!config.envCreds().pat,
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
  '/api/stop': (b) => (core.stop(needFullName(b)), { ok: true }),
  '/api/open': (b) => (core.openFolder(needFullName(b)), { ok: true }),
  '/api/container': actContainer,
  '/api/restart': (b) => (core.setRestart(b.names || [], !!b.on),
                          { ok: true }),
  '/api/sync': (b) => (core.requestSync(), { ok: true }),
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
  '/', '/index.html', '/repos', '/settings', '/configuracion',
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
