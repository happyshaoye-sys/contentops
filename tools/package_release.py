"""打包交付给第三方（私有化部署）：生成一个干净的 zip + 交付说明。

用法：
  python tools/package_release.py                    # 默认不带 docs/ 和我们的商品清单
  python tools/package_release.py --with-docs        # 把 docs/ 也打进去（内部说明，谨慎外发）
  python tools/package_release.py --with-catalog     # 带 products.csv（款号映射种子）
  python tools/package_release.py --out D:\\交付       # 指定输出目录

**永不打进 zip 的东西**：`data/`（里面有 token、密钥、客户图和数据库）、`.git/`、
`__pycache__`、任何 `*.zip`、`tools/_*.py`（临时脚本）、`docs/`（默认排除，里面有内部踩坑记录）。
"""

from __future__ import annotations

import argparse
import shutil
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "contentops" / "const.py"

ALWAYS = ["server.py", "requirements.txt", "workflow.py", "jimeng.py", "operations.py",
          "launcher.cmd", "启动中台.cmd", "启动浏览器.cmd", "README.md"]
DIRECTORIES = ["contentops", "web", "product-page-extension", "tools"]
SKIP_DIRS = {"__pycache__", ".git", "data", "release", "_shots"}
SKIP_SUFFIX = {".pyc", ".pyo", ".log", ".db", ".sqlite3", ".zip", ".7z", ".rar", ".mp4"}
SKIP_NAMES = {"enc_src.txt", "server.lock", "jobs.sqlite3", "contentops.db"}
# 即梦 CLI（35MB）默认打进去；不需要即梦出图时用 --no-jimeng 排除
JIMENG_DIR = "tools/jimeng-canvas"

README = """# 内容运营中台 · 交付说明（V{version}）

## 这是什么

一套跑在**你自己的 Windows 机器**上的内容运营中台：浏览器扩展负责在淘宝/千牛/光合页面上操作，
中台负责排队、记账、生成、发布与看板。**数据、密钥、成片全部留在你这台机器上**。

## 一、安装（约 5 分钟）

1. 装 Python 3.11+（安装时勾选 Add to PATH）。
2. 解压本包到任意目录（路径别带空格也行，但**不要放在网盘同步目录**里）。
3. 在这个目录打开 PowerShell，装依赖：
   ```powershell
   pip install -r requirements.txt
   ```
4. 启动中台：
   ```powershell
   启动中台.cmd
   ```
   首次启动会自动生成登录账号，**初始密码写在 `data/首次登录.txt`**。

## 二、第一次登录

1. 浏览器打开 <http://127.0.0.1:18765/>
2. 用户名 `admin`，密码取 `data/首次登录.txt`
3. 登录后点左下角 **「改密码」** 换成你自己的密码，然后删掉 `data/首次登录.txt`

> 忘记密码：在服务器上运行 `python tools/reset_admin.py 新密码`

## 三、装浏览器扩展

1. Chrome 打开 `chrome://extensions`，开启右上角「开发者模式」
2. 「加载已解压的扩展程序」→ 选择本包的 `product-page-extension` 目录
3. 点扩展图标打开侧栏，确认「中台地址」是 `http://127.0.0.1:18765`、心跳显示在线
4. 首次使用前在侧栏点一次「读平台 token」（买家秀出图要用）

## 四、配密钥（只能在命令行写，网页不显示明文）

```powershell
python tools/set_secret.py buyershow_token=你的素材大师token
python tools/set_secret.py gemini_api_key=你的模型key gemini_text_model=gemini-flash-lite-latest
python tools/set_secret.py --list      # 只看配置了没有
```

即梦出图还要装即梦 CLI（`tools/jimeng-canvas/`，随包提供）并在「系统设置 → 即梦」里完成授权。

## 五、安全须知（重要）

- 中台**只监听 127.0.0.1**，默认只有本机能访问；要放给局域网时务必放到 HTTPS 反向代理后面，
  并设置环境变量 `CONTENTOPS_HOSTS=你的域名`、`CONTENTOPS_HTTPS=1`。
- 登录闸门：未登录访问任何页面都会跳登录页，未登录调接口一律 401。
  例外只有两个：登录页本身，以及**本机脚本**（`tools/*.py`，用 `data/api.key` 直连）。
- 凭证类设置（素材大师 token、模型 key）**接口永远不回明文**，网页只显示「已配置」。
- `data/` 目录等于你的全部家当（数据库、成片、token），**备份它就等于备份全部**。

## 六、日常入口

| 想做什么 | 去哪 |
| --- | --- |
| 看今天出了多少、发了多少 | 总览看板 |
| 出买家秀图 | 买家秀 → 新建批次 |
| 查每条链路进度 | 内容任务（成片 / 光合 / 搜推 / 主图视频 / 商机发现） |
| 视频成片任务（老链路） | 视频成片任务 |
| 自检环境是否健康 | `python tools/selfcheck.py` |

打包时间：{stamp}　｜　包里不含 `data/`，所以**第一次启动是干净的**
"""


def version():
    text = VERSION_FILE.read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("EXTENSION_MIN_VERSION"):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return "unknown"


def should_skip(path: Path, with_jimeng: bool = True) -> bool:
    if any(part in SKIP_DIRS for part in path.parts):
        return True
    if not with_jimeng and JIMENG_DIR in path.as_posix():
        return True
    if path.suffix.lower() in SKIP_SUFFIX:
        return True
    if path.name in SKIP_NAMES:
        return True
    if path.name.startswith("_") and path.suffix == ".py":
        return True
    return False


def collect(with_docs: bool, with_catalog: bool, with_jimeng: bool = True):
    files = []
    for name in ALWAYS:
        path = ROOT / name
        if path.is_file() and not should_skip(path, with_jimeng):
            files.append(path)
    for name in DIRECTORIES:
        base = ROOT / name
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if path.is_file() and not should_skip(path, with_jimeng):
                files.append(path)
    if with_docs and (ROOT / "docs").is_dir():
        files.extend(p for p in (ROOT / "docs").rglob("*") if p.is_file())
    if with_catalog and (ROOT / "products.csv").is_file():
        files.append(ROOT / "products.csv")
    return files


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "release"))
    parser.add_argument("--with-docs", action="store_true")
    parser.add_argument("--with-catalog", action="store_true")
    parser.add_argument("--no-jimeng", action="store_true", help="不打即梦 CLI（省 35MB，但即梦出图不可用）")
    parser.add_argument("--name", default="")
    args = parser.parse_args()

    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    tag = args.name or f"内容运营中台-{version()}-{stamp}"
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{tag}.zip"

    files = collect(args.with_docs, args.with_catalog, not args.no_jimeng)
    readme = README.format(version=version(), stamp=datetime.now().strftime("%Y-%m-%d %H:%M"))
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        archive.writestr(f"{tag}/README-交付.md", readme)
        for path in files:
            archive.write(path, f"{tag}/{path.relative_to(ROOT).as_posix()}")

    size = target.stat().st_size / 1024 / 1024
    print(f"已生成：{target}（{size:.1f} MB，{len(files)} 个文件）")
    print("不含：data/、.git/、__pycache__、*.zip"
          + ("、docs/" if not args.with_docs else "")
          + ("、products.csv" if not args.with_catalog else "")
          + ("、即梦 CLI" if args.no_jimeng else "、即梦 CLI（含）"))
    print("对方解压后：pip install -r requirements.txt → 启动中台.cmd → 用 data/首次登录.txt 里的密码登录")


if __name__ == "__main__":
    main()
