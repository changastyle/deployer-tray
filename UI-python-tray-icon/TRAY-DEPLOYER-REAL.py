#!/usr/bin/env python3
"""Launcher + tray icon de DEPLOYER.

Con sesion grafica: levanta el servicio Node (servicio-web-en-node/
server.js: daemon de sync + web :4848) en background y muestra la tray
(menu sobre la misma SQLite que escribe el daemon).

Sin display (server headless): este proceso SE REEMPLAZA por
`node server.js` en foreground (apto para systemd). El modo se puede
forzar con --service aunque haya display.

Corre como proceso propio:  python3 TRAY-DEPLOYER-REAL.py  [--service]
(o via el shim TRAY-DEPLOYER-WRAPPER.py en la raiz del repo)
"""
import glob
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent          # UI-python-tray-icon/
# El servicio es la carpeta hermana (misma raiz del repo). Frozen
# (PyInstaller/AppImage): el dir completo viaja en _MEIPASS via --add-data.
_FROZEN = getattr(sys, "frozen", False)
_BASE = Path(sys._MEIPASS) if _FROZEN else ROOT.parent
NODE_SERVER = _BASE / "servicio-web-en-node" / "server.js"

# Datos compartidos con el servicio Node: misma listener.db /
# REPOS-CLONADOS / log. Frozen: junto al .exe (AppRun del AppImage ya
# exporta GH_DATA_DIR a ~/.local/share/deployer).
_DATA = Path(sys.executable).resolve().parent if _FROZEN else NODE_SERVER.parent
os.environ.setdefault("GH_DATA_DIR", str(_DATA))


def _detect_display() -> bool:
    """True si hay sesion grafica usable para la tray."""
    if sys.platform in ("win32", "darwin"):
        return True
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return True
    # sesion X corriendo aunque el shell no la exporte (SSH a host con i3)
    for s in glob.glob("/tmp/.X11-unix/X*"):
        os.environ["DISPLAY"] = ":" + s.rsplit("X", 1)[-1]
        xauth = Path.home() / ".Xauthority"
        if not os.environ.get("XAUTHORITY") and xauth.exists():
            os.environ["XAUTHORITY"] = str(xauth)
        return True
    return False


HAS_DISPLAY = _detect_display() and "--service" not in sys.argv

if HAS_DISPLAY:
    try:
        import pystray
        from PIL import Image
        from pystray import Menu, MenuItem as item
    except Exception:
        # display detectado pero sin conexion real (xauth de otro
        # usuario, X roto): cae a modo servicio en vez de crashear
        HAS_DISPLAY = False
        pystray = Menu = item = Image = None
else:
    pystray = Menu = item = Image = None

from UTILS import core
from UTILS.ghrepo.db import DB

if HAS_DISPLAY:
    from UTILS.logo_utils.generar_logo import generar_logo_png

# ghrepo/core tambien importables como paquetes planos
sys.path.insert(0, str(ROOT / "UTILS"))

RECENT_LIMIT = 40
_icon = None
_MAIN = {"win": None, "nb": None}   # ventana principal + notebook


# ---------------- icono ----------------

COLOR_OK = "#ffffff"      # cohete blanco: todo en orden
COLOR_FALLO = "#e74c3c"   # cohete rojo: la ultima descarga fallo
COLOR_OFF = "#e74c3c"     # cohete rojo: el servicio esta detenido


def make_image(color: str = COLOR_OK) -> Image.Image:
    """Logo cohete rasterizado a 64x64 para la tray."""
    # lazy: el import de arriba es solo-con-display y en headless/builds
    # (AppImage icon) make_image tiene que funcionar igual.
    from UTILS.logo_utils.generar_logo import generar_logo_png
    return generar_logo_png(color, 64)


def _hubo_fallo() -> bool:
    """True si la ultima descarga registrada termino en error."""
    try:
        with DB() as db:
            ult = db.last_downloads(1)
        return bool(ult) and ult[0]["status"] == "error"
    except Exception:
        return False


def _color_actual() -> str:
    return COLOR_FALLO if _hubo_fallo() else COLOR_OK


_svc_state = {"running": None}
_LAST_ICON_COLOR = {"c": None}


def _icon_color() -> str:
    """Negro si el servicio esta detenido; si no, blanco/rojo."""
    return COLOR_OFF if not core.service_running() else _color_actual()


