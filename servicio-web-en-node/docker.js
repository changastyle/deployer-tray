// Operaciones docker contra GHCR (port de docker_ops.py).
// DOCKER_CONFIG propio para evitar el credential store 'pass' del usuario;
// DOCKER_HOST hacia Docker Desktop si su socket existe.
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import readline from 'node:readline';

import * as config from './config.js';
import * as dockerHost from './utils/docker-host/index.js';

export function dockerEnv() {
  // DOCKER_CONFIG aislado + DOCKER_HOST segun OS (utils/docker-host).
  return { ...process.env, ...dockerHost.env() };
}

function _run(args, env, stdin = null) {
  return spawnSync('docker', args, {
    env, input: stdin, encoding: 'utf-8', timeout: 60000,
  });
}

export function login(registry, owner, token, env) {
  fs.mkdirSync(config.DOCKER_CONFIG, { recursive: true });
  const res = _run(['login', registry, '-u', owner, '--password-stdin'],
                   env, token);
  return [res.status === 0, (res.stderr || res.stdout || '').trim()];
}

export async function pull(image, env, onProgress = null) {
  // Devuelve [ok, detalle]. detalle = digest o ultima linea de error.
  // onProgress(pct, detail): % por capas completadas/totales; si lanza,
  // mata el pull (cancelado).
  const proc = spawn('docker', ['pull', image], { env });
  const layers = new Set();
  const done = new Set();
  let last = '';
  try {
    const rl = readline.createInterface({ input: proc.stdout });
    for await (const line of rl) {
      const l = line.trim();
      if (!l) continue;
      if (l.includes('Digest:')) last = l;
      else if (last.includes(':') || !last) last = l;
      const [lid, status] = l.split(/:(.*)/s).map((s) => s.trim());
      if (status && lid && !lid.includes(' ')) {
        layers.add(lid);
        if (['Pull complete', 'Already exists',
             'Download complete'].includes(status)) {
          done.add(lid);
        }
        if (onProgress && layers.size) {
          onProgress(Math.floor(done.size * 100 / layers.size), l);
        }
      }
    }
    await new Promise((res) => proc.on('close', res));
  } catch (e) {
    proc.kill();
    await new Promise((res) => proc.on('close', res));
    throw e;
  }
  if (onProgress) onProgress(100, last);
  return [proc.exitCode === 0, last];
}

// ---------------- relanzado tras pull ----------------

function _inspect(pathOrName, env) {
  const res = _run(['inspect', pathOrName], env);
  try {
    const data = JSON.parse(res.stdout || '[]');
    return data[0] || {};
  } catch {
    return {};
  }
}

function _imageBelongs(imgref, repo, env, cache) {
  // True si imgref (tag o ID) corresponde al repo de imagen dado.
  const ref = imgref.toLowerCase();
  if (ref.startsWith(repo + ':') || ref === repo) return true;
  if (imgref in cache) return cache[imgref];
  const info = _inspect(imgref, env);
  let ok = false;
  for (const tag of info.RepoTags || []) {
    if (tag.toLowerCase().split('/').pop().startsWith(repo + ':')) ok = true;
  }
  for (const dig of info.RepoDigests || []) {
    if (dig.toLowerCase().split('/').pop().startsWith(repo + '@')) ok = true;
  }
  cache[imgref] = ok;
  return ok;
}

function _runArgsFromInspect(info, image) {
  // Reconstruye `docker run` para un contenedor suelto (sin compose)
  // a partir de su inspect, apuntando a la NUEVA imagen.
  const cfg = info.Config || {};
  const host = info.HostConfig || {};
  const name = (info.Name || '').replace(/^\//, '');
  const args = ['run', '-d', '--name', name];
  const rp = host.RestartPolicy || {};
  if (rp.Name && !['no', ''].includes(rp.Name)) {
    args.push('--restart', rp.Name);
  }
  const net = host.NetworkMode;
  if (net && net !== 'default') args.push('--network', net);
  for (const e of cfg.Env || []) args.push('-e', e);
  for (const [cport, binds] of Object.entries(host.PortBindings || {})) {
    for (const b of binds || []) {
      const hip = b.HostIp || '';
      args.push('-p', `${hip ? hip + ':' : ''}${b.HostPort}:${cport}`);
    }
  }
  for (const b of host.Binds || []) args.push('-v', b);
  for (const mp of host.Mounts || []) { // named volumes
    if (mp.Type === 'volume' && mp.Source && mp.Destination) {
      args.push('-v', `${mp.Source}:${mp.Destination}`);
    }
  }
  for (const [k, v] of Object.entries(cfg.Labels || {})) {
    args.push('--label', `${k}=${v}`);
  }
  args.push(image);
  return args;
}

export function relaunch(image, env) {
  // Tras un pull, recrea los contenedores que corren ESA imagen.
  // compose -> `docker compose up -d` por project dir; sueltos -> rm + run.
  const repo = image.split(':')[0].split('/').pop().toLowerCase();
  const res = _run(['ps', '-a', '--format', '{{.Names}}|{{.Image}}'], env);
  if (res.status !== 0) return [];
  const cache = {};
  const names = [];
  for (const line of (res.stdout || '').split('\n')) {
    const [name, , img] = line.split('|').map((s) => s.trim());
    if (!name) continue;
    if (_imageBelongs(img || '', repo, env, cache)
        || name.toLowerCase().startsWith(repo + '-')
        || name.toLowerCase() === repo) {
      names.push(name);
    }
  }
  if (!names.length) return [];
  const relaunched = [];
  const plain = [];
  const projDirs = new Set();
  for (const n of names) {
    const info = _inspect(n, env);
    const wdir = (info.Config?.Labels || {})
      ['com.docker.compose.project.working_dir'];
    if (wdir) {
      projDirs.add(wdir);
      relaunched.push(n);
    } else if (info.Name) {
      plain.push([n, info]);
    }
  }
  for (const wd of projDirs) {
    // pull para servicios con imagen de registry; --build para los que
    // buildean local (image: local/... + build:.) — sin --build el
    // contenedor se recrea pero con la imagen vieja.
    _run(['compose', '--project-directory', wd, 'pull',
          '--ignore-pull-failures'], env);
    _run(['compose', '--project-directory', wd, 'up', '-d',
          '--build'], env);
  }
  for (const [n, info] of plain) {
    const args = _runArgsFromInspect(info, image);
    _run(['rm', '-f', n], env);
    if (_run(args, env).status === 0) relaunched.push(n);
  }
  return relaunched;
}
