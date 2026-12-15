// procesos: listar procesos y matarlos por PID. Interfaz comun:
//   listar()      -> [[pid, cmdline], ...]
//   matar(pid)    -> error|null
import * as config from '../../config.js';
import * as linux from './linux.js';
import * as windows from './windows.js';

const impl = (config.PLATFORM === 'win32' ? windows : linux);

export const listar = impl.listar;
export const matar = impl.matar;
export const IMPLEMENTACION = (config.PLATFORM === 'win32'
                               ? 'windows' : 'linux');
