"""读 mp4 的时长/分辨率（解析 moov/mvhd + tkhd，不依赖 ffprobe）。"""

import io
import struct
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


def read_duration(path: Path):
    data = path.read_bytes()
    # 找 mvhd（moov 里）
    index = data.find(b"mvhd")
    if index < 0:
        return None
    version = data[index + 4]
    if version == 1:
        timescale, duration = struct.unpack(">IQ", data[index + 20:index + 32])
    else:
        timescale, duration = struct.unpack(">II", data[index + 12:index + 20])
    return (duration / timescale) if timescale else None


def read_size(path: Path):
    data = path.read_bytes()
    index = data.find(b"tkhd")
    if index < 0:
        return None
    version = data[index + 4]
    offset = index + (88 if version == 1 else 76)
    width, height = struct.unpack(">II", data[offset:offset + 8])
    return (width >> 16, height >> 16)


def main():
    for item in sys.argv[1:]:
        path = Path(item)
        if not path.is_file():
            print("缺失:", path)
            continue
        duration = read_duration(path)
        size = read_size(path)
        print(f"{path.name}｜{path.stat().st_size / 1048576:.1f} MB｜"
              f"时长 {duration:.2f}s" if duration else "时长未知", end="")
        print(f"｜{size[0]}x{size[1]}" if size else "")


if __name__ == "__main__":
    main()
