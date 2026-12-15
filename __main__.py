"""Permite `python deployer-tray/` -> ejecuta TRAY-DEPLOYER.py (launcher)."""
import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).resolve().parent / "TRAY-DEPLOYER.py"),
               run_name="__main__")
