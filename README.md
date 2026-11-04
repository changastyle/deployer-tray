# GITHUB-REPO-LISTENER

Servicio + tray icon para seguir repositorios de GitHub y descargar
automaticamente sus artifacts (releases `.jar`, imagenes GHCR) cuando cambian.

## Componentes

| Archivo | Rol |
|---|---|
| `UTILS/service.py` | Daemon: sincroniza repos y descarga artifacts de los seguidos |
| `deployer.py` | Tray icon (UI separada): marcar ⭐, buscar, ver descargas |
| `UTILS/install_autostart.py` | Auto-arranque en login (Linux `.desktop` / Windows registry) |
| `database/database.sql` | Schema SQLite; los datos viven en `database/listener.db` |
| `UTILS/ghrepo` | Modulos: `config`, `db`, `github_client`, `docker_ops` |
| `UTILS/descargar-imagen-github.py` | Herramienta standalone: pull+run de una imagen GHCR |
| `TEST-INTEGRACION` | Listado simple de repos por terminal |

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
python3 UTILS/service.py           # daemon (o: --once para un solo ciclo)
python3 deployer.py                # icono de bandeja
python3 UTILS/install_autostart.py # registra ambos al login (Linux/Windows)
```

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