def actualizar_icono() -> None:
    """Pone el icono blanco/rojo/negro segun estado; si el servicio
    cambio de estado reconstruye el menu (Iniciar/Detener)."""
    if _icon is None:
        return
    running = core.service_running()
    prev = _svc_state["running"]
    _svc_state["running"] = running
    if prev is not None and prev != running:
        refresh_menu()
    color = COLOR_OFF if not running else _color_actual()
    if hasattr(_icon, "set_estado"):
        _icon.set_estado(color)
    else:
        try:
            _icon.icon = make_image(color)
        except Exception:
            pass


def refresh_menu() -> None:
    if _icon:
        _icon.menu = build_menu()
        _icon.update_menu()


# ---------------- acciones ----------------

def toggle_follow(full_name: str):
    def _action(icon, _item):
        core.toggle_follow(full_name)
        refresh_menu()
    return _action


def on_sync_now(icon, _item):
    core.request_sync()


def _svc_label(_item) -> str:
    """Texto dinamico del item: pystray lo llama como text(item)."""
    return "Detener servicio" if core.service_running() \
        else "Iniciar servicio"


def on_toggle_service(icon, _item):
    if core.service_running():
        core.stop_service()
    else:
        core.start_service()
    actualizar_icono()
    refresh_menu()


def on_quit(icon, _item):
    icon.stop()


def _launch_browser(url: str) -> None:
    """Abre url en Chrome si existe; si no, navegador por defecto."""
    if not sys.platform.startswith("linux"):
        import webbrowser
        webbrowser.open(url)
        return
    import shutil as _sh
    for exe in ("google-chrome", "google-chrome-stable",
                "chromium", "chromium-browser"):
        if _sh.which(exe):
            subprocess.Popen([exe, url], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return
    subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)


def on_open_web(icon, _item):
    _launch_browser(core.web_url())


# ---------------- ventana principal (tabs) ----------------

RUN_MARKUP = {
    "running": "",
    "jar_proc": "<span foreground='#1a7f37' size='large'>●</span> JAR",
    "proc": "<span foreground='#1a7f37' size='large'>●</span> proceso",
    "stopped": "<span foreground='#888' size='large'>○</span> Docker (parado)",
    "image": "<span foreground='#888' size='large'>○</span> imagen local",
    "jar": "JAR",
    "clone": "<span foreground='#888'>full clone</span>",
    "none": "—",
}


def open_repo_folder(r) -> None:
    """Abre la carpeta del repo en el gestor de archivos."""
    core.open_folder(r["full_name"])


