#!/usr/bin/env bash
# ============================================================================
#  GENERAR-APPIMAGE.SH
#  Build completo de Deployer (Linux):
#    pip install (requirements + pyinstaller) + PyInstaller ->
#    AppDir + appimagetool -> OUT/Deployer-<VERSION>-x86_64.AppImage
#
#  VERSIONES Y FECHA:
#    - La version se lee del archivo VERSION en la raiz del proyecto.
#    - La fecha del build se muestra en el resumen (YYYY-MM-DD).
#    - Uso: ./GENERAR-APPIMAGE.sh [nueva_version]
#      Si se pasa una version (ej: 1.1.0) se actualiza VERSION antes de compilar.
#
#  El AppImage contiene tray + servicio: AppRun levanta el daemon en
#  background y luego la tray. Los datos van a
#  ${XDG_DATA_HOME:-~/.local/share}/deployer (el mount es read-only).
# ============================================================================
set -euo pipefail

# El .sh esta en UI-python-tray-icon/UTILS/SCRIPTS/:
#   APP_ROOT = UI-python-tray-icon (tray, requirements, UTILS/)
#   ROOT     = raiz del repo (VERSION, OUT/, servicio-web-en-node/)
SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ROOT="$(cd "$SELF_DIR/../.." && pwd)"
ROOT="$(cd "$SELF_DIR/../../.." && pwd)"
OUT="$ROOT/OUT"
DIST="$SELF_DIR/dist"
WORK="$SELF_DIR/build"
TOOLS="$SELF_DIR/tools"
APPDIR="$SELF_DIR/Deployer.AppDir"
APPIMAGETOOL="$TOOLS/appimagetool"
ARCH="$(uname -m)"

die() { echo; echo "ERROR: $1"; exit 1; }

echo
echo "============================================================"
echo "  Build Deployer  ->  OUT/ (AppImage)"
echo "============================================================"
echo

# ---------------------------------------------------------------------------
# 1 - VERIFICAR PYTHON, PIP Y DESCARGADOR:
# ---------------------------------------------------------------------------
echo "[1/6] Verificando Python, pip y wget/curl..."

# Usar siempre el .venv del proyecto: en Debian/Ubuntu el Python de sistema
# es "externally managed" (PEP 668) y pip install falla. Si no existe, se
# crea aca (requiere python3-venv).
if [ ! -x "$ROOT/.venv/bin/python" ]; then
    SYS_PY="$(command -v python3 || true)"
    [ -n "$SYS_PY" ] || die "Python 3 no encontrado en el PATH (se necesita 3.10+)."
    echo "     - Creando entorno virtual en .venv/ ..."
    "$SYS_PY" -m venv "$ROOT/.venv" \
        || die "No se pudo crear .venv. Instala: sudo apt install python3-venv python3-full"
fi
PY="$ROOT/.venv/bin/python"
"$PY" -m pip --version >/dev/null 2>&1 || die "pip no disponible para $PY."
command -v wget >/dev/null 2>&1 || command -v curl >/dev/null 2>&1 \
    || die "Se necesita wget o curl para bajar appimagetool."
echo "      $("$PY" --version 2>&1) OK  ($PY)"

# ---------------------------------------------------------------------------
# 2 - VERSION (archivo VERSION) Y FECHA DEL BUILD:
# ---------------------------------------------------------------------------
echo
echo "[2/6] Leyendo version de VERSION y fecha del build..."

VERSION="?"
[ -f "$ROOT/VERSION" ] && VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"

# Si se paso una version por parametro -> actualizar VERSION antes de compilar:
if [ -n "${1:-}" ]; then
    echo "      Actualizando version en VERSION: $VERSION -> $1"
    echo "$1" > "$ROOT/VERSION"
    VERSION="$1"
fi

FECHA="$(date +%Y-%m-%d)"
echo "      Version: $VERSION  -  Fecha: $FECHA"

# ---------------------------------------------------------------------------
# 3 - MATAR PROCESOS QUE BLOQUEEN OUT\ Y LIMPIAR BUILD ANTERIOR:
# ---------------------------------------------------------------------------
echo
echo "[3/6] Cerrando instancias previas..."

pkill -f "Deployer" >/dev/null 2>&1 || true
sleep 1

rm -rf "$APPDIR"
rm -f  "$OUT"/Deployer-*.AppImage
rm -f  "$DIST/Deployer"

echo "     - Limpieza completada."

# ---------------------------------------------------------------------------
# 4 - INSTALAR DEPENDENCIAS Y COMPILAR CON PYINSTALLER:
# ---------------------------------------------------------------------------
echo
echo "[4/6] Instalando dependencias y compilando con PyInstaller..."

# python-xlib: backend de pystray usable en frozen (gi/AppIndicator son libs
# de sistema y PyInstaller no las empaqueta; _xorg es Python puro).
"$PY" -m pip install --quiet -r "$APP_ROOT/requirements.txt" pyinstaller python-xlib

# -p APP_ROOT: resuelve 'UTILS.ghrepo.*' (imports de la tray)
# -p APP_ROOT/UTILS: resuelve 'ghrepo.*' plano
# --add-data: el servicio Node COMPLETO va embebido en _MEIPASS/
#   servicio-web-en-node (server.js + WEB/index.html + DATABASE.sql +
#   utils/): la tray frozen lo localiza via sys._MEIPASS y lo corre con
#   el `node` del host (Node 22+ requerido en la maquina destino).
# --hidden-import: pystray elige backend por importlib (PyInstaller no lo ve).
echo "     - Deployer (tray + servicio Node embebido)..."
"$PY" -m PyInstaller --noconfirm --clean --onefile \
    --name Deployer \
    --distpath "$DIST" --workpath "$WORK" --specpath "$SELF_DIR" \
    -p "$APP_ROOT" -p "$APP_ROOT/UTILS" \
    --add-data "$ROOT/servicio-web-en-node:servicio-web-en-node" \
    --hidden-import=pystray._xorg \
    "$APP_ROOT/TRAY-DEPLOYER-REAL.py"

