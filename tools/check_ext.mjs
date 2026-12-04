// 检查扩展脚本的语法：module 类文件（background/page_api/mtop）按 ESM 解析，
// 内容脚本（rpa_agent）按普通脚本解析。以前只用 node --check，会把 ESM 的语法错误漏掉。
// 用法：node tools/check_ext.mjs
import {copyFileSync, mkdtempSync, rmSync} from "node:fs";
import {spawnSync} from "node:child_process";
import {tmpdir} from "node:os";
import {join} from "node:path";

const ROOT = "product-page-extension";
const MODULES = ["background.js", "page_api.js", "mtop.js", "version.js"];
const SCRIPTS = ["rpa_agent.js", "popup.js", "sidepanel.js"];
const temp = mkdtempSync(join(tmpdir(), "ext-check-"));
const problems = [];

for (const file of [...MODULES, ...SCRIPTS]) {
  const target = join(temp, file.replace(/\.js$/, MODULES.includes(file) ? ".mjs" : ".cjs"));
  try {
    copyFileSync(join(ROOT, file), target);
  } catch {
    console.log(`skip  ${file}（不存在）`);
    continue;
  }
  const result = spawnSync(process.execPath, ["--check", target], {encoding: "utf8"});
  if (result.status === 0) {
    console.log(`ok    ${file}（${MODULES.includes(file) ? "ESM" : "script"}）`);
  } else {
    console.log(`FAIL  ${file}`);
    console.log(String(result.stderr || "").split("\n").slice(0, 6).join("\n"));
    problems.push(file);
  }
}
rmSync(temp, {recursive: true, force: true});
console.log();
console.log(problems.length ? `有 ${problems.length} 个文件语法不通过：${problems.join(" / ")}` : "扩展脚本语法全部通过");
process.exitCode = problems.length ? 1 : 0;
