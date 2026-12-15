// variables-de-entorno: persistir GITHUB_USER / GITHUB_PAT a nivel
// sistema (usuario). Estilo "interfaz + implementacion por OS":
// cada archivo de implementacion exporta la MISMA firma:
//
//   setSystemEnv(user, pat) -> [error|null, nota]
//
// y este index elige cual usar segun process.platform. Ademas aplica
// las vars a ESTE proceso para efecto inmediato.
import * as config from '../../config.js';
import * as linux from './linux.js';
import * as windows from './windows.js';

const impl = (config.PLATFORM === 'win32' ? windows : linux);

export function setSystemEnv(user, pat) {
  if (user) process.env.GITHUB_USER = user;
  if (pat) process.env.GITHUB_PAT = pat;
  return impl.setSystemEnv(user, pat);
}

export const IMPLEMENTACION = (config.PLATFORM === 'win32'
                               ? 'windows' : 'linux');
