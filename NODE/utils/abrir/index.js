// abrir: abrir una carpeta en el gestor de archivos del OS.
// Interfaz comun:
//   carpeta(dest)  -> void (dispara el gestor, detached)
import * as config from '../../config.js';
import * as linux from './linux.js';
import * as windows from './windows.js';

const impl = (config.PLATFORM === 'win32' ? windows : linux);

export const carpeta = impl.carpeta;
export const IMPLEMENTACION = (config.PLATFORM === 'win32'
                               ? 'windows' : 'linux');
