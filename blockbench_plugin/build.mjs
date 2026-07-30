import * as esbuild from 'esbuild';

const ctx = await esbuild.context({
  entryPoints: ['index.ts'],
  bundle: true,
  format: 'iife',
  platform: 'browser',
  target: 'es2022',
  outfile: 'dist/blockblend.js',
  minify: !process.argv.includes('--sourcemap'),
  sourcemap: process.argv.includes('--sourcemap'),
  logLevel: 'info',
  define: {
    // Blockbench desktop 提供 require 全局；net 模块在运行时通过 requireNativeModule 获取
  },
});

if (process.argv.includes('--watch')) {
  await ctx.watch();
  console.log('[blockblend] watching...');
} else {
  await ctx.rebuild();
  await ctx.dispose();
}
