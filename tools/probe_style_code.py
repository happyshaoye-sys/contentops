"""看款号映射（style_mappings）与目标商品的数据。"""

import io
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

PRODUCT = sys.argv[1] if len(sys.argv) > 1 else "1000006456772"


def main():
    with db.connect() as connection:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(style_mappings)")]
        print("style_mappings 列:", columns)
        rows = connection.execute("SELECT * FROM style_mappings LIMIT 8").fetchall()
        for row in rows:
            print("  ", tuple(row))
        print(f"\n商品 {PRODUCT} 的映射:")
        found = connection.execute(
            "SELECT * FROM style_mappings WHERE product_id=?", (PRODUCT,)).fetchall()
        if not found:
            print("  （没有）")
        for row in found:
            print("  ", tuple(row))
        print("\ntasks 里这个商品的款号线索:")
        for row in connection.execute(
                "SELECT id, module, title, notes FROM tasks WHERE product_id=?"
                " ORDER BY created_at DESC LIMIT 3", (PRODUCT,)):
            print("  ", row["id"], "|", str(row["title"])[:40], "|", str(row["notes"])[:60])


if __name__ == "__main__":
    main()
