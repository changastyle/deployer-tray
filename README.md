# DEPLOYER

Daemon + web UI para seguir repositorios de GitHub y descargar
automaticamente sus artifacts (releases `.jar`, imagenes GHCR, clones)
cuando cambian. En escritorio suma un tray icon (Python) que lanza y
controla el servicio.

## Estructura

| Carpeta | Rol |
|---|---|
| `TRAY-DEPLOYER-WRAPPER.py` | Entry de la raiz: shim `runpy` hacia el REAL (permite `python TRAY-DEPLOYER-WRAPPER.py`) |
| `servicio-web-en-node/` | El servicio completo (Node >=22.5, cero dependencias npm) |
| `servicio-web-en-node/server.js` | Entrada: daemon de sync + web `:4848` |
| `servicio-web-en-node/utils/<feature>/` | Modulos por plataforma (index + windows + linux) |
| `servicio-web-en-node/utils/deps/` | Dependencias: lee los `.txt` de `dependencies/`, chequea e instala (apt/winget) |
| `servicio-web-en-node/dependencies/<linux|windows>/*.txt` | Definicion declarativa por dependencia: `paso` + `check` + `cmd` (+ `note`); agregar una = tirar un archivo |
| `servicio-web-en-node/WEB/index.html` | SPA que sirve la web (paginas /repos y /configuracion) |
| `servicio-web-en-node/DATABASE/` | Schema SQLite; los datos viven ahi (`listener.db`) |
| `docker-compose/` | Variante headless: el servicio dentro de un contenedor `node:22` (sin Dockerfile) |
| `UI-python-tray-icon/` | Todo el lado Python: tray icon + launcher |
| `UI-python-tray-icon/TRAY-DEPLOYER-REAL.py` | Launcher: con display levanta el servicio Node en bg + tray; sin display hace `node server.js` directo |
| `UI-python-tray-icon/UTILS/` | Soporte Python de la tray (core, ghrepo, logo) |
| `UI-python-tray-icon/UTILS/SCRIPTS/` | Archivo historico de la version 100% Python |
| `UI-python-tray-icon/UTILS/OUT/` | Ultimo AppImage generado de la version Python |

## Uso

```bash
python3 TRAY-DEPLOYER-WRAPPER.py                        # tray + servicio (entry raiz)
python UI-python-tray-icon/TRAY-DEPLOYER-REAL.py        # lo mismo, directo al REAL
python UI-python-tray-icon/TRAY-DEPLOYER-REAL.py --service  # fuerza modo daemon

# o el servicio Node directo (headless, systemd):
cd servicio-web-en-node && node server.js
node server.js --once          # un solo ciclo de sync y sale

# o el servicio dentro de Docker (headless):
cd docker-compose && docker compose up -d
```

La interfaz web queda en `http://localhost:4848` (paginas `/repos` y
`/configuracion`). Env: `DEPLOYER_WEB_HOST` (default `0.0.0.0`, usar
`127.0.0.1` para solo local), `DEPLOYER_WEB_PORT` (default `4848`),
`GH_DATA_DIR` (mover los datos fuera del codigo — la tray lo exporta a
`servicio-web-en-node/` para compartir la DB), `GITHUB_USER` /
`GITHUB_PAT` (alias `GH_USER`/`GH_TOKEN`; o el campo Token en la UI),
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

## Play, logs y errores

- **Play (▶)** arranca lo que el repo declare: contenedor parado → `docker start`; compose → `compose up -d --build` (con fallback a build local si el pull de GHCR falla); `.jar` → `java -jar`; o launcher detectado (`npm`, `python`).
- Si el repo tiene **`deployer-prep.sh`** en la raiz, el play lo corre primero — convencion para generar artefactos gitignored que el build necesite (lo que el CI haria: stamps, modelos descargados).
- **Log en vivo** (`▸ log` debajo de auto-start, o el boton ≡): consola inline que mezcla las ops del deployer y `docker logs` de los contenedores, con busqueda, auto-seguir y actualizacion por segundo. Durante "iniciando…" el **⏹ rojo** aborta la operacion (mata el proceso y limpia lo que quedo a medias).
- **✗ error** clickeable abre el log completo del ultimo fallo (boton Copiar); si es una dependencia faltante ofrece instalarla desde la card **Dependencias**.

## Dependencias

Card **Dependencias** en `/configuracion`: lista lo que el servicio puede
necesitar (docker+compose, git, java, python, ufw…) con estado **por paso**
(p.ej. docker = engine + plugin compose + daemon corriendo + permiso socket)
y boton "ejecutar" por paso o "instalar todo". Cada definicion vive en
`dependencies/<os>/<dep>.txt`:

```
nombre: Docker + Compose

paso: engine instalado
check: docker --version
cmd: apt-get install -y docker.io

paso: permiso socket (grupo docker)
check: docker info
cmd: usermod -aG docker $USER
note: cerrar sesion y volver a entrar para que tome el grupo
```

`check` debe salir ok para considerar el paso completo; `cmd` lo corrige
(apt con `sudo -S`/`pkexec` en Linux, winget en Windows) con log en vivo en
la propia card. Agregar una dependencia nueva = tirar un `.txt`, sin tocar
codigo.

## Autostart

El toggle (web o ventana GTK de la tray) escribe
`~/.config/autostart/deployer.desktop` (o `HKCU\...\Run` en Windows)
apuntando **a la tray** — asi al iniciar sesion se ve el icono y ella levanta
el servicio. Si el servicio corre standalone sin tray (headless), el
autostart apunta a `node server.js`.

Credenciales docker aisladas en `~/.ghcr-docker-config` (evita el store `pass`).
Log del servicio: `listener.log`.
