// Dependencias declarativas (Windows 10/11): lee
// dependencies/windows/*.txt — cada "check:" corre con cmd /c y cada
// "cmd:" directo (winget dispara el UAC del instalador: sin password).
import { spawn, spawnSync } from 'node:child_process';
import { loadDeps } from './parser.js';

const _DEPS = loadDeps('windows');
const _st = { dep: null, running: false, done: false, ok: false,
              log: '' };

const _ok = (check) =>
  spawnSync('cmd.exe', ['/c', check],
            { encoding: 'utf-8', timeout: 30000 }).status === 0;

export function deps() {
  const out = {};
  for (const [k, d] of Object.entries(_DEPS)) {
    out[k] = { nombre: d.nombre, steps: d.steps.map((s) => ({
      label: s.label,
      ok: s.check ? _ok(s.check) : !s.cmd,
      has_cmd: !!s.cmd,
    })) };
  }
  out.node = { nombre: 'Node.js', steps: [
    { label: 'runtime del servicio', ok: true, has_cmd: false }] };
  return out;
}

export function install(dep, step) {
  // [error|null]. step = indice de paso (null = todos los que fallen).
  const d = _DEPS[dep];
  if (!d) return [`dependencia desconocida: ${dep}`];
  if (_st.running) return ['ya hay una instalacion en curso'];
  const idx = (step === null || step === undefined)
    ? null : parseInt(step, 10);
  const todo = (idx === null ? d.steps
                : (d.steps[idx] ? [d.steps[idx]] : []))
    .filter((s) => s.cmd && !(s.check && _ok(s.check)));
  if (!todo.length) return ['nada que hacer: ya esta ok'];
  const script = todo.map((s) => s.cmd).join(' && ');
  const note = todo.map((s) => s.note).filter(Boolean).join('\n');
  _st.dep = dep; _st.running = true; _st.done = false;
  _st.ok = false; _st.log = '';
  const onData = (x) => {
    _st.log += x;
    _st.log = _st.log.slice(-30000);
  };
  const p = spawn('cmd.exe', ['/c', script]);
  p.stdout.on('data', onData);
  p.stderr.on('data', onData);
  p.on('error', (e) => {
    _st.running = false; _st.done = true; _st.ok = false;
    _st.log += String(e && e.message || e);
  });
  p.on('close', (code) => {
    _st.running = false; _st.done = true;
    // lo recien instalado aun no esta en PATH de este proceso:
    // ok = el comando termino bien; la verificacion real es post-relog.
    _st.ok = code === 0;
    _st.log += `\n[fin: exit ${code}]` +
               (_st.ok && note ? '\n' + note : '');
  });
  return [null];
}

export function status() {
  return { ..._st };
}
