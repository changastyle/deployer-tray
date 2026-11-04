#!/usr/bin/env python3
"""Tray icon de DEPLOYER (UI separada del servicio).

Menu:
  - Repositorios / Editar: abren la ventana principal (tabs)
  - Repos recientes: toggle rapido de seguimiento desde el menu
  - Sincronizar ahora: pide al servicio un ciclo inmediato
  - Ultimas descargas: lo que bajo el servicio
  - Detener servicio / Salir

La tray clona/actualiza directamente en su propio hilo; el servicio
(service.py) solo sincroniza la lista de repos y detecta cambios
(releases/imagenes nuevos de los repos seguidos).
Corre como proceso propio:  python3 deployer.py
"""
import math
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pystray
from PIL import Image, ImageDraw
from pystray import Menu, MenuItem as item

from UTILS.ghrepo.db import DB

# service.py importa 'ghrepo' como paquete plano; exponer UTILS/ en el path
sys.path.insert(0, str(Path(__file__).resolve().parent / "UTILS"))

RECENT_LIMIT = 40
_icon = None
_MAIN = {"win": None, "nb": None}   # ventana principal + notebook


# ---------------- icono ----------------

def make_image() -> Image.Image:
    """Circulo oscuro con estrella amarilla, 64x64, dibujado sin fonts."""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, 62, 62), fill="#24292f")
    cx, cy, r_out, r_in = 32, 34, 19, 8
    pts = []
    for i in range(10):
        ang = -math.pi / 2 + i * math.pi / 5
        r = r_out if i % 2 == 0 else r_in
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    d.polygon(pts, fill="#ffd33d")
    return img


def refresh_menu() -> None:
    if _icon:
        _icon.menu = build_menu()
        _icon.update_menu()


# ---------------- acciones ----------------

def toggle_follow(full_name: str):
    def _action(icon, _item):
        with DB() as db:
            rows = [r for r in db.list_repos() if r["full_name"] == full_name]
            if rows:
                db.set_followed(full_name, not rows[0]["followed"])
        refresh_menu()
    return _action


def on_sync_now(icon, _item):
    with DB() as db:
        db.set_meta("refresh_requested", "1")


def on_stop_service(icon, _item):
    with DB() as db:
        db.set_meta("stop_service", "1")


def on_quit(icon, _item):
    icon.stop()


def _mask(token: str) -> str:
    if not token:
        return "(vacio)"
    return token[:7] + "..." + token[-4:] if len(token) > 15 else "***"


# ---------------- ventana principal (tabs) ----------------

KIND_LABEL = {"repo": "repo completo", "image": "imagen docker",
              "release": "release"}


def _fmt_ports(s: str) -> str:
    """'0.0.0.0:4111->1111/tcp, :::4111->1111/tcp, 3306/tcp' ->
    '4111 · 3306' (solo puerto exterior, dedup ipv4/ipv6)."""
    out = []
    for part in s.split(","):
        part = part.strip()
        m = re.search(r":(\d+)->\d+", part) if "->" in part \
            else re.match(r"(\d+)/", part)
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return " · ".join(out)


def _started_ago(status: str) -> str:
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


def _dir_mtime(p) -> str | None:
    """'YYYY-MM-DD HH:MM:SS' del mtime de la carpeta, o None."""
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S",
                             time.localtime(p.stat().st_mtime))
    except OSError:
        return None


def open_repo_folder(r) -> None:
    """Abre la carpeta del repo en el gestor de archivos.
    Si todavia no existe, abre la carpeta comun de descargas."""
    try:
        from pathlib import Path
        with DB() as db:
            dest = db.repo_dir(r)
            if not dest.exists():
                dest = Path(db.get_settings()["download_dir"])
        subprocess.Popen(["xdg-open", str(dest)],
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except Exception:
        pass


def open_main(page: int):
    """Menu action: abre la ventana principal en la tab `page` (0..1)."""
    def _a(icon, _item):
        def work():
            if _MAIN["win"] is None:
                _build_main(page)
            else:
                _MAIN["nb"].set_current_page(page)
                _MAIN["win"].present()
            return False
        try:
            from gi.repository import GLib
            GLib.idle_add(work)
        except Exception:
            pass
    return _a


def _build_main(page: int) -> None:
    from gi.repository import Gdk, Gtk
    win = Gtk.Window()
    hb = Gtk.HeaderBar(title="Deployer")
    hb.set_show_close_button(True)
    hb.get_style_context().add_class("deployer-bar")
    win.set_titlebar(hb)
    css = Gtk.CssProvider()
    css.load_from_data(b"""
        .deployer-bar {
            background-image: none;
            background-color: #1d63ed;
            box-shadow: none;
            border: none;
        }
        .deployer-bar .title { color: #ffffff; font-weight: bold; }
        .deployer-bar button {
            color: #ffffff;
            background-image: none;
            background-color: transparent;
            border: none;
            box-shadow: none;
        }
        .deployer-bar button:hover {
            background-color: rgba(255,255,255,0.15);
        }
        .settings-card {
            background-color: #ffffff;
            border: 1px solid #e2e2e6;
            border-radius: 8px;
            padding: 15px;
        }
        .settings-save {
            background-image: none;
            background-color: #1d63ed;
            color: #ffffff;
            border: none;
            border-radius: 6px;
            padding: 6px 14px;
            font-weight: bold;
        }
        .settings-save:hover { background-color: #1a54c9; }
    """)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), css,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    win.set_default_size(1368, 600)
    nb = Gtk.Notebook()
    win.add(nb)
    _MAIN["win"], _MAIN["nb"] = win, nb
    alive = {"v": True}

    nb.set_show_tabs(False)
    nb.append_page(_repos_page(win, alive), Gtk.Label(label="Repositorios"))
    nb.append_page(_settings_page(), Gtk.Label(label="Configuracion"))
    gear = Gtk.Button()
    gear.set_relief(Gtk.ReliefStyle.NONE)
    gear.set_tooltip_text("Configuracion")
    glab = Gtk.Label()
    glab.set_markup("<span size='x-large'>⚙</span>")
    gear.add(glab)
    hb.pack_end(gear)

    def on_gear(*_):
        p = nb.get_current_page()
        nb.set_current_page(1 - p)
        glab.set_markup(
            "<span size='x-large'>%s</span>" % ("←" if p == 0 else "⚙"))

    gear.connect("clicked", on_gear)

    def on_destroy(*_):
        alive["v"] = False
        _MAIN["win"] = _MAIN["nb"] = None

    win.connect("destroy", on_destroy)
    nb.set_current_page(page)
    win.show_all()


