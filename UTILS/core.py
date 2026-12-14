"""Capa comun de DEPLOYER: estado y acciones compartidas por las UIs.

Sin imports de UI aca: la tray GTK (deployer.py) y la web :4848
(UTILS/web-manager-deployer.py) consumen `build_snapshot()` para pintar
y las acciones de mas abajo (follow, clone, play/stop, settings, docker).

Import dual: funciona como paquete `UTILS.core` (desde la raiz del
proyecto) o como `core` plano (sys.path apuntando a UTILS/, como
hace service.py).
"""
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

try:
    from .ghrepo.db import DB
except ImportError:  # corrido plano: sys.path = UTILS/
    from ghrepo.db import DB

KIND_LABEL = {"repo": "repo completo", "image": "imagen docker",
              "release": "release"}

DOCKER_TTL = 10        # segundos de cache del snapshot de docker
PENDING = {}           # clave (full_name o nombre contenedor) -> texto en curso
_CLONING = set()       # full_names con clone/update pedido desde una UI


def _run(cmd: list, timeout: int) -> str:
    return subprocess.run(cmd, capture_output=True, text=True,
                          timeout=timeout).stdout


# ---------------- formato ----------------

def fmt_ports_list(s: str) -> list:
    """'0.0.0.0:4111->1111/tcp, :::4111->1111/tcp, 3306/tcp' ->
    ['4111', '3306'] (solo puerto exterior, dedup ipv4/ipv6)."""
    out = []
    for part in s.split(","):
        part = part.strip()
        m = re.search(r":(\d+)->\d+", part) if "->" in part \
            else re.match(r"(\d+)/", part)
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out


def port_binds(s: str) -> dict:
    """Clasifica cada puerto del host por su bind IP (de `docker ps` Ports):
    '0.0.0.0:8080->8080/tcp' -> 'pub'  (expuesto publicamente)
    '127.0.0.1:3306->3306/tcp' -> 'local' (solo localhost)
    '3306/tcp' (sin ->) -> 'int' (ni siquiera publicado al host).
    Sin root y mas veraz que ufw: docker puentea ufw via su cadena
    iptables, asi que el bind IP es la exposicion real."""
    rank = {"pub": 2, "local": 1, "int": 0}
    out = {}
    for part in s.split(","):
        part = part.strip()
        if "->" in part:
            host = part.split("->", 1)[0]
            m = re.search(r":(\d+)$", host)
            if not m:
                continue
            ip = host.rsplit(":", 1)[0].strip("[]")
            st = "local" if ip.startswith("127.") else "pub"
            p = m.group(1)
            if p not in out or rank[st] > rank[out[p]]:
                out[p] = st
        else:
            m = re.match(r"(\d+)/", part)
            if m and m.group(1) not in out:
                out[m.group(1)] = "int"
    return out


def fmt_ports(s: str) -> str:
    return " · ".join(fmt_ports_list(s))


def started_ago(status: str) -> str:
    """'Up 12 hours' -> 'hace 12 h'; 'Exited ...' -> ''."""
    if not status.lower().startswith("up"):
        return ""
    ago = status[3:].strip()
    if "less than" in ago.lower():
        return "hace <1 s"
    ago = re.sub(r"about an hour", "1 hours", ago, flags=re.I)
    ago = re.sub(r"about", "~", ago, flags=re.I)
    ago = re.sub(r"seconds?", "s", ago)
    ago = re.sub(r"minutes?", "min", ago)
    ago = re.sub(r"hours?", "h", ago)
    ago = re.sub(r"days?", "d", ago)
    ago = re.sub(r"weeks?", "sem", ago)
    ago = re.sub(r"months?", "mes", ago)
    return f"hace {ago.strip()}"


def dir_mtime(p) -> str | None:
    """'YYYY-MM-DD HH:MM:SS' del mtime de la carpeta, o None."""
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S",
                             time.localtime(p.stat().st_mtime))
    except OSError:
        return None


_SZ_UNIT = {"B": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}


def _size_bytes(s: str) -> int:
    """'385MB' / '10.3GB' / '4.5kB' de docker images -> bytes (0 si no)."""
    m = re.match(r"([\d.]+)\s*([KMGT]?i?B|kB)", (s or "").strip(), re.I)
    if not m:
        return 0
    u = m.group(2).upper().replace("IB", "B")
    return int(float(m.group(1)) * _SZ_UNIT.get(u, 1))


