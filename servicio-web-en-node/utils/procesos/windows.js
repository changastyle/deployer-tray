// Implementacion Windows de procesos.
// listar() -> PowerShell Get-CimInstance Win32_Process (ps no existe);
// matar(pid) -> taskkill /T /F (mata el arbol del proceso).
import { spawnSync } from 'node:child_process';

export function listar() {
  try {
    const r = spawnSync('powershell', ['-NoProfile', '-Command',
      'Get-CimInstance Win32_Process | ForEach-Object '
      + '{ "$($_.ProcessId)`t$($_.CommandLine)" }'],
      { encoding: 'utf-8', timeout: 15000 });
    const out = [];
    for (const l of (r.stdout || '').split(/\r?\n/)) {
      const m = /^\s*(\d+)\t(.+)$/.exec(l);
      if (m) out.push([m[1], m[2].trim()]);
    }
    return out;
  } catch {
    return [];
  }
}

export function matar(pid) {
  try {
    const r = spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'],
                        { timeout: 10000 });
    return r.status === 0 ? null : `taskkill ${pid} fallo`;
  } catch (e) {
    return String(e);
  }
}
