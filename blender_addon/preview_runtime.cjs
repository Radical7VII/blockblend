// One entity owns its variables. Every reference to a controller gets its
// own state, clip clocks and previous state, even when a graph is reused.
const {Context, number, clamp, list, remap} = require('./preview_molang.cjs');
const sample = require('./preview_tracks.cjs');

function blend(state, t) {
  const duration = state.blend_transition;
  if (!duration) return 1;
  if (typeof duration !== 'object') return clamp(t/duration, 0, 1);
  if (t >= Math.max(...Object.keys(duration).map(Number))) return 1;
  return clamp(1-remap(duration, t), 0, 1);
}

function eventTable(clip) {
  const fields = clip.metadata?.fields || {};
  const result = [];
  for (const kind of ['timeline', 'sound_effects', 'particle_effects']) {
    for (const [stamp, items] of Object.entries(fields[kind] || {})) {
      for (const item of list(items)) result.push({stamp:+stamp, kind, item, index:result.length});
    }
  }
  return result.sort((a,b) => a.stamp-b.stamp);
}

class Clock {
  constructor(clip, ctx) {
    this.clip = clip;
    this.rest = Math.max(0, ctx.value(clip.start_delay, 0, {'query.anim_time':0}));
    this.last = 0;
    this.t = 0;
    this.visible = false;
    this.started = false;
    this.finished = false;
    this.crossed = [];
  }
  visit(a, b, now=b) {
    for (const e of this.clip.events) {
      if (a < e.stamp && e.stamp <= b) this.crossed.push({...e, age:now-e.stamp});
    }
  }
  advance(elapsed, ctx) {
    const clip = this.clip, length = clip.length;
    const dt = Math.max(0, elapsed-this.last);
    this.last = elapsed;
    this.crossed = [];
    if (dt < this.rest-1e-9) {
      this.rest -= dt;
      this.visible = false;
      return;
    }
    const delta = Math.max(0, dt-this.rest);
    this.rest = 0;
    let target = this.t+delta;
    if (clip.anim_time_update) {
      target = Math.max(0, ctx.value(clip.anim_time_update, 0, {
        'query.anim_time':this.t, 'query.delta_time':delta,
      }));
    }
    this.visible = true;
    if (target < this.t-1e-8) this.started = false;
    const repeat = clip.loop === 'loop' && length > 0;
    const epsilon = repeat && !clip.loop_delay ? .001 : 1e-8;
    let loops = 0;
    while (length && target > length+epsilon) {
      if (++loops > 4096) throw new Error('单帧跨过的动画循环次数过多');
      this.finished = true;
      // A seek can cross multiple complete loops plus their delays. A sound
      // from the first loop must not restart at the offset of the last one.
      this.visit(this.started ? this.t : -Infinity, length, target);
      this.t = length;
      this.started = true;
      if (!repeat) {
        this.visible = clip.loop === 'hold';
        return;
      }
      const delay = Math.max(0, ctx.value(clip.loop_delay, 0, {'query.anim_time':length}));
      target -= length+delay;
      this.t = 0;
      this.started = false;
      if (target < -1e-9) {
        this.rest = -target;
        this.visible = false;
        return;
      }
      target = Math.max(target, 0);
    }
    this.visit(this.started ? this.t : -Infinity, target);
    this.t = target;
    this.started = true;
    if (!length && elapsed > 0) this.finished = true;
  }
}

function accumulate(target, layer, weight, override, shortest=false) {
  for (const [bone, channels] of Object.entries(layer)) {
    const result = target[bone] ||= {};
    for (const [channel, vector] of Object.entries(channels)) {
      const scale = channel === 'scale';
      const base = !override && result[channel] || Array(3).fill(scale ? 1 : 0);
      result[channel] = vector.map((v, i) => {
        // Blender's native visibility and exact-zero keys must stay collapsed.
        if (scale) return base[i] * (1+(v-1)*weight);
        if (channel === 'rotation' && shortest) {
          const from = base[i] / (1-weight || 1);
          v -= 360 * Math.round((v-from)/360);
        }
        return base[i] + v*weight;
      });
    }
  }
}

