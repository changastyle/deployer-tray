# GITHUB-REPO-LISTENER

Servicio + tray icon para seguir repositorios de GitHub y descargar
automaticamente sus artifacts (releases `.jar`, imagenes GHCR) cuando cambian.

## Componentes

| Archivo | Rol |
|---|---|
| `UTILS/service.py` | Daemon: sincroniza repos y descarga artifacts de los seguidos |
| `UTILS/core.py` | Capa comun: `build_snapshot()` + acciones (docker, clone, settings) |
| `deployer.py` | Tray icon (UI GTK sobre `core`): marcar ⭐, buscar, ver descargas |
| `UTILS/web-manager-deployer.py` | Web UI en `:4848` (misma logica que la tray, via `core`) |
| `WEB/index.html` | SPA que sirve la web (tabla de repos + settings) |
| `UTILS/install_autostart.py` | Auto-arranque en login (Linux `.desktop` / Windows registry) |
| `DATABASE` | Schema SQLite; los datos viven en `DATABASE` |
| `UTILS/ghrepo` | Modulos: `config`, `db`, `github_client`, `docker_ops` |
| `UTILS/descargar-imagen-github.py` | Herramienta standalone: pull+run de una imagen GHCR |
| `TEST-INTEGRACION` | Listado simple de repos por terminal |
| `swap-resizer/` | App PyQt6 standalone: monitoriza y redimensiona `/swapfile` (ver `SWAP-RESIZER.md`) |

## Instalacion

```bash
pip install -r requirements.txt
```

> **Linux**: los dialogos (buscar repo, settings) usan **Gtk via `gi`** — la
> misma libreria del backend `appindicator`, no hace falta tkinter.
> **Debian/Ubuntu sin pip**: `sudo apt install python3-pystray python3-pil`
> (el system python ya trae `gi`/`Gtk`/`PIL`). Importante: la tray necesita
> un python con `gi` para que pystray use el backend `appindicator`
> (con menu). Sin `gi` cae al backend `xorg`, cuyo click NO abre menu.
> El `.venv` del proyecto se creo con `--system-site-packages` por esto.

El token se toma de `GH_TOKEN` (hay uno por defecto en `UTILS/ghrepo`).
Intervalo del daemon: `GH_POLL_SECONDS` (default 60).

## Uso

```bash
python3 UTILS/service.py               # daemon (o: --once para un solo ciclo)
python3 deployer.py                    # icono de bandeja
python3 UTILS/web-manager-deployer.py  # solo la web :4848 (opcional; la
                                       # levantan service.py y deployer.py)
python3 UTILS/install_autostart.py     # registra ambos al login (Linux/Windows)
```

La interfaz web replica la UI de la tray en `http://localhost:4848`
(misma tabla de repos, play/stop de contenedores, estrellas, sync y
settings). La levantan `service.py` y `deployer.py` en un hilo; si uno ya
bindeo el puerto, el otro reintenta en loop. Env: `DEPLOYER_WEB_HOST`
(default `0.0.0.0`, usar `127.0.0.1` para solo local) y
`DEPLOYER_WEB_PORT` (default `4848`).

## Como funciona

- La tray marca `repos.followed=1` en SQLite; el servicio la lee cada ciclo.
- Push nuevo en repo seguido **con package GHCR** → `docker pull ghcr.io/<owner>/<pkg>:<tag>`.
- Release nuevo en repo seguido → descarga el asset (`.jar` preferido).
- **Repo completo** (opcion en Settings) → `git clone` / `git pull` (o zipball si no hay git).
- **Destino**: carpeta comun en Settings (`download_dir`) → `<comun>/<repo>/`;
  cada repo seguido puede elegir su propia carpeta desde el menu (submenu del repo).
- Cada descarga queda en la tabla `downloads`; la tray la notifica.
- Comunicacion tray↔servicio via tabla `meta` (`refresh_requested`, `stop_service`).

Credenciales docker aisladas en `~/.ghcr-docker-config` (evita el store `pass`).
Log del servicio: `listener.log`.
