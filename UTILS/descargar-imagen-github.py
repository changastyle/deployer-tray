#!/usr/bin/env python3
"""Levanta un contenedor desde una imagen de GHCR autenticandose con el PAT.

Uso:
    python descargar-imagen-github.py ghcr.io/changastyle/clocker-ws:0.2.4

- Token: variable de entorno GH_TOKEN (o el valor por defecto).
- Credenciales: ~/.ghcr-docker-config (aisladas de ~/.docker/config.json,
  evitando el problema del credential store 'pass').
- Apunta a Docker Desktop si su socket existe; si no, al dockerd del sistema.
- Publica automaticamente los puertos que expone la imagen (mismo puerto host).
- Si ya existe un contenedor con el mismo nombre, lo reemplaza.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

TOKEN = os.environ.get("GH_TOKEN", "***REMOVED***")
DOCKER_CONFIG = Path.home() / ".ghcr-docker-config"
DESKTOP_SOCK = Path.home() / ".docker" / "desktop" / "docker.sock"


def parse_image(image: str) -> tuple[str, str, str]:
    """Devuelve (registry, owner, nombre) de ghcr.io/owner/repo:tag."""
    parts = image.split("/")
    if len(parts) < 3 or "." not in parts[0]:
        sys.exit(
            f"Referencia invalida: {image!r}\n"
            "Formato esperado: <registry>/<owner>/<imagen>:<tag>"
        )
    name = re.sub(r"[^a-zA-Z0-9_.-]+", "-", parts[-1].split(":")[0])
    return parts[0], parts[1], name


def docker_env() -> dict:
    env = {**os.environ, "DOCKER_CONFIG": str(DOCKER_CONFIG)}
    # El config aislado no hereda el contexto 'desktop-linux' del usuario y
    # caeria en el dockerd del sistema. DOCKER_HOST apunta directo a Desktop.
    if DESKTOP_SOCK.exists():
        env["DOCKER_HOST"] = f"unix://{DESKTOP_SOCK}"
    return env


def docker(args: list, env: dict, stdin: str = None,
           capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", *args], env=env, input=stdin, text=True,
        capture_output=capture,
    )


def exposed_ports(image: str, env: dict) -> list:
    res = docker(["image", "inspect", image, "--format",
                  "{{json .Config.ExposedPorts}}"], env, capture=True)
    if res.returncode != 0 or res.stdout.strip() in ("", "null"):
        return []
    return [p.split("/")[0] for p in json.loads(res.stdout)]


def main() -> None:
    prog = Path(sys.argv[0]).name
    if len(sys.argv) != 2:
        sys.exit(
            f"Uso: {prog} <registry>/<owner>/<imagen>:<tag>\n"
            f"Ej:  {prog} ghcr.io/changastyle/clocker-ws:0.2.4"
        )

    image = sys.argv[1]
    registry, owner, name = parse_image(image)

    if shutil.which("docker") is None:
        sys.exit("Error: docker no esta instalado o no esta en el PATH")

    DOCKER_CONFIG.mkdir(parents=True, exist_ok=True)
    env = docker_env()

    print(f"[1/4] docker login {registry} (usuario: {owner})", flush=True)
    if docker(["login", registry, "-u", owner, "--password-stdin"],
              env, stdin=TOKEN).returncode != 0:
        sys.exit("Fallo docker login")

    if docker(["image", "inspect", image], env, capture=True).returncode == 0:
        print(f"[2/4] imagen ya descargada: {image}", flush=True)
    else:
        print(f"[2/4] docker pull {image}", flush=True)
        if docker(["pull", image], env).returncode != 0:
            sys.exit("Fallo docker pull")

    ports = exposed_ports(image, env)
    port_args = [a for p in ports for a in ("-p", f"{p}:{p}")]

    print(f"[3/4] removiendo contenedor previo '{name}' (si existe)", flush=True)
    docker(["rm", "-f", name], env, capture=True)

    cmd = ["run", "-d", "--name", name, *port_args, image]
    print(f"[4/4] docker {' '.join(cmd)}", flush=True)
    res = docker(cmd, env, capture=True)
    if res.returncode != 0:
        sys.stderr.write(res.stderr)
        sys.exit("Fallo docker run")

    print(f"\nOK - contenedor '{name}' corriendo ({res.stdout.strip()[:12]})", flush=True)
    if ports:
        print("  puertos: " + ", ".join(f"{p}:{p}" for p in ports), flush=True)
    print(f"  logs:  docker logs -f {name}", flush=True)
    print(f"  stop:  docker stop {name}", flush=True)


if __name__ == "__main__":
    main()
