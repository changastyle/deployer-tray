// Implementacion Windows de docker-host: Docker Desktop ya registra el
// named pipe \\.\pipe\docker_engine como default del CLI -> no hay que
// setear DOCKER_HOST; solo el config aislado de credenciales.
import * as config from '../../config.js';

export function env() {
  return { DOCKER_CONFIG: config.DOCKER_CONFIG };
}