def _repos_page(win, alive):
    """Tab Repositorios: todos los repos, buscar, seguir, clonar, carpeta."""
    from gi.repository import Gdk, GLib, Gtk, Pango
    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    outer.set_border_width(10)
    top = Gtk.Box(spacing=8)
    entry = Gtk.SearchEntry()
    hb = win.get_titlebar()
    if isinstance(hb, Gtk.HeaderBar):
        tlab = Gtk.Label()
        tlab.set_markup("<b>Deployer</b>")
        tlab.get_style_context().add_class("title")
        hb.pack_start(tlab)
        entry.set_size_request(420, -1)
        hb.set_custom_title(entry)
    else:
        top.pack_start(entry, True, True, 0)
    cnt = Gtk.Label(xalign=1)

    def on_sync(*_):
        with DB() as db:
            db.set_meta("refresh_requested", "1")

    btn_sync = Gtk.Button(label="⟳ Sync ahora")
    btn_sync.connect("clicked", on_sync)
    cb_local = Gtk.CheckButton(label="solo locales")
    cb_local.set_active(True)
    top.pack_end(btn_sync, False, False, 0)
    top.pack_end(cb_local, False, False, 4)
    top.pack_end(cnt, False, False, 12)
    outer.pack_start(top, False, False, 0)
    sc = Gtk.ScrolledWindow()
    tbl = Gtk.Grid(column_spacing=10, margin_start=10, margin_end=10)
    for col, (title, width, xal) in enumerate([
            ("Repositorio", 250, 0.0),
            ("Tag", 60, 0.0), ("Imagen", 140, 0.0),
            ("Contenedor", 150, 0.0), ("Puerto", 60, 0.5),
            ("Peso", 70, 0.5), ("Imagen creada", 110, 0.5),
            ("Iniciado", 80, 0.5),
            ("Control", 90, 0.5)]):
        lab = Gtk.Label(xalign=xal)
        lab.set_markup(f"<b>{title}</b>")
        if width > 0:
            lab.set_size_request(width, -1)
        tbl.attach(lab, col * 2, 0, 1, 1)
    tbl.attach(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL),
               0, 1, 17, 1)
    sc.add(tbl)
    outer.pack_start(sc, True, True, 0)
    state = {"q": "", "names": [], "local_only": True}
    rows = {}
    body_widgets = []
    docker_cache = {"t": 0.0, "containers": [], "images": set(),
                    "imginfo": {}, "restart": {}}
    pending = {}

    def _pend(key, txt):
        """Marca una accion en curso y fuerza refresco del cache."""
        pending[key] = txt
        docker_cache["t"] = 0

    def _unpend(key):
        pending.pop(key, None)
        docker_cache["t"] = 0

    def docker_state():
        """Contenedores (imagen, nombre, activo) e imagenes (cache 10s)."""
        if time.monotonic() - docker_cache["t"] < 10:
            return
        docker_cache["t"] = time.monotonic()
        try:
            out = subprocess.run(
                ["docker", "ps", "-a", "--format",
                 "{{.ID}}|{{.Image}}|{{.Names}}|{{.Status}}|{{.Ports}}"],
                capture_output=True, text=True, timeout=5).stdout
            docker_cache["containers"] = [
                (p[0].strip(), p[1].strip(), p[2].strip(),
                 p[3].strip(), p[4].strip())
                for l in out.splitlines()
                if len(p := l.split("|")) == 5]
            docker_cache["restart"] = {}
            try:
                out2 = subprocess.run(
                    ["docker", "inspect", "-f",
                     "{{.Name}}|{{.HostConfig.RestartPolicy.Name}}"]
                    + [c[2] for c in docker_cache["containers"]],
                    capture_output=True, text=True, timeout=10).stdout
                for l in out2.splitlines():
                    n, _, pol = l.partition("|")
                    docker_cache["restart"][n.lstrip("/")] = pol
            except Exception:
                pass
            out = subprocess.run(
                ["docker", "images", "--format",
                 "{{.Repository}}:{{.Tag}}|{{.CreatedSince}}|{{.Size}}"],
                capture_output=True, text=True, timeout=5).stdout
            docker_cache["images"] = set()
            docker_cache["imginfo"] = {}
            for l in out.splitlines():
                p = l.split("|")
                if len(p) != 3:
                    continue
                rt, cs, sz = (x.strip() for x in p)
                docker_cache["imginfo"][rt] = (cs, sz)
                docker_cache["images"].add(
                    rt.rsplit(":", 1)[0].lower())
        except Exception:
            docker_cache["containers"] = []
            docker_cache["images"] = set()
            docker_cache["imginfo"] = {}

    active = set()

    def request_clone(full_name):
        """Clona/actualiza el repo directamente desde la UI (sin el servicio)."""
        if full_name in active:
            return
        active.add(full_name)

        def work():
            try:
                from UTILS.service import sync_repo_clone
                from UTILS.ghrepo.github_client import GitHubClient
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
                active.discard(full_name)
        threading.Thread(target=work, daemon=True).start()
        tick()

    def toggle_star(full_name):
        with DB() as db:
            rws = [r for r in db.list_repos() if r["full_name"] == full_name]
            if rws:
                db.set_followed(full_name, not rws[0]["followed"])
        refresh_menu()

    def cancel(full_name):
        with DB() as db:
            db.request_cancel(full_name, True)
        tick()

    def play(full_name):
        """Arranca el contenedor parado del repo, o su .jar con java."""
        _pend(full_name, "iniciando…")

        def work():
            try:
                with DB() as db:
                    rws = [x for x in db.list_repos()
                           if x["full_name"] == full_name]
                    if not rws:
                        return
                    d = db.repo_dir(rws[0])
                slug = rws[0]["name"].lower()
                toks = [t for t in slug.split("-") if len(t) > 3]
                try:
                    out = subprocess.run(
                        ["docker", "ps", "-a", "--format",
                         "{{.Image}}|{{.Names}}|{{.Status}}"],
                        capture_output=True, text=True, timeout=5).stdout
                    for l in out.splitlines():
                        img, _, rest = l.partition("|")
                        cname, _, st = rest.partition("|")
                        low = f"{img} {cname}".lower()
                        if (slug in low or any(k in low for k in toks)) and \
                                not st.strip().lower().startswith("up"):
                            subprocess.run(["docker", "start", cname.strip()],
                                           capture_output=True, timeout=60)
                            return
                except Exception:
                    pass
                for j in sorted(d.glob("*.jar")):
                    subprocess.Popen(
                        ["java", "-jar", str(j)], cwd=str(d),
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        start_new_session=True)
                    return
            except Exception:
                pass
            finally:
                _unpend(full_name)
        threading.Thread(target=work, daemon=True).start()

    def stop(full_name):
        """Para el contenedor del repo y mata sus procesos (jar/propios)."""
        _pend(full_name, "deteniendo…")

        def work():
            try:
                with DB() as db:
                    rws = [x for x in db.list_repos()
                           if x["full_name"] == full_name]
                    if not rws:
                        return
                    d = db.repo_dir(rws[0])
                slug = rws[0]["name"].lower()
                toks = [t for t in slug.split("-") if len(t) > 3]
                try:
                    out = subprocess.run(
                        ["docker", "ps", "--format", "{{.Image}}|{{.Names}}"],
                        capture_output=True, text=True, timeout=5).stdout
                    for l in out.splitlines():
                        img, _, cname = l.partition("|")
                        low = f"{img} {cname}".lower()
                        if slug in low or any(k in low for k in toks):
                            subprocess.run(["docker", "stop", cname.strip()],
                                           capture_output=True, timeout=60)
                except Exception:
                    pass
                try:
                    out = subprocess.run(
                        ["ps", "-eo", "pid=", "-o", "args="],
                        capture_output=True, text=True, timeout=5).stdout
                    for l in out.splitlines():
                        pid, _, args = l.strip().partition(" ")
                        if str(d) in args:
                            subprocess.run(["kill", pid],
                                           capture_output=True, timeout=5)
                except Exception:
                    pass
            except Exception:
                pass
            finally:
                _unpend(full_name)
        threading.Thread(target=work, daemon=True).start()

    def open_port(_lbl, uri):
        """Abre http://localhost:PORT en Chrome (fallback: navegador por defecto)."""
        for cmd in (["google-chrome", uri], ["xdg-open", uri]):
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                break
            except FileNotFoundError:
                continue
        return True

    def cont_start(cname):
        _pend(cname, "iniciando…")

        def work():
            try:
                subprocess.run(["docker", "start", cname],
                               capture_output=True, timeout=60)
            except Exception:
                pass
            finally:
                _unpend(cname)
        threading.Thread(target=work, daemon=True).start()

    def cont_stop(cname):
        _pend(cname, "deteniendo…")

        def work():
            try:
                subprocess.run(["docker", "stop", cname],
                               capture_output=True, timeout=60)
            except Exception:
                pass
            finally:
                _unpend(cname)
        threading.Thread(target=work, daemon=True).start()

    def toggle_auto(chk):
        """Check 'auto-start': aplica docker update --restart a los
        contenedores del repo."""
        names = getattr(chk, "_names", None)
        if getattr(chk, "_lock", False) or not names:
            return
        pol = "always" if chk.get_active() else "no"

        def work():
            try:
                subprocess.run(["docker", "update", "--restart", pol]
                               + names, capture_output=True, timeout=30)
            except Exception:
                pass
            finally:
                docker_cache["t"] = 0
        threading.Thread(target=work, daemon=True).start()

    def _copy_btn(lab, src=None, tip="click para copiar"):
        """Boton plano: muestra 'lab', copia el texto de 'src'."""
        src = src or lab
        b = Gtk.Button()
        b.set_relief(Gtk.ReliefStyle.NONE)
        b.add(lab)
        b.set_tooltip_text(tip)
        b.connect("clicked", lambda *_b, l=src:
                  Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
                  .set_text(l.get_text(), -1))
        return b

    def _common_prefix(names):
        """Prefijo comun de nombres de contenedores (p.ej.
        'compose-clinicapp-prod')."""
        if not names:
            return ""
        p = names[0]
        for n in names[1:]:
            while not n.startswith(p):
                p = p[:-1]
        return p.rstrip("-_.")

    def cont_cells(c, prefix="", last=False, auto_names=None,
                   auto_on=False):
        """Celdas de una fila de contenedor para la MISMA tabla:
        Repositorio (rama + nombre corto) y
        Contenedor/ID/Imagen/Puerto/Iniciado/Control."""
        sfx = c["name"][len(prefix):].lstrip("-_.") or c["name"]
        repo = Gtk.Label(xalign=0)
        repo.set_size_request(250, -1)
        repo.set_ellipsize(Pango.EllipsizeMode.END)
        repo.set_markup(
            ("<span foreground='#bbb'>└─ </span>" if last else
             "<span foreground='#bbb'>├─ </span>")
            + ("<span foreground='#1a7f37'>●</span> " if c["up"]
               else "<span foreground='#888'>○</span> ")
            + GLib.markup_escape_text(sfx))
        repo.get_style_context().add_class("dim-label")
        name = Gtk.Label(label=c["name"], xalign=0.5)
        name.set_justify(Gtk.Justification.CENTER)
        name.set_ellipsize(Pango.EllipsizeMode.END)
        name.get_style_context().add_class("dim-label")
        cid = Gtk.Label(label=c["id"])
        name_btn = _copy_btn(name, cid, "click para copiar el ID")
        name_btn.set_size_request(150, -1)
        img = Gtk.Label(xalign=0)
        img.set_size_request(140, -1)
        img.set_ellipsize(Pango.EllipsizeMode.END)
        img.set_text(c["img"].replace("ghcr.io/", ""))
        img.get_style_context().add_class("dim-label")
        port = Gtk.Label(xalign=0.5)
        port.set_justify(Gtk.Justification.CENTER)
        port.set_size_request(60, -1)
        port.set_ellipsize(Pango.EllipsizeMode.END)
        if c["ports"]:
            port.set_markup("\n".join(
                f"<a href='http://localhost:{p}'>{p}</a>"
                for p in c["ports"].split(" · ")))
        else:
            port.set_text("—")
        port.connect("activate-link", open_port)
        st = Gtk.Label(xalign=0.5)
        st.set_justify(Gtk.Justification.CENTER)
        st.set_size_request(80, -1)
        if c["name"] in pending:
            st.set_markup(
                f"<span foreground='#b58900'>"
                f"{pending[c['name']]}</span>")
        elif c["up"]:
            st.set_markup(
                f"<span foreground='#1a7f37'>Running\n"
                f"<span size='small'>{_started_ago(c['st'])}</span>"
                f"</span>")
        else:
            st.set_markup("<span foreground='#888'>parado</span>")
        pl = Gtk.Button(label="▶")
        pl.set_relief(Gtk.ReliefStyle.NONE)
        pl.set_size_request(30, -1)
        pl.get_child().set_markup(
            "<span foreground='#1a7f37'>▶</span>")
        pl.set_no_show_all(True)
        pl.set_visible(not c["up"] and c["name"] not in pending)
        pl.connect("clicked",
                   lambda *_b, n=c["name"]: cont_start(n))
        sp = Gtk.Button(label="⏹")
        sp.set_relief(Gtk.ReliefStyle.NONE)
        sp.set_size_request(30, -1)
        sp.get_child().set_markup(
            "<span foreground='#d32f2f'>⏹</span>")
        sp.set_no_show_all(True)
        sp.set_visible(c["up"] and c["name"] not in pending)
        sp.connect("clicked",
                   lambda *_b, n=c["name"]: cont_stop(n))
        cb = Gtk.Box(spacing=2, halign=Gtk.Align.CENTER)
        cb.pack_start(pl, False, False, 0)
        cb.pack_start(sp, False, False, 0)
        tag = Gtk.Label(xalign=0.5)
        tag.set_justify(Gtk.Justification.CENTER)
        tag.set_size_request(60, -1)
        tag.set_ellipsize(Pango.EllipsizeMode.END)
        tail = c["img"].rsplit("/", 1)[-1]
        tag.set_text(tail.split(":", 1)[1] if ":" in tail
                     else "latest")
        tag.get_style_context().add_class("dim-label")
        if last and auto_names:
            ac = Gtk.CheckButton()
            acl = Gtk.Label()
            acl.set_markup(
                "<span foreground='#1d63ed'>auto-start</span>")
            ac.add(acl)
            ac._lock = False
            ac._names = list(auto_names)
            ac.set_active(auto_on)
            ac.connect("toggled", toggle_auto)
            repo_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            repo_box.pack_start(repo, False, False, 0)
            repo_box.pack_start(ac, False, False, 0)
        else:
            repo_box = repo
        cre, sz = docker_cache["imginfo"].get(c["img"], ("—", "—"))
        cre_l = Gtk.Label(label=cre, xalign=0.5)
        cre_l.set_justify(Gtk.Justification.CENTER)
        cre_l.set_size_request(90, -1)
        cre_l.set_ellipsize(Pango.EllipsizeMode.END)
        cre_l.get_style_context().add_class("dim-label")
        sz_l = Gtk.Label(label=sz, xalign=0.5)
        sz_l.set_justify(Gtk.Justification.CENTER)
        sz_l.set_size_request(70, -1)
        sz_l.set_ellipsize(Pango.EllipsizeMode.END)
        sz_l.get_style_context().add_class("dim-label")
        return [repo_box, tag, img, name_btn, port, sz_l, cre_l, st, cb]

    def row_press(_w, event, r):
        if event.type == Gdk.EventType.DOUBLE_BUTTON_PRESS:
            open_repo_folder(r)
            return True
        return False

    def make_row(r):
        star = Gtk.Button(label="★" if r["followed"] else "☆")
        star.set_relief(Gtk.ReliefStyle.NONE)
        star.set_valign(Gtk.Align.CENTER)
        name = Gtk.Label(xalign=0)
        name.set_markup(f"<b>{r['name']}</b>")
        name.set_ellipsize(Pango.EllipsizeMode.END)
        sub = Gtk.Label(xalign=0)
        sub.set_ellipsize(Pango.EllipsizeMode.END)
        sub.get_style_context().add_class("dim-label")
        url = Gtk.Label(xalign=0)
        url.set_ellipsize(Pango.EllipsizeMode.END)
        url.get_style_context().add_class("dim-label")
        btn_refresh = Gtk.Button(label="⟳")
        btn_refresh.set_relief(Gtk.ReliefStyle.NONE)
        btn_refresh.set_size_request(24, 18)
        btn_refresh.set_valign(Gtk.Align.CENTER)
        btn_refresh.set_no_show_all(True)
        topline = Gtk.Box(spacing=2)
        topline.pack_start(name, True, True, 0)
        topline.pack_end(btn_refresh, False, False, 0)
        topline.pack_end(sub, False, False, 0)
        namebox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        namebox.pack_start(topline, False, False, 0)
        namebox.pack_start(url, False, False, 0)
        evb = Gtk.EventBox()
        evb.set_size_request(250, -1)
        evb.set_margin_top(4)
        evb.set_margin_bottom(4)
        evb.add(namebox)
        evb.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        evb.connect("button-press-event", row_press, r)
        run = Gtk.Label(xalign=0)
        run.set_ellipsize(Pango.EllipsizeMode.END)
        run.get_style_context().add_class("dim-label")
        namebox.pack_start(run, False, False, 0)
        auto = Gtk.CheckButton()
        _al = Gtk.Label()
        _al.set_markup("<span foreground='#1d63ed'>auto-start</span>")
        auto.add(_al)
        auto.set_no_show_all(True)
        auto._lock = False
        auto._names = []
        auto.connect("toggled", toggle_auto)
        namebox.pack_start(auto, False, False, 0)
        cinfo = {}
        for key, wpx in (("ctag", 60), ("cimg", 140), ("ccre", 90),
                         ("csize", 70), ("cport", 60), ("cstart", 80)):
            lab = Gtk.Label(xalign=0)
            lab.set_size_request(wpx, -1)
            lab.set_ellipsize(Pango.EllipsizeMode.END)
            lab.get_style_context().add_class("dim-label")
            cinfo[key] = lab
        for k in ("ctag", "cport", "csize", "ccre", "cstart"):
            cinfo[k].set_xalign(0.5)
            cinfo[k].set_justify(Gtk.Justification.CENTER)
        for key in ("cname", "cid"):
            lab = Gtk.Label(xalign=0.5)
            lab.set_ellipsize(Pango.EllipsizeMode.END)
            lab.get_style_context().add_class("dim-label")
            cinfo[key] = lab
        name_btn = _copy_btn(cinfo["cname"], cinfo["cid"],
                             "click para copiar el ID")
        name_btn.set_size_request(150, -1)
        cinfo["cport"].connect("activate-link", open_port)
        btn_play = Gtk.Button(label="▶")
        btn_play.set_relief(Gtk.ReliefStyle.NONE)
        btn_play.set_size_request(34, -1)
        btn_play.set_no_show_all(True)
        btn_stop = Gtk.Button(label="⏹")
        btn_stop.set_relief(Gtk.ReliefStyle.NONE)
        btn_stop.set_size_request(34, -1)
        btn_stop.set_no_show_all(True)
        ctrl = Gtk.Box(spacing=2, halign=Gtk.Align.CENTER)
        ctrl.pack_start(btn_play, False, False, 0)
        ctrl.pack_start(btn_stop, False, False, 0)
        ctrl.pack_end(star, False, False, 0)
        bar = Gtk.ProgressBar()
        bar.set_show_text(True)
        bar.set_hexpand(True)
        bar.set_no_show_all(True)
        btn_cancel = Gtk.Button(label="✕")
        btn_cancel.set_no_show_all(True)
        prow = Gtk.Box(spacing=6, margin_end=10, margin_bottom=5)
        prow.pack_start(bar, True, True, 0)
        prow.pack_end(btn_cancel, False, False, 0)
        prow.set_no_show_all(True)
        explabel = Gtk.Label(xalign=0)
        explabel.get_style_context().add_class("dim-label")
        exp = Gtk.EventBox()
        exp.add(explabel)
        explabel.show()
        exp.set_no_show_all(True)
        ccells = []
        exptext = [""]
        expstate = [False]

        def _exp_click(_w, _ev, cc=ccells, lbl=explabel,
                       et=exptext, st=expstate):
            st[0] = not st[0]
            for ch in cc:
                ch.set_visible(st[0])
            lbl.set_markup(f"{'▾' if st[0] else '▸'}  {et[0]}")
            return True

        exp.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        exp.connect("button-press-event", _exp_click)
        star.connect("clicked",
                     lambda *_b, fn=r["full_name"]: toggle_star(fn))
        btn_refresh.connect(
            "clicked",
            lambda *_b, fn=r["full_name"]: request_clone(fn))
        btn_cancel.connect(
            "clicked",
            lambda *_b, fn=r["full_name"]: cancel(fn))
        btn_play.connect(
            "clicked",
            lambda *_b, fn=r["full_name"]: play(fn))
        btn_stop.connect(
            "clicked",
            lambda *_b, fn=r["full_name"]: stop(fn))
        cells = [evb, cinfo["ctag"], cinfo["cimg"], name_btn,
                 cinfo["cport"], cinfo["csize"], cinfo["ccre"],
                 cinfo["cstart"], ctrl]
        w = {"star": star, "name": name, "sub": sub, "url": url,
             "run": run, "auto": auto, "bar": bar, "refresh": btn_refresh,
             "cancel": btn_cancel, "play": btn_play, "stop": btn_stop,
             "prow": prow, "exp": exp, "explabel": explabel, "expkey": "",
             "exptext": exptext, "expstate": expstate,
             "ccells": ccells, "nsub": 0, "base": 0,
             **cinfo}
        return cells, exp, prow, w

    def refresh_list(repos):
        for w in rows.values():
            for ch in w["ccells"]:
                tbl.remove(ch)
        for wdg in body_widgets:
            tbl.remove(wdg)
        body_widgets.clear()
        rows.clear()
        state["names"] = []
        for i, r in enumerate(repos):
            base = 2 + i * 3
            cells, exp, prow, w = make_row(r)
            w["base"] = base
            for j, cell in enumerate(cells):
                tbl.attach(cell, j * 2, base, 1, 1)
                body_widgets.append(cell)
            tbl.attach(exp, 0, base + 1, 2, 1)
            body_widgets.append(exp)
            tbl.attach(prow, 2, base + 1, 15, 1)
            body_widgets.append(prow)
            hs = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
            tbl.attach(hs, 0, base + 2, 17, 1)
            body_widgets.append(hs)
            rows[r["full_name"]] = w
            state["names"].append(r["full_name"])
        for c in range(1, 9):
            vs = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
            tbl.attach(vs, c * 2 - 1, 0, 1, 2 + len(repos) * 3)
            body_widgets.append(vs)
        tbl.show_all()

    def tick():
        if not alive["v"]:
            return False
        docker_state()
        try:
            with DB() as db:
                allr = db.list_repos()
                prog = {p["repo_id"]: p for p in db.all_progress()}
                dirs = {r["full_name"]: db.repo_dir(r) for r in allr}
                lasts = db.last_downloads_map()
            exists_map = {}
            for r in allr:
                dd = dirs[r["full_name"]]
                try:
                    exists_map[r["full_name"]] = \
                        dd.exists() and any(dd.iterdir())
                except OSError:
                    exists_map[r["full_name"]] = False
            repos = [r for r in allr
                     if state["q"] in r["full_name"].lower()
                     and (not state["local_only"]
                          or exists_map[r["full_name"]])]
            if [r["full_name"] for r in repos] != state["names"]:
                refresh_list(repos)
            procs = []
            try:
                out = subprocess.run(
                    ["ps", "-eo", "pid=", "-o", "args="],
                    capture_output=True, text=True, timeout=5).stdout
                procs = [l.strip().split(None, 1)
                         for l in out.splitlines()
                         if len(l.strip().split(None, 1)) == 2]
            except Exception:
                pass
            nrun = 0
            for ridx, r in enumerate(repos):
                w = rows.get(r["full_name"])
                if not w:
                    continue
                w["star"].get_child().set_markup(
                    "<span foreground='#e6b800'>★</span>"
                    if r["followed"] else
                    "<span foreground='#999'>☆</span>")
                d = dirs[r["full_name"]]
                exists = exists_map[r["full_name"]]
                try:
                    jars = exists and list(d.glob("*.jar"))
                except OSError:
                    jars = []
                slug = r["name"].lower()
                toks = [t for t in slug.split("-") if len(t) > 3]
                conts, run_hits, stopped_hits = [], [], []
                for cid, img, cname, st, ports in docker_cache["containers"]:
                    low = f"{img} {cname}".lower()
                    if slug in low or any(k in low for k in toks):
                        c = {"id": cid, "img": img, "name": cname,
                             "st": st, "ports": _fmt_ports(ports),
                             "up": st.lower().startswith("up")}
                        conts.append(c)
                        (run_hits if c["up"] else stopped_hits).append(c)
                has_img = bool(run_hits or stopped_hits) or any(
                    slug in i or any(k in i for k in toks)
                    for i in docker_cache["images"])
                dstr = str(d)
                proc_hits = [pid for pid, args in procs if dstr in args]
                running = bool(run_hits or proc_hits)
                if running:
                    nrun += 1
                w["name"].set_markup(
                    ("<span foreground='#1a7f37'>●</span> " if running
                     else "<span foreground='#999'>●</span> ")
                    + f"<b>{r['name']}</b>")
                ld = lasts.get(r["id"]) or (exists and _dir_mtime(d)) or None
                w["url"].set_markup(
                    f"<span size='small'>"
                    f"{GLib.markup_escape_text(r['html_url'] or r['full_name'])}"
                    f"</span>")
                w["sub"].set_markup(
                    f"<span size='small' foreground='#888'>"
                    f"{ld[8:10]}/{ld[5:7]} {ld[11:16]}</span>"
                    if ld else "")
                w["sub"].set_tooltip_text(
                    f"ultima actualizacion: {ld}" if ld else None)
                tip = (f"{r['full_name']}\n"
                       f"ult. actualizacion: {lasts.get(r['id']) or 'nunca'}")
                if run_hits:
                    tip += "\ndocker: " + ", ".join(
                        c["name"] for c in run_hits)
                if proc_hits:
                    tip += "\nprocesos: " + ", ".join(proc_hits)
                w["name"].set_tooltip_text(tip)
                if len(conts) == 1:
                    c = conts[0]
                    w["cname"].set_text(c["name"])
                    w["cid"].set_text(c["id"])
                    w["cimg"].set_text(c["img"].replace("ghcr.io/", ""))
                    _tail = c["img"].rsplit("/", 1)[-1]
                    w["ctag"].set_text(
                        _tail.split(":", 1)[1] if ":" in _tail
                        else "latest")
                    _cre, _sz = docker_cache["imginfo"].get(
                        c["img"], ("—", "—"))
                    w["ccre"].set_text(_cre)
                    w["csize"].set_text(_sz)
                    if c["ports"]:
                        w["cport"].set_markup("\n".join(
                            f"<a href='http://localhost:{p}'>{p}</a>"
                            for p in c["ports"].split(" · ")))
                    else:
                        w["cport"].set_text("—")
                    if c["name"] in pending:
                        w["cstart"].set_markup(
                            f"<span foreground='#b58900'>"
                            f"{pending[c['name']]}</span>")
                    elif c["up"]:
                        w["cstart"].set_markup(
                            f"<span foreground='#1a7f37'>Running\n"
                            f"<span size='small'>"
                            f"{_started_ago(c['st'])}</span></span>")
                    else:
                        w["cstart"].set_markup(
                            "<span foreground='#888'>parado</span>")
                    w["exp"].set_visible(False)
                elif conts:
                    for k in ("cname", "cid", "cimg", "ctag", "ccre",
                              "csize", "cport", "cstart"):
                        w[k].set_text("—")
                    w["exptext"][0] = (
                        f"{_common_prefix([c['name'] for c in conts])}"
                        f" · {len(conts)}")
                    w["explabel"].set_markup(
                        f"{'▾' if w['expstate'][0] else '▸'}"
                        f"  {w['exptext'][0]}")
                    w["exp"].set_visible(True)
                else:
                    for k in ("cname", "cid", "cimg", "ctag", "ccre",
                              "csize", "cport", "cstart"):
                        w[k].set_text("")
                    w["exp"].set_visible(False)
                auto = w["auto"]
                auto._names = [c["name"] for c in conts]
                allauto = bool(conts) and all(
                    docker_cache["restart"].get(c["name"], "")
                    in ("always", "unless-stopped") for c in conts)
                auto.set_visible(len(conts) == 1)
                auto._lock = True
                auto.set_active(allauto)
                auto._lock = False
                nsub = len(conts) if len(conts) > 1 else 0
                newkey = "|".join(
                    f"{c['id']}:{c['img']}:{c['up']}:{c['ports']}"
                    f"{'!' if c['name'] in pending else ''}"
                    for c in conts) + f"#{allauto}" if nsub else ""
                if nsub != w["nsub"] or newkey != w["expkey"]:
                    for _ in range(w["nsub"]):
                        tbl.remove_row(w["base"] + 2)
                    w["ccells"].clear()
                    expd = w["expstate"][0]
                    prefix = _common_prefix([c["name"] for c in conts])
                    for j in range(nsub):
                        tbl.insert_row(w["base"] + 2 + j)
                        for col2, cell in zip(
                                (0, 2, 4, 6, 8, 10, 12, 14, 16),
                                cont_cells(
                                    conts[j], prefix,
                                    last=j == nsub - 1,
                                    auto_names=[c2["name"]
                                                for c2 in conts],
                                    auto_on=allauto)):
                            tbl.attach(cell, col2,
                                       w["base"] + 2 + j, 1, 1)
                            cell.show_all()
                            cell.set_visible(expd)
                            w["ccells"].append(cell)
                    shift = nsub - w["nsub"]
                    w["nsub"] = nsub
                    w["expkey"] = newkey
                    if shift:
                        for fn2 in state["names"][ridx + 1:]:
                            if fn2 in rows:
                                rows[fn2]["base"] += shift
                if run_hits:
                    w["run"].set_text("")
                elif proc_hits:
                    w["run"].set_markup(
                        "<span foreground='#1a7f37'>● "
                        f"{'JAR' if jars else 'proceso'}</span>")
                elif stopped_hits:
                    w["run"].set_markup(
                        "<span foreground='#888'>○ Docker (parado)</span>")
                elif has_img:
                    w["run"].set_markup(
                        "<span foreground='#888'>○ imagen local</span>")
                elif jars:
                    w["run"].set_text("JAR")
                elif exists and (d / ".git").exists():
                    w["run"].set_markup(
                        "<span foreground='#888'>full clone</span>")
                else:
                    w["run"].set_text("—")
                if r["full_name"] in pending:
                    w["play"].set_visible(False)
                    w["stop"].set_visible(False)
                    w["run"].set_markup(
                        f"<span foreground='#b58900'>"
                        f"{pending[r['full_name']]}</span>")
                else:
                    can_play = not run_hits and (
                        bool(stopped_hits) or
                        bool(jars and not proc_hits))
                    w["play"].set_visible(can_play)
                    w["play"].get_child().set_markup(
                        "<span foreground='#1a7f37' size='large'>▶</span>")
                    w["stop"].set_visible(running)
                    w["stop"].get_child().set_markup(
                        "<span foreground='#d32f2f' size='large'>⏹</span>")
                p = prog.get(r["id"])
                if p:
                    w["prow"].set_visible(True)
                    w["bar"].set_visible(True)
                    w["bar"].set_fraction(min(100, p["pct"]) / 100)
                    w["bar"].set_text(
                        p["detail"] or
                        f"{KIND_LABEL.get(p['kind'], p['kind'])} {p['pct']}%")
                    w["refresh"].set_visible(False)
                    w["cancel"].set_visible(True)
                elif r["full_name"] in active:
                    w["prow"].set_visible(True)
                    w["bar"].set_visible(True)
                    w["bar"].pulse()
                    w["bar"].set_text("preparando…")
                    w["refresh"].set_visible(False)
                    w["cancel"].set_visible(True)
                else:
                    w["prow"].set_visible(False)
                    w["bar"].set_visible(False)
                    w["cancel"].set_visible(False)
                    w["refresh"].set_tooltip_text(
                        "Actualizar" if exists else "Clonar")
                    w["refresh"].set_sensitive(True)
                    w["refresh"].set_visible(True)
            cnt.set_text(f"{len(repos)} repos · {nrun} en ejecucion")
        except Exception:
            import traceback
            traceback.print_exc()
        return True

    def on_q(e):
        state["q"] = e.get_text().strip().lower()
        tick()

    def on_local(cb):
        state["local_only"] = cb.get_active()
        tick()

    entry.connect("search-changed", on_q)
    cb_local.connect("toggled", on_local)
    tick()
    GLib.timeout_add(1000, tick)
    return outer