echo
echo "      Compilacion exitosa!"

# ---------------------------------------------------------------------------
# 5 - ARMAR AppDir Y EMPAQUETAR CON APPIMAGETOOL:
# ---------------------------------------------------------------------------
echo
echo "[5/6] Armando AppDir y generando AppImage..."

mkdir -p "$APPDIR/usr/bin" "$TOOLS"
cp "$DIST/Deployer" "$APPDIR/usr/bin/"

# Icono: el mismo que dibuja la tray (estrella amarilla sobre circulo oscuro).
# PYSTRAY_BACKEND=dummy: importar el modulo no exige display X (headless/CI).
# TRAY-DEPLOYER-REAL.py tiene guiones: se carga por runpy, no por import.
( cd "$APP_ROOT" && PYSTRAY_BACKEND=dummy "$PY" -c \
    "import runpy; runpy.run_path('TRAY-DEPLOYER-REAL.py')['make_image']().resize((256,256)).save('$APPDIR/deployer.png')" )

# AppRun: el mount de la AppImage es read-only -> los datos van a
# XDG_DATA_HOME; con display levanta el servicio en bg y la tray,
# sin display (o --service) corre solo el daemon + web :4848:
cat > "$APPDIR/AppRun" <<'APPRUN'
#!/usr/bin/env bash
HERE="$(dirname "$(readlink -f "$0")")"
export GH_DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/deployer"
mkdir -p "$GH_DATA_DIR"
# Si el shell no tiene display pero hay una sesion X corriendo en la
# maquina (ej: SSH a un host con i3 en :0), adoptarla para la tray:
if [ -z "${DISPLAY:-}" ] && [ -z "${WAYLAND_DISPLAY:-}" ]; then
    for s in /tmp/.X11-unix/X*; do
        [ -S "$s" ] || continue
        export DISPLAY=":${s#/tmp/.X11-unix/X}"
        if [ -z "${XAUTHORITY:-}" ] && [ -f "$HOME/.Xauthority" ]; then
            export XAUTHORITY="$HOME/.Xauthority"
        fi
        break
    done
fi
# Headless (server sin X/Wayland) o --service: el propio binario hace
# `exec node _MEIPASS/servicio-web-en-node/server.js` (daemon + web :4848);
# la tray no puede correr sin display.
SERVICE_ONLY=0
[ "${1:-}" = "--service" ] && { SERVICE_ONLY=1; shift; }
if [ "$SERVICE_ONLY" = "1" ] || \
   { [ -z "${DISPLAY:-}" ] && [ -z "${WAYLAND_DISPLAY:-}" ]; }; then
    exec "$HERE/usr/bin/Deployer" --service "$@"
fi
exec "$HERE/usr/bin/Deployer" "$@"
APPRUN
chmod +x "$APPDIR/AppRun"

cat > "$APPDIR/deployer.desktop" <<'DESKTOP'
[Desktop Entry]
Type=Application
Name=Deployer
Comment=Escucha repos de GitHub: releases, imagenes GHCR y clones
Exec=Deployer
Icon=deployer
Categories=Development;Utility;
Terminal=false
DESKTOP

# appimagetool: del PATH o bajado a UTILS/SCRIPTS/tools/:
if ! command -v appimagetool >/dev/null 2>&1 && [ ! -x "$APPIMAGETOOL" ]; then
    echo "     - Descargando appimagetool ($ARCH)..."
    URL="https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-$ARCH.AppImage"
    if command -v wget >/dev/null 2>&1; then
        wget -q "$URL" -O "$APPIMAGETOOL"
    else
        curl -sSL "$URL" -o "$APPIMAGETOOL"
    fi
    chmod +x "$APPIMAGETOOL"
fi
AITOOL="$(command -v appimagetool || echo "$APPIMAGETOOL")"

APPIMAGE="$OUT/Deployer-$VERSION-$ARCH.AppImage"
mkdir -p "$OUT"

# appimagetool necesita FUSE; si no hay, corre extract-and-run:
if ! ARCH="$ARCH" "$AITOOL" "$APPDIR" "$APPIMAGE" 2>/dev/null; then
    ARCH="$ARCH" "$AITOOL" --appimage-extract-and-run "$APPDIR" "$APPIMAGE" \
        || die "appimagetool fallo (revisa los mensajes de arriba)."
fi
chmod +x "$APPIMAGE"

echo "     - OUT/$(basename "$APPIMAGE")"
echo

# ---------------------------------------------------------------------------
# 6 - VERIFICAR QUE QUEDO EL APPIMAGE EN OUT/:
# ---------------------------------------------------------------------------
echo "[6/6] Verificando OUT/..."
[ -f "$APPIMAGE" ] || die "No se genero el AppImage en OUT/."

echo
echo "============================================================"
echo "  BUILD COMPLETADO - OUT/"
echo "============================================================"
echo
echo "  Version:  $VERSION"
echo "  Fecha:    $FECHA"
echo
echo "  Para ejecutar:"
echo "    OUT/$(basename "$APPIMAGE")"
echo
echo "  IMPORTANTE: necesita FUSE en el host (o correr con"
echo "  --appimage-extract-and-run). Los datos persisten en"
echo "  ~/.local/share/deployer (database + REPOS-CLONADOS)."
echo
