// 调试日志：位置/旋转同步诊断用（BB 端统一入口）。
// 开关：Settings 键 blockblend_debug（'true'/'false'），默认开。
// 日志前缀统一 `[blockblend]`，进 DevTools console，方便过滤。

function debugEnabled(): boolean {
  try {
    // 测试/无 BB 全局环境静默（Settings 未定义时直接 false，不刷屏）
    if (typeof Settings === 'undefined') return false;
    const v = Settings.get('blockblend_debug');
    return v === undefined || v === null || String(v) !== 'false';
  } catch {
    return false;
  }
}

export function dbg(msg: string): void {
  if (debugEnabled()) console.log(`[blockblend] ${msg}`);
}

export function fmt(v: number[] | undefined | null): string {
  if (!v) return '[?]';
  return '[' + v.map((x) => (+x).toFixed(3)).join(', ') + ']';
}

export function maxCubes(): number | null {
  // 调试用：只同步前 N 个 cube（Settings 键 blockblend_max_cubes，0/缺省 = 不限）
  try {
    if (typeof Settings === 'undefined') return null;
    const v = Settings.get('blockblend_max_cubes');
    const n = Number(v);
    return Number.isFinite(n) && n > 0 ? Math.floor(n) : null;
  } catch {
    return null;
  }
}
