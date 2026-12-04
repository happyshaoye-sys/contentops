"""单测：内容中心文案生成（标题/正文/话题/关联商品 + 校验）。

用法：D:\\python\\python.exe tools/test_copywriting.py
"""

import sys

sys.path.insert(0, ".")

from contentops import copywriting

PRODUCTS = [
    "Basic House/百家好撞色假两件拼接连帽羽绒服宽松白鸭绒保暖外套",
    "百家好90白鸭绒连帽羽绒服女轻薄排骨款简约百搭冬季显瘦保暖外套",
    "Basic House/百家好复古高腰阔腿牛仔裤女装简约宽松显瘦百搭长裤",
    "百家好羊毛双面呢大衣女秋冬高级感宽松短款通勤外套",
]
problems = []


def check(ok, name, extra=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {name}{(' · ' + str(extra)) if extra else ''}")
    if not ok:
        problems.append(name)


for title in PRODUCTS:
    info = copywriting.parse_product(title)
    result = copywriting.compose(title, form="image", position="guangguang", linked=["1090506359491"])
    print(f"\n[{title[:24]}…]")
    print(f"  解析：品类={info['category']} 材质={info['materials']} 版型={info['fits']} "
          f"细节={info['details']} 风格={info['styles']} 场景={info['scenes']}")
    print(f"  标题：{result['title']}（{len(result['title'])} 字）")
    print(f"  话题：{result['tags']}")
    print(f"  正文：{result['caption'].replace(chr(10), ' / ')[:160]}")
    check(0 < len(result["title"]) <= 15, "标题 ≤15 字", f"{len(result['title'])} 字")
    check(0 < len(result["caption"]) <= 1000, "正文 ≤1000 字", f"{len(result['caption'])} 字")
    head = result["caption"].split("\n")[0]
    check(len(head) <= 15, "正文首句 ≤15 字（图文无独立标题）", f"{len(head)} 字")
    check(3 <= len(result["tags"]) <= 5, "话题 3–5 个", f"{len(result['tags'])} 个")
    check(len(result["product_ids"]) == 1, "关联商品 1 个", result["product_ids"])
    check(not copywriting.validate(result["caption"], result["tags"], result["product_ids"]),
          "生成结果通过校验",
          copywriting.validate(result["caption"], result["tags"], result["product_ids"]))
    check("Basic House" not in result["caption"] and "百家好" not in result["caption"],
          "正文不带品牌前缀")

# 校验能拦住问题
check(copywriting.validate("", [], []), "空正文被判问题")
check(any("1000" in item for item in copywriting.validate("字" * 1001, ["a"], ["1"])),
      "超长正文被判问题")
check(any("标签" in item for item in copywriting.validate("正文", [], ["1"])),
      "无标签被判问题")
check(any("关联商品" in item for item in copywriting.validate("正文", ["a"], [])),
      "无关联商品被判问题")
check(any("首句" in item for item in copywriting.validate("这是一句明显超过十五个字的正文首句内容用来测试", ["a"], ["1"])),
      "图文首句过长被判问题")

# 视频形式：不再校验首句标题
video = copywriting.compose(PRODUCTS[0], form="video", linked=["1"])
check(not any("首句" in item for item in
              copywriting.validate(video["caption"], video["tags"], video["product_ids"], form="video")),
      "视频形式不校验首句长度")
check("图文种草" in copywriting.make_topics(PRODUCTS[0], form="image"), "图文话题带形式词")
check("图文种草" not in copywriting.make_topics(PRODUCTS[0], form="video"), "视频话题不带图文词")

print()
print("全部通过" if not problems else f"有 {len(problems)} 项不通过：{' / '.join(problems)}")
