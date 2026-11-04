"""Operaciones docker contra GHCR con credenciales aisladas.

Usa DOCKER_CONFIG propio (~/.ghcr-docker-config) para evitar el credential
store 'pass' del config del usuario, y DOCKER_HOST hacia Docker Desktop
si su socket existe (el config aislado caeria en el dockerd del sistema).
"""
import subprocess

from . import config


def docker_env() -> dict:
    env = {**__import__("os").environ, "DOCKER_CONFIG": str(config.DOCKER_CONFIG)}
    if config.DESKTOP_SOCK.exists():
        env["DOCKER_HOST"] = f"unix://{config.DESKTOP_SOCK}"
    return env


def _run(args: list, env: dict, stdin: str = None) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], env=env, input=stdin,
                          text=True, capture_output=True)


def login(registry: str, owner: str, token: str, env: dict) -> tuple[bool, str]:
    config.DOCKER_CONFIG.mkdir(parents=True, exist_ok=True)
    res = _run(["login", registry, "-u", owner, "--password-stdin"], env, stdin=token)
    return res.returncode == 0, (res.stderr or res.stdout).strip()


def pull(image: str, env: dict, on_progress=None) -> tuple[bool, str]:
    """Devuelve (ok, detalle). detalle = digest o ultima linea de error.
    on_progress(pct, detail) reporta % por capas completadas/totales."""
    proc = subprocess.Popen(["docker", "pull", image], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True)
    layers, done, last = set(), set(), ""
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            if "Digest:" in line:
                last = line  # preferir el Digest como detalle
            elif ":" in last or not last:
                last = line
            lid, _, status = line.partition(":")
            if status and " " not in lid:  # "<layer_id>: <estado>"
                layers.add(lid)
                if status.strip() in ("Pull complete", "Already exists",
                                      "Download complete"):
                    done.add(lid)
                if on_progress and layers:
                    on_progress(len(done) * 100 // len(layers), line)
        proc.wait()
    except BaseException:  # cancelado/error: no dejar pull zombie
        proc.kill()
        proc.wait()
        raise
    if on_progress:
        on_progress(100, last)
    return proc.returncode == 0, last