class Instance {
  constructor(player, name) {
    this.player = player;
    this.name = name;
    this.graph = player.program.graphs[name];
    if (!this.graph) throw new Error('未找到控制器 ' + name);
  }
  rebind() {
    this.previous = null;
    this.graph = this.player.program.graphs[this.name];
    const s = this.active;
    if (!s) return !!this.graph;
    const def = this.graph?.states[s.name];
    if (!def || def.slots.length !== s.slots.length) return false;
    s.def = def;
    return s.slots.every((item, i) => {
      const slot = def.slots[i];
      if (slot.action !== item.slot.action || slot.controller !== item.slot.controller) return false;
      item.slot = slot;
      if (item.child) return item.child.rebind();
      item.clock.clip = this.player.program.animations[slot.action];
      return !!item.clock.clip;
    });
  }
  enter(name, start, weight=1) {
    const p = this.player, ctx = p.ctx;
    const def = this.graph.states[name];
    const s = this.active = {name, def, start, weight, id: ++p.nextId, slots:[]};
    const outer = ctx.scope(0, def.slots.map(() => false), def.variables);
    ctx.script(def.on_entry);
    if (weight) for (const kind of ['sound_effects','particle_effects']) {
      for (const [i,item] of (def[kind] || []).entries()) p.emit(kind, item, s.id, 0, true, 'state'+i);
    }
    for (const slot of def.slots) {
      if (slot.controller) {
        const child = new Instance(p, slot.controller);
        s.slots.push({slot, child});
      } else {
        const clip = p.program.animations[slot.action];
        if (!clip) throw new Error('找不到动作 ' + slot.action);
        s.slots.push({slot, clock:new Clock(clip, ctx), index:s.slots.length});
      }
    }
    ctx.locals = outer;
    return s;
  }
  finished(s) {
    return s.slots.map(({clock, child}) => clock ? clock.finished :
      !!child.active && child.finished(child.active).every(Boolean));
  }
  prepare(s) {
    // Advance each live clock exactly once, bottom-up, before testing a
    // parent's finished queries. Keep the child's remapped variables local.
    const p = this.player, ctx = p.ctx;
    if (s.frame === p.frameId) return;
    s.frame = p.frameId;
    const elapsed = p.time - s.start;
    const outer = ctx.scope(elapsed, this.finished(s), s.def.variables);
    for (const {clock, child} of s.slots) {
      if (clock) clock.advance(elapsed, ctx);
      if (child?.active) child.prepare(child.active);
    }
    const finished = this.finished(s);
    ctx.locals['query.any_animation_finished'] = +finished.some(Boolean);
    ctx.locals['query.all_animations_finished'] = +finished.every(Boolean);
    s.locals = ctx.locals;
    ctx.locals = outer;
  }
  exit(s) {
    const p = this.player, ctx = p.ctx;
    const outer = ctx.locals;
    ctx.locals = s.locals;
    for (const {child} of s.slots) if (child?.active) child.exit(child.active);
    this.events(s);
    ctx.script(s.def.on_exit);
    p.ended.push(s.id);
    ctx.locals = outer;
  }
  tick(weight, target, fading=false) {
    const p = this.player, ctx = p.ctx;
    const fresh = !this.active;
    if (fresh) this.enter(this.graph.initial_state, p.time, weight);
    let s = this.active;
    s.weight = weight;
    let elapsed = p.time-s.start;
    const outer = ctx.locals;
    this.prepare(s);
    ctx.locals = s.locals;
    if (!fresh && !fading) {
      const edge = s.def.transitions?.find(pair => ctx.value(Object.values(pair)[0]));
      if (edge) {
        ctx.locals = outer;
        this.exit(s);
        this.previous = s;
        s = this.enter(Object.keys(edge)[0], p.time, weight);
        elapsed = 0;
        this.prepare(s);
        ctx.locals = s.locals;
      }
    }
    if (!fading) p.states.push({graph:this.name, state:s.name, start:s.start, id:s.id});
    const mix = this.previous ? blend(this.previous.def, elapsed) : 1;
    const shortest = mix < 1 && this.previous.def.blend_via_shortest_path;
    const current = shortest ? Object.create(null) : target;
    this.layers(s, shortest ? mix : weight*mix, current, fading);
    if (!fading) this.events(s);
    ctx.locals = outer;
    if (mix < 1) {
      const prev = this.previous;
      this.prepare(prev);
      ctx.locals = prev.locals;
      if (shortest) {
        const old = Object.create(null);
        // Use unweighted angles to decide which 360-degree branch to blend.
        this.layers(prev, 1, old, true);
        accumulate(current, old, 1-mix, false, true);
        accumulate(target, current, weight, false);
      } else {
        this.layers(prev, weight*(1-mix), target, true);
      }
      ctx.locals = outer;
    } else this.previous = null;
  }
  layers(s, weight, target, fading) {
    const ctx = this.player.ctx;
    let last;
    for (const {slot, clock, child} of s.slots) {
      const influence = weight * ctx.value(slot.weight, 1);
      if (child) {
        if (!fading || child.active) child.tick(influence, target, fading);
        continue;
      }
      if (!clock.visible) continue;
      const clip = clock.clip;
      const t = clock.t, saved = ctx.locals['query.anim_time'];
      ctx.locals['query.anim_time'] = t;
      const amount = influence * Math.max(0, ctx.value(clip.blend_weight, 1));
      if (!fading) this.player.clips.push({action:slot.action, time:t, weight:amount});
      const values = sample(ctx, clip, t, last);
      if (amount) {
        accumulate(target, values, amount, clip.metadata?.fields?.override_previous_animation);
        for (const [key, fields] of Object.entries(clip.metadata?.bone_fields || {})) {
          if (fields.relative_to?.rotation === 'entity') this.player.globalRotations.add(key);
        }
      }
      last = values;
      ctx.locals['query.anim_time'] = saved;
    }
  }
  events(s) {
    const p = this.player, ctx = p.ctx;
    for (const {clock, slot, index} of s.slots) {
      if (!clock?.crossed.length || ctx.value(slot.weight, 1) === 0) continue;
      const saved = ctx.locals['query.anim_time'];
      for (const event of clock.crossed) {
        ctx.locals['query.anim_time'] = event.stamp;
        if (event.kind === 'timeline') ctx.script(event.item);
        else if (s.weight && ctx.value(clock.clip.blend_weight, 1) > 0) {
          p.emit(event.kind, event.item, s.id, event.age, false, index + ':' + event.index);
        }
      }
      ctx.locals['query.anim_time'] = saved;
    }
  }
}

