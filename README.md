# DEPLOYER

Daemon + web UI para seguir repositorios de GitHub y descargar
automaticamente sus artifacts (releases `.jar`, imagenes GHCR, clones)
cuando cambian. En escritorio suma un tray icon (Python) que lanza y
controla el servicio.

## Estructura

| Carpeta | Rol |
|---|---|
| `TRAY-DEPLOYER.py` | Launcher: con display levanta el servicio Node en bg + tray icon; sin display hace `node server.js` directo |
| `NODE/` | El servicio completo (Node >=22.5, cero dependencias npm) |
| `NODE/server.js` | Entrada: daemon de sync + web `:4848` |
| `NODE/WEB/index.html` | SPA que sirve la web (tabla de repos + settings) |
| `NODE/DATABASE/` | Schema SQLite; los datos viven ahi (`listener.db`) — la tray y el daemon comparten la misma DB |
| `UTILS/` | Soporte Python de la tray (core, ghrepo, logo) |
| `UTILS/SCRIPTS/` | Archivo historico de la version 100% Python (service.py, web-manager, builds PyInstaller) |
| `UTILS/OUT/` | Ultimo AppImage generado de la version Python |

## Uso

```bash
python3 TRAY-DEPLOYER.py            # con display: tray icon + servicio Node
python3 TRAY-DEPLOYER.py --service  # fuerza modo daemon (sin tray)

# o el servicio Node directo (headless, systemd):
cd NODE && node server.js
node server.js --once          # un solo ciclo de sync y sale
```

La interfaz web queda en `http://localhost:4848` (tabla de repos,
play/stop de contenedores, estrellas, sync y settings).
Env: `DEPLOYER_WEB_HOST` (default `0.0.0.0`, usar `127.0.0.1` para solo
local), `DEPLOYER_WEB_PORT` (default `4848`), `GH_DATA_DIR` (mover los
datos fuera del codigo — la tray lo exporta a `NODE/` para compartir la
DB), `GH_TOKEN` / `GH_USER` (o el campo Token en la UI),
`GH_POLL_SECONDS` (default 60).

Deteccion de display (Linux): `DISPLAY`/`WAYLAND_DISPLAY` -> sesion X
activa en `/tmp/.X11-unix/` (cubre SSH a un host con i3) -> headless.

## Como funciona

- La web marca `repos.followed=1` en SQLite; el daemon la lee cada ciclo.
- Push nuevo en repo seguido **con package GHCR** -> `docker pull ghcr.io/<owner>/<pkg>:<tag>` y relanza los contenedores.
- Release nuevo en repo seguido -> descarga el asset (`.jar` preferido).
- **Repo completo** (opcion en Settings) -> `git clone` / `git pull` (o tarball si no hay git).
- Cada descarga queda en la tabla `downloads`.
- Comunicacion UI <-> daemon via tabla `meta` (`refresh_requested`, `stop_service`) y, para clones, `POST /api/clone` en el puerto web.
- La tray es solo vista/control: el daemon Node es quien hace todo el trabajo.

Credenciales docker aisladas en `~/.ghcr-docker-config` (evita el store `pass`).
Log del servicio: `listener.log`.
