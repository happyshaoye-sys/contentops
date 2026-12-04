"""校验 release 包内容 = 当前源码（逐个文件比对 sha256）+ 关键修复标记是否在包里。"""

import hashlib
import io
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

zips = sorted((ROOT / "release").glob("*.zip"))
if not zips:
    raise SystemExit("release 下没有 zip")
target = zips[-1]
print("校验包:", target.name, f"{target.stat().st_size / 1024 / 1024:.1f} MB")
archive = zipfile.ZipFile(target)
names = archive.namelist()
prefix = names[0].split("/")[0]
print("包内文件数:", len(names), "| 顶层目录:", prefix)


def sha(data):
    return hashlib.sha256(data).hexdigest()[:12]


checks = ["server.py", "workflow.py", "jimeng.py", "launcher.cmd", "启动中台.cmd",
          "contentops/auth.py", "contentops/bootstrap.py", "contentops/api.py",
          "web/js/login.js", "web/login.html", "tools/package_release.py",
          "tools/reset_admin.py", "tools/set_secret.py", "tools/fix_cmd_lineendings.py",
          "README-交付.md"]
print(f"\n{'文件':<30}{'包内':<15}{'磁盘':<15}状态")
mismatch = 0
for rel in checks:
    inner = f"{prefix}/{rel}"
    if inner not in names:
        print(f"{rel:<30}{'缺失':<15}{'-':<15}❌")
        mismatch += 1
        continue
    a = sha(archive.read(inner))
    disk = ROOT / rel
    b = sha(disk.read_bytes()) if disk.is_file() else "-"
    ok = a == b
    mismatch += 0 if ok else 1
    print(f"{rel:<30}{a:<15}{b:<15}{'✅' if ok else '❌ 不一致'}")

launcher = archive.read(f"{prefix}/launcher.cmd").decode("utf-8", "replace")
print("\n关键修复是否在包里：")
for label, marker in (("mkdir data", 'mkdir "%ROOT%data"'),
                      ("依赖预检含 imageio_ffmpeg", "imageio_ffmpeg"),
                      ("自动装依赖提问", "Install them now?"),
                      ("失败打印 err.log", "last 15 lines"),
                      ("cmd 原生启动", 'start "" /b')):
    print(f"  {label:<24}{'✅' if marker in launcher else '❌'}")

wrapper = archive.read(f"{prefix}/启动中台.cmd")
print(f"  {'启动中台.cmd 是 wrapper':<24}"
      f"{'✅' if b'launcher.cmd' in wrapper and len(wrapper) < 400 else '❌'}"
      f" | CRLF={b'\\r\\n' in wrapper} | 行数={wrapper.count(b'\\n')}")

api_src = archive.read(f"{prefix}/contentops/api.py").decode("utf-8", "replace")
print(f"  {'登录密码 trim':<24}"
      f"{'✅' if chr(34) + 'password' + chr(34) in api_src and '.strip()' in api_src else '?'}")
server_src = archive.read(f"{prefix}/server.py").decode("utf-8", "replace")
print(f"  {'扩展回环放行':<24}"
      f"{'✅' if 'X-Forwarded-For' in server_src else '❌'}")
boot_src = archive.read(f"{prefix}/contentops/bootstrap.py").decode("utf-8", "replace")
print(f"  {'bootstrap 建懒表':<24}{'✅' if 'videos.ensure_tables' in boot_src else '❌'}")

print(f"\n结论：{'包 = 当前源码（全部一致）' if mismatch == 0 else f'{mismatch} 个文件与磁盘不一致'}")
