"""把「弹层里塞本地文件」改成：真鼠标点「本地上传」→ 拦 fileChooserOpened → DOM.setFileInputFiles。

原因：千牛「视频选择」弹层里的视频空间是独立素材池，从「我的图片/视频」传上去的视频
不会出现在这里（截图实证：搜索我们的成片名，列表是空的）。所以必须在弹层里用
「本地上传」把成片传进去 —— 而这个按钮要真实用户手势才会弹系统选文件框。
"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

start = text.index("    // 4. 往「视频选择」弹层 iframe 的 file input 塞文件。")
end = text.index("    // 5. 塞完文件就进入等待上传完成")
old_block = text[start:end]

new_block = '''    // 4. 在弹层里点「本地上传」用真鼠标（CDP Input），才有用户手势弹系统选文件框；
    //    拦下 Page.fileChooserOpened 拿到 backendNodeId，再把本地成片塞进去。
    //    注意：千牛「视频选择」里的视频空间是独立素材池，从「我的图片/视频」传的视频不在这里。
    const fileName = videoPath.split(/[\\\\/]/).pop() || "video.mp4";
    let injected = {ok: false};
    let chooserParams = null;
    let cdpOn = false;
    const onChooser = (source, method, params) => {
      if (method === "Page.fileChooserOpened") chooserParams = params;
    };
    try {
      await chrome.debugger.attach({tabId}, "1.3");
      cdpOn = true;
      await chrome.debugger.sendCommand({tabId}, "Page.enable").catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Page.setInterceptFileChooserDialog",
        {enabled: true}).catch(() => {});
      chrome.debugger.onEvent.addListener(onChooser);
      await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
    } catch { cdpOn = false; }
    const [frameOffset] = await chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const frame = [...document.querySelectorAll("iframe")]
          .find((node) => /video-selector/.test(node.src || ""));
        if (!frame) return null;
        const rect = frame.getBoundingClientRect();
        return {x: Math.round(rect.left), y: Math.round(rect.top)};
      },
    }).catch(() => []);
    const offset = (frameOffset || {}).result || null;
    const [uploadPoint] = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const button = [...document.querySelectorAll("button, div, span")]
          .filter(visible).filter((node) => textOf(node) === "本地上传")
          .sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return a.width * a.height - b.width * b.height;
          })[0];
        if (!button) return null;
        const rect = button.getBoundingClientRect();
        return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
      },
    }).catch(() => []);
    const point = (uploadPoint || {}).result;
    if (cdpOn && offset && point) {
      const x = Math.round(offset.x + point.x);
      const y = Math.round(offset.y + point.y);
      await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
        {type: "mouseMoved", x, y}).catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
        {type: "mousePressed", x, y, button: "left", clickCount: 1}).catch(() => {});
      await new Promise((resolve) => setTimeout(resolve, 90));
      await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
        {type: "mouseReleased", x, y, button: "left", clickCount: 1}).catch(() => {});
      for (let waited = 0; waited < 24 && !chooserParams; waited += 1) {
        await new Promise((resolve) => setTimeout(resolve, 300));
      }
      if (chooserParams?.backendNodeId) {
        await chrome.debugger.sendCommand({tabId}, "DOM.setFileInputFiles",
          {files: [videoPath], backendNodeId: chooserParams.backendNodeId}).catch(() => {});
        injected = {ok: true, mode: chooserParams.mode || "", node: chooserParams.backendNodeId,
          clicked: {x, y}};
      } else {
        injected = {ok: false, why: "点了「本地上传」但没弹文件框", clicked: {x, y}};
      }
    } else {
      injected = {ok: false, why: offset ? "没找到「本地上传」按钮" : "没找到弹层 iframe",
        offset, point, cdp_on: cdpOn};
    }
    chrome.debugger.onEvent.removeListener(onChooser);
    if (cdpOn) {
      try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
    }
    progress("弹层本地上传", injected.ok, JSON.stringify(injected).slice(0, 180));

'''

text = text[:start] + new_block + text[end:]
PATH.write_text(text, encoding="utf-8")
print("block replaced:", len(old_block), "->", len(new_block))
