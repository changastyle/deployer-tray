"""Shim de conveniencia: permite `python TRAY-DEPLOYER-WRAPPER.py [--service]`
desde la raiz del repo. El launcher real vive en
UI-python-tray-icon/TRAY-DEPLOYER-REAL.py."""
import runpy
import sys
from pathlib import Path

_REAL = (Path(__file__).resolve().parent
         / "UI-python-tray-icon" / "TRAY-DEPLOYER-REAL.py")

# run_path no toca sys.path: hay que agregar la carpeta del launcher
# real para que resuelva `from UTILS import ...`.
sys.path.insert(0, str(_REAL.parent))

runpy.run_path(str(_REAL), run_name="__main__")
