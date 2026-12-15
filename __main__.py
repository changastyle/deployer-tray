"""Permite `python deployer-tray/` -> ejecuta deployer.py (launcher)."""
import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).resolve().parent / "deployer.py"),
               run_name="__main__")
