"""Native, rig-scoped Blender editor for Bedrock animation controllers."""
import json
from pathlib import Path
from time import monotonic
from uuid import uuid4

import bpy
from bpy.props import (BoolProperty, CollectionProperty, FloatProperty, IntProperty,
                       PointerProperty, StringProperty)

from . import animlib, controllers, exporter_geo, molang_preview
from .ui import (BlockBlendSection, SIDEBAR_CATEGORY, _animation_rig, _frame_editor,
                 _mcblend_arm, _split_editor)

TREE = "BlockBlendControllerTree"
STATE = "BlockBlendState"
SOCKET = "BlockBlendTransition"
JUMP = "BlockBlendJump"


def _fold_cycles(tree):
    """Blender rejects cyclic data-flow. Keep back edges as named jump targets.

    Scan in insertion order, folding only the edge that closes a cycle. This
    leaves arbitrary forward links and layout reroutes editable as usual.
    """
    edges = {}
    back = []
    for link in tree.links:
        src, dst = link.from_node, link.to_node
        if dst.bl_idname == JUMP:
            continue
        stack, seen = [dst], set()
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            stack.extend(edges.get(n, ()))
        if src in seen and dst.bl_idname == STATE:
            back.append((link, src, dst, link.from_socket))
        else:
            edges.setdefault(src, []).append(dst)
    for link, src, dst, socket in back:
        jump = tree.nodes.new(JUMP)
        jump.target = dst.uid
        jump.parent = src.parent
        index = list(src.outputs).index(socket)
        x, y = src.location.x + src.width + 55, src.location.y - 96*index
        # Imported rows can already contain another state to the right.
        for obstacle in sorted(tree.nodes, key=lambda n: -n.location.y):
            if obstacle == jump or obstacle.parent != jump.parent:
                continue
            if obstacle.location.x + obstacle.width + 10 < x or obstacle.location.x > x + jump.width + 10:
                continue
            h = (max(215, 145 + len(obstacle.clips)*52 + len(obstacle.outputs)*26)
                 if obstacle.bl_idname == STATE else 80)
            if obstacle.location.y - h - 12 < y < obstacle.location.y + 88:
                y = obstacle.location.y - h - 12
        jump.location = x, y
        jump.select = False
        tree.links.remove(link)
        tree.links.new(socket, jump.inputs[0])


def _fold_pending():
    for tree in list(_pending):
        try:
            if tree.bl_idname == TREE and not tree.library:
                _fold_cycles(tree)
        except ReferenceError:
            pass
    _pending.clear()


_pending = set()


def trees(arm):
    return [t for t in bpy.data.node_groups if t.bl_idname == TREE and t.rig == arm]


def _tree(context):
    space = context.space_data
    if getattr(space, 'tree_type', '') == TREE:
        return space.edit_tree or space.node_tree


def _actions(arm):
    if not arm:
        return []
    ids = {entry['id'] for entry in animlib.entries(arm)}
    return [action for action in bpy.data.actions if action.get('blockblend_id') in ids]


def _poll_action(slot, action):
    rig = slot.id_data.rig
    return bool(rig and animlib.entry_for_id(rig, action.get('blockblend_id')))


def _export_name(action):
    meta = json.loads(action.get('blockblend_metadata', '{}'))
    return meta['original'] if meta.get('assigned') == action.name else action.name


def _set_alias(slot, context):
    if slot.action and (not slot.alias or slot.alias == slot.generated_alias):
        slot.alias = slot.generated_alias = _export_name(slot.action).split('.')[-1]


def _controller_alias(slot, context):
    if slot.controller:
        slot.nested = True
        if not slot.alias or slot.alias == slot.generated_alias:
            slot.alias = slot.generated_alias = slot.controller.identifier.split('.')[-1]


def _clips(tree):
    for node in tree.nodes:
        if node.bl_idname == STATE:
            yield from node.clips


def hierarchy(tree):
    """Depth-first, preserving slot order. Shared descendants are legal."""
    groups, stack = [], []

    def visit(item):
        if item in stack:
            raise ValueError("控制器引用成环：" + ' → '.join(t.identifier for t in stack + [item]))
        if item in groups:
            return
        if item.bl_idname != TREE or item.rig != tree.rig:
            raise ValueError("控制器只能引用当前骨架的子控制器")
        stack.append(item)
        groups.append(item)
        for slot in _clips(item):
            if slot.nested and slot.controller:
                visit(slot.controller)
        stack.pop()
    visit(tree)
    return groups


def _poll_controller(slot, tree):
    if tree.bl_idname != TREE or tree.rig != slot.id_data.rig:
        return False
    try:
        return slot.id_data not in hierarchy(tree)
    except ValueError:
        return False


