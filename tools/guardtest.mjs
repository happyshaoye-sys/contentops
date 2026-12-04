// 自检：确认无头 Chrome 在脚本退出后不会留下进程与临时目录（防再次把机器内存/磁盘吃光）。
// 用法：node tools/guardtest.mjs
import {spawn} from "node:child_process";
import {mkdirSync, existsSync} from "node:fs";
import {join} from "node:path";
import {guardChrome, CHROME_EXE} from "./chrome_guard.mjs";

const PROFILE = join(process.env.TEMP || ".", `dsh-guardtest-${Date.now()}`);
mkdirSync(PROFILE, {recursive: true});
const child = guardChrome(spawn(CHROME_EXE, [
  "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
  `--user-data-dir=${PROFILE}`, "--remote-debugging-port=0", "about:blank",
], {stdio: "ignore"}), PROFILE);

console.log("启动无头 Chrome：pid =", child.pid);
console.log("临时配置目录：", PROFILE);
console.log("2.5 秒后退出，退出后应当：进程树被杀、目录被删除");

process.on("exit", () => {
  console.log("退出时目录是否还在（应为 false）：", existsSync(PROFILE));
});
setTimeout(() => process.exit(0), 2500);
