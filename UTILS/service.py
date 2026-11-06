#!/usr/bin/env python3
"""Daemon de DEPLOYER.

Corre independiente de la UI. En cada ciclo:
  1. Sincroniza la lista de repos a SQLite.
  2. Por cada repo seguido (followed=1):
     - si hay release nuevo -> descarga el asset (.jar preferido)
     - si cambio pushed_at y hay package 'container' -> docker pull de GHCR
  3. Registra cada descarga en la tabla `downloads` (la tray notifica).

Flags IPC via tabla `meta` (la tray las escribe):
  - refresh_requested=1 -> fuerza un ciclo inmediato
  - stop_service=1      -> el servicio termina

Los clones/updates manuales los hace la propia tray; el servicio solo
sincroniza y detecta cambios.

Uso:
    python3 service.py          # daemon (loop cada GH_POLL_SECONDS, default 60)
    python3 service.py --once   # un solo ciclo y sale
"""
import logging
import os
import sys
import time

from ghrepo import config, docker_ops
from ghrepo.db import DB
from ghrepo.github_client import GitHubClient

LOG_FILE = config.BASE_DIR / "listener.log"
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(LOG_FILE, encoding="utf-8"),
              logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("listener")


class Cancelled(Exception):
    """La UI pidio abortar la descarga/clonado (flag cancel_requested en SQLite)."""


def _prog_cb(db: DB, repo_id: int, kind: str):
    """Callback de progreso que aborta si la UI marco cancel_requested."""
    def cb(p: int, d: str = None) -> None:
        if db.is_cancel_requested(repo_id):
            raise Cancelled()
        db.set_progress(repo_id, kind, p, d)
    return cb


def download_release(client: GitHubClient, db: DB, repo) -> None:
    """Si hay un release nuevo con assets, descarga el mejor asset (.jar primero)."""
    rel = client.latest_release(repo["full_name"])
    if not rel:
        return
    tag = rel["tag_name"]
    if not db.unseen_release(repo, tag):
        return
    asset = GitHubClient.pick_asset(rel)
    if not asset:
        log.info("%s: release %s sin assets, se marca visto", repo["name"], tag)
        db.mark_release_seen(repo["id"], tag)
        return
    try:
        dest = client.download_asset(asset, db.repo_dir(repo),
                                     on_progress=_prog_cb(db, repo["id"],
                                                          "release"))
        db.add_download(repo["id"], "release", f"{tag}/{asset['name']}",
                        dest=str(dest), status="ok")
        log.info("%s: release %s -> %s", repo["name"], tag, dest)
    except Cancelled:
        db.add_download(repo["id"], "release", tag, status="cancel",
                        detail="abortado por el usuario")
        log.info("%s: release %s cancelado", repo["name"], tag)
    except Exception as e:  # noqa: BLE001 - registrar y seguir
        db.add_download(repo["id"], "release", tag, status="error", detail=str(e))
        log.error("%s: error bajando release %s: %s", repo["name"], tag, e)
    else:
        db.mark_release_seen(repo["id"], tag)
    db.clear_progress(repo["id"])
    db.clear_cancel_requested(repo["id"])


def pkgs_for_repo(pkgs: list, repo) -> list:
    """Packages del repo: match por repository link; fallback por nombre."""
    full = repo["full_name"].lower()
    name = repo["name"].lower()
    linked = [p for p in pkgs
              if (p.get("repository") or {}).get("full_name", "").lower() == full]
    if linked:
        return linked
    return [p for p in pkgs if p["name"].lower() == name]