def fmt_size_total(b: int) -> str:
    """Bytes -> '754MB' / '1.5GB' para la celda de resumen del padre."""
    if b >= 1e9:
        return f"{b / 1e9:.1f}".rstrip("0").rstrip(".") + "GB"
    if b >= 1e6:
        return f"{b / 1e6:.0f}MB"
    if b >= 1e3:
        return f"{b / 1e3:.0f}kB"
    return f"{b}B"


def _up_secs(st: str) -> float | None:
    """'Up 5 minutes' -> 300; 'Up About an hour' -> 3600; None si no corre."""
    s = (st or "").lower()
    if not s.startswith("up"):
        return None
    if "less than" in s:
        return 0.5
    if "about an hour" in s:
        return 3600.0
    m = re.search(r"up (?:about )?(\d+) (\w+)", s)
    if not m:
        return None
    n, u = int(m.group(1)), m.group(2)
    factor = next((f for k, f in (("week", 604800), ("day", 86400),
                                  ("hour", 3600), ("minute", 60),
                                  ("second", 1)) if u.startswith(k)), 1)
    return float(n * factor)


def _ago_secs(s: str) -> float | None:
    """'9 days ago' -> 777600; 'About an hour ago' -> 3600; None si no."""
    t = (s or "").lower()
    if "less than" in t:
        return 0.5
    if "about an hour" in t:
        return 3600.0
    m = re.search(r"(\d+)\s+(\w+)s?\s+ago", t)
    if not m:
        return None
    n, u = int(m.group(1)), m.group(2)
    factor = next((f for k, f in (("year", 31536000), ("month", 2592000),
                                  ("week", 604800), ("day", 86400),
                                  ("hour", 3600), ("minute", 60),
                                  ("second", 1)) if u.startswith(k)), 0)
    return float(n * factor) if factor else None


def common_prefix(names: list) -> str:
    """Prefijo comun de nombres de contenedores (p.ej.
    'compose-clinicapp-prod')."""
    if not names:
        return ""
    p = names[0]
    for n in names[1:]:
        while not n.startswith(p):
            p = p[:-1]
    return p.rstrip("-_.")


def mask_token(token: str) -> str:
    if not token:
        return "(vacio)"
    return token[:7] + "..." + token[-4:] if len(token) > 15 else "***"


# ---------------- docker ----------------

class DockerState:
    """Cache de `docker ps -a` + `docker images` (TTL DOCKER_TTL)."""

    def __init__(self):
        self.t = 0.0
        self.containers = []  # dicts {id,img,name,st,ports,ports_l,up,tag,created,size,ago,low}
        self.images = set()   # repos de imagen en minuscula (sin tag)
        self.imginfo = {}     # "repo:tag" -> (created, size)
        self.restart = {}     # nombre contenedor -> politica restart

    def invalidate(self) -> None:
        self.t = 0.0

    def refresh(self) -> None:
        if time.monotonic() - self.t < DOCKER_TTL:
            return
        self.t = time.monotonic()
        try:
            out = _run(["docker", "ps", "-a", "--format",
                        "{{.ID}}|{{.Image}}|{{.Names}}|{{.Status}}|{{.Ports}}"],
                       5)
            conts = []
            for l in out.splitlines():
                p = l.split("|")
                if len(p) != 5:
                    continue
                cid, img, name, st, ports = (x.strip() for x in p)
                binds = port_binds(ports)
                tail = img.rsplit("/", 1)[-1]
                conts.append({
                    "id": cid, "img": img, "name": name, "st": st,
                    "ports": fmt_ports(ports),
                    "ports_l": fmt_ports_list(ports),
                    "ports_pub": [p for p, s in binds.items()
                                  if s == "pub"],
                    "ports_local": [p for p, s in binds.items()
                                    if s == "local"],
                    "up": st.lower().startswith("up"),
                    "ago": started_ago(st),
                    "tag": tail.split(":", 1)[1] if ":" in tail else "latest",
                    "low": f"{img} {name}".lower(),
                })
            self.containers = conts
            self.restart = {}
            try:
                out2 = _run(
                    ["docker", "inspect", "-f",
                     "{{.Name}}|{{.HostConfig.RestartPolicy.Name}}"]
                    + [c["name"] for c in conts], 10)
                for l in out2.splitlines():
                    n, _, pol = l.partition("|")
                    self.restart[n.lstrip("/")] = pol
            except Exception:
                pass
            out = _run(["docker", "images", "--format",
                        "{{.ID}}|{{.Repository}}:{{.Tag}}|{{.CreatedSince}}|{{.Size}}"],
                       5)
            self.images = set()
            self.imginfo = {}
            for l in out.splitlines():
                p = l.split("|")
                if len(p) != 4:
                    continue
                iid, rt, cs, sz = (x.strip() for x in p)
                self.imginfo[rt] = (cs, sz)
                if iid:
                    # contenedor cuya imagen quedo <none> tras un pull:
                    # docker ps la reporta por ID
                    self.imginfo.setdefault(iid, (cs, sz))
                repo = rt.rsplit(":", 1)[0]
                self.images.add(repo.lower())
                if repo != "<none>":
                    # docker ps puede reportar la imagen sin tag
                    self.imginfo.setdefault(repo, (cs, sz))
            for c in self.containers:
                c["created"], c["size"] = \
                    self.imginfo.get(c["img"], ("—", "—"))
        except Exception:
            self.containers = []
            self.images = set()
            self.imginfo = {}


