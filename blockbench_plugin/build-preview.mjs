// Rebuild the standalone Blender helpers from the same MIT packages as BB 5.2.4.
import {build} from 'esbuild';
import {fileURLToPath} from 'node:url';
import {join} from 'node:path';
import {copyFileSync, readFileSync} from 'node:fs';

const root = fileURLToPath(new URL('.', import.meta.url));
const out = join(root, '../blender_addon/vendor');
const source = p => join(root, 'node_modules', p);
for (const name of ['three', 'molangjs', 'tinycolor2', 'wintersky']) {
  copyFileSync(source(name + '/LICENSE'), join(out, name.toUpperCase() + '-LICENSE'));
}
copyFileSync(source('molangjs/dist/molang.cjs.js'), join(out, 'molang.cjs'));
await build({
  stdin: {
    contents: "export {default as Wintersky} from 'wintersky'; export {Object3D, Vector3} from 'three';",
    resolveDir: root,
  },
  platform: 'node', format: 'cjs', target: 'node18', bundle: true, minify: true,
  mainFields: ['module', 'main'],
  alias: {three: source('three/build/three.module.js')},
  banner: {js: '// Wintersky 1.4.0, Three.js r129, tinycolor2 1.6.0 (MIT). See adjacent licenses.\nclass Image {}'},
  outfile: join(out, 'wintersky.cjs'),
  plugins: [{
    name: 'local-assets',
    setup(api) {
      api.onResolve({filter: /^molangjs$/}, () => ({path: './molang.cjs', external: true}));
      // Blender loads the user's texture through bpy. No DOM, no bundled artwork.
      api.onLoad({filter: /wintersky\.esm\.js$/}, args => ({
        contents: readFileSync(args.path, 'utf8').replace(/data:image\/png;base64,[\w+/=]+/g, ''),
      }));
    },
  }],
});