def sync_repo_clone(client: GitHubClient, db: DB, repo, settings: dict,
                    force: bool = False) -> None:
    """Si settings.download_full_repo (o force, pedido desde la UI) y hay
    push nuevo: git clone/pull (o zipball si no hay git) en la carpeta."""
    if not force and not settings["download_full_repo"]:
        return
    if not force and repo["pushed_at"] == repo["last_seen_clone"]:
        return
    dest = db.repo_dir(repo)
    url = repo["html_url"] or f"https://github.com/{repo['full_name']}"
    token = settings["token"]
    cb = _prog_cb(db, repo["id"], "repo")
    try:
        if (dest / ".git").exists():
            ok, detail = _git(["-C", str(dest), "pull", "--ff-only",
                               "--progress"], token, cb)
            status, ref = ("ok" if ok else "error"), f"pull {url}"
        elif dest.exists() and any(dest.iterdir()):
            log.info("%s: %s existe (no-git), skip clone", repo["name"], dest)
            db.mark_clone_seen(repo["id"], repo["pushed_at"])
            db.clear_cancel_requested(repo["id"])
            return
        elif _has_git():
            ok, detail = _git(["clone", "--progress", url, str(dest)],
                              token, cb)
            status, ref = ("ok" if ok else "error"), f"clone {url}"
        else:
            out = client.download_zipball(repo["full_name"], dest.parent,
                                          on_progress=cb)
            ok, detail, status = True, str(out), "ok"
            ref = f"zipball {url}"
        db.add_download(repo["id"], "repo", ref, dest=str(dest),
                        status=status, detail=detail)
        log.info("%s: repo %s -> %s", repo["name"], ref, dest)
    except Cancelled:
        db.add_download(repo["id"], "repo", url, status="cancel")
        log.info("%s: %s cancelado por el usuario", repo["name"], url)
    except Exception as e:  # noqa: BLE001 - registrar y seguir
        db.add_download(repo["id"], "repo", url, status="error", detail=str(e))
        log.error("%s: error clonando %s: %s", repo["name"], url, e)
    else:
        db.mark_clone_seen(repo["id"], repo["pushed_at"])
    db.clear_progress(repo["id"])
    db.clear_cancel_requested(repo["id"])


def _has_git() -> bool:
    import shutil
    return shutil.which("git") is not None


def _git(args: list, token: str, on_progress=None) -> tuple[bool, str]:
    """git con auth por header (sin token en la URL/remote).
    on_progress(pct, linea) parsea los '... N%' que git emite por stderr."""
    import base64
    import re
    import subprocess
    b64 = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    cmd = ["git", "-c", f"http.extraHeader=Authorization: Basic {b64}", *args]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    last = ""
    try:
        for line in proc.stdout:  # progreso usa \r, text mode lo splitea
            line = line.strip()
            if not line:
                continue
            last = line
            if on_progress:
                m = re.search(r"(\d+)%", line)
                if m:
                    on_progress(int(m.group(1)), line)
        proc.wait(timeout=600)
    except BaseException:  # cancelado/error: no dejar git zombie
        proc.kill()
        proc.wait()
        raise
    return proc.returncode == 0, last


def pull_package(client: GitHubClient, db: DB, repo, pkgs: list, env: dict) -> None:
    """Si el repo tiene package container en GHCR y hubo push nuevo -> docker pull."""
    if repo["pushed_at"] == repo["last_seen_pushed"]:
        return
    owner = repo["full_name"].split("/")[0]
    pkgs = pkgs_for_repo(pkgs, repo)
    if not pkgs:
        log.info("%s: push nuevo pero sin package container, skip", repo["name"])
        db.mark_pushed_seen(repo["id"], repo["pushed_at"])
        return
    for pkg in pkgs:
        tag = client.latest_package_tag(owner, pkg["name"])
        image = f"{config.REGISTRY}/{owner}/{pkg['name']}:{tag}"
        cb = _prog_cb(db, repo["id"], "image")
        try:
            ok, detail = docker_ops.pull(image, env, on_progress=cb)
        except Cancelled:
            db.add_download(repo["id"], "image", image, status="cancel")
            log.info("%s: pull %s cancelado", repo["name"], image)
            db.clear_progress(repo["id"])
            db.clear_cancel_requested(repo["id"])
            return  # sin mark_pushed_seen: reintenta en el proximo ciclo
        db.add_download(repo["id"], "image", image,
                        status="ok" if ok else "error", detail=detail)
        log.info("%s: pull %s -> %s (%s)", repo["name"], image,
                 "ok" if ok else "error", detail[:120])
        if ok:
            try:
                relaunched = docker_ops.relaunch(image, env)
                if relaunched:
                    log.info("%s: relanzados %s", repo["name"],
                             ", ".join(relaunched))
            except Exception as e:  # noqa: BLE001
                log.error("%s: fallo relanzando %s: %s",
                          repo["name"], image, e)
        db.clear_progress(repo["id"])
    db.mark_pushed_seen(repo["id"], repo["pushed_at"])