DOCKER = DockerState()


def repo_dir_exists(d: Path) -> bool:
    try:
        return d.exists() and any(d.iterdir())
    except OSError:
        return False


# exes que NO cuentan como 'app corriendo' aunque lleven el path del
# repo en su cmdline (gestores de archivos / aperturas / editores)
_OPENER_EXES = {
    "xdg-open", "gio", "kde-open", "kde-open5", "exo-open",
    "nautilus", "nemo", "caja", "thunar", "dolphin", "konqueror",
    "pcmanfm", "pcmanfm-qt", "krusader", "doublecmd", "peony",
    "dde-file-manager", "code", "codium",
}


def _is_opener(args: str) -> bool:
    """True si el proceso es un gestor/apertura, no la app del repo."""
    try:
        return os.path.basename(args.split(None, 1)[0]) in _OPENER_EXES
    except (IndexError, AttributeError):
        return False


def list_procs() -> list:
    """[(pid, args)] de `ps -eo pid= -o args=`; [] si falla."""
    try:
        out = _run(["ps", "-eo", "pid=", "-o", "args="], 5)
        return [l.strip().split(None, 1) for l in out.splitlines()
                if len(l.strip().split(None, 1)) == 2]
    except Exception:
        return []


def match_repo(repo, low: str) -> bool:
    """Matchea el repo contra texto libre ya en minuscula
    ('imagen nombre' de contenedor, nombre de imagen...)."""
    slug = repo["name"].lower()
    toks = [t for t in slug.split("-") if len(t) > 3]
    return slug in low or any(k in low for k in toks)


# ---------------- snapshot ----------------

