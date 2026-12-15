// Implementacion Linux de autostart: archivo .desktop en
// ~/.config/autostart/ (XDG Autostart, lo leen GNOME/KDE/i3/etc).
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const DESKTOP = path.join(os.homedir(), '.config', 'autostart',
                          'deployer.desktop');

export function enabled() {
  return fs.existsSync(DESKTOP);
}

export function set(on, exe, arg) {
  if (on) {
    fs.mkdirSync(path.dirname(DESKTOP), { recursive: true });
    fs.writeFileSync(DESKTOP,
      '[Desktop Entry]\n'
      + 'Type=Application\n'
      + 'Name=Deployer\n'
      + `Exec=${exe} ${arg}\n`
      + 'Terminal=false\n'
      + 'X-GNOME-Autostart-enabled=true\n');
  } else {
    fs.rmSync(DESKTOP, { force: true });
  }
  return null;
}
