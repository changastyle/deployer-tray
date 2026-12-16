"""Configuracion central del proyecto."""
import os
import sys
from pathlib import Path

# Credenciales (sobreescribibles por entorno). Las "oficiales" son
# GITHUB_USER/GITHUB_PAT; GH_USER/GH_TOKEN quedan como alias.
TOKEN = os.environ.get("GITHUB_PAT") or os.environ.get("GH_TOKEN", "")
USER = os.environ.get("GITHUB_USER") or os.environ.get("GH_USER", "changastyle")

# Rutas (el proyecto vive en la raiz; el codigo en UTILS/).
# Frozen (PyInstaller): la data persiste junto al .exe y el schema SQL
# se lee del bundle (_MEIPASS), donde va empaquetado via --add-data.
# GH_DATA_DIR (lo exporta AppRun en el AppImage) pisa todo: el mount de
# la AppImage es read-only y no puede alojar listener.db.
_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = (Path(os.environ["GH_DATA_DIR"]) if os.environ.get("GH_DATA_DIR")
            else Path(sys.executable).resolve().parent if _FROZEN
            else Path(__file__).resolve().parents[2])
DB_DIR = BASE_DIR / "DATABASE"
DB_SCHEMA = (Path(sys._MEIPASS) / "servicio-web-en-node" / "DATABASE"
             / "DATABASE.sql" if _FROZEN else DB_DIR / "DATABASE.sql")
DB_PATH = DB_DIR / "listener.db"
# Un nivel arriba del dir de datos: DEPLOYER/REPOS-CLONADOS/<name>.
DOWNLOADS_DIR = BASE_DIR.parent / "REPOS-CLONADOS"

# Docker / GHCR (mismo criterio que descargar-imagen-github.py)
REGISTRY = "ghcr.io"
DOCKER_CONFIG = Path.home() / ".ghcr-docker-config"
DESKTOP_SOCK = Path.home() / ".docker" / "desktop" / "docker.sock"

# Servicio
POLL_INTERVAL = int(os.environ.get("GH_POLL_SECONDS", "60"))  # segundos entre syncs
TICK_SECONDS = 5  # granularidad para chequear flags de meta