def _repo_item(r, d: Path, exists: bool, prog: dict, lasts: dict,
               procs: list, ufw: set = frozenset(),
               ufw_d: set = frozenset()) -> dict:
    """Item de repo listo para renderizar (JSON-safe)."""
    try:
        jars = list(d.glob("*.jar")) if exists else []
    except OSError:
        jars = []
    conts = []
    for c in DOCKER.containers:
        if match_repo(r, c["low"]):
            c2 = {k: v for k, v in c.items() if k != "low"}
            c2["pend"] = PENDING.get(c["name"])
            c2["ports_ufw"] = [p for p in c2.get("ports_l", [])
                               if str(p) in ufw]
            c2["ports_denied"] = [p for p in c2.get("ports_l", [])
                                  if str(p) in ufw_d]
            conts.append(c2)
    run_hits = [c for c in conts if c["up"]]
    stopped = [c for c in conts if not c["up"]]
    # resumen del padre cuando hay varios contenedores
    sum_size = min_ago = min_created = run_state = ""
    n_ports = 0
    if len(conts) > 1:
        n_ports = len({p for c in conts for p in c["ports_l"]})
        tot = sum(_size_bytes(c.get("size", "")) for c in conts)
        sum_size = fmt_size_total(tot) if tot else "—"
        crs = [(t, c.get("created", "")) for c in conts
               if (t := _ago_secs(c.get("created", ""))) is not None]
        min_created = min(crs)[1] if crs else "—"
        ups = [(t, c["ago"]) for c in run_hits
               if (t := _up_secs(c["st"])) is not None]
        min_ago = (min(ups)[1] if ups
                   else (run_hits[0]["ago"] if run_hits else ""))
        run_state = ("all" if len(run_hits) == len(conts)
                     else "partial" if run_hits else "none")
    has_img = bool(conts) or any(
        match_repo(r, i) for i in DOCKER.images)
    dstr = str(d)
    has_compose = exists and any(
        (d / f).exists() for f in
        ("compose.yaml", "compose.yml",
         "docker-compose.yaml", "docker-compose.yml"))
    proc_hits = [pid for pid, args in procs
                 if dstr in args and not _is_opener(args)]
    running = bool(run_hits or proc_hits)
    if run_hits:
        run_kind = "running"
    elif proc_hits:
        run_kind = "jar_proc" if jars else "proc"
    elif stopped:
        run_kind = "stopped"
    elif has_img:
        run_kind = "image"
    elif jars:
        run_kind = "jar"
    elif exists and (d / ".git").exists():
        run_kind = "clone"
    else:
        run_kind = "none"
    p = prog.get(r["id"])
    return {
        "id": r["id"], "name": r["name"], "full_name": r["full_name"],
        "followed": bool(r["followed"]),
        "html_url": r["html_url"], "private": bool(r["private"]),
        "dir": dstr, "exists": exists,
        "last": lasts.get(r["id"]) or (exists and dir_mtime(d)) or None,
        "last_dl": lasts.get(r["id"]),
        "conts": conts,
        "prefix": common_prefix([c["name"] for c in conts])
        if len(conts) > 1 else "",
        "allauto": bool(conts) and all(
            DOCKER.restart.get(c["name"], "")
            in ("always", "unless-stopped") for c in conts),
        "running": running, "run_kind": run_kind,
        "sum_size": sum_size, "min_ago": min_ago,
        "min_created": min_created,
        "n_ports": n_ports,
        "run_state": run_state,
        "procs": proc_hits,
        "can_play": not run_hits and (
            bool(stopped) or has_compose or
            bool(jars and not proc_hits)),
        "pend": PENDING.get(r["full_name"]),
        "error": _err(r["full_name"]),
        "cloning": r["full_name"] in _CLONING,
        "prog": ({"kind": p["kind"], "pct": p["pct"],
                  "detail": p["detail"],
                  "label": KIND_LABEL.get(p["kind"], p["kind"])}
                 if p else None),
    }


def build_snapshot(q: str = "", local_only: bool = True) -> dict:
    """Estado completo de la app para cualquier UI (dict JSON-safe).
    Reune: repos filtrados, contenedores/imagenes docker, procesos,
    progreso de descargas, ultimas descargas y ultima sync."""
    q = (q or "").strip().lower()
    DOCKER.refresh()
    with DB() as db:
        allr = db.list_repos()
        prog = {p["repo_id"]: p for p in db.all_progress()}
        lasts = db.last_downloads_map()
        last_sync = db.get_meta("last_sync_at", "")
        ufw_open = {p.strip() for p in
                    db.get_meta("ufw_open", "").split(",") if p.strip()}
        ufw_denied = {p.strip() for p in
                      db.get_meta("ufw_denied", "").split(",")
                      if p.strip()}
        downloads = [dict(d) for d in db.last_downloads(10)]
        dirs = {r["full_name"]: db.repo_dir(r) for r in allr}
    procs = list_procs()
    repos = []
    nrun = 0
    for r in allr:
        d = dirs[r["full_name"]]
        exists = repo_dir_exists(d)
        if q not in r["full_name"].lower():
            continue
        if local_only and not exists:
            continue
        item = _repo_item(r, d, exists, prog, lasts, procs,
                          ufw_open, ufw_denied)
        repos.append(item)
        nrun += 1 if item["running"] else 0
    return {"total": len(repos), "total_all": len(allr), "running": nrun,
            "repos": repos, "last_sync": last_sync,
            "downloads": downloads, "ts": int(time.time())}


# ---------------- acciones ----------------

_ERRORS = {}   # full_name -> (ts, msg) — visible ~120s en la UI


def _pend(key: str, txt: str) -> None:
    """Marca una accion en curso y fuerza refresco del cache docker."""
    _ERRORS.pop(key, None)   # nueva accion: descartar error anterior
    PENDING[key] = txt
    DOCKER.invalidate()


def _unpend(key: str) -> None:
    PENDING.pop(key, None)
    DOCKER.invalidate()


def _fail(fn: str, raw) -> None:
    """Guarda la ultima linea util de stderr/stdout como error visible."""
    txt = raw.decode(errors="replace") if isinstance(raw, bytes) \
        else str(raw or "")
    lines = [l.strip() for l in txt.splitlines() if l.strip()]
    _ERRORS[fn] = (time.time(), (lines[-1] if lines else "error")[:140])


