// The host supplies data, never executable JavaScript. Keep one Molang parser
// per entity, with a fresh temporary scope per expression.
const Molang = require('./vendor/molang.cjs');

const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const number = (v, fallback = 0) => Number.isFinite(+v) ? +v : fallback;
const list = value => value == null ? [] : Array.isArray(value) ? value : [value];

function remap(curve, x) {
  const keys = Object.entries(curve).map(([k, v]) => [+k, v]).sort((a,b) => a[0]-b[0]);
  if (!keys.length) return x;
  if (x <= keys[0][0]) return keys[0][1];
  for (let i = 1; i < keys.length; ++i) {
    const [t, v] = keys[i], [p, prev] = keys[i-1];
    if (x <= t) return prev + (v-prev) * (x-p)/(t-p);
  }
  return keys.at(-1)[1];
}

class Context {
  constructor({ysmSpring=false} = {}) {
    this.parser = new Molang();
    this.parser.variableHandler = (...args) => this.lookup(...args);
    this.resolving = new Set();
    this.unresolved = new Set();
    this.springs = ysmSpring ? new Map() : null;
  }
  frame(time, dt, variables = {}, camera = {}, pivots = {}) {
    this.time = time;
    this.inputs = variables;
    this.unresolved.clear();
    this.locals = Object.create(null);
    const distance = number(camera.distance);
    this.parser.global_variables = {
      'query.life_time': time,
      'query.delta_time': dt,
      'query.time_stamp': Math.floor(time * 20),
      'query.anim_time': time, 'query.state_time': time,
      'query.get_default_bone_pivot': (name, axis) => {
        const pivot = pivots[String(name).toLowerCase()];
        return pivot && axis >= 0 && axis < 3 ? pivot[axis] * (axis === 0 ? -1 : 1) : 0;
      },
      'query.distance_from_camera': distance,
      'query.camera_rotation': axis => camera.rotation?.[axis ? 1 : 0] || 0,
      'query.rotation_to_camera': axis => camera.toCamera?.[axis ? 1 : 0] || 0,
      'query.camera_distance_range_lerp': (a, b) => clamp((distance-a)/(b-a), 0, 1),
      'query.lod_index': (...args) => args.filter(d => distance >= d).length,
      time, true: 1, false: 0,
    };
    for (const k of Object.keys(variables)) {
      if (k.startsWith('query.') && !['query.anim_time', 'query.life_time', 'query.state_time',
          'query.delta_time', 'query.time_stamp'].includes(k)) delete this.parser.global_variables[k];
    }
  }
  spring([id, input, frequency, damping, response]) {
    // Optional approximation of YSM's named second-order system. Integrate
    // once per entity/time, even if multiple hair bones call the same name.
    const x = number(input);
    let state = this.springs.get(id);
    if (!state || this.time < state.time) {
      state = {x, y:x, speed:0, time:this.time};
      this.springs.set(id, state);
      return x;
    }
    const dt = Math.min(.1, this.time - state.time);
    if (dt <= 0) return state.y;
    const omega = 2 * Math.PI * clamp(number(frequency, 1), .001, 60);
    const z = clamp(number(damping), 0, 4);
    const vx = (x-state.x) / dt;
    const steps = Math.ceil(dt * omega * Math.max(1, z) * 6);
    const h = dt / steps;
    for (let i=0; i<steps; ++i) {
      const target = state.x + (i+1) * h * vx;
      const acc = omega*omega*(target-state.y) + z*omega*(number(response)*vx-2*state.speed);
      state.speed += acc*h;
      state.y += state.speed*h;
    }
    state.x = x;
    state.time = this.time;
    return state.y;
  }
  lookup(key, context, args) {
    const signature = args?.length ? key + '(' + args.map(
      a => typeof a === 'string' ? "'" + a + "'" : a).join(',') + ')' : key;
    const raw = Object.hasOwn(this.inputs, key) ? this.inputs[key] :
      Object.hasOwn(this.inputs, signature) ? this.inputs[signature] : undefined;
    if (raw == null) {
      if (key === 'query.model_scale') return 1/16;
      if (key === 'query.is_first_person' || key === 'context.is_first_person') return 0;
      if (this.springs && key === 'ysm.second_order' && args?.length === 5) return this.spring(args);
      if (/^(query|context|ysm)\./.test(key)) this.unresolved.add(signature);
      return undefined;
    }
    if (typeof raw === 'number' || String(raw).startsWith("'")) return raw;
    if (this.resolving.has(key)) throw new Error('预览变量循环引用 ' + key);
    this.resolving.add(key);
    try {
      return this.parser.parse(String(raw), context);
    } finally {
      this.resolving.delete(key);
    }
  }
  value(expression, fallback=0, extra) {
    if (expression == null || expression === '') return fallback;
    for (const k in this.parser.variables) {
      if (k.startsWith('temp.')) delete this.parser.variables[k];
    }
    const v = this.parser.parse(expression, {...this.locals, ...extra});
    if (!Number.isFinite(+v)) throw new Error('Molang 返回了无效数值 ' + expression);
    return +v;
  }
  script(lines) {
    for (const line of list(lines)) {
      if (typeof line !== 'string') continue;
      const code = line.split(/\r?\n/).filter(s => !/^\s*(\/|#|@)/.test(s)).join('\n');
      if (code.trim()) this.value(code);
    }
  }
  scope(elapsed, finished, variables) {
    const outer = this.locals;
    this.locals = {...outer, 'query.state_time': elapsed, 'query.anim_time': elapsed,
      'query.any_animation_finished': +finished.some(Boolean),
      'query.all_animations_finished': +finished.every(Boolean)};
    for (const [key, spec] of Object.entries(variables || {})) {
      const x = this.value(spec.input);
      this.locals['variable.' + key.toLowerCase().replace(/^(v|variable)\./,'')] =
        spec.remap_curve ? remap(spec.remap_curve, x) : x;
    }
    return outer;
  }
}
module.exports = {Context, number, clamp, list, remap};
