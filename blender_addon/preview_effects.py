"""Short-lived audio handles and a depth-tested Blender viewport particle pass."""
from __future__ import annotations

from pathlib import Path

from . import preview_assets


def _matrix(matrix, *, camera=False):
    """Blender -> Three, column major. Camera axes remain local XYZ."""
    from mathutils import Matrix
    basis = Matrix(((-1, 0, 0, 0), (0, 0, 1, 0), (0, 1, 0, 0), (0, 0, 0, 1)))
    model = basis @ matrix if camera else basis @ matrix @ basis
    return [v for column in model.col for v in column]


def _view():
    import bpy
    for area in getattr(bpy.context.screen, 'areas', ()):
        if area.type == 'VIEW_3D':
            return area.spaces.active.region_3d.view_matrix.inverted_safe()


def _redraw():
    import bpy
    for area in getattr(bpy.context.screen, 'areas', ()):
        if area.type == 'VIEW_3D':
            area.tag_redraw()


def _shader():
    import gpu
    varying = gpu.types.GPUStageInterfaceInfo('blockblend_sprite')
    varying.smooth('VEC2', 'uv')
    varying.smooth('VEC4', 'tint')
    desc = gpu.types.GPUShaderCreateInfo()
    desc.push_constant('MAT4', 'viewProjection')
    desc.push_constant('INT', 'material')
    desc.sampler(0, 'FLOAT_2D', 'atlas')
    desc.vertex_in(0, 'VEC3', 'pos')
    desc.vertex_in(1, 'VEC2', 'tex')
    desc.vertex_in(2, 'VEC4', 'color')
    desc.vertex_out(varying)
    desc.fragment_out(0, 'VEC4', 'outColor')
    desc.vertex_source("""
        void main() {
          gl_Position = viewProjection * vec4(pos, 1.0);
          uv = tex;
          tint = color;
        }
    """)
    desc.fragment_source("""
        void main() {
          ivec2 dims = textureSize(atlas, 0);
          ivec2 coord = clamp(ivec2(fract(uv) * vec2(dims)), ivec2(0), dims - 1);
          vec4 s = texelFetch(atlas, coord, 0);
          if (material == 0 && s.a < 0.5) discard;
          float a = material <= 1 ? 1.0 : s.a * tint.a;
          vec3 rgb = pow(max(s.rgb, vec3(0.0)), vec3(1.0/2.2)) * tint.rgb;
          outColor = vec4(rgb, a);
        }
    """)
    return gpu.shader.create_from_info(desc)


class Overlay:
    def __init__(self, scene):
        import bpy
        self.scene = scene
        self.handle = None
        self.shader = self.white = None
        self.groups, self.images, self.materials = {}, {}, {}
        self.temporary = []
        self.error = ''
        if not bpy.app.background:
            self.handle = bpy.types.SpaceView3D.draw_handler_add(self.draw, (), 'WINDOW', 'POST_VIEW')

    def texture(self, alias, path, material):
        import bpy
        self.materials[alias] = material
        if not path or bpy.app.background:
            return
        image = bpy.data.images.load(str(path), check_existing=False)
        self.images[alias] = image
        self.temporary.append(image)

    def draw(self):
        import bpy
        import gpu
        import numpy as np
        from gpu_extras.batch import batch_for_shader
        if not self.groups or self.error or bpy.context.scene != self.scene:
            return
        blend, depth = gpu.state.blend_get(), gpu.state.depth_test_get()
        mask = gpu.state.depth_mask_get()
        try:
            if self.shader is None:
                self.shader = _shader()
                white = gpu.types.Buffer('FLOAT', 4, [1.0]*4)
                self.white = gpu.types.GPUTexture((1, 1), format='RGBA32F', data=white)
            shader = self.shader
            shader.bind()
            shader.uniform_float('viewProjection', bpy.context.region_data.perspective_matrix)
            gpu.state.depth_test_set('LESS_EQUAL')
            gpu.state.depth_mask_set(False)
            for alias, packets in self.groups.items():
                if not packets:
                    continue
                a = np.asarray(packets, dtype='f')
                coords = dict(pos=a[:, :12].reshape(-1, 3), tex=a[:, 12:20].reshape(-1, 2),
                              color=np.repeat(a[:, 20:24], 4, axis=0))
                indices = (np.arange(len(a))[:, None]*4 + [0, 2, 1, 2, 3, 1]).reshape(-1, 3)
                batch = batch_for_shader(shader, 'TRIS', coords, indices=indices.tolist())
                kind = self.materials.get(alias)
                mode = {'particles_alpha': 0, 'particles_opaque': 1, 'particles_add': 3}.get(kind, 2)
                gpu.state.blend_set('ADDITIVE' if mode == 3 else 'ALPHA')
                image = self.images.get(alias)
                shader.uniform_int('material', mode)
                shader.uniform_sampler('atlas', gpu.texture.from_image(image) if image else self.white)
                batch.draw(shader)
        except Exception as exc:
            self.error = f'粒子绘制失败 {exc}'
            print('[BlockBlend]', self.error)
        finally:
            gpu.state.depth_test_set(depth)
            gpu.state.depth_mask_set(mask)
            gpu.state.blend_set(blend)

    def close(self):
        import bpy
        if self.handle is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self.handle, 'WINDOW')
            self.handle = None
        self.shader = self.white = None
        self.groups.clear()
        self.images.clear()
        for image in self.temporary:
            if image.users == 0:
                bpy.data.images.remove(image)
        self.temporary.clear()
        _redraw()


