#!/usr/bin/env python3
"""Registra el auto-arranque del servicio y la tray al iniciar sesion.

    python3 install_autostart.py             # instalar
    python3 install_autostart.py --uninstall # quitar

Linux:   ~/.config/autostart/*.desktop (XDG autostart)
Windows: HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run
"""
import platform
import shutil
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent   # UTILS/
ROOT = BASE.parent                        # raiz del proyecto
PY = Path(sys.executable)
ENTRIES = [
    ("deployer-service", BASE / "service.py",
     "Deployer - daemon de sync"),
    ("deployer-tray", ROOT / "deployer.py",
     "Deployer - tray icon"),
]


def python_for(script: Path) -> str:
    """Para la tray (pystray) elegir un python que pueda importar `gi`,
    asi usa el backend appindicator (con menu) y no xorg (sin menu)."""
    if script.name != "deployer.py":
        return str(PY)
    for cand in (PY, Path(shutil.which("python3") or ""), Path("/usr/bin/python3")):
        if cand.exists() and subprocess.run(
                [str(cand), "-c", "import gi"], capture_output=True).returncode == 0:
            return str(cand)
    return str(PY)


def _desktop_entry(comment: str, script: Path) -> str:
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={comment}\n"
        f"Exec={python_for(script)} {script}\n"
        "X-GNOME-Autostart-enabled=true\n"
        "Terminal=false\n"
    )


def install_linux() -> None:
    auto = Path.home() / ".config" / "autostart"
    auto.mkdir(parents=True, exist_ok=True)
    for name, script, comment in ENTRIES:
        f = auto / f"{name}.desktop"
        f.write_text(_desktop_entry(comment, script), encoding="utf-8")
        print(f"  + {f}")
    print("Autostart Linux instalado. Activo desde el proximo login.")


def uninstall_linux() -> None:
    auto = Path.home() / ".config" / "autostart"
    for name, *_ in ENTRIES:
        f = auto / f"{name}.desktop"
        if f.exists():
            f.unlink()
            print(f"  - {f}")
    print("Autostart Linux quitado.")


def _windows_key(uninstall: bool):
    import winreg
    return winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Run",
        0, winreg.KEY_SET_VALUE)


def install_windows() -> None:
    import winreg
    # pythonw.exe evita la consola negra al arrancar
    with _windows_key(False) as k:
        for name, script, _ in ENTRIES:
            base_py = Path(python_for(script))
            pyw = base_py.with_name("pythonw.exe")
            exe = pyw if pyw.exists() else base_py
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ,
                              f'"{exe}" "{script}"')
            print(f"  + HKCU Run: {name}")
    print("Autostart Windows instalado. Activo desde el proximo login.")


def uninstall_windows() -> None:
    import winreg
    with _windows_key(True) as k:
        for name, *_ in ENTRIES:
            try:
                winreg.DeleteValue(k, name)
                print(f"  - HKCU Run: {name}")
            except FileNotFoundError:
                pass
    print("Autostart Windows quitado.")


def main() -> None:
    uninstall = "--uninstall" in sys.argv
    system = platform.system()
    if system == "Linux":
        (uninstall_linux if uninstall else install_linux)()
    elif system == "Windows":
        (uninstall_windows if uninstall else install_windows)()
    else:
        sys.exit(f"Plataforma no soportada: {system}")


if __name__ == "__main__":
    main()