class BlockBlendClip(bpy.types.PropertyGroup):
    alias: StringProperty(name="游戏别名")
    generated_alias: StringProperty(options={'HIDDEN'})
    action: PointerProperty(name="动作", type=bpy.types.Action, poll=_poll_action, update=_set_alias)
    nested: BoolProperty(name="子控制器", description="切换动作和子控制器")
    controller: PointerProperty(name="子控制器", type=bpy.types.NodeTree,
                                poll=_poll_controller, update=_controller_alias)
    weight: StringProperty(name="权重", description="Molang 表达式，留空为 1")


class BlockBlendScript(bpy.types.PropertyGroup):
    code: StringProperty(name="Molang")


class BlockBlendStateEffect(bpy.types.PropertyGroup):
    effect: StringProperty(name="效果别名")
    locator: StringProperty(name="挂点")
    bind: BoolProperty(name="跟随实体", default=True)
    script: StringProperty(name="触发前脚本")
    extra: StringProperty(default='{}')


class BlockBlendControllerTree(bpy.types.NodeTree):
    bl_idname = TREE
    bl_label = "BlockBlend 动画控制器"
    bl_icon = 'NODETREE'

    rig: PointerProperty(type=bpy.types.Object, name="骨架",
                         poll=lambda self, obj: obj.type == 'ARMATURE' and 'blockblend_bb_bones' in obj)
    identifier: StringProperty(name="控制器名称")
    initial: StringProperty()
    version: StringProperty(default=controllers.VERSION)
    extra: StringProperty(default='{}')
    preview: StringProperty(options={'SKIP_SAVE'})
    preview_start: FloatProperty(options={'SKIP_SAVE'})

    def update(self):
        # Run after Blender finishes inserting/removing links, never re-enter
        # its topology update callback with a half-built tree.
        if not bpy.app.background and self not in _pending:
            _pending.add(self)
            if not bpy.app.timers.is_registered(_fold_pending):
                bpy.app.timers.register(_fold_pending)


class BlockBlendJump(bpy.types.Node):
    bl_idname = JUMP
    bl_label = "跳转到状态"
    bl_icon = 'LOOP_BACK'
    bl_width_default = 135
    target: StringProperty()

    @classmethod
    def poll(cls, tree):
        return tree.bl_idname == TREE

    def init(self, context):
        self.inputs.new(SOCKET, "跳转")
        self.use_custom_color = True
        self.color = (.08, .23, .20)

    def destination(self):
        return next((n for n in self.id_data.nodes if n.bl_idname == STATE and n.uid == self.target), None)

    def draw_label(self):
        target = self.destination()
        return "返回 · " + target.name if target else "目标已删除"

    def draw_buttons(self, context, layout):
        target = self.destination()
        if target:
            _button(layout, target, 'focus', 'VIEWZOOM', '定位')
        else:
            layout.label(text="请重新连线", icon='ERROR')


class BlockBlendTransition(bpy.types.NodeSocket):
    bl_idname = SOCKET
    bl_label = "状态转移"
    condition: StringProperty(name="条件", default="1")

    def draw(self, context, layout, node, text):
        if self.is_output:
            row = layout.row(align=True)
            row.alert = not self.is_linked or not self.condition.strip()
            row.prop(self, 'condition', text=str(list(node.outputs).index(self) + 1))
        else:
            layout.label(text="进入")

    def draw_color(self, context, node):
        return (0.27, 0.78, 0.67, 1.0)


def _button(layout, node, kind, icon, text='', index=-1):
    op = layout.operator('blockblend.state_edit', text=text, icon=icon)
    op.node_name, op.kind, op.index = node.name, kind, index


def _clip_selector(row, node, i, slot):
    row.prop(slot, 'nested', text='', icon='NODETREE' if slot.nested else 'ACTION', toggle=True)
    if slot.nested:
        row.prop(slot, 'controller', text='')
        if slot.controller:
            row.operator('blockblend.controller_open', text='', icon='FORWARD').tree_name = slot.controller.name
    else:
        row.prop(slot, 'action', text='')
        if slot.action:
            _button(row, node, 'edit', 'GREASEPENCIL', index=i)


