// Evaluate both ends at the current sample time, including expressions.
module.exports = function sample(ctx, req, t, previous) {
  const out = Object.create(null);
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
      const prior = previous?.[bone]?.[channel] || [0, 0, 0];
      const evaluate = (key, axis, usePost) => {
        const raw = usePost && key.post ? key.post[axis] :
          key.expr ? key.expr['xyz'[axis]] : key.value[axis];
        const value = ctx.value(raw, 0, {this: prior[axis], 'query.anim_time': t});
        return value;
      };
      values[channel] = [0, 1, 2].map(axis => {
        const a = evaluate(first, axis, !!second || t > first.time + epsilon);
        if (!second) return a;
        const b = evaluate(second, axis, false);
        const kinds = [first.interpolation, second.interpolation];
        if (kinds.includes('catmullrom')) {
          const i = ordered.indexOf(first);
          const wrap = req.loop === 'loop' && ordered.length >= 3;
          const before = ordered[i - 1] || (wrap && ordered.at(-2));
          const after = ordered[i + 2] || (wrap && ordered[1]);
          const p = before && !first.post ? evaluate(before, axis, true) : a;
          const q = after && !second.post ? evaluate(after, axis, false) : b;
          const u = 1 - alpha;
          return a + (b-a)*alpha*alpha*(3-2*alpha) +
            0.5*alpha*u*((b-p)*u - (q-a)*alpha);
        }
        if (kinds.includes('bezier')) {
          const span = second.time - first.time;
          const handle = (key, name, fallback) => key.interpolation === 'bezier'
            ? (key['bezier_' + name]?.[axis] ?? fallback) : 0;
          const x1 = Math.min(1, Math.max(0, handle(first, 'right_time', .1)/span));
          const x2 = 1 + Math.max(-1, Math.min(0, handle(second, 'left_time', -.1)/span));
          const y1 = a + handle(first, 'right_value', 0);
          const y2 = b + handle(second, 'left_value', 0);
          const cubic = (f, p, q, r, s) => {
            const u = 1-f;
            return p*u*u*u + 3*u*f*(q*u+r*f) + s*f*f*f;
          };
          let lo = 0, hi = 200;
          while (hi-lo > 1) {
            const mid = (lo+hi) >> 1;
            if (cubic(mid/200, 0, x1, x2, 1) < alpha) lo = mid;
            else hi = mid;
          }
          const x = cubic(lo/200, 0, x1, x2, 1), y = cubic(lo/200, a, y1, y2, b);
          return y + (cubic(hi/200, a, y1, y2, b)-y) * (alpha-x) /
            (cubic(hi/200, 0, x1, x2, 1)-x);
        }
        return a + (b - a) * alpha;
      });
    }
  }
  return out;
};