def _settings_page():
    """Tab Configuracion: credenciales, polling, carpeta, repo completo."""
    from gi.repository import Gtk
    with DB() as db:
        s = db.get_settings()
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
    box.set_border_width(18)

    def _card(title):
        c = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        c.get_style_context().add_class("settings-card")
        h = Gtk.Label(xalign=0)
        h.set_markup(f"<span size='large'><b>{title}</b></span>")
        c.pack_start(h, False, False, 0)
        box.pack_start(c, False, False, 0)
        return c

    c1 = _card("GitHub")
    g1 = Gtk.Grid(column_spacing=10, row_spacing=10)
    c1.pack_start(g1, False, False, 0)
    g1.attach(Gtk.Label(label="Usuario", xalign=0), 0, 0, 1, 1)
    e_user = Gtk.Entry()
    e_user.set_hexpand(True)
    e_user.set_text(s["user"])
    g1.attach(e_user, 1, 0, 1, 1)
    g1.attach(Gtk.Label(label="Token (PAT)", xalign=0), 0, 1, 1, 1)
    e_tok = Gtk.Entry()
    e_tok.set_hexpand(True)
    e_tok.set_text(s["token"])
    e_tok.set_visibility(False)
    e_tok.set_icon_from_icon_name(
        Gtk.EntryIconPosition.SECONDARY, "view-reveal-symbolic")
    e_tok.set_icon_tooltip_text(
        Gtk.EntryIconPosition.SECONDARY, "mostrar / ocultar")
    e_tok.connect("icon-press", lambda e, *_:
                  e.set_visibility(not e.get_visibility()))
    g1.attach(e_tok, 1, 1, 1, 1)

    c2 = _card("General")
    g2 = Gtk.Grid(column_spacing=10, row_spacing=10)
    c2.pack_start(g2, False, False, 0)
    g2.attach(Gtk.Label(label="Polling (seg, min 10)", xalign=0), 0, 0, 1, 1)
    e_poll = Gtk.Entry(width_chars=10)
    e_poll.set_text(str(s["poll_seconds"]))
    g2.attach(e_poll, 1, 0, 1, 1)
    g2.attach(Gtk.Label(label="Carpeta de descarga", xalign=0), 0, 1, 1, 1)
    hdir = Gtk.Box(spacing=4)
    e_dir = Gtk.Entry()
    e_dir.set_hexpand(True)
    e_dir.set_text(s["download_dir"])
    hdir.pack_start(e_dir, True, True, 0)
    btn_dir = Gtk.Button(label="...")
    hdir.pack_start(btn_dir, False, False, 0)
    g2.attach(hdir, 1, 1, 1, 1)
    cb_repo = Gtk.CheckButton(
        label="Descargar repo completo (git clone / zip)")
    cb_repo.set_active(s["download_full_repo"])
    g2.attach(cb_repo, 0, 2, 2, 1)

    c3 = _card("Sistema")
    autostart = (Path.home() / ".config" / "autostart" /
                 "deployer.desktop")
    cb_auto = Gtk.CheckButton(
        label="Arranque automatico (iniciar con Linux)")
    cb_auto.set_active(autostart.exists())
    c3.pack_start(cb_auto, False, False, 0)

    def toggle_autostart(chk):
        if chk.get_active():
            autostart.parent.mkdir(parents=True, exist_ok=True)
            autostart.write_text(
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=Deployer\n"
                f"Exec={sys.executable} {Path(__file__).resolve()}\n"
                "Terminal=false\n"
                "X-GNOME-Autostart-enabled=true\n")
        else:
            autostart.unlink(missing_ok=True)

    cb_auto.connect("toggled", toggle_autostart)

    hint = Gtk.Label(
        label="Un campo vacio usa el valor por defecto de config.py",
        xalign=0)
    hint.get_style_context().add_class("dim-label")
    box.pack_start(hint, False, False, 0)

    status = Gtk.Label(xalign=0)
    btn_save = Gtk.Button(label="Guardar")
    btn_save.get_style_context().add_class("settings-save")
    box.pack_start(btn_save, False, False, 0)
    box.pack_start(status, False, False, 0)

    def pick_dir(*_):
        fc = Gtk.FileChooserDialog(
            title="Elegir carpeta comun de descarga", parent=_MAIN["win"],
            action=Gtk.FileChooserAction.SELECT_FOLDER)
        fc.add_buttons("Cancelar", Gtk.ResponseType.CANCEL,
                       "Elegir", Gtk.ResponseType.OK)
        if fc.run() == Gtk.ResponseType.OK:
            e_dir.set_text(fc.get_filename())
        fc.destroy()

    def save(*_):
        poll_txt = e_poll.get_text().strip()
        poll = int(poll_txt) if poll_txt.isdigit() else 0
        if poll_txt and poll < 10:
            status.set_markup(
                '<span foreground="red">Polling minimo: 10s</span>')
            return
        with DB() as db:
            db.save_settings(e_user.get_text().strip(),
                             e_tok.get_text().strip(), poll or "",
                             e_dir.get_text().strip(), cb_repo.get_active())
            db.set_meta("refresh_requested", "1")
        status.set_text("Guardado ✓")
        refresh_menu()

    btn_dir.connect("clicked", pick_dir)
    btn_save.connect("clicked", save)
    return box


