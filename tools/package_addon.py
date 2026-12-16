"""Build an installable Blender add-on from tracked sources and local preview bundles."""
from argparse import ArgumentParser
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

ADDON = Path(__file__).resolve().parents[1] / 'blender_addon'
REQUIRED = {'__init__.py', 'model_ui.py', 'model_uv.py', 'box_uv.py', 'pixel_snap.py', 'native_export.py',
            'texture_canvas.py', 'texture_template.py', 'cube_render.py', 'controller_nodes.py',
            'workspace.py', 'workspace_assets.py', 'workspace_ui.py', 'workspace_editor.py',
            'workspace_browser.py', 'workspace_canvas.py',
            'workspace_preview.py', 'workspace_thumbs.py', 'motion_files.py', 'motion_time.py', 'motion_ui.py',
            'action_ui.py', 'molang_worker.cjs', 'preview_runtime.cjs', 'preview_particles.cjs',
            'preview_tracks.cjs', 'preview_molang.cjs', 'vendor/molang.cjs',
            'vendor/wintersky.cjs', 'vendor/MOLANGJS-LICENSE', 'vendor/WINTERSKY-LICENSE',
            'vendor/TINYCOLOR2-LICENSE', 'vendor/THREE-LICENSE'}


def build(destination):
    sources = {p.relative_to(ADDON).as_posix(): p for p in ADDON.rglob('*')
               if p.is_file() and (p.suffix in {'.py', '.cjs'} or p.name.endswith('-LICENSE'))}
    missing = REQUIRED - sources.keys()
    if missing:
        raise FileNotFoundError(f'缺少预览运行库文件 {sorted(missing)}，请先运行 npm run build:preview')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(destination, 'w', ZIP_DEFLATED, compresslevel=9) as archive:
        for name, source in sorted(sources.items()):
            archive.write(source, 'blender_addon/' + name)
    return len(sources)


if __name__ == '__main__':
    parser = ArgumentParser(description='打包 Blender 插件和本地预览依赖')
    parser.add_argument('output', type=Path, nargs='?', default=Path('dist/BlockBlend-Blender.zip'))
    args = parser.parse_args()
    print(args.output, build(args.output))
