// Implementacion Windows de firewall: reglas entrantes via netsh.
// netsh advfirewall requiere admin: si falla por permisos se reintenta
// elevado (UAC) con un .cmd temporal + Start-Process -Verb RunAs.
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const RULE = (p) => `Deployer ${p}`;

function netsh(args) {
  return spawnSync('netsh', args, { encoding: 'utf-8', timeout: 30000 });
}

function ruleExists(port) {
  const r = netsh(['advfirewall', 'firewall', 'show', 'rule',
                   `name=${RULE(port)}`]);
  return r.status === 0 && !/No rules match/i.test(r.stdout || '');
}

// Corre los comandos netsh elevados (UAC). true si la regla quedo.
function elevated(cmds, port, shouldExist) {
  const f = path.join(os.tmpdir(), `deployer-fw-${port}.cmd`);
  fs.writeFileSync(f, cmds.join('\r\n') + '\r\n');
  try {
    spawnSync('powershell', ['-NoProfile', '-Command',
      `Start-Process cmd -Verb RunAs -Wait -ArgumentList '/c','"${f}"'`],
      { encoding: 'utf-8', timeout: 120000 });
    return shouldExist ? ruleExists(port) : !ruleExists(port);
  } finally {
    fs.rmSync(f, { force: true });
  }
}

export function soportado() {
  const r = spawnSync('where', ['netsh'], { encoding: 'utf-8' });
  return r.status === 0;
}

// portRule(p, 'allow'|'deny'|'none', _passwordIgnorado)
// 'none' = borrar la regla del puerto. -> [error|null, nota|null]
export function portRule(port, action) {
  const del = ['advfirewall', 'firewall', 'delete', 'rule',
               `name=${RULE(port)}`];
  if (action === 'none') {
    if (netsh(del).status === 0 || !ruleExists(port)) return [null, null];
    return elevated([`netsh ${del.join(' ')}`], port, false)
      ? [null, 'aplicado con elevacion (UAC)']
      : ['netsh fallo o requiere admin (UAC cancelado)', null];
  }
  const add = ['advfirewall', 'firewall', 'add', 'rule',
    `name=${RULE(port)}`, 'dir=in',
    action === 'deny' ? 'action=block' : 'action=allow',
    'protocol=TCP', `localport=${port}`];
  if (netsh(del).status === 0 && netsh(add).status === 0) return [null, null];
  const ok = elevated([`netsh ${del.join(' ')}`, `netsh ${add.join(' ')}`],
                      port, true);
  if (ok) return [null, 'aplicado con elevacion (UAC)'];
  const out = 'netsh fallo o requiere admin (UAC cancelado)';
  return [out, null];
}
