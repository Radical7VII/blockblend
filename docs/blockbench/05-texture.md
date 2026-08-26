# 05 — 纹理系统

> 源码：`js/texturing/**`（textures.js / layers.js / texture_groups.js / texture_flipbook.js / color.js）
> 对应同步关注点：Texture 字段、像素存储、flipbook 动画、图层、贴图引用、PBR 材质组。

## 1. 核心结论（速览）

- 每张纹理的像素存于 **HTML canvas**（RGBA8 ImageData），通过 canvas → THREE.Texture 上传 GPU。
- **UV 坐标单位 = `block_size`（默认 16）像素/格**；UV 尺寸由 `Project.texture_width/height` 或 `Texture.uv_width/uv_height`（per_texture_uv_size）决定。
- `face.texture` 存 **Texture.uuid 字符串**引用（不是索引；仅 bbmodel 编译时临时存数组索引）。
- **flipbook 动画** = 把多帧**纵向堆叠**在同一张位图里，由 `frameCount/display_height` 与 `uv_height` 的纵横比推导得出。

## 2. Texture 类（js/texturing/textures.js）

### 2.1 字段（Property 声明 + 手动字段）

Property 层（textures.js:2223 起）：`path, name, folder, namespace, id, group, scope, width, height, uv_width, uv_height, particle, use_as_default, layers_enabled, sync_to_project, file_format('png'), render_mode('default'), render_sides('auto'), wrap_mode(默认 Format.texture_wrap_default), pbr_channel('color'), fps(7), frame_time(1), frame_order_type('loop'), frame_order, frame_interpolate`。

手动字段：`source`（data URL 或路径）、`selected/multi_selected`、`show_icon`、`error`、`visible`、`source_overwritten`、`img`（HTML Image）、`canvas/ctx`、`width/height`（像素）、`uv_width/uv_height`（UV 尺寸）、`currentFrame`、`saved`、`layers[]`、`layers_enabled`、`selected_layer`、`internal`（是否内嵌）、`uuid`、`flags`、`material`（THREE 材质）。

### 2.2 像素存储链路

```
加载图片 (img.onload, textures.js:90+)：
  img.naturalWidth/Height → this.width/height
  this.canvas.width/height = 图片尺寸
  this.ctx.drawImage(img, 0, 0)          // 像素进 canvas
  tex = new THREE.Texture(canvas)         // canvas → GPU
  tex.magFilter/minFilter = NearestFilter
  mat = new THREE.ShaderMaterial({uniforms:{map:tex,...}})
```

- `fromDataURL(data_url)`（textures.js:643）：`this.source = data_url; this.internal = true; this.saved = false`（内嵌纹理）。
- `getDataURL()`（textures.js:1762）：`canvas.toDataURL('image/png', 1)` → `data:image/png;base64,...`。
- `getBase64()`：去掉 `data:image/png;base64,` 前缀。

### 2.3 flipbook getter（textures.js:233）

```js
get frameCount() {
    if (Format.animated_textures && this.ratio !== (this.getUVWidth() / this.getUVHeight())) {
        let frames = Math.ceil((this.getUVWidth() / this.getUVHeight()) / this.ratio - 0.05);
        if (frames > 1) return frames;
    }
}
get display_height() { return this.height / (this.frameCount || 1); }
get ratio() { return this.width / this.height; }
```

**flipbook = 多帧纵向堆叠**：`height = frameCount × display_height`，`display_height` 是单帧高度。`getAnimationFrameIndices()`（textures.js:1581）按 `frame_order_type`（loop/backwards/back_and_forth/custom）算帧序。

### 2.4 UV 尺寸

`getUVWidth()/getUVHeight()`（textures.js:261）：`per_texture_uv_size ? uv_width : Project.texture_width`。`uv_width/uv_height` 构造时初始化为项目尺寸，加载时若 `detect_flipbook_textures` 开启且像 flipbook 则设为 `[width, display_height]`。

## 3. 贴图引用与 Face 关联

- `face.texture = texture.uuid`（Face 类，见 04 文档 §2）。
- `Face.getTexture()`：按 uuid 查 `Texture.all`（经 `per_group_texture`/`single_texture` 解析）。
- `Texture.getDefault()`（textures.js 附近）：返回 `use_as_default` 或第一个纹理（single_texture 格式默认纹理）。
- **bbmodel 编译时 face.texture 存数组索引**（`compiling_bbmodel` flag），解析时 `Texture.all[index].uuid` 还原。

## 4. TextureLayer（图层，js/texturing/layers.js）