def _err(fn: str):
    e = _ERRORS.get(fn)
    if not e:
        return None
    if time.time() - e[0] > 120:
        _ERRORS.pop(fn, None)
        return None
    return e[1]


def _bg(fn, *args) -> None:
    threading.Thread(target=fn, args=args, daemon=True).start()


def toggle_follow(full_name: str):
    """Alterna la estrella. Devuelve el nuevo estado (None si no existe)."""
    with DB() as db:
        rows = [r for r in db.list_repos() if r["full_name"] == full_name]
        if not rows:
            return None
        new = not rows[0]["followed"]
        db.set_followed(full_name, new)
        return new


def request_sync() -> None:
    with DB() as db:
        db.set_meta("refresh_requested", "1")


def stop_service() -> None:
    with DB() as db:
        db.set_meta("stop_service", "1")


_SERVICE_PY = Path(__file__).resolve().parent / "service.py"
_SVC_RX = re.compile(r"(^|[/\s])service\.py(\s|$)")


def service_running() -> bool:
    """True si hay un proceso UTILS/service.py vivo."""
    try:
        return any(_SVC_RX.search(args) for _, args in list_procs())
    except Exception:
        return False


def start_service() -> None:
    """Lanza UTILS/service.py detached (si ya corre no hace nada).
    El propio servicio pone stop_service=0 y levanta la web."""
    if service_running():
        return
    subprocess.Popen(
        [sys.executable, str(_SERVICE_PY)],
        cwd=str(_SERVICE_PY.parent.parent),  # raiz del proyecto
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True)


def request_clone(full_name: str) -> None:
    """Clona/actualiza el repo directamente desde la UI (sin el servicio)."""
    if full_name in _CLONING:
        return
    _CLONING.add(full_name)

    def work():
        try:
            try:
                from UTILS.service import sync_repo_clone
                from UTILS.ghrepo.github_client import GitHubClient
            except ImportError:
                from service import sync_repo_clone
                from ghrepo.github_client import GitHubClient
            with DB() as db:
                rws = [x for x in db.list_repos()
                       if x["full_name"] == full_name]
                if not rws:
                    return
                repo = rws[0]
                settings = db.get_settings()
                db.clear_cancel_requested(repo["id"])
            client = GitHubClient(settings["token"])
            with DB() as db:
                sync_repo_clone(client, db, repo, settings, force=True)
        except Exception:
            pass
        finally:
            _CLONING.discard(full_name)

    _bg(work)


def cancel(full_name: str) -> None:
    with DB() as db:
        db.request_cancel(full_name, True)


def _repo_and_dir(full_name: str):
    with DB() as db:
        rws = [x for x in db.list_repos() if x["full_name"] == full_name]
        if not rws:
            return None, None
        return rws[0], db.repo_dir(rws[0])


def _compose_images(cmd: list, f: Path, d: Path) -> list:
    """Tags `image:` del compose (config --images; fallback: regex)."""
    try:
        r = subprocess.run(cmd + ["-f", str(f), "config", "--images"],
                           cwd=str(d), capture_output=True, timeout=30)
        if r.returncode == 0:
            imgs = [l.strip() for l in r.stdout.decode().splitlines()
                    if l.strip()]
            if imgs:
                return imgs
    except Exception:
        pass
    try:
        return [m.group(1).strip('"\'') for m in
                re.finditer(r"^\s*image:\s*(\S+)", f.read_text(), re.M)]
    except OSError:
        return []


def _precreate_bind_sources(f: Path, d: Path) -> None:
    """Crea los bind sources relativos (./x) que faltan en el compose.
    Si no existen, docker los crea como DIRECTORIOS y rompe los
    mounts de archivos (p.ej. library.db).  Con extension -> archivo;
    sin extension -> directorio."""
    try:
        txt = f.read_text()
    except OSError:
        return
    for m in re.finditer(r"^\s*-\s*[\"']?(\.{1,2}/[^:\"'\n]+):",
                         txt, re.M):
        try:
            src = (d / m.group(1)).resolve()
            if not src.is_relative_to(d):
                continue
            is_file = "." in src.name
            if src.exists():
                # docker pudo crearlo como DIR en un up anterior
                # (p.ej. library.db/) -> sanear solo si esta vacio
                if is_file and src.is_dir() and \
                        not any(src.iterdir()):
                    src.rmdir()
                else:
                    continue
            if is_file:
                src.parent.mkdir(parents=True, exist_ok=True)
                src.touch()
            else:
                src.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue


