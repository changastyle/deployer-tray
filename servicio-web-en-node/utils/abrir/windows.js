// Implementacion Windows de abrir: `explorer <carpeta>` detached.
import { spawn } from 'node:child_process';

export function carpeta(dest) {
  const p = spawn('explorer', [dest], { detached: true, stdio: 'ignore' });
  p.unref();
}
