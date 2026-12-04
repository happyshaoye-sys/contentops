"""打印探针回执里的 frames（每个 iframe 的上传入口与 file input）。"""

import json
import sqlite3


def main():
    connection = sqlite3.connect("data/jobs.sqlite3")
    connection.row_factory = sqlite3.Row
    row = connection.execute(
        "SELECT * FROM rpa_queue WHERE action='probe_links' ORDER BY updated_at DESC LIMIT 1").fetchone()
    result = json.loads(row["result"] or "{}")
    facts = result.get("facts") or {}
    frames = facts.get("frames") or []
    print("frames:", len(frames))
    for frame in frames:
        print(f"== frame {frame.get('frameId')} {frame.get('title')!r}")
        print("   url:", frame.get("url"))
        for node in frame.get("hits") or []:
            print(f"   hit [{node['x']},{node['y']}] {node['tag']} type={node['type']!r} accept={node['accept']!r} text={node['text']!r} {node['cls']}")
        for node in frame.get("files") or []:
            print(f"   file accept={node['accept']!r} multiple={node['multiple']} visible={node['visible']}")
        print("   body:", str(frame.get("body"))[:400])


if __name__ == "__main__":
    main()
