// Implementacion Windows de autostart: valor "Deployer" en
// HKCU\Software\Microsoft\Windows\CurrentVersion\Run via `reg`.
// (En Windows no sirve el .desktop de XDG.)
import { spawnSync } from 'node:child_process';

const KEY = 'HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run';
const NAME = 'Deployer';

export function enabled() {
  const r = spawnSync('reg', ['query', KEY, '/v', NAME],
                      { encoding: 'utf-8', timeout: 10000 });
  return r.status === 0;
}

export function set(on, exe, arg) {
  if (on) {
    const r = spawnSync('reg',
      ['add', KEY, '/v', NAME, '/t', 'REG_SZ', '/d',
       `"${exe}" "${arg}"`, '/f'],
      { encoding: 'utf-8', timeout: 10000 });
    if (r.status !== 0) {
      return (r.stderr || r.stdout || 'reg add fallo').trim();
    }
  } else {
    spawnSync('reg', ['delete', KEY, '/v', NAME, '/f'],
              { encoding: 'utf-8', timeout: 10000 });
  }
  return null;
}
