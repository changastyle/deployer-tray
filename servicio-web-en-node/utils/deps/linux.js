// Dependencias declarativas (Debian/Ubuntu/Mint): lee
// dependencies/linux/*.txt — cada "check:" corre con sh -c y cada
// "cmd:" con sudo -S (password) o pkexec. La instalacion es async en
// background; status() expone progreso y log para la UI.
import { spawn, spawnSync } from 'node:child_process';
import os from 'node:os';
import { loadDeps } from './parser.js';

const _DEPS = loadDeps('linux');
const _st = { dep: null, running: false, done: false, ok: false,
              log: '' };

const _ok = (check) =>
  spawnSync('sh', ['-c', check],
            { encoding: 'utf-8', timeout: 20000 }).status === 0;

export function deps() {
  const out = {};
  for (const [k, d] of Object.entries(_DEPS)) {
    out[k] = {
      nombre: d.nombre,
      steps: d.steps.map((s) => ({
        label: s.label,
        ok: s.check ? _ok(s.check) : !s.cmd,
        has_cmd: !!s.cmd,
      })),
    };
  }
  out.node = { nombre: 'Node.js', steps: [
    { label: 'runtime del servicio', ok: true, has_cmd: false }] };
  return out;
}

export function install(dep, step, password) {
  // [error|null]. step = indice de paso (null = todos los que fallen).
  // Corre en background: status() reporta el progreso.
  if (process.platform === 'darwin') {
    return ['en macOS instala con brew (ej: brew install --cask docker)'];
  }
  const d = _DEPS[dep];
  if (!d) return [`dependencia desconocida: ${dep}`];
  if (_st.running) return ['ya hay una instalacion en curso'];
  const idx = (step === null || step === undefined)
    ? null : parseInt(step, 10);
  const todo = (idx === null ? d.steps
                : (d.steps[idx] ? [d.steps[idx]] : []))
    .filter((s) => s.cmd && !(s.check && _ok(s.check)));
  if (!todo.length) return ['nada que hacer: ya esta ok'];
  const me = os.userInfo().username;
  const script = todo
    .map((s) => s.cmd.replace(/\$USER|\$\{USER\}/g, me))
    .join(' && ');
  const note = todo.map((s) => s.note).filter(Boolean).join('\n');
  _st.dep = dep; _st.running = true; _st.done = false;
  _st.ok = false; _st.log = '';
  const onData = (x) => {
    _st.log += x;
    _st.log = _st.log.slice(-30000);
  };
  let p;
  if (password) {
    p = spawn('sudo', ['-S', '-k', '-p', '', 'sh', '-c', script]);
    p.stdin.write(password + '\n');
    p.stdin.end();
  } else {
    p = spawn('pkexec', ['sh', '-c', script]);
  }
  p.stdout.on('data', onData);
  p.stderr.on('data', onData);
  p.on('error', (e) => {
    _st.running = false; _st.done = true; _st.ok = false;
    _st.log += String(e && e.message || e);
  });
  p.on('close', (code) => {
    _st.running = false; _st.done = true;
    _st.ok = code === 0;
    _st.log += `\n[fin: exit ${code}]` +
               (_st.ok && note ? '\n' + note : '');
  });
  return [null];
}

export function status() {
  return { ..._st };
}
