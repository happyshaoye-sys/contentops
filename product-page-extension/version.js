// 版本号比较（独立模块，便于单测）：用于「中台期望版本 vs 本地加载版本」判断是否需要自动重载扩展。

export function compareVersions(a, b) {
  const left = String(a || "").split(".").map((value) => parseInt(value, 10) || 0);
  const right = String(b || "").split(".").map((value) => parseInt(value, 10) || 0);
  for (let index = 0; index < Math.max(left.length, right.length); index += 1) {
    const l = left[index] || 0;
    const r = right[index] || 0;
    if (l !== r) return l > r ? 1 : -1;
  }
  return 0;
}

/** 是否需要自动重载：中台期望版本更高，且距上次重载超过冷却时间（防止版本对不上时来回重载）。
 *  冷却取 60 秒：既避免死循环，又能在联调时快速迭代。 */
export function shouldAutoReload({expected, current, lastReloadAt = 0, now = Date.now(), cooldownMs = 60 * 1000}) {
  if (!expected || !current) return false;
  if (compareVersions(expected, current) <= 0) return false;
  return now - Number(lastReloadAt || 0) > cooldownMs;
}
