// Carga dependencies/<os>/*.txt — formato lineal por pasos:
//
//   nombre: Docker + Compose       (opcional, default: nombre del archivo)
//   # comentarios con #
//
//   paso: engine instalado         (etiqueta del paso)
//   check: docker --version        (debe salir con code 0 en sh -c / cmd /c)
//   cmd: apt-get install -y docker.io   (lo que lo arregla; $USER -> usuario)
//   note: aviso extra al terminar ok    (opcional)
//
// Agregar una dependencia = tirar un .txt nuevo en la carpeta.
import fs from 'node:fs';
import path from 'node:path';
import * as config from '../../config.js';

export function loadDeps(osDir) {
  // -> {key: {nombre, steps: [{label, check, cmd, note}]}}
  const dir = path.join(config.APP_DIR, 'dependencies', osDir);
  const out = {};
  let files = [];
  try {
    files = fs.readdirSync(dir).filter((f) => f.endsWith('.txt')).sort();
  } catch { return out; }
  for (const f of files) {
    const key = f.replace(/\.txt$/, '');
    const dep = _parse(fs.readFileSync(path.join(dir, f), 'utf-8'));
    dep.nombre = dep.nombre || key;
    out[key] = dep;
  }
  return out;
}

function _parse(text) {
  const dep = { nombre: null, steps: [] };
  let cur = null;
  for (const raw of String(text).split('\n')) {
    const l = raw.trim();
    if (!l || l.startsWith('#')) continue;
    const m = /^([a-z_-]+):\s*(.*)$/i.exec(l);
    if (!m) continue;
    const k = m[1].toLowerCase(), v = m[2];
    if (k === 'nombre') {
      dep.nombre = v;
    } else if (k === 'paso') {
      cur = { label: v, check: '', cmd: '', note: '' };
      dep.steps.push(cur);
    } else if (cur && ['check', 'cmd', 'note'].includes(k)) {
      cur[k] = v;
    }
  }
  dep.steps = dep.steps.filter((s) => s.check || s.cmd);
  return dep;
}
