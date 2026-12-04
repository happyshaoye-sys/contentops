"""换成「素材大师」那套：扩展后台读文件 → 把 base64 传进 iframe → Blob/DataTransfer 塞进 input.files。

绕开两件事：① 文件选择框需要真实手势；② 公网 HTTPS 页面对 127.0.0.1 的 fetch 会被 PNA/混合内容拦掉。
后台（扩展 origin）取字节不受这两条限制。
"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

start = text.index("    // 4. 在弹层里点「本地上传」用真鼠标")
end = text.index("    // 5. 塞完文件就进入等待上传完成")
old_block = text[start:end]

new_block = '''    // 4. 让扩展后台把成片读成 base64（后台不受 PNA/混合内容限制），再在弹层 iframe 里
    //    造 File 塞进 input.files —— 不用点「本地上传」，也就不需要真实用户手势。
    const fileName = videoPath.split(/[\\\\/]/).pop() || "video.mp4";
    const localUrl = `${String(config.serverUrl || "http://127.0.0.1:18765").replace(/\\/$/, "")}`
      + `/api/materials/raw?path=${encodeURIComponent(videoPath)}`;
    let injected = {ok: false};
    for (let attempt = 0; attempt < 4 && !injected.ok; attempt += 1) {
      const framesResult = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        args: [localUrl, fileName],
        func: (url, name) => new Promise((resolve) => {
          const input = document.querySelector('input[type="file"]');
          if (!input) {
            resolve({ok: false, why: "这一帧没有 file input", at: location.href.slice(0, 60)});
            return;
          }
          chrome.runtime.sendMessage({type: "dsh:read-file", url}, (reply) => {
            const error = chrome.runtime.lastError;
            if (error || !reply?.base64) {
              resolve({ok: false, why: `后台没取到文件：${error?.message || reply?.error || "空"}`,
                at: location.href.slice(0, 60)});
              return;
            }
            try {
              const binary = atob(reply.base64);
              const bytes = new Uint8Array(binary.length);
              for (let index = 0; index < binary.length; index += 1) {
                bytes[index] = binary.charCodeAt(index);
              }
              const file = new File([bytes], name, {type: "video/mp4"});
              const transfer = new DataTransfer();
              transfer.items.add(file);
              input.files = transfer.files;
              input.dispatchEvent(new Event("input", {bubbles: true}));
              input.dispatchEvent(new Event("change", {bubbles: true}));
              resolve({ok: true, size: bytes.length, name, at: location.href.slice(0, 60)});
            } catch (err) {
              resolve({ok: false, why: String(err.message || err).slice(0, 90)});
            }
          });
        }),
      }).catch((error) => [{result: {ok: false, why: String(error.message || error)}}]);
      const rows = (framesResult || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
      injected = rows.find((row) => row.ok) || rows[0] || {ok: false, why: "没有返回"};
      if (!injected.ok) await new Promise((resolve) => setTimeout(resolve, 2000));
    }
    progress("弹层本地上传", injected.ok,
      injected.ok ? `已塞入 ${fileName}（${Math.round((injected.size || 0) / 1024)}KB）`
        : String(injected.why || "未塞入").slice(0, 150));

'''

text = text[:start] + new_block + text[end:]

# 后台补一个取文件消息处理
old_case = '''    case "fetch-template":'''
new_case = '''    case "dsh:read-file": {
      // 页面/iframe 里读不到本地文件（PNA、混合内容、无文件系统权限），统一由后台代取
      const url = String(message.url || "");
      return finish((async () => {
        const response = await fetch(url);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const buffer = new Uint8Array(await response.arrayBuffer());
        let binary = "";
        const chunk = 0x8000;
        for (let index = 0; index < buffer.length; index += chunk) {
          binary += String.fromCharCode.apply(null, buffer.subarray(index, index + chunk));
        }
        return {base64: btoa(binary), size: buffer.length};
      })().catch((error) => ({error: String(error.message || error).slice(0, 120)})));
    }
    case "fetch-template":'''
if old_case in text:
    text = text.replace(old_case, new_case, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| read-file:", text.count("dsh:read-file"), "| len", len(old_block), "->", len(new_block))
