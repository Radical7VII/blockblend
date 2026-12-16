// BlockBlend local preview worker, using the same MolangJS 1.7.1 as BB 5.2.4.
const readline = require('node:readline');
const {Context, number} = require('./preview_molang.cjs');
const sample = require('./preview_tracks.cjs');
const sessions = new Map();

function run(req) {
  if (req.dispose) {
    sessions.delete(req.session);
    return true;
  }
  if (req.preview || req.particles) {
    if (req.program) {
      const Player = require(req.particles ? './preview_particles.cjs' : './preview_runtime.cjs');
      const old = sessions.get(req.session);
      if (req.forceStep && !req.reset && old?.rebind) old.rebind(req.program);
      else {
        if (sessions.size >= 128) sessions.delete(sessions.keys().next().value);
        sessions.set(req.session, new Player(req.program));
      }
    }
    const player = sessions.get(req.session);
    return player ? player.frame(req) : {needs_program: true};
  }
  const t = number(req.time);
  const lifeTime = number(req.life_time, t);
  let state = sessions.get(req.session);
  if (!state || req.reset || state.generation !== req.generation || lifeTime < state.lastLifeTime - 1e-8) {
    if (sessions.size >= 128) sessions.delete(sessions.keys().next().value);
    state = { generation: req.generation, ctx: new Context(), lastLifeTime: -Infinity, lastRequest: '' };
    sessions.set(req.session, state);
  }
  const { ctx, lastLifeTime } = state;
  const signature = JSON.stringify(req);
  if (!req.controller && signature === state.lastRequest) return state.lastAnswer;
  if (lifeTime !== lastLifeTime) {
    state.delta = lastLifeTime === -Infinity ? 0 : Math.min(Math.max(lifeTime - lastLifeTime, 0), 0.1);
  }
  // A controller uses the state's timeline. Its monotonic playback clock
  // still controls session resets and delta_time across transitions.
  const timeline = req.controller || req.layer ? number(req.variables?.['query.state_time'], lifeTime) : lifeTime;
  const aliases = req.variables || {};
  ctx.frame(timeline, state.delta, aliases, req.camera, req.pivots);
  ctx.locals = {'query.anim_time': t, 'query.state_time': number(aliases['query.state_time'], timeline)};
  const scripts = lines => ctx.script(lines);
  if (req.controller) {
    state.lastRequest = "";
    // Do not cache repeated clicks at the same playhead position.
    if (req.reset) scripts(req.entry);
    else {
      const index = req.transitions.findIndex(edge => !!ctx.value(edge.condition));
      if (index >= 0) {
        scripts(req.exit);
        ctx.locals['query.state_time'] = ctx.locals['query.anim_time'] = 0;
        scripts(req.transitions[index].entry);
      }
      state.lastLifeTime = lifeTime;
      return index;
    }
    state.lastLifeTime = lifeTime;
    return -1;
  }
  const weight = (req.weight ? ctx.value(req.weight) : 1) *
    (req.blend_weight ? Math.max(0, ctx.value(req.blend_weight)) : 1);
  const out = sample(ctx, req, t);
  if (req.layer && req.timeline) scripts(req.timeline);
  state.lastLifeTime = lifeTime;
  state.lastRequest = signature;
  state.lastAnswer = req.layer ? {values:out, weight} : out;
  return state.lastAnswer;
}

readline.createInterface({input: process.stdin}).on('line', line => {
  try {
    const request = JSON.parse(line);
    process.stdout.write(JSON.stringify({ok: true, values: run(request)}) + '\n');
  } catch (error) {
    process.stdout.write(JSON.stringify({ok: false, error: String(error)}) + '\n');
  }
});
