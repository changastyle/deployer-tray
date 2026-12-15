// autostart: arranque automatico del servicio al iniciar sesion.
// Interfaz comun:
//   enabled()           -> bool
//   set(on, exe, arg)   -> error|null   (exe+arg = comando a lanzar)
import * as config from '../../config.js';
import * as linux from './linux.js';
import * as windows from './windows.js';

const impl = (config.PLATFORM === 'win32' ? windows : linux);

export const enabled = impl.enabled;
export const set = impl.set;
export const IMPLEMENTACION = (config.PLATFORM === 'win32'
                               ? 'windows' : 'linux');
