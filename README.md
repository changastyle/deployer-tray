# DEPLOYER

Daemon + web UI para seguir repositorios de GitHub y descargar
automaticamente sus artifacts (releases `.jar`, imagenes GHCR, clones)
cuando cambian.

## Estructura

| Carpeta | Rol |
|---|---|
| `NODE/` | La app completa (Node >=22.5, cero dependencias npm) |
| `NODE/server.js` | Entrada: daemon de sync + web `:4848` |
| `NODE/WEB/index.html` | SPA que sirve la web (tabla de repos + settings) |
| `NODE/DATABASE/` | Schema SQLite; los datos viven ahi (`listener.db`) |
| `UTILS/SCRIPTS/` | Archivo historico de la version Python (tray GTK + PyInstaller) |
| `UTILS/OUT/` | Ultimo AppImage generado de la version Python |

## Uso

```bash
cd NODE
node server.js          # daemon + web (un solo proceso, headless OK)
node server.js --once   # un solo ciclo de sync y sale
```

La interfaz web queda en `http://localhost:4848` (tabla de repos,
play/stop de contenedores, estrellas, sync y settings).
Env: `DEPLOYER_WEB_HOST` (default `0.0.0.0`, usar `127.0.0.1` para solo
local), `DEPLOYER_WEB_PORT` (default `4848`), `GH_DATA_DIR` (mover los
datos fuera del codigo), `GH_TOKEN` / `GH_USER` (o el campo Token en la
UI), `GH_POLL_SECONDS` (default 60).

## Como funciona

- La web marca `repos.followed=1` en SQLite; el daemon la lee cada ciclo.
- Push nuevo en repo seguido **con package GHCR** → `docker pull ghcr.io/<owner>/<pkg>:<tag>` y relanza los contenedores.
- Release nuevo en repo seguido → descarga el asset (`.jar` preferido).
- **Repo completo** (opcion en Settings) → `git clone` / `git pull` (o tarball si no hay git).
- Cada descarga queda en la tabla `downloads`.
- Comunicacion web↔daemon via tabla `meta` (`refresh_requested`, `stop_service`).

Credenciales docker aisladas en `~/.ghcr-docker-config` (evita el store `pass`).
Log del servicio: `listener.log`.