def play(full_name: str) -> None:
    """Arranca el contenedor parado del repo, o su .jar con java."""
    _pend(full_name, "iniciando…")

    def work():
        try:
            repo, d = _repo_and_dir(full_name)
            if not repo:
                return
            try:
                out = _run(["docker", "ps", "-a", "--format",
                            "{{.Image}}|{{.Names}}|{{.Status}}"], 5)
                for l in out.splitlines():
                    img, _, rest = l.partition("|")
                    cname, _, st = rest.partition("|")
                    if match_repo(repo, f"{img} {cname}".lower()) and \
                            not st.strip().lower().startswith("up"):
                        r_ = subprocess.run(
                            ["docker", "start", cname.strip()],
                            capture_output=True, timeout=60)
                        if r_.returncode != 0:
                            _fail(full_name, r_.stderr or r_.stdout)
                        return
            except Exception:
                pass
            # compose: crear y arrancar contenedores desde cero
            for fname in ("compose.yaml", "compose.yml",
                          "docker-compose.yaml", "docker-compose.yml"):
                f = d / fname
                if not f.exists():
                    continue
                for cmd in (["docker", "compose"], ["docker-compose"]):
                    try:
                        r_ = subprocess.run(
                            cmd + ["-f", str(f), "up", "-d", "--build"],
                            cwd=str(d), capture_output=True, timeout=900)
                        # 'compose' no existe como subcomando -> probar
                        # el binario docker-compose
                        if b"not a docker command" in r_.stderr.lower():
                            continue
                        if r_.returncode == 0:
                            return
                        # pull fallo (p.ej. GHCR privado): si hay
                        # Dockerfile, buildear local con el tag que
                        # el compose espera y reintentar
                        if (d / "Dockerfile").exists():
                            for img in _compose_images(cmd, f, d):
                                subprocess.run(
                                    ["docker", "build", "-t", img, "."],
                                    cwd=str(d), capture_output=True,
                                    timeout=900)
                            r2 = subprocess.run(
                                cmd + ["-f", str(f), "up", "-d"],
                                cwd=str(d), capture_output=True,
                                timeout=900)
                            if r2.returncode == 0:
                                return
                            r_ = r2
                        _fail(full_name, r_.stderr or r_.stdout)
                        return
                    except FileNotFoundError:
                        continue
                    except Exception:
                        return
                return
            for j in sorted(d.glob("*.jar")):
                subprocess.Popen(["java", "-jar", str(j)], cwd=str(d),
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL,
                                 start_new_session=True)
                return
        except Exception:
            pass
        finally:
            _unpend(full_name)

    _bg(work)


def stop(full_name: str) -> None:
    """Para el contenedor del repo y mata sus procesos (jar/propios)."""
    _pend(full_name, "deteniendo…")

    def work():
        try:
            repo, d = _repo_and_dir(full_name)
            if not repo:
                return
            try:
                out = _run(["docker", "ps", "--format",
                            "{{.Image}}|{{.Names}}"], 5)
                for l in out.splitlines():
                    img, _, cname = l.partition("|")
                    if match_repo(repo, f"{img} {cname}".lower()):
                        subprocess.run(["docker", "stop", cname.strip()],
                                       capture_output=True, timeout=60)
            except Exception:
                pass
            try:
                for pid, args in list_procs():
                    if str(d) in args and not _is_opener(args):
                        subprocess.run(["kill", pid],
                                       capture_output=True, timeout=5)
            except Exception:
                pass
        except Exception:
            pass
        finally:
            _unpend(full_name)

    _bg(work)


def cont_start(cname: str) -> None:
    _cont_op(cname, "start", "iniciando…")


def cont_stop(cname: str) -> None:
    _cont_op(cname, "stop", "deteniendo…")


def _cont_op(cname: str, op: str, txt: str) -> None:
    _pend(cname, txt)

    def work():
        try:
            subprocess.run(["docker", op, cname],
                           capture_output=True, timeout=60)
        except Exception:
            pass
        finally:
            _unpend(cname)

    _bg(work)


def set_restart(names: list, on: bool) -> None:
    """Check 'auto-start': aplica docker update --restart a los
    contenedores dados."""
    pol = "always" if on else "no"

    def work():
        try:
            subprocess.run(["docker", "update", "--restart", pol]
                           + list(names), capture_output=True, timeout=30)
        except Exception:
            pass
        finally:
            DOCKER.invalidate()

    _bg(work)