class Effects:
    """Resolve only local, explicitly bound files. Never play an alias as a URL."""
    def __init__(self, arm, scene, device=None):
        self.arm, self.scene, self.device = arm, scene, device
        self.warnings = []
        self.handles, self.sounds = [], {}
        self.assets = {}
        self.session = self.overlay = None
        self.emitters = self.count = self.played = 0
        self.time = None
        self.locators = {o.get('blockblend_locator_name', o.name): o for o in arm.children
                         if o.get('blockblend_type') == 'locator'}
        for asset in getattr(arm, 'blockblend_effect_files', ()):
            if asset.alias and asset.path:
                self.assets[asset.kind, asset.alias.strip()] = asset
                if asset.identifier:
                    self.assets.setdefault((asset.kind, asset.identifier), asset)

    def _warn(self, warning):
        if warning not in self.warnings:
            self.warnings.append(warning)

    def _anchor(self, name):
        if name:
            obj = self.locators.get(name)
            if obj is not None:
                m = obj.matrix_world
                if obj.get('ignore_inherited_scale'):
                    m = m.normalized()
                return m
            pb = self.arm.pose.bones.get(name)
            if pb:
                return self.arm.matrix_world @ pb.matrix
            self._warn(f'找不到挂点 {name}，使用实体原点')
        return self.arm.matrix_world

    def _sound(self, item, owner=None, age=0):
        import bpy
        import aud
        alias = item.get('effect')
        if not self.arm.blockblend_sound_enabled:
            return
        asset = self.assets.get(('sound', alias))
        if not asset:
            self._warn(f'声音 {alias} 未绑定文件')
            return
        try:
            path = Path(bpy.path.abspath(asset.path))
            if path.suffix.lower() not in preview_assets.AUDIO_EXT or not path.is_file():
                raise ValueError('文件不存在或格式不支持')
            if path not in self.sounds:
                self.sounds[path] = aud.Sound(str(path))
            sound = self.sounds[path]
            offset = age * asset.pitch
            # AUD reports the length in sample frames, not seconds. Do not
            # start an already expired clip after a seek across several loops.
            if offset > 0 and sound.length > 0 and offset * sound.specs[0] >= sound.length:
                return
            if self.device is None:
                self.device = aud.Device()
            if len(self.handles) >= 64:
                self.handles.pop(0)[1].stop()
            voice = self.device.play(sound)
            if voice is None:
                raise RuntimeError('没有可用的音频输出')
            self.handles.append((owner, voice, item.get('locator')))
            voice.volume = self.arm.blockblend_sound_volume * asset.volume
            voice.pitch = asset.pitch
            if age > .05:
                voice.position = offset
            self.played += 1
        except Exception as exc:
            self._warn(f'声音 {alias} 加载失败 {exc}')

    def _voices(self, ended, view):
        import aud
        active = []
        for owner, voice, name in self.handles:
            if owner in ended or not self.arm.blockblend_sound_enabled:
                voice.stop()
            elif voice.status == aud.STATUS_PLAYING:
                if name and view:
                    # Position the emitter in listener space on the preview
                    # device without changing Blender's global listener.
                    voice.relative = True
                    voice.location = tuple(view.inverted_safe() @ self._anchor(name).translation)
                    voice.attenuation = 0
                active.append((owner, voice, name))
        self.handles = active

    def _particles(self):
        import bpy
        from .controller_preview import Session
        assets = {}
        self.overlay = Overlay(self.scene)
        for (kind, alias), item in self.assets.items():
            if kind != 'particle' or item.alias.strip() != alias:
                continue
            try:
                path = Path(bpy.path.abspath(item.path))
                if path.suffix.lower() != '.json':
                    raise ValueError('需要粒子 JSON')
                data = preview_assets.read_json(path)
                desc = data['particle_effect']['description']
                if not isinstance(data['particle_effect'].get('components'), dict):
                    raise ValueError('粒子 components 应为对象')
                if not isinstance(desc, dict):
                    raise ValueError('粒子 description 应为对象')
                material = desc.get('basic_render_parameters', {}).get('material')
                texture = (Path(bpy.path.abspath(item.texture)) if item.texture
                           else preview_assets.particle_texture(path, data))
                assets[alias] = data
                if not texture or not texture.is_file():
                    if desc.get('basic_render_parameters', {}).get('texture'):
                        self._warn(f'{alias} 缺少贴图，显示着色方片')
                    texture = None
                self.overlay.texture(alias, texture, material)
            except (KeyError, ValueError, OSError, TypeError, RuntimeError, AttributeError) as exc:
                self._warn(f'粒子 {alias} 加载失败 {exc}')
        self.session = Session(dict(assets=assets), particles=True)

    def update(self, time, frame, variables):
        import bpy
        if self.time is not None and time < self.time-1e-8:
            self.close()
        self.time = time
        events = frame['events']
        if not (events or self.emitters or self.handles):
            return
        if any(e['item'].get('locator') for e in events) or self.emitters or self.handles:
            # Pose updates must reach the bone-parented locator before a burst.
            if not bpy.context.screen or not bpy.context.screen.is_animation_playing:
                bpy.context.view_layer.update()
        view = _view()
        particles = []
        for e in events:
            item = e['item']
            if e['kind'] == 'sound_effects':
                self._sound(item, e['owner'] if e['entry'] else None, e['age'])
            elif e['kind'] == 'particle_effects' and self.arm.blockblend_particle_enabled:
                asset = self.assets.get(('particle', item['effect']))
                if asset:
                    particles.append(dict(e, item=dict(item, effect=asset.alias.strip())))
                else:
                    self._warn('粒子 ' + item['effect'] + ' 未绑定文件')
        if self.session and not self.arm.blockblend_particle_enabled:
            self._close_particles()
        if particles or self.emitters:
            if not self.session:
                self._particles()
                self.attached = {''}
            self.attached.update(e['item'].get('locator') or '' for e in particles)
            result = self.session.step(time=time, events=particles, ended=frame['ended'],
                                       anchors={k: _matrix(self._anchor(k)) for k in self.attached},
                                       camera=_matrix(view, camera=True) if view else None,
                                       variables=variables)
            self.overlay.groups = result['groups']
            self.emitters = result['emitters']
            self.count = result['count']
            for warning in result.get('warnings', []):
                self._warn(warning)
            for sound in result['sounds']:
                self._sound(sound)
            _redraw()
        if self.handles:
            self._voices(frame['ended'], view)

    def status(self):
        if self.overlay and self.overlay.error:
            return self.overlay.error
        if self.warnings:
            return self.warnings[-1]
        if self.session or self.played:
            return f"粒子 {self.count}   声音 {len(self.handles)}"
        return ''

    def _close_particles(self):
        if self.session:
            self.session.close()
            self.session = None
        if self.overlay:
            self.overlay.close()
            self.overlay = None
        self.emitters = self.count = 0

    def close(self):
        for _, voice, _ in self.handles:
            voice.stop()
        self.handles.clear()
        self.sounds.clear()
        self._close_particles()
