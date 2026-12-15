// Implementacion Linux/macOS de procesos.
// listar() -> `ps -eo pid= -o args=`; matar(pid) -> `kill`.
import { spawnSync } from 'node:child_process';

export function listar() {
  try {
    const r = spawnSync('ps', ['-eo', 'pid=', '-o', 'args='],
                        { encoding: 'utf-8', timeout: 5000 });
    const out = [];
    for (const l of (r.stdout || '').split('\n')) {
      const m = /^\s*(\S+)\s+(.+)$/.exec(l);
      if (m) out.push([m[1], m[2]]);
    }
    return out;
  } catch {
    return [];
  }
}

export function matar(pid) {
  try {
    const r = spawnSync('kill', [String(pid)], { timeout: 5000 });
    return r.status === 0 ? null : `kill ${pid} fallo`;
  } catch (e) {
    return String(e);
  }
}
