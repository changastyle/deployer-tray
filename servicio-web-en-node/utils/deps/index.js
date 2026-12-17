// deps: estado e instalacion de dependencias del servicio, cargadas
// de dependencies/<os>/*.txt (un archivo por dependencia, con sus
// pasos check/cmd).
// Interfaz comun:
//   deps()                      -> {dep: {nombre, steps:[{label,ok,has_cmd}]}}
//   install(dep, step, password)-> [error|null]  arranca en background
//   status()                    -> {dep, running, done, ok, log}
import * as config from '../../config.js';
import * as linux from './linux.js';
import * as windows from './windows.js';

const impl = (config.PLATFORM === 'win32' ? windows : linux);

export const deps = impl.deps;
export const install = impl.install;
export const status = impl.status;
export const IMPLEMENTACION = (config.PLATFORM === 'win32'
                               ? 'windows' : 'linux');
