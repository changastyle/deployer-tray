#!/usr/bin/env python3
"""Interfaz web de DEPLOYER en el puerto 4848.

Misma capa que la tray GTK: todo el estado sale de `core.build_snapshot()`
y las acciones llaman a las mismas funciones de `core` (nada duplicado).

Endpoints:
    GET  /                  -> SPA (WEB/index.html)
    GET  /api/state?q&local -> snapshot completo (repos+docker+progreso)
    GET  /api/settings      -> settings (token enmascarado) + autostart
    POST /api/settings      -> {user,token,poll,dir,full_repo,autostart}
    POST /api/follow|clone|cancel|play|stop|open   {full_name}
    POST /api/container     -> {name, action:"start"|"stop"}
    POST /api/restart       -> {names:[...], on:bool}  (auto-start docker)
    POST /api/sync          -> fuerza un ciclo del servicio

Standalone:  python3 UTILS/web-manager-deployer.py
Embebido:    start_in_thread()   (lo llaman service.py y deployer.py; quien
             bindee :4848 primero gana, el otro reintenta en loop)

Nota: el nombre del archivo lleva guiones, asi que no es importable con
`import` normal; los callers usan
`importlib.import_module("web-manager-deployer")`.

Env: DEPLOYER_WEB_HOST (default 0.0.0.0) / DEPLOYER_WEB_PORT (4848).
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    from . import core
    from .ghrepo.db import DB
except ImportError:  # corrido plano (sys.path = UTILS/) o frozen por file
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import core
        from ghrepo.db import DB
    except ImportError:  # frozen tray: el bundle los tiene como UTILS.*
        from UTILS import core
        from UTILS.ghrepo.db import DB

INDEX_HTML = Path(__file__).resolve().parents[1] / "WEB" / "index.html"

HOST = os.environ.get("DEPLOYER_WEB_HOST", "0.0.0.0")
PORT = int(os.environ.get("DEPLOYER_WEB_PORT", "4848"))


def _public_settings() -> dict:
    with DB() as db:
        s = db.get_settings()
    return {"user": s["user"], "token": core.mask_token(s["token"]),
            "poll_seconds": s["poll_seconds"],
            "download_dir": s["download_dir"],
            "download_full_repo": s["download_full_repo"],
            "autostart": core.autostart_enabled(),
            "web_port": core.web_port(),
            "web_ufw": core.web_ufw_enabled()}


def _save_settings(body: dict) -> dict:
    with DB() as db:
        cur = db.get_settings()
    tok = (body.get("token") or "").strip()
    if tok == core.mask_token(cur["token"]):
        tok = cur["token"]  # no pisar el token real con su mascara
    err = core.save_settings(body.get("user", ""), tok,
                             body.get("poll", ""), body.get("dir"),
                             body.get("full_repo"))
    if err:
        return {"ok": False, "error": err}
    if "autostart" in body:
        core.set_autostart(bool(body["autostart"]))
    if "web_port" in body:
        err = core.set_web_port(body.get("web_port"))
        if err:
            return {"ok": False, "error": err}
    if "web_ufw" in body:
        err = core.set_web_ufw(bool(body["web_ufw"]))
        if err:
            return {"ok": False, "error": err}
    return {"ok": True}


def _need_full_name(body: dict) -> str:
    fn = (body.get("full_name") or "").strip()
    if not fn:
        raise ValueError("full_name requerido")
    return fn


def _act_container(body: dict) -> dict:
    name = (body.get("name") or "").strip()
    if not name:
        raise ValueError("name requerido")
    (core.cont_start if body.get("action") == "start"
     else core.cont_stop)(name)
    return {"ok": True}


def _allow_port(body: dict) -> dict:
    err, note = core.ufw_port(body.get("port"), body.get("action"),
                              body.get("password"))
    out = {"ok": not err}
    if err:
        out["error"] = err
    if note:
        out["note"] = note
    return out


POST_ROUTES = {
    "/api/allow-port": _allow_port,
    "/api/follow": lambda b: (core.toggle_follow(_need_full_name(b)),
                              {"ok": True})[1],
    "/api/clone": lambda b: (core.request_clone(_need_full_name(b)),
                             {"ok": True})[1],
    "/api/cancel": lambda b: (core.cancel(_need_full_name(b)),
                              {"ok": True})[1],
    "/api/play": lambda b: (core.play(_need_full_name(b)), {"ok": True})[1],
    "/api/stop": lambda b: (core.stop(_need_full_name(b)), {"ok": True})[1],
    "/api/open": lambda b: (core.open_folder(_need_full_name(b)),
                            {"ok": True})[1],
    "/api/container": _act_container,
    "/api/restart": lambda b: (core.set_restart(b.get("names") or [],
                                                bool(b.get("on"))),
                               {"ok": True})[1],
    "/api/sync": lambda b: (core.request_sync(), {"ok": True})[1],
}


class Handler(BaseHTTPRequestHandler):
    server_version = "DeployerWeb/1.0"

    def _send(self, code: int, body: bytes = b"",
              ctype: str = "application/json; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, default=str).encode("utf-8"))

    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    def do_GET(self) -> None:
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            try:
                self._send(200, INDEX_HTML.read_bytes(),
                           "text/html; charset=utf-8")
            except OSError:
                self._send(404, b"WEB/index.html no encontrado",
                           "text/plain; charset=utf-8")
        elif u.path == "/api/state":
            qs = parse_qs(u.query)
            q = qs.get("q", [""])[0]
            local = qs.get("local", ["1"])[0] != "0"
            self._json(core.build_snapshot(q, local))
        elif u.path == "/api/settings":
            self._json(_public_settings())
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        u = urlparse(self.path)
        body = self._body()
        try:
            if u.path == "/api/settings":
                self._json(_save_settings(body))
                return
            fn = POST_ROUTES.get(u.path)
            if fn:
                self._json(fn(body))
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:  # noqa: BLE001 - la API responde el error
            self._json({"ok": False, "error": str(e)}, 500)

    def log_message(self, *_a) -> None:
        pass  # silencio: el servicio ya loguea en listener.log


def _desired_port(fallback: int = PORT) -> int:
    try:
        return core.web_port()
    except Exception:
        return fallback


def serve(host: str = HOST, port: int = None) -> None:
    """Sirve para siempre (bloqueante)."""
    port = port or _desired_port()
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"deployer web: http://{host}:{port}", file=sys.stderr)
    httpd.serve_forever()


def start_in_thread(host: str = HOST, port: int = None,
                    retry_s: int = 15) -> None:
    """Lanza el server en un hilo daemon. Si el puerto esta ocupado
    (otra instancia del deployer ya lo sirve) reintenta cada `retry_s`.
    Un watchdog rebindea solo si cambia el puerto en settings (meta)."""
    state = {"httpd": None}

    def watchdog():
        while True:
            time.sleep(5)
            h = state["httpd"]
            try:
                if h is not None and \
                        h.server_address[1] != _desired_port():
                    h.shutdown()  # serve_forever vuelve -> rebind
            except Exception:
                pass

    def loop():
        while True:
            try:
                p = port or _desired_port()
                httpd = ThreadingHTTPServer((host, p), Handler)
                state["httpd"] = httpd
                print(f"deployer web: http://{host}:{p}",
                      file=sys.stderr)
                httpd.serve_forever()
            except Exception:
                time.sleep(retry_s)
            finally:
                state["httpd"] = None

    threading.Thread(target=loop, daemon=True,
                     name="deployer-web").start()
    threading.Thread(target=watchdog, daemon=True,
                     name="deployer-web-port").start()


if __name__ == "__main__":
    serve()
