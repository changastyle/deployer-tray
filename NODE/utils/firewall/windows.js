// Implementacion Windows de firewall: reglas entrantes via netsh
// (necesita consola elevada; si no, devuelve el error de netsh).
import { spawnSync } from 'node:child_process';

const RULE = (p) => `Deployer ${p}`;

export function soportado() {
  const r = spawnSync('where', ['netsh'], { encoding: 'utf-8' });
  return r.status === 0;
}

// portRule(p, 'allow'|'deny'|'none', _passwordIgnorado)
// 'none' = borrar la regla del puerto. -> [error|null, nota|null]
export function portRule(port, action) {
  // si ya existia una regla para el puerto, la limpia antes
  const del = spawnSync('netsh',
    ['advfirewall', 'firewall', 'delete', 'rule', `name=${RULE(port)}`],
    { encoding: 'utf-8', timeout: 30000 });
  if (action === 'none') {
    return del.status === 0 ? [null, null]
                            : ['netsh fallo o requiere admin', null];
  }
  const args = ['advfirewall', 'firewall', 'add', 'rule',
    `name=${RULE(port)}`, 'dir=in',
    action === 'deny' ? 'action=block' : 'action=allow',
    'protocol=TCP', `localport=${port}`];
  const r = spawnSync('netsh', args,
                      { encoding: 'utf-8', timeout: 30000 });
  if (r.status === 0) return [null, null];
  const out = (r.stderr || r.stdout || '').trim();
  return [out || 'netsh requiere consola elevada (administrador)', null];
}
