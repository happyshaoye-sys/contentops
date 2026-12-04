"""诊断增强：失败请求带上 URL（记 requestId→url 映射），并按域名汇总。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")


def sub(old, new, label):
    global text
    assert old in text, f"锚点没找到：{label}"
    text = text.replace(old, new, 1)
    print(f"  ✓ {label}")


sub("""  const events = [];
  let tabId = 0;""",
    """  const events = [];
  const urls = new Map();
  let tabId = 0;""", "urls map")

sub("""      } else if (method === "Network.loadingFailed") {
        events.push({kind: "failed", error: String(params.errorText || "").slice(0, 80),
          type: params.type || ""});
      } else if (method === "Network.requestWillBeSent") {
        const target = String(params.request && params.request.url || "");
        if (events.length < 120) {
          events.push({kind: "req", method: params.request.method, url: target.slice(0, 150)});
        }
      }""",
    """      } else if (method === "Network.loadingFailed") {
        events.push({kind: "failed", error: String(params.errorText || "").slice(0, 60),
          type: params.type || "",
          url: String(urls.get(params.requestId) || "").slice(0, 160)});
      } else if (method === "Network.requestWillBeSent") {
        const target = String(params.request && params.request.url || "");
        urls.set(params.requestId, target);
        if (events.length < 200) {
          events.push({kind: "req", method: params.request.method, url: target.slice(0, 160)});
        }
      }""", "失败带 URL")

sub("""    const failures = events.filter((row) => row.kind !== "req");""",
    """    // 按域名汇总失败（判断是本机网络/拦截，还是千牛自己挂了）
    const hosts = {};
    for (const row of events) {
      if (row.kind === "req") continue;
      let host = "unknown";
      try { host = new URL(row.url || "http://unknown").host; } catch (error) { host = "unknown"; }
      hosts[host] = (hosts[host] || 0) + 1;
    }
    const failures = events.filter((row) => row.kind !== "req");""", "按域名汇总")

sub("""      facts: {url, state, failures: failures.slice(0, 25),
        requests: interesting.slice(0, 30)},""",
    """      facts: {url, state, hosts, failures: failures.slice(0, 25),
        requests: interesting.slice(0, 30)},""", "回执带 hosts")

PATH.write_text(text, encoding="utf-8")
print("done")
