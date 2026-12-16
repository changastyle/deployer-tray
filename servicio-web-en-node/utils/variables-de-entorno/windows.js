// Implementacion Windows de variables-de-entorno.
// Persiste las credenciales como variables de usuario del sistema
// via `setx` (HKCU\Environment): las ven las sesiones y procesos nuevos.
import { spawnSync } from 'node:child_process';

const VARS = [['GITHUB_USER', 'user'], ['GITHUB_PAT', 'pat']];

// Lee una variable de usuario del registro (HKCU\Environment). Sirve
// cuando el proceso fue lanzado desde un shell que no heredo el setx
// (p.ej. el tray o un bash ajeno a la sesion).
export function getSystemEnv(name) {
  const r = spawnSync('reg', ['query', 'HKCU\\Environment', '/v', name],
                      { encoding: 'utf-8' });
  if (r.status !== 0) return '';
  const m = /REG_(?:EXPAND_)?SZ\s+(.+)$/m.exec(r.stdout || '');
  return m ? m[1].trim() : '';
}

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