class BlockBlendState(bpy.types.Node):
    bl_idname = STATE
    bl_label = "动画状态"
    bl_icon = 'ACTION'
    bl_width_default = 250

    uid: StringProperty()
    clips: CollectionProperty(type=BlockBlendClip)
    on_entry: CollectionProperty(type=BlockBlendScript)
    on_exit: CollectionProperty(type=BlockBlendScript)
    sound_effects: CollectionProperty(type=BlockBlendStateEffect)
    particle_effects: CollectionProperty(type=BlockBlendStateEffect)
    blend: FloatProperty(name="混合（秒）", min=0, precision=4)
    shortest: BoolProperty(name="沿最短路径混合")
    curve: StringProperty(name="混合曲线", description="可选，JSON 格式的时间与权重映射，优先于混合秒数")
    extra: StringProperty(name="其他字段", default='{}',
                          description="变量等其他状态字段，JSON 对象")

    @classmethod
    def poll(cls, tree):
        return tree.bl_idname == TREE

    def init(self, context):
        self.uid = str(uuid4())
        self.name = "state"
        self.inputs.new(SOCKET, "进入").link_limit = 4095
        if not self.id_data.initial:
            self.id_data.initial = self.uid

    def copy(self, node):
        self.uid = str(uuid4())

    def draw_label(self):
        return ("▶ " if self.uid == self.id_data.preview else "") + (
            "初始 · " if self.uid == self.id_data.initial else "") + self.name

    def draw_buttons(self, context, layout):
        row = layout.row(align=True)
        row.prop(self, 'name', text='')
        _button(row, self, 'initial', 'RADIOBUT_ON' if self.uid == self.id_data.initial else 'RADIOBUT_OFF')
        for i, slot in enumerate(self.clips):
            row = layout.row(align=True)
            _clip_selector(row, self, i, slot)
            _button(row, self, 'clips_remove', 'X', index=i)
            row = layout.row(align=True)
            row.prop(slot, 'alias', text='', placeholder='游戏别名')
            row.prop(slot, 'weight', text='', placeholder='权重 1')
        row = layout.row(align=True)
        _button(row, self, 'clips_add', 'ADD', '动作')
        _button(row, self, 'nested_add', 'ADD', '子图')
        _button(row, self, 'outputs_add', 'ADD', '转移')
        if not self.curve:
            layout.prop(self, 'blend')


def add_state(tree, name, location):
    node = tree.nodes.new(STATE)
    node.name = name
    node.location = location
    tree.nodes.active = node
    return node


def _resolve(actions, alias):
    exact = [a for a in actions if _export_name(a) == alias]
    matches = exact or [a for a in actions if _export_name(a).split('.')[-1] == alias]
    return matches[0] if len(matches) == 1 else None


def _bind(slot, actions, groups, alias, explicit=None):
    if isinstance(explicit, bpy.types.Action):
        slot.action = explicit
        return True
    name = explicit or alias
    children = [g for g in groups if g.identifier == name]
    if not children and not explicit:
        children = [g for g in groups if g.identifier.rsplit('.', 1)[-1] == name and g != slot.id_data]
    action = None if explicit or slot.nested else _resolve(actions, name)
    if action and children:
        if _export_name(action) == name:
            children = []
        elif children[0].identifier == name:
            action = None
        else:
            return False
    if action:
        slot.action = action
    elif len(children) == 1:
        slot.controller = children[0]
    else:
        return False
    return True


