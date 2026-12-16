// Execute methods from a trusted local Blockbench v5.2.4 checkout.
// UI, file selection, Molang parsing and Three.js scene rendering are stubbed.
// The Bedrock loader and interpolation algorithms are the upstream methods.
const fs = require('node:fs');
const path = require('node:path');
const THREE = require('../blockbench_plugin/node_modules/three');
const root = process.argv[2];

function method(file, name, occurrence = 0) {
  const source = fs.readFileSync(path.join(root, 'js/animations', file + '.js'), 'utf8');
  let start = -1;
  for (let i = 0; i <= occurrence; i++) {
    start = source.indexOf('\n\t' + name + '(', start + 1);
    if (start < 0) throw Error('Missing reference method ' + name);
  }
  const end = source.indexOf('\n\t}', start);
  if (end < 0) throw Error('Unterminated method ' + name);
  return source.slice(start, end + 3);
}

const math = Object.create(Math);
math.clamp = (x, a, b) => Math.min(b, Math.max(a, x));
math.lerp = (a, b, f) => a + (b - a) * f;
math.getLerp = (a, b, x) => (x - a) / (b - a);
math.epsilon = (a, b, d) => Math.abs(a - b) < d;
math.roundTo = (v, p) => Number(v.toFixed(p));
math.degToRad = v => v*Math.PI/180;
Object.defineProperty(Array.prototype, 'equals', {value(other) {
  return this.length === other.length && this.every((v, i) => v === other[i]);
}});
let sequence = 0;
const env = {
  THREE, Math: math, getAxisNumber: axis => 'xyz'.indexOf(axis), Format: {},
  Animator: {_last_values: {}, MolangParser: {parse: Number}},
  Blockbench: {hasFlag: () => false, dispatchEvent: () => []},
  Group: {all: []}, Project: {}, guid: () => String(++sequence),
  Interface: {Panels: {variable_placeholders: {inside_vue: {text: ''}}}},
  invertMolang: v => -v, exportMolang: Number,
  oneLiner: class {constructor(o) {Object.assign(this, o);}},
  trimFloatNumber: (v, p) => Number(v.toFixed(p))
};
class OutlinerNode {
  constructor(data, parent) {
    Object.assign(this, data, {parent, mesh:new THREE.Object3D()});
    this.mesh.rotation.order = 'ZYX';
  }
  getTypeBehavior(k) { return ['parent', 'movable', 'rotatable', 'use_absolute_position'].includes(k); }
}
env.Format.bone_rig = true;
env.Project.model_3d = new THREE.Object3D();
env.OutlinerNode = OutlinerNode;
env.Reusable = {quat1:new THREE.Quaternion()};
const factory = new Function(...Object.keys(env), `
  class Keyframe {
    static interpolation = {linear:'linear', step:'step', catmullrom:'catmullrom', bezier:'bezier'};
    constructor(frame, animator) {
      Object.assign(this, frame);
      this.interpolation ||= 'linear';
      this.animator = animator;
      this.transform = true;
    }
    ${['get','getArray','calc','getLerp','getCatmullromLerp','getBezierLerp'].map(k => method('keyframe', k)).join('\n')}
  }
  class BoneAnimator {
    constructor(id, animation, name) {
      Object.assign(this, {animation, name, keyframes: []});
    }
    addKeyframe(frame) {
      const key = new Keyframe(frame, this);
      (this[key.channel] ??= []).push(key);
      this.keyframes.push(key);
      return key;
    }
    ${method('timeline_animators', 'interpolate')}
    ${method('timeline_animators', 'displayRotation')}
    ${method('timeline_animators', 'displayPosition')}
    ${method('timeline_animators', 'displayScale')}
  }
  BoneAnimator.prototype.channels = {rotation: true, position: true, scale: true};
  class Animation {
    constructor(data) { Object.assign(this, data, {animators:{}}); }
    add() {return this;}
    calculateSnappingFromKeyframes() {}
    setScopeFromAnimators() {}
  }
  class EffectAnimator extends BoneAnimator {}
  class Codec { ${method('../formats/bedrock/bedrock_animation', 'loadFile')} }
  class ControllerState {
    ${method('animation_controllers', 'compileForBedrock')}
  }
  class Controller {
    ${method('animation_controllers', 'compileForBedrock', 1)}
  }
  class Preview {
    dispatchEvent() {}
    ${method('../outliner/outliner', 'updateTransform')}
  }
  return {BoneAnimator, Codec, Controller, ControllerState, Preview};
`);
const {BoneAnimator, Codec, Controller, ControllerState, Preview} = factory(...Object.values(env));
const request = JSON.parse(fs.readFileSync(0, 'utf8'));
if (request.controllers) {
  const result = {};
  for (const raw of request.controllers) {
    const controller = Object.assign(new Controller(), raw);
    controller.states = raw.states.map(state => Object.assign(new ControllerState(), state, {controller}));
    result[raw.name] = controller.compileForBedrock();
  }
  process.stdout.write(JSON.stringify(result));
} else {
  const animation = request.bedrock ? new Codec().loadFile({json: request.bedrock})[0] : request.animation;
  const output = {};
  const bones = new Map();
  for (const [id, raw] of Object.entries(animation.animators)) {
    if (id === 'effects') continue;
    const bone = new BoneAnimator(id, animation, raw.name);
    bones.set(raw.name, bone);
    const values = output[raw.name] = {};
    for (const frame of raw.keyframes) bone.addKeyframe(frame);
    for (const channel of ['rotation', 'position', 'scale']) {
      if (!bone[channel]) continue;
      values[channel] = request.times.map(t => {
        animation.time = t;
        return bone.interpolate(channel);
      });
    }
  }
  if (request.hierarchy) {
    const preview = new Preview();
    const groups = new Map();
    for (const data of request.hierarchy) {
      const parent = groups.get(data.parent);
      const group = new OutlinerNode(data, parent);
      groups.set(data.name, group);
      bones.get(data.name).group = group;
      const animator = bones.get(data.name);
      const tracks = output[data.name];
      tracks.probe = [];
      for (let i = 0; i < request.times.length; i++) {
        const mesh = group.mesh;
        preview.updateTransform(group);
        mesh.scale.set(1, 1, 1);
        animator.displayRotation(tracks.rotation?.[i]);
        animator.displayPosition(tracks.position?.[i]);
        animator.displayScale(tracks.scale?.[i]);
        mesh.updateMatrix();
        const matrix = mesh.matrix.clone();
        if (parent) matrix.premultiply(parent.transforms[i]);
        (group.transforms ??= []).push(matrix);
        tracks.probe.push(new THREE.Vector3(...data.probe).applyMatrix4(matrix).toArray());
      }
    }
  }
  process.stdout.write(JSON.stringify(output));
}
