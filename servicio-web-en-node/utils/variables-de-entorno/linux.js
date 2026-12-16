// Implementacion Linux/macOS de variables-de-entorno.
// Persiste las credenciales como `export` en un bloque idempotente de
// ~/.profile (se reemplaza, no se duplica): las ven los logins nuevos.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const BLOCK_RX =
  /\n?# >>> deployer env >>>[\s\S]*?# <<< deployer env <<<\n?/g;

const shq = (s) => `'${String(s).replace(/'/g, `'\\''`)}'`;

// Lee una var `export NAME=...` de ~/.profile (deshace el quoting shq).
// Sirve cuando el proceso no heredo la variable de su padre.
export function getSystemEnv(name) {
  try {
    const txt = fs.readFileSync(path.join(os.homedir(), '.profile'),
                                'utf8');
    const m = new RegExp(`^export ${name}=(.*)$`, 'm').exec(txt);
    if (!m) return '';
    let v = m[1].trim();
    if (v.startsWith("'") && v.endsWith("'"))
      v = v.slice(1, -1).replace(/'\\''/g, "'");
    else if (v.startsWith('"') && v.endsWith('"')) v = v.slice(1, -1);
    return v;
  } catch { return ''; }
}

export function setSystemEnv(user, pat) {
  try {
    const p = path.join(os.homedir(), '.profile');
    let cur = '';
    try { cur = fs.readFileSync(p, 'utf8'); } catch { /* no existe */ }
    cur = cur.replace(BLOCK_RX, '');
    const lines = ['# >>> deployer env >>>'];
    if (user) lines.push(`export GITHUB_USER=${shq(user)}`);
    if (pat) lines.push(`export GITHUB_PAT=${shq(pat)}`);
    lines.push('# <<< deployer env <<<');
    if (cur && !cur.endsWith('\n')) cur += '\n';
    fs.writeFileSync(p, cur + lines.join('\n') + '\n');
    return [null, 'Linux: export agregado a ~/.profile (nuevos logins)'];
  } catch (e) {
    return [`escribir ~/.profile fallo: ${e.message || e}`, null];
  }
}