def _json(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'))


def import_document(arm, document, bindings=None):
    contents = controllers.validate(document)
    existing = {tree.identifier for tree in trees(arm)}
    if existing.intersection(contents):
        raise ValueError("同名控制器已存在，请先重命名：" + ', '.join(sorted(existing.intersection(contents))))
    if arm.get('blockblend_bb_bones') is None:
        from .native_export import bind_rig
        bind_rig(bpy.context.scene, arm)
    actions = _actions(arm)
    created, pending = [], []
    try:
        for name, controller in contents.items():
            tree = bpy.data.node_groups.new(name, TREE)
            created.append(tree)
            tree.use_fake_user = True
            tree.rig, tree.identifier = arm, name
            tree.version = document.get('format_version', controllers.VERSION)
            tree.extra = _json({k: v for k, v in controller.items() if k not in ('initial_state', 'states')})
            nodes = {}
            for i, (key, state) in enumerate(controller['states'].items()):
                node = nodes[key] = add_state(tree, key, ((i % 3)*340, -(i // 3)*440))
                if node.name != key:
                    raise ValueError(f"Blender 无法完整保存状态名 {key}")
                node.select = False
                blend = state.get('blend_transition', 0)
                if isinstance(blend, dict):
                    node.curve = _json(blend)
                else:
                    node.blend = blend
                node.shortest = state.get('blend_via_shortest_path', False)
                for field in ('on_entry', 'on_exit'):
                    for code in state.get(field, []):
                        getattr(node, field).add().code = code
                for field in ('sound_effects', 'particle_effects'):
                    for effect in state.get(field, []):
                        item = getattr(node, field).add()
                        other = dict(effect)
                        item.effect = other.pop('effect')
                        if field == 'particle_effects':
                            item.locator = other.pop('locator', '')
                            item.bind = other.pop('bind_to_actor', True)
                            item.script = other.pop('pre_effect_script', '')
                        item.extra = _json(other)
                for j, entry in enumerate(state.get('animations', [])):
                    slot = node.clips.add()
                    alias, weight = controllers.pair(entry, animation=True)
                    slot.alias, slot.weight = alias, str(weight)
                    pending.append((node, j, alias, (bindings or {}).get((name, key, j))))
                node.extra = _json({k: v for k, v in state.items() if k not in (
                    'animations', 'transitions', 'on_entry', 'on_exit', 'blend_transition',
                    'blend_via_shortest_path', 'sound_effects', 'particle_effects')})
            for key, state in controller['states'].items():
                for item in state.get('transitions', []):
                    target, condition = controllers.pair(item)
                    nodes[key].width = max(nodes[key].width, min(305, 88 + len(condition) * 6.5))
                    out = nodes[key].outputs.new(SOCKET, "转移")
                    out.condition = condition
                    tree.links.new(out, nodes[target].inputs[0])
            _fold_cycles(tree)
            first = nodes[controller.get('initial_state', 'default')]
            tree.initial = first.uid
            tree.nodes.active = first
            first.select = True
        groups = trees(arm)
        aliases = json.loads(arm.get('blockblend_entity_aliases', '{}'))
        for node, j, alias, target in pending:
            _bind(node.clips[j], actions, groups, aliases.get(alias, alias), target)
        for tree in created:
            hierarchy(tree)
    except Exception:
        for tree in created:
            bpy.data.node_groups.remove(tree)
        raise
    return created


def _extra(text, label):
    value = controllers.loads(text or '{}')
    if not isinstance(value, dict):
        raise ValueError(f"{label} 需要 JSON 对象")
    return value


def _destination(socket):
    if len(socket.links) != 1:
        raise ValueError(f"{socket.node.name} 转移需要连接一个目标")
    link = socket.links[0]
    visited = set()
    while True:
        if link.is_muted:
            raise ValueError(f"{socket.node.name} 的连线已禁用，请恢复或移除该转移")
        if link.to_node.type != 'REROUTE':
            break
        relay = link.to_node
        if relay in visited or len(relay.outputs[0].links) != 1:
            raise ValueError("转接点须连接一个状态")
        visited.add(relay)
        link = relay.outputs[0].links[0]
    if link.to_node.bl_idname == JUMP:
        target = link.to_node.destination()
        if not target:
            raise ValueError(f"{socket.node.name} 跳转的状态已删除，请重新连线")
        return target
    if link.to_node.bl_idname != STATE:
        raise ValueError("转移须连接到动画状态")
    return link.to_node


def export_document(groups):
    from .exporter_bbmodel import _uuid
    contents, bindings, assigned = {}, {}, {}
    for tree in groups:
        hierarchy(tree)
        name = tree.identifier.strip()
        if not name or name in contents:
            raise ValueError(f"控制器名为空或重复：{name}")
        controller = contents[name] = _extra(tree.extra, name)
        states = controller['states'] = {}
        actions = set(_actions(tree.rig))
        for node in tree.nodes:
            if node.bl_idname != STATE:
                continue
            if node.uid == tree.initial:
                controller['initial_state'] = node.name
            state = states[node.name] = _extra(node.extra, node.name)
            if any(k in state for k in ('animations', 'transitions', 'on_entry', 'on_exit',
                                       'blend_transition', 'blend_via_shortest_path',
                                       'sound_effects', 'particle_effects')):
                raise ValueError(f"{node.name} 的其他字段不能覆盖节点属性")
            for i, slot in enumerate(node.clips):
                alias, weight = slot.alias.strip(), slot.weight.strip()
                if slot.nested:
                    if slot.controller:
                        if assigned.setdefault(alias, slot.controller) != slot.controller:
                            raise ValueError(f"游戏别名 {alias} 被重复绑定，请改用不同别名")
                        bindings[name, node.name, i] = slot.controller.identifier.strip()
                elif slot.action:
                    if slot.action not in actions:
                        raise ValueError(f"{node.name} 引用了其他骨架的动作")
                    if assigned.setdefault(alias, slot.action) != slot.action:
                        raise ValueError(f"游戏别名 {alias} 对应了多个动作，请改用不同别名")
                    bindings[name, node.name, i] = _uuid(slot.action['blockblend_id'])
                state.setdefault('animations', []).append({alias: weight} if weight else alias)
            for out in node.outputs:
                target = _destination(out)
                state.setdefault('transitions', []).append({target.name: out.condition})
            for field in ('on_entry', 'on_exit'):
                lines = [line.code for line in getattr(node, field) if line.code.strip()]
                if lines:
                    state[field] = lines
            for field in ('sound_effects', 'particle_effects'):
                for item in getattr(node, field):
                    effect = _extra(item.extra, node.name)
                    effect['effect'] = item.effect.strip()
                    if field == 'particle_effects':
                        if item.locator:
                            effect['locator'] = item.locator
                        if item.script:
                            effect['pre_effect_script'] = item.script
                        if not item.bind:
                            effect['bind_to_actor'] = False
                    state.setdefault(field, []).append(effect)
            if node.curve.strip():
                state['blend_transition'] = _extra(node.curve, node.name)
            elif node.blend:
                state['blend_transition'] = round(node.blend, 7)
            if node.shortest:
                state['blend_via_shortest_path'] = True
        if 'initial_state' not in controller:
            raise ValueError(f"{name} 请先设置初始状态")
    document = dict(format_version=groups[0].version if groups else controllers.VERSION,
                    animation_controllers=contents)
    controllers.validate(document)
    return document, bindings


def entity_references(tree):
    """Build a client_entity.description fragment without touching a resource pack."""
    groups = hierarchy(tree)
    export_document(groups)
    animations = {}
    for group in groups:
        for slot in _clips(group):
            if not (slot.controller if slot.nested else slot.action):
                raise ValueError(f"{group.identifier} 的 {slot.alias} 尚未绑定")
            animations[slot.alias.strip()] = (slot.controller.identifier.strip() if slot.nested
                                               else _export_name(slot.action))
    name = tree.identifier.strip()
    alias = name.rsplit('.', 1)[-1] or 'controller'
    while alias in animations:
        alias = 'controller_' + alias
    animations[alias] = name
    scripts = json.loads(tree.rig.get('blockblend_entity_scripts', '{}'))
    result = {'animations': animations, 'scripts': dict(scripts, animate=[alias])}
    for item in getattr(tree.rig, 'blockblend_effect_files', ()):
        if item.identifier and item.alias:
            result.setdefault(item.kind + '_effects', {})[item.alias] = item.identifier
    return result


def bind_missing(tree, aliases=None):
    actions = _actions(tree.rig)
    if aliases is None:
        aliases = json.loads(tree.rig.get('blockblend_entity_aliases', '{}'))
    groups = trees(tree.rig)
    matched = missing = 0
    for node in tree.nodes:
        if node.bl_idname != STATE:
            continue
        for slot in node.clips:
            if (slot.controller if slot.nested else slot.action):
                continue
            alias = slot.alias.strip()
            if _bind(slot, actions, [g for g in groups if _poll_controller(slot, g)],
                     (aliases or {}).get(alias, alias)):
                matched += 1
            else:
                missing += 1
    return matched, missing


def _show(context, tree):
    area = context.area
    if area is None:
        return
    existing = next((a for a in context.screen.areas if a.ui_type == TREE), None)
    if existing:
        area = existing
    elif area.type == 'VIEW_3D' and not bpy.app.background:
        # Keep the model visible while editing the state machine.
        wide = area.width > area.height * 1.35
        area = _split_editor(context, vertical=wide, factor=.38 if wide else .55)
        if not area:
            raise ValueError("当前视口无法分屏，请退出全屏或手动打开节点编辑器")
    area.ui_type = TREE
    space = area.spaces.active
    space.node_tree = tree
    space.show_region_ui = area.width > 1050
    _frame_editor(context.window, area, bpy.ops.node.view_all,
                  lambda a: a.ui_type == TREE and a.spaces.active.node_tree == tree)


class BlockBlendOpenController(bpy.types.Operator):
    bl_idname = "blockblend.controller_open"
    bl_label = "打开动画控制器"
    bl_options = {'UNDO'}
    name: StringProperty(name="控制器名称", default="controller.animation.new", options={'SKIP_SAVE'})
    tree_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def invoke(self, context, event):
        if self.tree_name:
            return self.execute(context)
        return context.window_manager.invoke_props_dialog(self, width=360)

    def execute(self, context):
        arm = _animation_rig(context)
        if not arm:
            return {'CANCELLED'}
        try:
            if self.tree_name:
                tree = next(t for t in trees(arm) if t.name == self.tree_name)
            else:
                tree, = import_document(arm, {'animation_controllers': {
                    self.name.strip(): {'states': {'default': {}}}}})
            _show(context, tree)
        except (StopIteration, ValueError) as exc:
            self.report({'ERROR'}, str(exc) or "未找到控制器")
            return {'CANCELLED'}
        return {'FINISHED'}


class BlockBlendCopyEntity(bpy.types.Operator):
    bl_idname = "blockblend.controller_copy_entity"
    bl_label = "复制实体动画引用"
    bl_description = "复制当前控制器的 animations 和 scripts.animate 片段，用于合并到客户端实体的 description"

    def execute(self, context):
        tree = _tree(context)
        if not tree or not tree.rig:
            return {'CANCELLED'}
        try:
            content = entity_references(tree)
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        context.window_manager.clipboard = json.dumps(content, ensure_ascii=False, indent=2)
        self.report({'INFO'}, "已复制 animations 与 scripts.animate，请合并到客户端实体的 description")
        return {'FINISHED'}


class BlockBlendBindActions(bpy.types.Operator):
    bl_idname = "blockblend.controller_bind"
    bl_label = "匹配未绑定动作"
    bl_description = "在当前骨架按游戏别名查找同名动作或唯一的同名后缀，保留已经绑定的动作"
    bl_options = {'UNDO'}

    def execute(self, context):
        tree = _tree(context)
        if not tree or not tree.rig:
            return {'CANCELLED'}
        matched, missing = bind_missing(tree)
        self.report({'INFO'}, f"新绑定 {matched} 项，仍有 {missing} 项需要手动选择")
        return {'FINISHED'}


class BlockBlendDeleteController(bpy.types.Operator):
    bl_idname = "blockblend.controller_delete"
    bl_label = "删除控制器"
    bl_description = "仅删除此节点图，保留动作和外部文件"
    bl_options = {'UNDO'}
    tree_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        arm = _mcblend_arm(context.scene)
        tree = next((t for t in trees(arm) if t.name == self.tree_name), None)
        if not arm or not tree or tree.library:
            return {'CANCELLED'}
        bpy.data.node_groups.remove(tree)
        return {'FINISHED'}


class BlockBlendControllerFile(bpy.types.Operator):
    bl_idname = 'blockblend.controller_file'
    bl_label = "动画控制器 JSON"
    bl_options = {'UNDO'}
    filepath: StringProperty(subtype='FILE_PATH')
    check_existing: BoolProperty(default=True, options={'HIDDEN', 'SKIP_SAVE'})
    filter_glob: StringProperty(default="*.json", options={'HIDDEN'})
    write: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})
    single: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def invoke(self, context, event):
        tree = _tree(context)
        arm = tree.rig if tree else _animation_rig(context)
        if not arm:
            return {'CANCELLED'}
        stem = tree.identifier if self.single and tree else arm.name
        self.check_existing = self.write
        self.filepath = bpy.path.clean_name(stem) + controllers.SUFFIX if self.write else ""
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        tree = _tree(context)
        arm = tree.rig if tree else _animation_rig(context)
        if not arm or not self.filepath:
            return {'CANCELLED'}
        path = Path(bpy.path.abspath(self.filepath))
        try:
            if self.write:
                if path.suffix.lower() != '.json':
                    path = Path(str(path) + controllers.SUFFIX)
                document, _ = export_document(hierarchy(tree) if self.single and tree else trees(arm))
                exporter_geo.write_json(path, document)
                self.report({'INFO'}, f"已导出 {path.name}")
            else:
                document = controllers.loads(path.read_text(encoding='utf-8-sig'))
                created = import_document(arm, document)
                self.report({'INFO'}, f"已导入 {len(created)} 个控制器")
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class BlockBlendStateEdit(bpy.types.Operator):
    bl_idname = "blockblend.state_edit"
    bl_label = "编辑动画状态"
    bl_options = {'UNDO'}
    node_name: StringProperty(options={'SKIP_SAVE'})
    kind: StringProperty(options={'SKIP_SAVE'})
    index: IntProperty(default=-1, options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        return {
            'edit': "激活这条动作并打开原生动作编辑器",
            'initial': "设为控制器的初始状态",
            'focus': "定位返回的状态节点",
            'outputs_add': "添加一个转移条件，拖动右侧插口连接目标状态",
            'clips_add': "添加可按权重叠加的动作",
            'nested_add': "嵌入同一模型的另一个控制器，可单独调节权重",
        }.get(properties.kind, "编辑动画状态")

    def execute(self, context):
        tree = _tree(context)
        node = tree.nodes.get(self.node_name) if tree else None
        if not node or node.bl_idname != STATE:
            return {'CANCELLED'}
        i = self.index
        if self.kind == 'initial':
            tree.initial = node.uid
        elif self.kind == 'nested_add':
            node.clips.add().nested = True
        elif self.kind == 'focus':
            for item in tree.nodes:
                item.select = item == node
            tree.nodes.active = node
            if bpy.ops.node.view_selected.poll():
                bpy.ops.node.view_selected()
        elif self.kind in ('use', 'edit'):
            if not 0 <= i < len(node.clips):
                return {'CANCELLED'}
            action = node.clips[i].action
            if tree.rig != _mcblend_arm(context.scene) or not action:
                self.report({'ERROR'}, "请先选择对应的活动模型及动作")
                return {'CANCELLED'}
            result = bpy.ops.blockblend.anim_use(anim_id=action['blockblend_id'])
            if 'FINISHED' in result:
                context.scene.frame_set(1)
                if self.kind == 'edit':
                    bpy.ops.blockblend.open_action_editor()
            return result
        else:
            field, operation = self.kind.rsplit('_', 1)
            if field not in ('outputs', 'clips', 'on_entry', 'on_exit', 'sound_effects', 'particle_effects'):
                return {'CANCELLED'}
            data = getattr(node, field)
            if operation == 'add':
                if field == 'outputs':
                    data.new(SOCKET, '转移')
                else:
                    item = data.add()
                    if field == 'clips' and tree.rig:
                        item.action = animlib.current_action(tree.rig)
            elif not 0 <= i < len(data):
                return {'CANCELLED'}
            elif operation == 'remove':
                data.remove(data[i] if field == 'outputs' else i)
            elif operation in ('up', 'down'):
                target = i + (1 if operation == 'down' else -1)
                if 0 <= target < len(data):
                    data.move(i, target)
        return {'FINISHED'}


def _add_state(layout):
    op = layout.operator("node.add_node", text="添加状态", icon='ADD')
    op.type = STATE
    op.use_transform = True


def _add_menu(self, context):
    if getattr(context.space_data, 'tree_type', '') == TREE:
        _add_state(self.layout)


def _header(self, context):
    if getattr(context.space_data, 'tree_type', '') != TREE:
        return
    row = self.layout.row(align=True)
    _add_state(row)
    row.operator("blockblend.controller_play", text="预览", icon='PLAY')
    row.operator("blockblend.controller_step", text="", icon='REW').reset = True
    row.operator("blockblend.controller_step", text="", icon='NEXT_KEYFRAME')
    op = row.operator("blockblend.controller_file", text="", icon='EXPORT')
    op.write = op.single = True


def _items(layout, node, field, title):
    box = layout.box()
    _button(box, node, field + '_add', 'ADD', title)
    items = getattr(node, field)
    for i, item in enumerate(items):
        row = box.row(align=True)
        if field == 'outputs':
            try:
                target = _destination(item).name
            except ValueError:
                target = '未连接'
                row.alert = True
            row.label(text=f"{i+1} → {target}")
        elif field == 'clips':
            _clip_selector(row, node, i, item)
        elif field in ('sound_effects', 'particle_effects'):
            row.prop(item, 'effect', text='', placeholder="效果别名")
        else:
            row.prop(item, 'code', text='')
        if i > 0:
            _button(row, node, field + '_up', 'TRIA_UP', index=i)
        if i+1 < len(items):
            _button(row, node, field + '_down', 'TRIA_DOWN', index=i)
        _button(row, node, field + '_remove', 'X', index=i)
        if field == 'outputs':
            box.prop(item, 'condition', text='')
        elif field == 'clips':
            box.prop(item, 'alias')
            box.prop(item, 'weight')
        elif field == 'particle_effects':
            box.prop(item, 'locator')
            box.prop(item, 'bind')
            box.prop(item, 'script')


class BLOCKBLEND_PT_controller(bpy.types.Panel):
    bl_space_type = 'NODE_EDITOR'
    bl_region_type = 'UI'
    bl_category = SIDEBAR_CATEGORY
    bl_label = "动画控制器"

    @classmethod
    def poll(cls, context):
        return _tree(context) is not None

    def draw(self, context):
        tree = _tree(context)
        layout = self.layout
        layout.prop(tree, 'rig')
        layout.prop(tree, 'identifier')
        for parent in trees(tree.rig):
            if any(slot.nested and slot.controller == tree for slot in _clips(parent)):
                layout.operator('blockblend.controller_open', text=parent.identifier,
                                icon='BACK').tree_name = parent.name
        _add_state(layout)
        layout.operator('blockblend.controller_play', icon='PLAY')
        layout.operator('blockblend.controller_bind', icon='LINKED')
        layout.operator('blockblend.controller_copy_entity', icon='COPYDOWN')
        molang_preview.draw_variables(layout, context.scene, tree.rig, '测试变量')
        if tree.rig:
            from .preview_ui import draw_inputs
            draw_inputs(layout, tree.rig)
        from .controller_preview import test_queries
        for i, query in enumerate(test_queries(tree), 1):
            layout.label(text=f"预览时按 {i} 切换 q.{query}", icon='KEYINGSET')
        row = layout.row(align=True)
        row.operator("blockblend.controller_step", text="重置", icon='REW').reset = True
        row.operator("blockblend.controller_step", text="测试转移", icon='NEXT_KEYFRAME')
        node = tree.nodes.active
        if not node or node.bl_idname != STATE:
            return
        layout.separator()
        layout.prop(node, 'name', text='状态')
        _button(layout, node, 'initial', 'RADIOBUT_ON' if node.uid == tree.initial else 'RADIOBUT_OFF', '设为初始状态')
        _items(layout, node, 'clips', '动作')
        _items(layout, node, 'outputs', '转移 · 从上到下判断')
        _items(layout, node, 'on_entry', '进入时执行')
        _items(layout, node, 'on_exit', '退出时执行')
        _items(layout, node, 'sound_effects', '声音')
        _items(layout, node, 'particle_effects', '粒子')
        layout.prop(node, 'blend')
        layout.prop(node, 'curve')
        layout.prop(node, 'shortest')
        layout.prop(node, 'extra')


class BLOCKBLEND_PT_controllers(BlockBlendSection, bpy.types.Panel):
    bl_order = 30
    bl_options = {'DEFAULT_CLOSED'}
    bl_label = "动画控制器"

    @classmethod
    def poll(cls, context):
        return _animation_rig(context) is not None

    def draw(self, context):
        layout = self.layout
        row = layout.row(align=True)
        row.operator("blockblend.controller_open", text="新建", icon='ADD')
        row.operator("blockblend.controller_file", text="导入", icon='IMPORT')
        groups = trees(_animation_rig(context))
        if groups:
            row.operator("blockblend.controller_file", text="导出全部", icon='EXPORT').write = True
        for tree in groups:
            row = layout.row(align=True)
            row.operator("blockblend.controller_open", text=tree.identifier or tree.name,
                         icon='NODETREE').tree_name = tree.name
            if not tree.library:
                row.operator("blockblend.controller_delete", text="", icon='TRASH').tree_name = tree.name


def step(tree, scene, reset=False):
    """Advance at most one edge, in socket order, using user-supplied queries."""
    from . import controller_preview, coord
    time = max(0, (scene.frame_current_final - 1) / coord.effective_fps(scene))
    return controller_preview.advance(tree, scene, time, reset)[0]


class BlockBlendControllerPlay(bpy.types.Operator):
    bl_idname = "blockblend.controller_play"
    bl_label = "播放控制器"
    bl_description = "连续预览条件、动作叠加和过渡。空格或 Esc 停止并还原原姿态"
    _timer = None
    _playback = None
    _area = None
    action_only: BoolProperty(options={'SKIP_SAVE'})
    _keymap = {key: i for i, key in enumerate(
        ('ONE', 'TWO', 'THREE', 'FOUR', 'FIVE', 'SIX', 'SEVEN', 'EIGHT', 'NINE'))}

    def invoke(self, context, event):
        from . import controller_preview, coord, watcher
        tree = None if self.action_only else _tree(context)
        arm = tree.rig if tree else _mcblend_arm(context.scene)
        action = animlib.current_action(arm) if self.action_only and arm else None
        if (not tree and not action) or context.screen.is_animation_playing:
            self.report({'ERROR'}, "请先停止时间轴播放并选择控制器或动作")
            return {'CANCELLED'}
        try:
            self._area = context.area
            self._playback = controller_preview.Playback(tree, context.scene, action=action, arm=arm)
            watcher.suspend()
            self._playback.update(0)
            self._start = monotonic()
            wm = context.window_manager
            self._timer = wm.event_timer_add(1 / min(60, coord.effective_fps(context.scene)),
                                             window=context.window)
            wm.modal_handler_add(self)
            return {'RUNNING_MODAL'}
        except Exception as exc:
            self.cancel(context)
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}

    def modal(self, context, event):
        if event.type in {'ESC', 'SPACE', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self.cancel(context)
            return {'CANCELLED'}
        if event.type in self._keymap and event.value == 'PRESS' and not event.is_repeat:
            self._playback.toggle_query(self._keymap[event.type])
        if event.type == 'TIMER' and getattr(event, 'timer', self._timer) == self._timer:
            try:
                self._playback.update(monotonic() - self._start)
                if self._area:
                    self._area.header_text_set(f"▶  {self._playback.label()}    ·    空格 / Esc 停止预览")
                    self._area.tag_redraw()
            except Exception as exc:
                self.cancel(context)
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
        return {'RUNNING_MODAL'}

    def cancel(self, context):
        from . import watcher
        if self._timer:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None
        if self._area:
            self._area.header_text_set(None)
            self._area = None
        if self._playback:
            try:
                self._playback.restore()
            finally:
                self._playback = None
                watcher.resume()


class BlockBlendControllerStep(bpy.types.Operator):
    bl_idname = "blockblend.controller_step"
    bl_label = "测试状态转移"
    bl_description = "按当前时间和预览变量判断一次转移，选中目标状态，不修改动作"
    reset: BoolProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        try:
            tree = _tree(context)
            if not tree:
                return {'CANCELLED'}
            node = step(tree, context.scene, self.reset)
            self.report({'INFO'}, f"当前状态：{node.name}")
        except (ValueError, RuntimeError, KeyError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


_CLASSES = (BlockBlendClip, BlockBlendScript, BlockBlendStateEffect, BlockBlendControllerTree, BlockBlendTransition,
            BlockBlendState, BlockBlendJump, BlockBlendOpenController, BlockBlendStateEdit, BlockBlendControllerFile,
            BlockBlendBindActions, BlockBlendCopyEntity, BlockBlendDeleteController, BlockBlendControllerStep,
            BlockBlendControllerPlay, BLOCKBLEND_PT_controllers, BLOCKBLEND_PT_controller)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.NODE_MT_add.append(_add_menu)
    bpy.types.NODE_HT_header.append(_header)


def unregister():
    if bpy.app.timers.is_registered(_fold_pending):
        bpy.app.timers.unregister(_fold_pending)
    _pending.clear()
    bpy.types.NODE_HT_header.remove(_header)
    bpy.types.NODE_MT_add.remove(_add_menu)
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
