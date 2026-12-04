"""加 skip_upload：第二段可重入——第一次只上传，审核通过后再跑一次只做「选中+确认上传」。"""

import pathlib

BG = pathlib.Path("product-page-extension/background.js")
text = BG.read_text(encoding="utf-8")
before = text

old = "    let injected = {ok: false};\n    for (let attempt = 0; attempt < 4 && !injected.ok; attempt += 1) {"
new = ("    let injected = {ok: false, skipped: Boolean(payload.skip_upload)};\n"
       "    for (let attempt = 0; !payload.skip_upload && attempt < 4 && !injected.ok; attempt += 1) {")
if old in text:
    text = text.replace(old, new, 1)
BG.write_text(text, encoding="utf-8")
print("bg changed:", before != text)

ENG = pathlib.Path("contentops/engine.py")
etext = ENG.read_text(encoding="utf-8")
ebefore = etext
etext = etext.replace(
    'def enqueue_attach_basic_video(connection, shop_id, product_id, video_path, task_id="", video_name=""):',
    'def enqueue_attach_basic_video(connection, shop_id, product_id, video_path, task_id="", video_name="",\n'
    '                               skip_upload=False):')
etext = etext.replace(
    '    if video_name:\n        payload["video_name"] = str(video_name)[:60]',
    '    if video_name:\n        payload["video_name"] = str(video_name)[:60]\n'
    '    if skip_upload:\n        payload["skip_upload"] = True')
ENG.write_text(etext, encoding="utf-8")
print("engine changed:", ebefore != etext)

API = pathlib.Path("contentops/api.py")
atext = API.read_text(encoding="utf-8")
abefore = atext
atext = atext.replace(
    '                video_name=str(payload.get("video_name") or ""))',
    '                video_name=str(payload.get("video_name") or ""),\n'
    '                skip_upload=bool(payload.get("skip_upload")))')
API.write_text(atext, encoding="utf-8")
print("api changed:", abefore != atext)

TOOL = pathlib.Path("tools/attach_video.py")
ttext = TOOL.read_text(encoding="utf-8")
tbefore = ttext
ttext = ttext.replace('    parser.add_argument("--wait", type=int, default=300)',
                      '    parser.add_argument("--skip-upload", dest="skip_upload", action="store_true",\n'
                      '                        help="不再上传，只做选中+确认上传（审核通过后用）")\n'
                      '    parser.add_argument("--wait", type=int, default=300)')
ttext = ttext.replace('"video_name": args.name, "upload_first": args.upload_first})',
                      '"video_name": args.name, "upload_first": args.upload_first,\n'
                      '                    "skip_upload": args.skip_upload})')
TOOL.write_text(ttext, encoding="utf-8")
print("tool changed:", tbefore != ttext)