# ---------------- menu ----------------

def build_menu() -> Menu:
    with DB() as db:
        last_sync = db.get_meta("last_sync_at", "nunca")
        downloads = db.last_downloads(5)
        s = db.get_settings()

    dl_items = [
        item(f"{d['created_at']}  {d['kind']}  {d['ref'][:40]}  [{d['status']}]",
             None, enabled=False)
        for d in downloads
    ] or [item("(sin descargas)", None, enabled=False)]

    return Menu(
        item("Deployer", None, enabled=False),
        Menu.SEPARATOR,
        item("Repositorios...", open_main(0), default=True),
        Menu.SEPARATOR,
        item("Sincronizar ahora", on_sync_now),
        item(f"Ultima sync: {last_sync}", None, enabled=False),
        item("Ultimas descargas", Menu(*dl_items)),
        item("Configuracion", Menu(
            item(f"Usuario: {s['user'] or '(vacio)'}", None, enabled=False),
            item(f"Token: {_mask(s['token'])}", None, enabled=False),
            item(f"Polling: {s['poll_seconds']}s", None, enabled=False),
            item(f"Carpeta: {s['download_dir']}", None, enabled=False),
            item(f"Repo completo: {'si' if s['download_full_repo'] else 'no'}",
                 None, enabled=False),
            Menu.SEPARATOR,
            item("Editar...", open_main(1)),
        )),
        Menu.SEPARATOR,
        item("Detener servicio", on_stop_service),
        item("Salir", on_quit),
    )


