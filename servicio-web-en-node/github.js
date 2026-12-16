// Cliente minimo de la API REST de GitHub (port de github_client.py).
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { Readable } from 'node:stream';
import { pipeline } from 'node:stream/promises';

import * as config from './config.js';

const API = 'https://api.github.com';

// Ejecuta un comando sin bloquear el event loop.
// -> [error|null, stdout+stderr]
function run(cmd, args, timeoutMs = 60000) {
  return new Promise((resolve) => {
    const p = spawn(cmd, args, { windowsHide: true });
    let out = '', killed = false;
    const timer = setTimeout(() => { killed = true; p.kill('SIGKILL'); },
                             timeoutMs);
    p.stdout.on('data', (d) => { out += d; });
    p.stderr.on('data', (d) => { out += d; });
    p.on('error', (e) => { clearTimeout(timer); resolve([String(e), out]); });
    p.on('close', (code) => {
      clearTimeout(timer);
      resolve([killed ? `timeout ${timeoutMs}ms`
                      : (code === 0 ? null : `exit ${code}`), out]);
    });
  });
}

export class GitHubClient {
  constructor(token = config.TOKEN) {
    this.headers = {
      'Authorization': `Bearer ${token}`,
      'Accept': 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
    };
  }

  async _get(p, params = {}) {
    const url = new URL(`${API}${p}`);
    for (const [k, v] of Object.entries(params)) {
      url.searchParams.set(k, v);
    }
    const r = await fetch(url, { headers: this.headers });
    if (r.status === 404) return null;
    if (!r.ok) throw new Error(`GitHub ${r.status} ${p}: ${await r.text()}`);
    return r.json();
  }

  // ---------- repos ----------

  async listRepos() {
    const repos = [];
    for (let page = 1; ; page++) {
      const batch = await this._get('/user/repos', {
        per_page: 100, page, sort: 'pushed', direction: 'desc',
      });
      if (!batch || !batch.length) break;
      repos.push(...batch);
    }
    return repos;
  }

  // Eventos recientes del usuario (para la vista "actividad"): Push,
  // Create, PRs, issues... ~90 dias que da la API.
  async listEvents(username) {
    const evs = await this._get(`/users/${username}/events`, {
      per_page: 100,
    }) || [];
    return evs.map((e) => ({
      type: e.type,
      repo: e.repo && e.repo.name,
      at: e.created_at,
      commits: (e.payload && (e.payload.size
        || (e.payload.commits || []).length)) || 0,
      action: e.payload && e.payload.action,
      ref: e.payload && e.payload.ref,
      title: e.payload && e.payload.pull_request
        ? e.payload.pull_request.title
        : (e.payload && e.payload.issue
          ? e.payload.issue.title : null),
    }));
  }

  // ---------- releases ----------

  async latestRelease(fullName) {
    return this._get(`/repos/${fullName}/releases/latest`);
  }

  static pickAsset(release) {
    // Prefiere .jar; si no, el primer asset.
    const assets = release.assets || [];
    return assets.find((a) => a.name.toLowerCase().endsWith('.jar'))
        || assets[0] || null;
  }

  async downloadAsset(asset, destDir, onProgress = null) {
    // Descarga un asset de release (privados via API url).
    fs.mkdirSync(destDir, { recursive: true });
    const dest = path.join(destDir, asset.name);
    const r = await fetch(asset.url, {
      headers: { ...this.headers, 'Accept': 'application/octet-stream' },
      redirect: 'follow',
    });
    if (!r.ok) throw new Error(`asset ${r.status}: ${asset.name}`);
    await this._streamToFile(r, dest, onProgress);
    if (onProgress) onProgress(100, 'listo');
    return dest;
  }

  async _streamToFile(r, dest, onProgress) {
    const total = parseInt(r.headers.get('content-length') || '0', 10);
    let done = 0;
    const out = fs.createWriteStream(dest);
    const reader = Readable.fromWeb(r.body);
    reader.on('data', (chunk) => {
      done += chunk.length;
      if (onProgress && total) {
        onProgress(Math.floor(done * 100 / total),
                   `${done >> 20}/${total >> 20} MiB`);
      }
    });
    await pipeline(reader, out);
  }

  async downloadZipball(fullName, destDir, onProgress = null) {
    // Baja el tarball del repo y lo extrae en dest_dir/<name>/.
    // Fallback cuando no hay `git` (snapshot sin historial). Usa /tarball
    // + `tar` del sistema (Node no extrae zip nativamente; tar existe en
    // Linux/macOS y Windows 10+).
    fs.mkdirSync(destDir, { recursive: true });
    const zpath = path.join(destDir, `${fullName.replace('/', '_')}.tar.gz`);
    const r = await fetch(`${API}/repos/${fullName}/tarball`, {
      headers: this.headers, redirect: 'follow',
    });
    if (!r.ok) throw new Error(`tarball ${r.status}: ${fullName}`);
    await this._streamToFile(r, zpath,
        onProgress ? (p) => onProgress(p, 'tarball') : null);
    if (onProgress) onProgress(95, 'extrayendo');
    const out = path.join(destDir, fullName.split('/').pop());
    fs.mkdirSync(out, { recursive: true });
    // tar async: spawnSync aca congelaba el event loop y toda la web
    // quedaba colgada mientras duraba la extraccion.
    const [tErr, tOut] = await run('tar',
      ['-xzf', zpath, '-C', out], 120000);
    fs.rmSync(zpath, { force: true });
    if (tErr) throw new Error(`tar fallo: ${tErr} ${tOut}`.trim());
    if (onProgress) onProgress(100, 'listo');
    return out;
  }

  // ---------- container packages (GHCR) ----------

  async listContainerPackages() {
    // Todos los packages 'container' del usuario (c/u con repo link).
    try {
      const pkgs = [];
      for (let page = 1; ; page++) {
        const batch = await this._get('/user/packages', {
          package_type: 'container', per_page: 100, page,
        }) || [];
        if (!batch.length) break;
        pkgs.push(...batch);
      }
      return pkgs;
    } catch {
      return [];
    }
  }

  async latestPackageTag(owner, pkgName) {
    // Primer tag de la version mas reciente; 'latest' de fallback.
    try {
      const versions = await this._get(
        `/user/packages/container/${pkgName}/versions`,
        { per_page: 1 }) || [];
      const tags = versions.length
        ? (versions[0].metadata?.container?.tags || []) : [];
      return tags[0] || 'latest';
    } catch {
      return 'latest';
    }
  }
}
