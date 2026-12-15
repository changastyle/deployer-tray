// docker-host: variables de entorno para llamar al CLI de docker.
// Interfaz comun:
//   env() -> {DOCKER_CONFIG, DOCKER_HOST?}  (merged sobre process.env)
import * as config from '../../config.js';
import * as linux from './linux.js';
import * as windows from './windows.js';

const impl = (config.PLATFORM === 'win32' ? windows : linux);

export const env = impl.env;
export const IMPLEMENTACION = (config.PLATFORM === 'win32'
                               ? 'windows' : 'linux');