module.exports = class Player {
  constructor(program) {
    this.frameId = 0;
    this.rebind(program);
  }
  rebind(program) {
    // Manual steps can be interleaved with editing transition conditions.
    this.program = program;
    for (const clip of Object.values(program.animations)) clip.events = eventTable(clip);
    if (this.root && (this.root.name !== program.root || !this.root.rebind())) this.root = null;
  }
  emit(kind, item, owner, age, entry, source) {
    const event = {kind, item, owner, age, entry, source};
    if (kind === 'particle_effects') event.params = {...this.ctx.parser.variables, ...this.ctx.locals};
    this.events.push(event);
  }
  frame(req) {
    const time = number(req.time);
    const reset = !this.root || req.reset || time < this.time-1e-8;
    const signature = JSON.stringify([time, req.variables, req.camera]);
    if (!reset && !req.forceStep && signature === this.signature) return {...this.result, events:[], ended:[]};
    ++this.frameId;
    const dt = reset ? 0 : Math.min(Math.max(time-this.time,0),.1);
    this.time = time;
    this.events = []; this.states = []; this.clips = []; this.ended = [];
    this.globalRotations = new Set();
    if (reset) {
      this.nextId = 0;
      this.ctx = new Context(this.program);
      this.root = new Instance(this, this.program.root);
    }
    this.ctx.frame(time, dt, req.variables, req.camera, this.program.pivots);
    if (reset) {
      this.ctx.script(this.program.scripts?.initialize);
      // An Action preview may begin halfway through the timeline.
      if (this.program.timeline) this.root.enter(this.root.graph.initial_state, 0);
    }
    this.ctx.script(this.program.scripts?.pre_animation);
    const values = Object.create(null);
    this.root.tick(1, values);
    this.signature = signature;
    return this.result = {values, states:this.states, clips:this.clips, events:this.events,
      ended:this.ended, global:[...this.globalRotations], missing:[...this.ctx.unresolved],
      variables:{...this.ctx.parser.variables}};
  }
};
