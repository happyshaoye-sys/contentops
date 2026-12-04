// 自动重载判断单测：期望版本更高才重载、带冷却、不会无限重载。
// 用法：node tools/version_test.mjs
import {compareVersions, shouldAutoReload} from "../product-page-extension/version.js";

const problems = [];
const check = (ok, name, extra = "") => {
  console.log(`${ok ? "ok  " : "FAIL"}  ${name}${extra ? ` · ${extra}` : ""}`);
  if (!ok) problems.push(name);
};

check(compareVersions("2.31.0", "2.30.0") === 1, "2.31.0 > 2.30.0");
check(compareVersions("2.30.0", "2.30.0") === 0, "同版本相等");
check(compareVersions("2.9.0", "2.10.0") === -1, "2.9.0 < 2.10.0（按数字而不是字符串比较）");
check(compareVersions("", "1.0.0") === -1, "空版本视为更小");

const now = 1_000_000_000;
check(shouldAutoReload({expected: "2.31.0", current: "2.30.0", now, lastReloadAt: 0}) === true,
  "期望更高 → 重载");
check(shouldAutoReload({expected: "2.30.0", current: "2.30.0", now}) === false,
  "版本相同 → 不重载");
check(shouldAutoReload({expected: "2.29.0", current: "2.30.0", now}) === false,
  "本地更新 → 不重载");
check(shouldAutoReload({expected: "2.31.0", current: "2.30.0", now, lastReloadAt: now - 1000}) === false,
  "60 秒冷却内不重复重载");
check(shouldAutoReload({expected: "2.31.0", current: "2.30.0", now, lastReloadAt: now - 70 * 1000}) === true,
  "超过冷却（60 秒）可再次重载");
check(shouldAutoReload({expected: "", current: "2.30.0", now}) === false, "没有期望版本不动作");

console.log();
console.log(problems.length ? `有 ${problems.length} 项不通过：${problems.join(" / ")}` : "自动重载逻辑全部通过");
process.exitCode = problems.length ? 1 : 0;