- 每个 Texture 可开图层（`layers_enabled`），`Texture.layers: TextureLayer[]`。
- `TextureLayer` 字段：`name, uuid, canvas/ctx, offset:[x,y], scale, blend_mode, opacity, render_sides, clamp_to_texture, mirror`。
- 图层合成：各图层 canvas 按 offset/scale/blend_mode/opacity 叠到纹理 canvas（`updateLayerChanges`）。
- `getSaveCopy()`：`{name, uuid, blend_mode, opacity, render_sides, clamp_to_texture, mirror, offset, scale}` + `image_data`（非 layers_enabled 时）。

## 5. TextureGroup（材质分组，js/texturing/texture_groups.js）

- `TextureGroup`：按 uuid 分组管理纹理，`textures: uuid[]`。
- `TextureGroupMaterialConfig`：PBR 四通道材质（color/normal/mer/specular），导出 `texture_set.json`。
- `getSaveCopy()`：`{name, uuid, model, textures, materials}`。
- 用于 multi-file 导出时把纹理按组打包。

## 6. TextureAnimator（flipbook 播放，js/texturing/texture_flipbook.js）

`TextureAnimator.update(textures)`：按 `currentFrame` 更新所有 flipbook 纹理的 THREE.Texture offset（v 方向每帧下移 `1/frameCount`）。帧编辑器 UI 可设 `fps/frame_time/frame_order_type/frame_interpolate`。`getMCMetaContent()`（textures.js:1561）生成 `animation: {frametime, width?, height?, interpolate?}` 的 mcmeta。

## 7. 纹理的保存/加载（bbmodel 内嵌 vs 外部）

**保存（compile，bbmodel.js:280）**：
- `handleAssetPath(t,'path','relative_path')`：`export_asset_paths` 设置决定写绝对 `path` 或相对 `relative_path`。
- 内嵌条件：`embed_textures || backup || options.bitmaps` → `t.source = tex.getDataURL()` + `t.internal = true`。
- `saveTextures()`（textures.js:2267）：把 `saved==false` 的贴图写盘（canvas.toDataURL → PNG）。

**加载（parse，bbmodel.js:400）优先级**：
1. `relative_path` + `Project.save_path` 目录解析存在 → `loadContentFromPath`；
2. 绝对 `path` 存在且非 backup → `loadContentFromPath`；
3. `source` 以 `data:` 开头 → `fromDataURL`。

**Texture 两类形态**：`mode='link'`（外部文件，有 path）+ `mode='bitmap'`/`internal`（内嵌 dataURL）。Web 版 `internal = !isApp`。

## 8. bbmodel 中 Texture 的 JSON schema

```jsonc
{
  "name": "tex.png", "path"?: "C:/...", "relative_path"?: "textures/tex.png",
  "folder"?: "block", "namespace"?: "...", "id"?: "...", "group"?: uuid, "scope"?: 0,
  "width"?: 64, "height"?: 64, "uv_width"?: 16, "uv_height"?: 16,   // per_texture_uv_size 时
  "particle"?: true, "use_as_default"?: true, "layers_enabled"?: true,
  "sync_to_project"?: "...", "file_format"?: "png", "render_mode"?: "default",
  "render_sides"?: "auto", "wrap_mode"?: "limited", "pbr_channel"?: "color",
  "fps"?: 7, "frame_time"?: 1, "frame_order_type"?: "loop", "frame_order"?: "...",
  "frame_interpolate"?: true,
  "visible": true, "internal": true, "saved": false, "uuid": "...",
  "layers"?: [ {name, uuid, blend_mode, ...} ],
  "source"?: "data:image/png;base64,..."
}
```

## 9. 同步语义要点

1. **贴图引用用 uuid**（运行时）或 **数组索引**（bbmodel 文件内）。同步侧应维护"纹理名 ↔ 图像"映射；BlockBlend 用纹理名做 Blender 材质槽名。
2. **UV 尺寸决定归一化分母**：`Project.getUVWidth/Height`（或 per-texture 的 uv_width/uv_height）。Blender 侧 UV 归一化需除这个尺寸；BlockBlend 记录 `blockblend_texture_size` 到对象属性。
3. **flipbook**：多帧纵向堆叠，`display_height = height/frameCount`。导入 Blender 时若保留动画需拆帧或做 Image Texture 序列；BlockBlend 传输位图时按整张 PNG。
4. **位图传输**：BlockBlend 2026-08-18 起 payload 带 `textures`（PNG base64），Blender 端 `images.load` 解码 → `_ensure_material_nodes` 赋给 Image Texture 节点。位图缺失回退用户手动指定。
5. **`face.texture` 查不到同名纹理时保持原纹理不动**（BlockBlend applier 语义：`uv:null` 是"别碰"不是"清空"）。
6. **图层/材质组**：`layers_enabled` 纹理的位图是合成后的（`getDataURL` 导出合成结果）；`TextureGroup` 的 PBR 材质组一般不随同步传输。
