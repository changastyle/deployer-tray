// Cliente minimo de la API REST de GitHub (port de github_client.py).
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { Readable } from 'node:stream';
import { pipeline } from 'node:stream/promises';

import * as config from './config.js';

const API = 'https://api.github.com';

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
    const t = spawnSync('tar', ['-xzf', zpath, '-C', out],
                        { encoding: 'utf-8', timeout: 120000 });
    fs.rmSync(zpath, { force: true });
    if (t.status !== 0) {
      throw new Error(`tar fallo: ${(t.stderr || t.stdout || '').trim()}`);
    }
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
