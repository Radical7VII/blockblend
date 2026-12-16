// Run Wintersky's real simulation on CPU. Blender supplies locator matrices
// in metres and draws textured triangles from the returned mesh attributes.
const {Wintersky, Object3D, Vector3} = require('./vendor/wintersky.cjs');
const {Context} = require('./preview_molang.cjs');
const LIMIT = 2048, RATE = 30;

function pose(object, matrix) {
  if (!matrix) return;
  object.matrix.fromArray(matrix);
  object.matrix.decompose(object.position, object.quaternion, object.scale);
  object.updateMatrixWorld(true);
}

module.exports = class Particles {
  constructor(program) {
    this.program = program;
    this.scene = new Wintersky.Scene({tick_rate:RATE, parent_mode:'entity',
      max_emitter_particles:LIMIT});
    this.ctx = new Context();
    this.active = new Map();
    this.configs = Object.create(null);
    this.camera = new Object3D();
    this.camera.position.set(0,0,5);
    this.scene.child_configs = Object.create(null);
    this.warnings = [];
    for (const [key, source] of Object.entries(program.assets)) {
      try {
        const config = this.configs[key] = new Wintersky.Config(this.scene, source);
        config.previewKey = key;
        if (config.identifier) this.scene.child_configs[config.identifier] = config;
      } catch (error) {
        this.warnings.push('粒子 ' + key + ' 加载失败 ' + error.message);
      }
    }
  }
  remove(key) {
    const item = this.active.get(key);
    item.emitter.delete();
    item.anchor.removeFromParent();
    this.active.delete(key);
  }
  start(event, req) {
    const {item, owner} = event;
    const config = this.configs[item.effect];
    if (!config) return;
    // One emitter per slot on subsequent cycles, as in EffectAnimator.
    const key = JSON.stringify([owner, event.source, item.effect, item.locator]);
    if (this.active.has(key)) this.remove(key);
    if (this.active.size >= 64) this.remove(this.active.keys().next().value);
    const anchor = new Object3D();
    const emitter = new Wintersky.Emitter(this.scene, config, {
      parent_mode:item.locator ? 'locator' : 'entity'});
    this.scene.space.add(anchor);
    anchor.add(emitter.local_space);
    const loc = item.locator || '';
    pose(anchor, req.anchors[loc] || req.anchors['']);
    const entry = {emitter, anchor, loc, owner, start:req.time-event.age, ticks:0,
      bound:item.bind_to_actor !== false};
    this.active.set(key, entry);
    const curves = emitter.Molang.variableHandler;
    emitter.Molang.variableHandler = (k, ctx, args) => {
      const curve = curves(k, ctx);
      if (curve !== undefined) return curve;
      return event.params?.[k] ?? this.ctx.lookup(k, ctx, args);
    };
    emitter.Molang.global_variables = this.ctx.parser.global_variables;
    emitter.pre_effect_expression = item.pre_effect_script || '';
    emitter.on('play_sound', ({sound_effect}) => {
      this.sounds.push({effect:sound_effect.event_name || sound_effect.effect, locator:loc});
    });
    emitter.start();
  }
  frame(req) {
    this.sounds = [];
    const dt = this.last == null ? 0 : Math.max(0,req.time-this.last);
    if (req.time < this.last) for (const k of this.active.keys()) this.remove(k);
    this.last = req.time;
    this.ctx.frame(req.time,dt,req.variables);
    pose(this.camera,req.camera);
    for (const event of req.events) this.start(event, req);
    for (const [key, item] of this.active) {
      const {emitter, anchor, loc} = item;
      if (item.bound) pose(anchor, req.anchors[loc] || req.anchors['']);
      if (req.ended.includes(item.owner)) {
        // Stop generating, but let particles already in flight finish.
        emitter.loop_mode = 'once';
        if (emitter.enabled) emitter.stop();
        item.bound = false;
      }
      emitter.Molang.global_variables = this.ctx.parser.global_variables;
      const ticks = Math.round((req.time-item.start)*RATE);
      if (ticks-item.ticks > 1200) item.ticks = ticks-1200;
      while (item.ticks < ticks) {
        ++item.ticks;
        emitter.tick(item.ticks !== ticks);
      }
      if (!emitter.enabled && !emitter.particles.length && !emitter.child_emitters.length &&
          !(emitter.loop_mode === 'auto' && emitter.config.emitter_lifetime_mode === 'looping')) {
        this.remove(key);
      }
    }
    this.scene.space.updateMatrixWorld(true);
    this.scene.updateFacingRotation(this.camera);
    this.scene.space.updateMatrixWorld(true);
    const groups = Object.create(null), v = new Vector3();
    let count = 0;
    for (const emitter of this.scene.emitters) {
      const name = emitter.config.previewKey;
      const packets = groups[name] ||= [];
      for (const p of emitter.particles) {
        if (count === LIMIT) break;
        const {position, uv, clr} = p.geometry.attributes;
        const row = [];
        for (let i = 0; i < 4; ++i) {
          v.fromBufferAttribute(position,i).applyMatrix4(p.mesh.matrixWorld);
          row.push(-v.x, v.z, v.y);
        }
        row.push(...uv.array, ...clr.array.subarray(0,4));
        if (row.every(Number.isFinite)) {
          packets.push(row);
          ++count;
        }
      }
    }
    return {groups, sounds:this.sounds, count, emitters:this.active.size, warnings:this.warnings};
  }
};
