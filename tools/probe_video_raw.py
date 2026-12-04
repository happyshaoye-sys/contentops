"""生一条测试视频，并把 CLI 的完整回执打出来（定位产物字段）。"""

import io
import json
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import jimeng_image as ji  # noqa: E402
from contentops.jimeng_image import _cli  # noqa: E402

REF = sys.argv[1] if len(sys.argv) > 1 else "d27bf428-99e5-4708-8bcf-6d79704af816"
PROMPT = "模特轻轻转身，衣料自然摆动，镜头缓慢推近，生活化自然光"


def main():
    project = ji.project_id()
    args = ["node", "create", "video", "--project-id", project, "--mode", "m2v",
            "--model", "seedance_2.5", "--ratio", "3:4", "--resolution", "720p",
            "--duration", "5", "--count", "1", "--title", "视频测试",
            "--prompt", PROMPT, "--ref", f"res:{REF}",
            "--run", "--wait", "--timeout", "600s", "--yes"]
    data = _cli(*args, timeout=720)
    print(json.dumps(data, ensure_ascii=False)[:3000])


if __name__ == "__main__":
    main()
