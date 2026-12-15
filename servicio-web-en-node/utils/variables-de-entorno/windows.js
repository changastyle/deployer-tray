// Implementacion Windows de variables-de-entorno.
// Persiste las credenciales como variables de usuario del sistema
// via `setx` (HKCU\Environment): las ven las sesiones y procesos nuevos.
import { spawnSync } from 'node:child_process';

const VARS = [['GITHUB_USER', 'user'], ['GITHUB_PAT', 'pat']];

export function setSystemEnv(user, pat) {
  for (const [k, campo] of VARS) {
    const v = { user, pat }[campo];
    if (!v) continue;
    const r = spawnSync('setx', [k, v],
                        { encoding: 'utf-8', timeout: 10000 });
    if (r.status !== 0) {
      return [`setx ${k} fallo: ${(r.stderr || r.stdout || '').trim()}`,
              null];
    }
  }
  return [null,
          'Windows: variables de usuario persistentes (setx); '
          + 'las sesiones nuevas las ven'];
}