def _gtk_menu(pmenu, icon):
    """Convierte un pystray.Menu en Gtk.Menu."""
    from gi.repository import Gtk
    gm = Gtk.Menu()
    for it in pmenu:
        if it is Menu.SEPARATOR:
            gm.append(Gtk.SeparatorMenuItem())
            continue
        txt = it.text(icon, it) if callable(it.text) else it.text
        gi = Gtk.MenuItem(label=txt or "")
        if it.submenu is not None:
            gi.set_submenu(_gtk_menu(it.submenu, icon))
        en = it.enabled(icon, it) if callable(it.enabled) else it.enabled
        gi.set_sensitive(bool(en))
        if it._action is not None:
            gi.connect("activate", lambda *_a, i=it: i(icon))
        gi.show_all()
        gm.append(gi)
    return gm


class _XTray:
    """Tray via XApp.StatusIcon (Cinnamon): el click izquierdo dispara
    'activate' y abre la ventana; el click derecho arma el menu como
    Gtk.Menu a partir de build_menu()."""

    def __init__(self, name, tooltip):
        import gi
        gi.require_version("XApp", "1.0")
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk, XApp
        self._Gtk = Gtk
        self._si = XApp.StatusIcon()
        self._si.set_name(name)
        self._si.set_tooltip_text(tooltip)
        png = "/tmp/deployer-tray.png"
        make_image().save(png)
        self._si.set_icon_name(png)
        self._si.connect("activate", self._on_activate)
        self._si.connect("button-release-event", self._on_button)
        self.menu = None

    def _on_activate(self, *_):
        if _MAIN["win"] is None:
            _build_main(0)
        else:
            _MAIN["nb"].set_current_page(0)
            _MAIN["win"].present()

    def _on_button(self, *_a):
        # XApp emite (icon, x, y, button, time, panel_position)
        if len(_a) > 3 and _a[3] == 3:
            _gtk_menu(build_menu(), self).popup_at_pointer(None)
            return True
        return False

    def run(self):
        self._Gtk.main()

    def stop(self):
        self._Gtk.main_quit()

    def update_menu(self):
        pass  # el menu se reconstruye en cada click derecho

    def notify(self, *_a, **_k):
        pass  # XApp no expone notificaciones


# ---------------- watcher de descargas ----------------

def notify_watcher(icon) -> None:
    """Notifica en la tray cada descarga nueva que registre el servicio."""
    while True:
        try:
            with DB() as db:
                pending = db.unnotified()
                for d in pending:
                    msg = f"{d['full_name']}: {d['kind']} {d['ref']} [{d['status']}]"
                    try:
                        icon.notify(msg, "Deployer")
                    except Exception:
                        pass  # backend sin notificaciones
                if pending:
                    db.mark_notified([d["id"] for d in pending])
                    refresh_menu()
        except Exception:
            pass
        time.sleep(10)


def main() -> None:
    global _icon
    try:
        _icon = _XTray("deployer", "Deployer")
    except Exception:
        _icon = pystray.Icon("deployer", make_image(),
                             "Deployer", build_menu())
    threading.Thread(target=notify_watcher, args=(_icon,), daemon=True).start()
    _icon.run()


if __name__ == "__main__":
    main()
