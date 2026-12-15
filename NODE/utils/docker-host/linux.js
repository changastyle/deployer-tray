// Implementacion Linux/macOS de docker-host: DOCKER_HOST apunta al
// socket unix de Docker Desktop si existe (~/.docker/desktop/docker.sock).
import fs from 'node:fs';
import * as config from '../../config.js';

export function env() {
  const env = { DOCKER_CONFIG: config.DOCKER_CONFIG };
  if (fs.existsSync(config.DESKTOP_SOCK)) {
    env.DOCKER_HOST = `unix://${config.DESKTOP_SOCK}`;
  }
  return env;
}