def run_cycle(db: DB, env: dict) -> None:
    settings = db.get_settings()  # hot-reload: la tray puede cambiar user/token/poll
    client = GitHubClient(settings["token"])

    # 1) sync repos
    repos = client.list_repos()
    for r in repos:
        db.upsert_repo(r)
    db.conn.commit()
    db.set_meta("last_sync_at", time.strftime("%Y-%m-%d %H:%M:%S"))
    log.info("sync: %d repos", len(repos))

    # 2) asegurar login docker una sola vez por ciclo si hay algo que procesar
    followed = db.list_repos(followed_only=True)
    pending_push = [r for r in followed if r["pushed_at"] != r["last_seen_pushed"]]
    env_ready = False
    pkgs = []
    if pending_push:
        pkgs = client.list_container_packages()
        ok, detail = docker_ops.login(config.REGISTRY,
                                      settings["user"], settings["token"], env)
        env_ready = ok
        if not ok:
            log.error("docker login fallo: %s", detail)

    # 3) por cada repo seguido: release nuevo y/o imagen nueva
    for repo in followed:
        try:
            download_release(client, db, repo)
            sync_repo_clone(client, db, repo, settings)
            if env_ready:
                pull_package(client, db, repo, pkgs, env)
            elif repo["pushed_at"] != repo["last_seen_pushed"]:
                db.mark_pushed_seen(repo["id"], repo["pushed_at"])
        except Exception as e:  # noqa: BLE001 - un repo no frena al resto
            log.error("%s: error procesando: %s", repo["name"], e)


def wait_tick(db: DB) -> bool:
    """Espera hasta el proximo ciclo. True = hacer ciclo ya (flag o fin de espera)."""
    poll = db.get_settings()["poll_seconds"]
    ticks = max(1, poll // config.TICK_SECONDS)
    for _ in range(ticks):
        time.sleep(config.TICK_SECONDS)
        if db.get_meta("stop_service") == "1":
            return False
        if db.get_meta("refresh_requested") == "1":
            db.set_meta("refresh_requested", "0")
            return True
    return True


def _start_web() -> None:
    """Interfaz web :4848 en un hilo daemon (comparte UTILS/core con la tray)."""
    try:
        import importlib
        try:
            webapp = importlib.import_module("web-manager-deployer")
        except ImportError:
            webapp = importlib.import_module("UTILS.web-manager-deployer")
        webapp.start_in_thread()
        log.info("web ui en http://%s:%d", webapp.HOST, webapp.PORT)
    except Exception as e:  # noqa: BLE001 - la web no debe frenar al daemon
        log.warning("web ui deshabilitada: %s", e)


def main() -> None:
    once = "--once" in sys.argv
    if not once:
        _start_web()
    env = docker_ops.docker_env()
    with DB() as db:
        db.set_meta("stop_service", "0")
        db.clear_progress()  # limpiar restos de una corrida anterior
        log.info("servicio iniciado (intervalo %ss) pid=%d",
                 db.get_settings()["poll_seconds"], os.getpid())
        while True:
            try:
                run_cycle(db, env)
            except Exception as e:  # noqa: BLE001 - el daemon no debe morir
                log.exception("ciclo fallo: %s", e)
            if once:
                break
            if not wait_tick(db):
                log.info("stop_service=1 -> saliendo")
                break


if __name__ == "__main__":
    main()