def open_main(page: int):
    """Menu action: abre la ventana principal en la tab `page` (0..1).
    Sin GTK (Windows/mac no hay PyGObject): la web :4848 cubre esa
    misma UI (tabla de repos + settings)."""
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
        except Exception:
            # Sin GTK: la web tiene una ruta por vista (/repos, /configuracion)
            import webbrowser
            webbrowser.open(core.web_url()
                            + ("/configuracion" if page == 1 else "/repos"))
            return
        GLib.idle_add(work)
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
        .subrow {
            background-color: #f4f6fb;
            border-left: 3px solid #dfe4f0;
            padding-left: 6px;
        }
        .subrow-last {
            border-bottom-left-radius: 8px;
            border-bottom: 1px solid #dfe4f0;
            padding-bottom: 3px;
        }
        .subrow-first {
            border-top-left-radius: 8px;
            border-top-right-radius: 8px;
            border-bottom: none;
        }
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
            ("Repositorio", 250, 0.5),
            ("Tags", 60, 0.5), ("Imagenes", 140, 0.5),
            ("Contenedores", 150, 0.5), ("Puertos", 60, 0.5),
            ("Peso", 70, 0.5), ("Imagen creada", 110, 0.5),
            ("Ultimo Pull", 90, 0.5), ("Iniciado", 80, 0.5),
            ("Control", 90, 0.5)]):
        lab = Gtk.Label(xalign=xal)
        lab.set_markup(f"<b>{title}</b>")
        if width > 0:
            lab.set_size_request(width, -1)
        tbl.attach(lab, col * 2, 0, 1, 1)
    tbl.attach(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL),
               0, 1, 19, 1)
    sc.add(tbl)
    outer.pack_start(sc, True, True, 0)
    state = {"q": "", "names": [], "local_only": True}
    rows = {}
    body_widgets = []

    def request_clone(full_name):
        core.request_clone(full_name)
        tick()

    def toggle_star(full_name):
        core.toggle_follow(full_name)
        refresh_menu()

    def cancel(full_name):
        core.cancel(full_name)
        tick()

    def play(full_name):
        core.play(full_name)

    def stop(full_name):
        core.stop(full_name)

    def open_port(_lbl, uri):
        """Abre http://localhost:PORT en el navegador."""
        _launch_browser(uri)
        return True

    def cont_start(cname):
        core.cont_start(cname)

    def cont_stop(cname):
        core.cont_stop(cname)

    def toggle_auto(chk):
        """Check 'auto-start': aplica docker update --restart a los
        contenedores del repo."""
        names = getattr(chk, "_names", None)
        if getattr(chk, "_lock", False) or not names:
            return
        core.set_restart(list(names), chk.get_active())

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
            ("<span foreground='#9db8f0'>└─ </span>" if last else
             "<span foreground='#9db8f0'>├─ </span>")
            + ("<span foreground='#1a7f37' size='large'>●</span> " if c["up"]
               else "<span foreground='#888' size='large'>○</span> ")
            + GLib.markup_escape_text(sfx))
        repo.get_style_context().add_class("dim-label")
        repo.get_style_context().add_class("subrow")
        if last:
            repo.get_style_context().add_class("subrow-last")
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
        if c["ports_l"]:
            pub = set(c.get("ports_pub") or [])
            loc = set(c.get("ports_local") or [])
            port.set_markup("\n".join(
                f"<a href='http://localhost:{p}'>{p}</a>"
                + (" \U0001f513" if p in pub else
                   " \U0001f512" if p in loc else "")
                for p in c["ports_l"]))
            if pub or loc:
                port.set_tooltip_text(
                    "\U0001f513 expuesto publicamente (0.0.0.0)\n"
                    "\U0001f512 solo localhost (127.0.0.1)")
        else:
            port.set_text("—")
        port.connect("activate-link", open_port)
        st = Gtk.Label(xalign=0.5)
        st.set_justify(Gtk.Justification.CENTER)
        st.set_size_request(80, -1)
        if c["pend"]:
            st.set_markup(
                f"<span foreground='#b58900'>"
                f"{c['pend']}</span>")
        elif c["up"]:
            st.set_markup(
                f"<span foreground='#1a7f37'>Running\n"
                f"<span size='small'>{c['ago']}</span>"
                f"</span>")
        else:
            st.set_markup("<span foreground='#888'>parado</span>")
        pl = Gtk.Button(label="▶")
        pl.set_relief(Gtk.ReliefStyle.NONE)
        pl.set_size_request(30, -1)
        pl.get_child().set_markup(
            "<span foreground='#1a7f37'>▶</span>")
        pl.set_no_show_all(True)
        pl.set_visible(not c["up"] and not c["pend"])
        pl.connect("clicked",
                   lambda *_b, n=c["name"]: cont_start(n))
        sp = Gtk.Button(label="⏹")
        sp.set_relief(Gtk.ReliefStyle.NONE)
        sp.set_size_request(30, -1)
        sp.get_child().set_markup(
            "<span foreground='#d32f2f'>⏹</span>")
        sp.set_no_show_all(True)
        sp.set_visible(c["up"] and not c["pend"])
        sp.connect("clicked",
                   lambda *_b, n=c["name"]: cont_stop(n))
        cb = Gtk.Box(spacing=2, halign=Gtk.Align.CENTER)
        cb.pack_start(pl, False, False, 0)
        cb.pack_start(sp, False, False, 0)
        tag = Gtk.Label(xalign=0.5)
        tag.set_justify(Gtk.Justification.CENTER)
        tag.set_size_request(60, -1)
        tag.set_ellipsize(Pango.EllipsizeMode.END)
        tag.set_text(c["tag"])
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
        cre_l = Gtk.Label(label=c["created"], xalign=0.5)
        cre_l.set_justify(Gtk.Justification.CENTER)
        cre_l.set_size_request(90, -1)
        cre_l.set_ellipsize(Pango.EllipsizeMode.END)
        cre_l.get_style_context().add_class("dim-label")
        upd_l = Gtk.Label(label="—", xalign=0.5)
        upd_l.set_justify(Gtk.Justification.CENTER)
        upd_l.set_size_request(90, -1)
        upd_l.get_style_context().add_class("dim-label")
        sz_l = Gtk.Label(label=c["size"], xalign=0.5)
        sz_l.set_justify(Gtk.Justification.CENTER)
        sz_l.set_size_request(70, -1)
        sz_l.set_ellipsize(Pango.EllipsizeMode.END)
        sz_l.get_style_context().add_class("dim-label")
        return [repo_box, tag, img, name_btn, port, sz_l, cre_l,
                upd_l, st, cb]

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
        url.connect("activate-link", open_port)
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
        _al.show()  # no_show_all del padre impediria que se muestre
        auto.set_no_show_all(True)
        auto._lock = False
        auto._names = []
        auto.connect("toggled", toggle_auto)
        namebox.pack_start(auto, False, False, 0)
        cinfo = {}
        for key, wpx in (("ctag", 60), ("cimg", 140), ("ccre", 90),
                         ("cupd", 90),
                         ("csize", 70), ("cport", 60), ("cstart", 80)):
            lab = Gtk.Label(xalign=0)
            lab.set_size_request(wpx, -1)
            lab.set_ellipsize(Pango.EllipsizeMode.END)
            lab.get_style_context().add_class("dim-label")
            cinfo[key] = lab
        for k in ("ctag", "cport", "csize", "ccre", "cupd", "cstart"):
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
        exp.get_style_context().add_class("subrow")
        exp.get_style_context().add_class("subrow-first")
        ccells = []
        exptext = [""]
        expstate = [True]  # hijos siempre desplegados al inicio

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
                 cinfo["cupd"], cinfo["cstart"], ctrl]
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
                if i:
                    cell.set_margin_top(15)
                tbl.attach(cell, j * 2, base, 1, 1)
                body_widgets.append(cell)
            tbl.attach(exp, 0, base + 1, 2, 1)
            body_widgets.append(exp)
            tbl.attach(prow, 2, base + 1, 17, 1)
            body_widgets.append(prow)
            hs = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
            tbl.attach(hs, 0, base + 2, 19, 1)
            body_widgets.append(hs)
            rows[r["full_name"]] = w
            state["names"].append(r["full_name"])
        for c in range(1, 10):
            vs = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
            tbl.attach(vs, c * 2 - 1, 0, 1, 2 + len(repos) * 3)
            body_widgets.append(vs)
        tbl.show_all()

    def tick():
        if not alive["v"]:
            return False
        try:
            snap = core.build_snapshot(state["q"], state["local_only"])
            repos = snap["repos"]
            if [r["full_name"] for r in repos] != state["names"]:
                refresh_list(repos)
            for ridx, r in enumerate(repos):
                w = rows.get(r["full_name"])
                if not w:
                    continue
                w["star"].get_child().set_markup(
                    "<span foreground='#e6b800'>★</span>"
                    if r["followed"] else
                    "<span foreground='#999'>☆</span>")
                conts = r["conts"]
                run_hits = [c for c in conts if c["up"]]
                running = r["running"]
                w["name"].set_markup(
                    ("<span foreground='#1a7f37' size='large'>●</span> "
                     if running else
                     "<span foreground='#999' size='large'>●</span> ")
                    + f"<b>{r['name']}</b>")
                ld = r["last"]
                u = r["html_url"] or r['full_name']
                w["url"].set_markup(
                    f"<span size='small'>"
                    + (f"<a href='{GLib.markup_escape_text(u)}'>"
                       f"{GLib.markup_escape_text(u)}</a>"
                       if r["html_url"] else
                       GLib.markup_escape_text(u))
                    + "</span>")
                w["sub"].set_markup("")
                w["cupd"].set_markup(
                    f"<span size='small'>"
                    f"{ld[8:10]}/{ld[5:7]}/{ld[0:4]}"
                    f"\n{ld[11:16]}</span>"
                    if ld else "—")
                w["cupd"].set_tooltip_text(
                    f"ultima actualizacion: {ld}" if ld else None)
                tip = (f"{r['full_name']}\n"
                       f"ult. actualizacion: {r['last_dl'] or 'nunca'}")
                if run_hits:
                    tip += "\ndocker: " + ", ".join(
                        c["name"] for c in run_hits)
                if r["procs"]:
                    tip += "\nprocesos: " + ", ".join(r["procs"])
                w["name"].set_tooltip_text(tip)
                if len(conts) == 1:
                    c = conts[0]
                    w["cname"].set_text(c["name"])
                    w["cid"].set_text(c["id"])
                    w["cimg"].set_text(c["img"].replace("ghcr.io/", ""))
                    w["ctag"].set_text(c["tag"])
                    w["ccre"].set_text(c["created"])
                    w["csize"].set_text(c["size"])
                    if c["ports_l"]:
                        pub = set(c.get("ports_pub") or [])
                        loc = set(c.get("ports_local") or [])
                        w["cport"].set_markup("\n".join(
                            f"<a href='http://localhost:{p}'>{p}</a>"
                            + (" \U0001f513" if p in pub else
                               " \U0001f512" if p in loc else "")
                            for p in c["ports_l"]))
                        if pub or loc:
                            w["cport"].set_tooltip_text(
                                "\U0001f513 expuesto publicamente (0.0.0.0)\n"
                                "\U0001f512 solo localhost (127.0.0.1)")
                    else:
                        w["cport"].set_text("—")
                    if c["pend"]:
                        w["cstart"].set_markup(
                            f"<span foreground='#b58900'>"
                            f"{c['pend']}</span>")
                    elif c["up"]:
                        w["cstart"].set_markup(
                            f"<span foreground='#1a7f37'>Running\n"
                            f"<span size='small'>"
                            f"{c['ago']}</span></span>")
                    else:
                        w["cstart"].set_markup(
                            "<span foreground='#888'>parado</span>")
                    w["exp"].set_visible(False)
                elif conts:
                    w["cid"].set_text("—")
                    for k in ("cimg", "ctag", "cname"):
                        w[k].set_text(str(len(conts)))
                    w["cport"].set_text(
                        str(r["n_ports"]) if r["n_ports"] else "—")
                    w["ccre"].set_text(r["min_created"] or "—")
                    w["csize"].set_text(r["sum_size"] or "—")
                    scol, stxt = {
                        "all": ("#1a7f37", "All Running"),
                        "partial": ("#b58900", "Partial Running"),
                        "none": ("#d73a49", "All Stopped"),
                    }[r["run_state"]]
                    w["cstart"].set_markup(
                        f"<span foreground='{scol}'>{stxt}"
                        + (f"\n<span size='small'>{r['min_ago']}</span>"
                           if r["min_ago"] else "")
                        + "</span>")
                    w["exptext"][0] = f"<b>{len(conts)} Hijos</b>"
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
                allauto = r["allauto"]
                auto.set_visible(len(conts) == 1)
                auto._lock = True
                auto.set_active(allauto)
                auto._lock = False
                nsub = len(conts) if len(conts) > 1 else 0
                newkey = "|".join(
                    f"{c['id']}:{c['img']}:{c['up']}:{c['ports']}"
                    f"{'!' if c['pend'] else ''}"
                    for c in conts) + f"#{allauto}" if nsub else ""
                if nsub != w["nsub"] or newkey != w["expkey"]:
                    for _ in range(w["nsub"]):
                        tbl.remove_row(w["base"] + 2)
                    w["ccells"].clear()
                    expd = w["expstate"][0]
                    prefix = r["prefix"]
                    for j in range(nsub):
                        tbl.insert_row(w["base"] + 2 + j)
                        for col2, cell in zip(
                                (0, 2, 4, 6, 8, 10, 12, 14, 16, 18),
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
                w["run"].set_markup(
                    RUN_MARKUP.get(r["run_kind"], "—")
                    + (f"\n<span size='small' foreground='#d32f2f'>"
                       f"{GLib.markup_escape_text(r['error'])}</span>"
                       if r.get("error") else ""))
                if r["pend"]:
                    w["play"].set_visible(False)
                    w["stop"].set_visible(False)
                    w["run"].set_markup(
                        f"<span foreground='#b58900'>"
                        f"{r['pend']}</span>")
                else:
                    w["play"].set_visible(r["can_play"])
                    w["play"].get_child().set_markup(
                        "<span foreground='#1a7f37' size='large'>▶</span>")
                    w["stop"].set_visible(running)
                    w["stop"].get_child().set_markup(
                        "<span foreground='#d32f2f' size='large'>⏹</span>")
                p = r["prog"]
                if p:
                    w["prow"].set_visible(True)
                    w["bar"].set_visible(True)
                    w["bar"].set_fraction(min(100, p["pct"]) / 100)
                    w["bar"].set_text(
                        p["detail"] or f"{p['label']} {p['pct']}%")
                    w["refresh"].set_visible(False)
                    w["cancel"].set_visible(True)
                elif r["cloning"]:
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
                        "Actualizar" if r["exists"] else "Clonar")
                    w["refresh"].set_sensitive(True)
                    w["refresh"].set_visible(True)
            cnt.set_text(
                f"{len(repos)} repos · {snap['running']} en ejecucion")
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
    cb_auto = Gtk.CheckButton(
        label="Arranque automatico (iniciar con Linux)")
    cb_auto.set_active(core.autostart_enabled())
    c3.pack_start(cb_auto, False, False, 0)
    cb_auto.connect(
        "toggled", lambda chk: core.set_autostart(chk.get_active()))

    c4 = _card("Web")
    g4 = Gtk.Grid(column_spacing=10, row_spacing=10)
    c4.pack_start(g4, False, False, 0)
    g4.attach(Gtk.Label(label="Puerto", xalign=0), 0, 0, 1, 1)
    e_webport = Gtk.Entry(width_chars=10)
    e_webport.set_text(str(core.web_port()))
    g4.attach(e_webport, 1, 0, 1, 1)
    btn_web = Gtk.LinkButton(uri=core.web_url(), label=core.web_url())
    g4.attach(btn_web, 2, 0, 1, 1)

    def _upd_web_link(*_):
        btn_web.set_uri(core.web_url(e_webport.get_text().strip() or None))
        btn_web.set_label(btn_web.get_uri())

    def _open_web(btn):
        """True siempre: la apertura la maneja _launch_browser."""
        _launch_browser(btn.get_uri())
        return True

    e_webport.connect("changed", _upd_web_link)
    btn_web.connect("activate-link", _open_web)
    cb_ufw = Gtk.CheckButton(
        label="Permitir en firewall (ufw allow)")
    cb_ufw.set_active(core.web_ufw_enabled())
    g4.attach(cb_ufw, 0, 1, 2, 1)
    cb_ufw._lock = False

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
        err = core.save_settings(e_user.get_text().strip(),
                                 e_tok.get_text().strip(),
                                 e_poll.get_text().strip(),
                                 e_dir.get_text().strip(),
                                 cb_repo.get_active())
        err = err or core.set_web_port(e_webport.get_text().strip())
        if err:
            status.set_markup(f'<span foreground="red">{err}</span>')
            return
        status.set_text("Guardado ✓")
        refresh_menu()

    def toggle_ufw(chk):
        if chk._lock:
            return
        err = core.set_web_ufw(chk.get_active())
        if err:
            chk._lock = True
            chk.set_active(not chk.get_active())
            chk._lock = False
            status.set_markup(
                f'<span foreground="red">ufw: {err}</span>')

    cb_ufw.connect("toggled", toggle_ufw)
    btn_dir.connect("clicked", pick_dir)
    btn_save.connect("clicked", save)
    return box


