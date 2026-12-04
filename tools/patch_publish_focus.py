"""发布页卡「加载中」：开 tab 后先做窗口前置 + CDP 焦点模拟（Emulation.setFocusEmulationEnabled），
就绪后再断开。这是 sucai-filler 里 minimized_antifreeze 的做法。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """    const tab = await chrome.tabs.create({url, active: true});
    tabId = tab.id;
    await waitForTab(tabId, 45000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 4000));
    // 就绪检查：轮询 30 秒，逐帧看有没有标题输入框 / 上传图片图位"""

new = """    const tab = await chrome.tabs.create({url, active: true});
    tabId = tab.id;
    await waitForTab(tabId, 45000).catch(() => {});
    // 后台标签会被降频，SPA 会一直停在「加载中」：窗口前置 + CDP 焦点模拟（sucai-filler 的做法）
    let focusHeld = false;
    try {
      await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
      await chrome.tabs.update(tabId, {active: true, autoDiscardable: false}).catch(() => {});
      await chrome.debugger.attach({tabId}, "1.3");
      focusHeld = true;
      await chrome.debugger.sendCommand({tabId}, "Page.enable").catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Emulation.setFocusEmulationEnabled",
        {enabled: true}).catch(() => {});
      record("窗口前置与焦点模拟", true, "已 bringToFront + setFocusEmulationEnabled");
    } catch (error) {
      record("窗口前置与焦点模拟", false, String(error.message || error).slice(0, 90));
    }
    await new Promise((resolve) => setTimeout(resolve, 2500));
    // 就绪检查：轮询 30 秒，逐帧看有没有标题输入框 / 上传图片图位"""

assert old in text, "锚点没找到"
text = text.replace(old, new, 1)

# 就绪后释放焦点模拟（继续填表时保持前置即可）
old2 = """    progress("表单就绪", ready.ok, ready.ok"""
new2 = """    if (focusHeld) {
      await chrome.debugger.sendCommand({tabId}, "Emulation.setFocusEmulationEnabled",
        {enabled: false}).catch(() => {});
      await chrome.debugger.detach({tabId}).catch(() => {});
    }
    progress("表单就绪", ready.ok, ready.ok"""
assert old2 in text
text = text.replace(old2, new2, 1)

PATH.write_text(text, encoding="utf-8")
print("ok")
