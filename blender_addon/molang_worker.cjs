// BlockBlend local preview worker. The bundled MolangJS is version 1.7.0 (MIT).
const readline = require('node:readline');
const Molang = require('./vendor/molang.cjs');
const sessions = new Map();
let generation;

function number(value, fallback = 0) {
  const n = Number(value);
  return Number.isFinite(n) ? n : fallback;
}

function run(req) {
  const t = number(req.time);
  const lifeTime = number(req.life_time, t);
  if (generation !== req.generation) {
    sessions.clear();
    generation = req.generation;
  }
  let state = sessions.get(req.session);
  if (!state || lifeTime < state.lastLifeTime - 1e-8) {
    state = { parser: new Molang(), lastLifeTime: -Infinity, lastRequest: '' };
    sessions.set(req.session, state);
  }
  const { parser, lastLifeTime } = state;
  const signature = JSON.stringify(req);
  if (signature === state.lastRequest) return state.lastAnswer;
  parser.global_variables = {
    'query.life_time': lifeTime,
    'query.time_stamp': Math.floor(lifeTime * 20) / 20,
    'query.delta_time': lastLifeTime === -Infinity ? 0 : Math.min(Math.max(lifeTime - lastLifeTime, 0), 0.1),
    'query.anim_time': t,
    time: t,
    true: 1,
    false: 0,
  };
  const aliases = req.variables || {};
  parser.variableHandler = (key, context) => {
    const val = aliases[key];
    return val === undefined ? undefined : parser.parse(String(val), context);
  };
  const out = {};
  const epsilon = 1 / 1200;
  for (const [bone, channels] of Object.entries(req.bones || {})) {
    const values = out[bone] = {};
    for (const [channel, keys] of Object.entries(channels)) {
      if (!keys.length) continue;
      const ordered = keys.slice().sort((a, b) => a.time - b.time);
      let before, after;
      for (const key of ordered) {
        if (key.time < t) before = key;
        else if (!after) after = key;
      }
      let first = before, second = after, alpha = 0;
      if (before && Math.abs(before.time - t) < epsilon) second = undefined;
      else if (after && Math.abs(after.time - t) < epsilon) { first = after; second = undefined; }
      else if (before && before.interpolation === 'step') second = undefined;
      else if (!before) { first = after; second = undefined; }
      else if (!after) second = undefined;
      else alpha = (t - before.time) / (after.time - before.time);
      if (!first) continue;
      const prior = [0, 0, 0];
      const evaluate = (key, axis, usePost) => {
        const raw = usePost && key.post ? key.post[axis] :
          key.expr ? key.expr['xyz'[axis]] : key.value[axis];
        const value = parser.parse(raw, {this: prior[axis], 'query.anim_time': t});
        prior[axis] = value;
        return value;
      };
      values[channel] = [0, 1, 2].map(axis => {
        const a = evaluate(first, axis, !!second || t > first.time + epsilon);
        return second ? a + (evaluate(second, axis, false) - a) * alpha : a;
      });
    }
  }
  state.lastLifeTime = lifeTime;
  state.lastRequest = signature;
  state.lastAnswer = out;
  return out;
}

readline.createInterface({input: process.stdin}).on('line', line => {
  try {
    const request = JSON.parse(line);
    process.stdout.write(JSON.stringify({ok: true, values: run(request)}) + '\n');
  } catch (error) {
    process.stdout.write(JSON.stringify({ok: false, error: String(error)}) + '\n');
  }
});