# ---------------- menu ----------------

def build_menu() -> Menu:
    with DB() as db:
        last_sync = db.get_meta("last_sync_at", "nunca")
        downloads = db.last_downloads(5)

    dl_items = [
        item(f"{d['created_at']}  {d['kind']}  {d['ref'][:40]}  [{d['status']}]",
             None, enabled=False)
        for d in downloads
    ] or [item("(sin descargas)", None, enabled=False)]

    return Menu(
        item("Deployer", None, enabled=False),
        Menu.SEPARATOR,
        item("Repos", open_main(0), default=True),
        item("Web Administrator", on_open_web),
        Menu.SEPARATOR,
        item("Sincronizar ahora", on_sync_now),
        # item(f"Ultima sync: {last_sync}", None, enabled=False),
        # item("Ultimas descargas", Menu(*dl_items)),
        item("Configuracion", open_main(1)),
        Menu.SEPARATOR,
        item(_svc_label, on_toggle_service),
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
    """Tray via XApp.StatusIcon (Cinnamon): XApp ancla y muestra los menus
    por nosotros (click izquierdo = menu primario, derecho = secundario).
    El icono es el cohete: blanco en estado normal, rojo si la ultima
    descarga fallo (ver set_estado)."""

    def __init__(self, name, tooltip):
        import gi
        gi.require_version("XApp", "1.0")
        gi.require_version("Gtk", "3.0")
        from gi.repository import XApp
        self._si = XApp.StatusIcon()
        self._si.set_name(name)
        self._si.set_tooltip_text(tooltip)
        self._GLib = None
        try:
            from gi.repository import GLib
            self._GLib = GLib
        except Exception:
            pass
        self._pngs = {
            COLOR_OK: "/tmp/deployer-tray.png",
            COLOR_FALLO: "/tmp/deployer-tray-fallo.png",
            COLOR_OFF: "/tmp/deployer-tray-off.png",
        }
        for color, png in self._pngs.items():
            make_image(color).save(png)
        self._color = None
        self._menus = None
        self.set_estado(_icon_color())
        self._set_menus()
        self.menu = None

    def _set_menus(self):
        """(Re)construye los menus Gtk y los registra en XApp.
        Debe correr en el main thread (ver update_menu)."""
        self._menus = (_gtk_menu(build_menu(), self),
                       _gtk_menu(build_menu(), self))
        self._si.set_primary_menu(self._menus[0])
        self._si.set_secondary_menu(self._menus[1])

    def set_estado(self, color: str) -> None:
        """Cambia el icono (blanco/rojo/negro) si el estado cambio.
        GTK no es thread-safe: el cambio se encola al main loop."""
        if color == self._color:
            return
        self._color = color
        if self._GLib is not None:
            self._GLib.idle_add(self._si.set_icon_name,
                                self._pngs[color])
        else:
            self._si.set_icon_name(self._pngs[color])

    def run(self):
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        Gtk.main()

    def stop(self):
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        Gtk.main_quit()

    def update_menu(self):
        # refresh_menu() puede venir del hilo watcher: encolar en GTK.
        if self._GLib is not None:
            self._GLib.idle_add(self._set_menus)
        else:
            self._set_menus()

    def notify(self, *_a, **_k):
        pass  # XApp no expone notificaciones


# ---------------- watcher de descargas ----------------

def notify_watcher(icon) -> None:
    """Notifica en la tray cada descarga nueva que registre el servicio."""
    while True:
        try:
            actualizar_icono()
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


def _otra_instancia() -> bool:
    """True si ya hay otro python ejecutando la tray. El cmdline puede
    terminar en -real.py (directo) o -wrapper.py (via shim/runpy)."""
    try:
        me = os.getpid()
        for pid, args in core.list_procs():
            low = args.rstrip().lower()
            if int(pid) != me and "python" in low and \
                    (low.endswith("tray-deployer-real.py") or
                     low.endswith("tray-deployer-wrapper.py")):
                return True
    except Exception:
        pass
    return False


def _exec_node_service() -> int:
    """Headless: corre `node server.js` en foreground (exec real en
    POSIX; en Windows un child que devuelve su exit code)."""
    node = shutil.which("node") or shutil.which("nodejs")
    if not node:
        print("deployer: 'node' no encontrado en PATH "
              "(se necesita Node >=22.5 para el servicio)",
              file=sys.stderr)
        return 1
    if os.name == "posix":
        os.execv(node, ["node", str(NODE_SERVER)])
        return 0
    return subprocess.call([node, str(NODE_SERVER)],
                           cwd=str(NODE_SERVER.parent))


def main() -> None:
    global _icon
    if not HAS_DISPLAY:
        sys.exit(_exec_node_service())
    core.start_service()  # node server.js en bg: daemon + web :4848
    if _otra_instancia():
        # Dos iconos XApp se pisan el nombre en dbus; la segunda cae al
        # backend appindicator que termina en SIGSEGV. Mejor salir.
        print("deployer: ya hay una instancia corriendo; saliendo",
              file=sys.stderr)
        return
    # _XTray es solo para Linux (XApp/GTK); el resto va por pystray.
    if sys.platform.startswith("linux"):
        try:
            _icon = _XTray("deployer", "Deployer")
        except Exception:
            _icon = None
    if _icon is None:
        _icon = pystray.Icon("deployer", make_image(_icon_color()),
                             "Deployer", build_menu())
    threading.Thread(target=notify_watcher, args=(_icon,), daemon=True).start()
    _icon.run()


if __name__ == "__main__":
    main()
