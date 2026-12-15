// Implementacion Linux de firewall: `ufw allow|deny <port>/tcp`.
// Escalada: password -> sudo -S; sino sudo -n, pkexec o directo.
import { spawnSync } from 'node:child_process';

function _which(cmd) {
  const r = spawnSync('which', [cmd], { encoding: 'utf-8' });
  return r.status === 0;
}

export function soportado() {
  return _which('ufw');
}

function _verify(p, password) {
  try {
    const r = spawnSync('sudo', ['-S', '-p', '', 'ufw', 'status'],
                        { input: (password || '') + '\n',
                          encoding: 'utf-8', timeout: 30000 });
    const out = r.stdout || '';
    if (out.includes('Status: inactive')) {
      return 'ufw esta INACTIVO: la regla quedo pero no se aplica';
    }
    if (out.includes(`${p}/tcp`)) {
      return 'verificado: la regla figura activa en ufw status';
    }
    return 'la regla no aparece en ufw status';
  } catch {
    return null;
  }
}

// portRule(p, 'allow'|'deny'|'none', password) -> [error|null, nota|null]
// 'none' = borrar la regla allow existente.
export function portRule(port, action, password) {
  if (!soportado()) return ['ufw no esta instalado', null];
  const rule = action === 'none'
    ? ['ufw', 'delete', 'allow', `${port}/tcp`]
    : ['ufw', action, `${port}/tcp`];
  if (password) {
    try {
      const r = spawnSync('sudo', ['-S', '-k', '-p', '', ...rule], {
        input: password + '\n', encoding: 'utf-8', timeout: 60000,
      });
      if (r.status === 0) return [null, _verify(port, password)];
      return [(r.stderr || r.stdout || 'sudo fallo').trim(), null];
    } catch (e) {
      return [String(e), null];
    }
  }
  let last = '';
  for (const prefix of [['sudo', '-n'], ['pkexec'], []]) {
    try {
      const [cmd, args] = prefix.length
        ? [prefix[0], [...prefix.slice(1), ...rule]]
        : [rule[0], rule.slice(1)];
      const r = spawnSync(cmd, args,
                          { encoding: 'utf-8', timeout: 60000 });
      if (r.status === 0) return [null, null];
      last = (r.stderr || r.stdout || '').trim();
    } catch {
      continue;
    }
  }
  return [last || 'ufw requiere permisos de root', null];
}
