// 无头 Chrome 兜底清理：脚本被中断（超时/关窗/异常）时也要把浏览器整棵进程树带走，
// 否则残留的 --headless 进程会一路堆积，把机器的提交内存耗尽（Chrome 报 0xc000012d 起不来）。
import {spawnSync} from "node:child_process";
import {rmSync} from "node:fs";

export const CHROME_EXE = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";

/** 杀掉本次启动的 Chrome 整棵进程树。用 spawnSync，保证在 process 'exit' 回调里也能真正执行完。
 *  注意：不能因为 child.killed 为真就跳过——chrome.kill() 只杀浏览器主进程，GPU/渲染子进程会留下。 */
export function killTree(child) {
  if (!child || !child.pid) return;
  try {
    if (process.platform === "win32") {
      spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], {stdio: "ignore", timeout: 15000});
    } else {
      spawnSync("kill", ["-9", String(child.pid)], {stdio: "ignore"});
    }
  } catch {
    // 忽略：进程可能已经退出
  }
}

/** 同步删掉临时配置目录（进程刚退出时句柄可能没释放，重试几次）。 */
export function cleanupProfile(dir) {
  if (!dir) return;
  for (let attempt = 0; attempt < 5; attempt += 1) {
    try {
      rmSync(dir, {recursive: true, force: true});
      return;
    } catch {
      try { Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 200); } catch { /* 忽略 */ }
    }
  }
}

/** 按临时配置目录兜底清理：主进程被杀后 GPU/渲染子进程会变成孤儿，只能靠命令行里的
 *  --user-data-dir 路径把它们找出来（每个测试脚本都用唯一目录，不会误伤日常浏览器）。
 *  用 -EncodedCommand 传脚本，避开 Windows 命令行引号被吃掉导致的静默失败。 */
export function killByProfile(dir) {
  if (!dir || process.platform !== "win32") return;
  const script = [
    "$ErrorActionPreference = 'SilentlyContinue'",
    `Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object { $_.CommandLine -like '*${dir}*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }`,
    "Start-Sleep -Milliseconds 700",
    `Remove-Item -LiteralPath '${dir}' -Recurse -Force`,
  ].join("\n");
  try {
    spawnSync("powershell", ["-NoProfile", "-NonInteractive", "-EncodedCommand",
      Buffer.from(script, "utf16le").toString("base64")], {stdio: "ignore", timeout: 25000});
  } catch {
    // 忽略：清理失败不影响测试结果
  }
}

/** 安装兜底：正常结束、异常、Ctrl+C、被 SIGTERM 杀掉，都要清理进程树与临时目录。 */
export function guardChrome(child, profileDir = "") {
  const cleanup = () => {
    killTree(child);
    killByProfile(profileDir);
    cleanupProfile(profileDir);
  };
  process.on("exit", cleanup);
  process.on("uncaughtException", (error) => {
    console.error("未捕获异常:", error?.message || error);
    cleanup();
    process.exit(1);
  });
  process.on("unhandledRejection", (error) => {
    console.error("未处理的 Promise 拒绝:", error?.message || error);
    cleanup();
    process.exit(1);
  });
  for (const signal of ["SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"]) {
    process.on(signal, () => {
      cleanup();
      process.exit(130);
    });
  }
  return child;
}
