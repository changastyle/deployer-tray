// Configuracion central de DEPLOYER (version Node).
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
// Se importan los impl directos (no el index, que ya importa este
// archivo: seria circular). No importan config: no hay ciclo.
import * as _envLin from './utils/variables-de-entorno/linux.js';
import * as _envWin from './utils/variables-de-entorno/windows.js';

// servicio-web-en-node/ es autocontenido: codigo + WEB/ + DATABASE/ (schema).
export const APP_DIR = path.dirname(fileURLToPath(import.meta.url));

// Sistema operativo detectado (se muestra en el header de la web y
// elige la implementacion de utils/ por plataforma).
export const PLATFORM = process.platform;   // 'win32' | 'linux' | 'darwin'
export const OS_NAME = (PLATFORM === 'win32' ? 'Windows'
                      : PLATFORM === 'darwin' ? 'macOS' : 'Linux');

// Credenciales (sobreescribibles por entorno). Las "oficiales" son
// GITHUB_USER/GITHUB_PAT; GH_USER/GH_TOKEN quedan como alias.
// Si el proceso no heredo la var de su padre, se lee de la persistencia
// del OS (registro HKCU\Environment / ~/.profile).
const _sysEnv = (PLATFORM === 'win32' ? _envWin : _envLin);
const _env = (n) =>
  process.env[n] || _sysEnv.getSystemEnv(n) || '';

export const TOKEN = _env('GITHUB_PAT') || process.env.GH_TOKEN || '';
export const USER = _env('GITHUB_USER') || process.env.GH_USER || '';

// Lectura viva: si el proceso setea las vars en runtime (popup de la
// web -> /api/env) getSettings las ve sin reiniciar.
export function envCreds() {
  return {
    user: _env('GITHUB_USER') || process.env.GH_USER || '',
    pat: _env('GITHUB_PAT') || process.env.GH_TOKEN || '',
  };
}

// Rutas: GH_DATA_DIR pisa todo (datos fuera del codigo si se desea).
export const BASE_DIR = process.env.GH_DATA_DIR || APP_DIR;
export const DB_DIR = path.join(BASE_DIR, 'DATABASE');
export const DB_SCHEMA = path.join(APP_DIR, 'DATABASE', 'DATABASE.sql');
export const DB_PATH = path.join(DB_DIR, 'listener.db');
// Los clones van un nivel arriba del dir de datos, junto a la raiz del
// proyecto: DEPLOYER/REPOS-CLONADOS/<name>.
export const DOWNLOADS_DIR = path.join(path.dirname(BASE_DIR),
                                       'REPOS-CLONADOS');
export const LOG_FILE = path.join(BASE_DIR, 'listener.log');

// Docker / GHCR
export const REGISTRY = 'ghcr.io';
export const DOCKER_CONFIG = path.join(os.homedir(), '.ghcr-docker-config');
export const DESKTOP_SOCK = path.join(os.homedir(), '.docker', 'desktop', 'docker.sock');

// Servicio
export const POLL_INTERVAL = parseInt(process.env.GH_POLL_SECONDS || '60', 10);
export const TICK_SECONDS = 5; // granularidad para chequear flags de meta

// Web
export const INDEX_HTML = path.join(APP_DIR, 'WEB', 'index.html');
export const WEB_HOST = process.env.DEPLOYER_WEB_HOST || '0.0.0.0';
export const WEB_PORT = parseInt(process.env.DEPLOYER_WEB_PORT || '4848', 10);
