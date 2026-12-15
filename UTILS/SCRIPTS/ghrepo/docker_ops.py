"""Operaciones docker contra GHCR con credenciales aisladas.

Usa DOCKER_CONFIG propio (~/.ghcr-docker-config) para evitar el credential
store 'pass' del config del usuario, y DOCKER_HOST hacia Docker Desktop
si su socket existe (el config aislado caeria en el dockerd del sistema).
"""
import json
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


# ---------------- relanzado tras pull ----------------

def _inspect(path: str, env: dict) -> dict:
    res = _run(["inspect", path], env)
    try:
        data = json.loads(res.stdout)
        return data[0] if data else {}
    except Exception:
        return {}


def _image_belongs(imgref: str, repo: str, env: dict, cache: dict) -> bool:
    """True si imgref (tag o ID) corresponde al repo de imagen dado.
    Cuando un pull nuevo deja la imagen vieja sin tag, docker ps muestra el
    ID: en ese caso se mira RepoDigests/RepoTags de la imagen vieja."""
    ref = imgref.lower()
    if ref.startswith(repo + ":") or ref == repo:
        return True
    if imgref in cache:
        return cache[imgref]
    info = _inspect(imgref, env)
    ok = False
    for tag in (info.get("RepoTags") or []):
        t = tag.lower()
        if t.rsplit("/", 1)[-1].startswith(repo + ":"):
            ok = True
    for dig in (info.get("RepoDigests") or []):
        d = dig.lower()
        if d.rsplit("/", 1)[-1].startswith(repo + "@"):
            ok = True
    cache[imgref] = ok
    return ok


def _run_args_from_inspect(info: dict, image: str) -> list:
    """Reconstruye `docker run` para un contenedor suelto (sin compose)
    a partir de su inspect, apuntando a la NUEVA imagen."""
    cfg = info.get("Config", {}) or {}
    host = info.get("HostConfig", {}) or {}
    name = (info.get("Name") or "").lstrip("/")
    args = ["run", "-d", "--name", name]
    rp = host.get("RestartPolicy") or {}
    if rp.get("Name") and rp["Name"] not in ("no", ""):
        args += ["--restart", rp["Name"]]
    net = host.get("NetworkMode")
    if net and net != "default":
        args += ["--network", net]
    for e in cfg.get("Env") or []:
        args += ["-e", e]
    for cport, binds in (host.get("PortBindings") or {}).items():
        for b in binds or []:
            hip = b.get("HostIp") or ""
            spec = (f"{hip}:" if hip else "") + f"{b['HostPort']}:{cport}"
            args += ["-p", spec]
    for b in host.get("Binds") or []:
        args += ["-v", b]
    for mp in host.get("Mounts") or []:  # named volumes (binds ya van por Binds)
        if mp.get("Type") == "volume" and mp.get("Source") \
                and mp.get("Destination"):
            args += ["-v", f"{mp['Source']}:{mp['Destination']}"]
    for k, v in (cfg.get("Labels") or {}).items():
        args += ["--label", f"{k}={v}"]
    args.append(image)
    return args


def relaunch(image: str, env: dict) -> list:
    """Tras un pull, recrea los contenedores que corren ESA imagen para que
    usen la version nueva (su uptime vuelve a 0).
    Devuelve los nombres relanzados.
    - contenedores compose -> `docker compose up -d` por project dir (solo
      recrea los servicios cuya imagen cambio)
    - contenedores sueltos -> rm + docker run reconstruido desde inspect"""
    repo = image.split(":", 1)[0].rsplit("/", 1)[-1].lower()
    res = _run(["ps", "-a", "--format", "{{.Names}}|{{.Image}}"], env)
    if res.returncode != 0:
        return []
    cache, names = {}, []
    for line in res.stdout.splitlines():
        name, _, img = line.partition("|")
        name, img = name.strip(), img.strip()
        if not name:
            continue
        if _image_belongs(img, repo, env, cache) or \
                name.lower().startswith(repo + "-") or \
                name.lower() == repo:
            names.append(name)
    if not names:
        return []
    relaunched, plain = [], []
    proj_dirs = set()
    for n in names:
        info = _inspect(n, env)
        labels = (info.get("Config") or {}).get("Labels") or {}
        wdir = labels.get("com.docker.compose.project.working_dir")
        if wdir:
            proj_dirs.add(wdir)
            relaunched.append(n)
        elif info:
            plain.append((n, info))
    for wd in proj_dirs:
        _run(["compose", "--project-directory", wd, "up", "-d"], env)
    for n, info in plain:
        args = _run_args_from_inspect(info, image)
        _run(["rm", "-f", n], env)
        if _run(args, env).returncode == 0:
            relaunched.append(n)
    return relaunched