def open_folder(full_name: str) -> None:
    """Abre la carpeta del repo en el gestor de archivos.
    Si todavia no existe, abre la carpeta comun de descargas."""
    try:
        with DB() as db:
            rws = [x for x in db.list_repos()
                   if x["full_name"] == full_name]
            dest = db.repo_dir(rws[0]) if rws else \
                Path(db.get_settings()["download_dir"])
            if not dest.exists():
                dest = Path(db.get_settings()["download_dir"])
        subprocess.Popen(["xdg-open", str(dest)],
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except Exception:
        pass


# ---------------- settings / sistema ----------------

def save_settings(user: str, token: str, poll,
                  download_dir: str = None,
                  full_repo: bool = None):
    """Valida y guarda settings; devuelve mensaje de error o None."""
    poll_txt = str(poll).strip()
    n = int(poll_txt) if poll_txt.isdigit() else 0
    if poll_txt and n < 10:
        return "Polling minimo: 10s"
    with DB() as db:
        db.save_settings((user or "").strip(), (token or "").strip(),
                         n or "", download_dir, full_repo)
        db.set_meta("refresh_requested", "1")
    return None


_AUTOSTART = Path.home() / ".config" / "autostart" / "deployer.desktop"
_DEPLOYER_PY = Path(__file__).resolve().parents[1] / "deployer.py"


def autostart_enabled() -> bool:
    return _AUTOSTART.exists()


def set_autostart(on: bool) -> None:
    if on:
        _AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
        _AUTOSTART.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Deployer\n"
            f"Exec={sys.executable} {_DEPLOYER_PY}\n"
            "Terminal=false\n"
            "X-GNOME-Autostart-enabled=true\n")
    else:
        _AUTOSTART.unlink(missing_ok=True)


# ---------------- interfaz web ----------------

WEB_PORT_DEFAULT = 4848


def web_port() -> int:
    """Puerto configurado para la web: meta.web_port > DEPLOYER_WEB_PORT
    > 4848."""
    try:
        with DB() as db:
            v = (db.get_meta("web_port", "") or "").strip()
        if v.isdigit():
            return int(v)
    except Exception:
        pass
    env = os.environ.get("DEPLOYER_WEB_PORT", "")
    return int(env) if env.isdigit() else WEB_PORT_DEFAULT


def set_web_port(port) -> str | None:
    """Guarda el puerto web en meta; ''/4848 vuelve al default.
    Devuelve error o None. El server rebindea solo (watchdog)."""
    txt = str(port or "").strip()
    p = int(txt) if txt.isdigit() else 0
    if txt and not (1024 <= p <= 65535):
        return "Puerto invalido (1024-65535)"
    with DB() as db:
        db.set_meta("web_port", "" if p in (0, WEB_PORT_DEFAULT) else str(p))
    return None


def web_ufw_enabled() -> bool:
    """Estado deseado de la regla ufw (meta.web_ufw)."""
    try:
        with DB() as db:
            return db.get_meta("web_ufw", "0") == "1"
    except Exception:
        return False


def set_web_ufw(on: bool) -> str | None:
    """Aplica `ufw allow <port>/tcp` (o lo borra). Necesita root: prueba
    sudo -n, pkexec y ejecucion directa. Devuelve error o None."""
    if not shutil.which("ufw"):
        return "ufw no esta instalado"
    port = web_port()
    cmd = ["ufw"] + ([] if on else ["delete"]) + ["allow", f"{port}/tcp"]
    last = ""
    for prefix in (["sudo", "-n"], ["pkexec"], []):
        try:
            r = subprocess.run(prefix + cmd, capture_output=True,
                               text=True, timeout=60)
            if r.returncode == 0:
                with DB() as db:
                    db.set_meta("web_ufw", "1" if on else "0")
                return None
            last = (r.stderr or r.stdout or "").strip()
        except FileNotFoundError:
            continue
        except Exception as e:  # noqa: BLE001 - reportar al UI
            last = str(e)
    return last or "ufw requiere permisos de root"


def _mark_ufw(p: str, on: bool) -> None:
    """Recuerda el estado ufw del puerto (meta ufw_open / ufw_denied)."""
    try:
        with DB() as db:
            def _s(key):
                return {x.strip() for x in
                        db.get_meta(key, "").split(",") if x.strip()}
            op, de = _s("ufw_open"), _s("ufw_denied")
            (op.add if on else de.add)(p)
            (de.discard if on else op.discard)(p)
            db.set_meta("ufw_open", ",".join(sorted(op, key=int)))
            db.set_meta("ufw_denied", ",".join(sorted(de, key=int)))
    except Exception:
        pass


