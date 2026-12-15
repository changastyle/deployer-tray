// firewall: abrir/bloquear un puerto entrante TCP.
// Interfaz comun:
//   soportado()                          -> bool (la impl existe en el OS)
//   portRule(port, action, password)     -> [error|null, nota|null]
//     action: 'allow' | 'deny' | 'none' (borra la regla);
//     password: para sudo (solo Linux)
import * as config from '../../config.js';
import * as linux from './linux.js';
import * as windows from './windows.js';

const impl = (config.PLATFORM === 'win32' ? windows : linux);

export const soportado = impl.soportado;
export const portRule = impl.portRule;
export const IMPLEMENTACION = (config.PLATFORM === 'win32'
                               ? 'windows' : 'linux');
