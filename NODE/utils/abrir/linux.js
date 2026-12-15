// Implementacion Linux/macOS de abrir: gestor de archivos con
// `open` (mac) o `xdg-open` (linux), detached.
import { spawn } from 'node:child_process';
import * as config from '../../config.js';

export function carpeta(dest) {
  const cmd = config.PLATFORM === 'darwin' ? 'open' : 'xdg-open';
  const p = spawn(cmd, [dest], { detached: true, stdio: 'ignore' });
  p.unref();
}