def _ufw_verify(p: str, password: str | None) -> str | None:
    """Tras `ufw allow`: chequea con `ufw status` que la regla quedo
    y si ufw esta activo (regla sin efecto si esta inactivo).
    Devuelve una nota para el UI o None si no pudo verificar."""
    if not password:
        return None
    try:
        r = subprocess.run(["sudo", "-S", "-k", "-p", "",
                            "ufw", "status"],
                           input=password + "\n",
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            return None
        out = r.stdout
        if "Status: inactive" in out:
            return "ufw esta INACTIVO: la regla quedo pero no se aplica"
        if f"{p}/tcp" in out:
            return "verificado: la regla figura activa en ufw status"
        return "la regla no aparece en ufw status"
    except Exception:
        return None


def ufw_port(port, action: str = "allow",
             password: str | None = None):
    """`ufw <allow|deny> <port>/tcp`.  Con `password` usa sudo -S
    (stdin); si no, prueba sudo -n, pkexec y ejecucion directa.
    Devuelve (error|None, nota_verificacion|None)."""
    if not shutil.which("ufw"):
        return "ufw no esta instalado", None
    p = str(port or "").strip()
    action = "deny" if str(action).lower() == "deny" else "allow"
    if not p.isdigit() or not (0 < int(p) < 65536):
        return f"puerto invalido: {p}", None
    rule = ["ufw", action, f"{p}/tcp"]
    if password:
        try:
            r = subprocess.run(["sudo", "-S", "-k", "-p", ""] + rule,
                               input=password + "\n",
                               capture_output=True, text=True, timeout=60)
            if r.returncode == 0:
                _mark_ufw(p, action == "allow")
                return None, _ufw_verify(p, password)
            return (r.stderr or r.stdout or "sudo fallo").strip(), None
        except Exception as e:  # noqa: BLE001 - reportar al UI
            return str(e), None
    last = ""
    for prefix in (["sudo", "-n"], ["pkexec"], []):
        try:
            r = subprocess.run(prefix + rule, capture_output=True,
                               text=True, timeout=60)
            if r.returncode == 0:
                _mark_ufw(p, action == "allow")
                return None, None
            last = (r.stderr or r.stdout or "").strip()
        except FileNotFoundError:
            continue
        except Exception as e:  # noqa: BLE001 - reportar al UI
            last = str(e)
    return last or "ufw requiere permisos de root", None


def web_url(port=None) -> str:
    """URL principal de la web: IP LAN + puerto configurado (o el dado)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
    except Exception:
        ip = "127.0.0.1"
    p = int(port) if str(port or "").isdigit() else web_port()
    return f"http://{ip}:{p}"


def _load_webapp():
    """Importa el modulo de la web (:4848).

    web-manager-deployer.py tiene guiones en el nombre: no es importable
    con `import` y PyInstaller nunca lo ve -> en frozen va como data en
    _MEIPASS/UTILS/ y se carga por file location. Devuelve el modulo o
    None si no se pudo."""
    import importlib
    import importlib.util
    for name in ("web-manager-deployer", "UTILS.web-manager-deployer"):
        try:
            return importlib.import_module(name)
        except ImportError:
            continue
    src = (Path(getattr(sys, "_MEIPASS", "") or "") / "UTILS"
           / "web-manager-deployer.py")
    if not src.is_file():
        return None
    # 'import core' dentro del modulo debe resolver a ESTE core aunque
    # en el bundle exista como UTILS.core (tray) y no como core plano.
    sys.modules.setdefault("core", sys.modules[__name__])
    spec = importlib.util.spec_from_file_location("web_manager_deployer",
                                                  src)
    webapp = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(webapp)
    except Exception:
        return None
    return webapp


def start_web(log=None) -> bool:
    """Levanta la UI web (:4848) en un hilo daemon. Devuelve False si no
    arranco (la web es opcional: la tray y el daemon funcionan igual)."""
    webapp = _load_webapp()
    if webapp is None:
        if log:
            log.warning("web ui deshabilitada: modulo no disponible")
        return False
    try:
        webapp.start_in_thread()
    except Exception as e:  # noqa: BLE001 - la web no debe frenar nada
        if log:
            log.warning("web ui deshabilitada: %s", e)
        return False
    if log:
        log.info("web ui en http://%s:%d", webapp.HOST, webapp.PORT)
    return True
