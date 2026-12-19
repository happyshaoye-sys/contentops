# -*- coding: utf-8 -*-
"""面料检查的回归用例：D:\\python\\python.exe tools\\test_copy_guard.py

用例都来自 2026-12-15 回放历史文案时的真实写法（该拦的、不该拦的各一批）。
改 contentops/copy_guard.py 之后必须跑一遍，全绿才能发布。
"""
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import copy_writer, scene_planner  # noqa: E402
from contentops.copy_guard import problems  # noqa: E402

FLEECE = "Basic House/百家好秋冬费尔岛风摇粒绒短外套女宽松加厚毛绒上衣"
FAKE_LAMB = "百家好仿羊羔绒毛短外套女复古上衣翻领宽松保暖仿麂皮毛一体夹克"
DRESS = "Basic House/百家好连衣裙女秋冬"
HOODIE = "百家好字母印花加绒卫衣女秋冬内搭圆领宽松遮肉显瘦正肩长袖上衣"
CARDIGAN = "BasicHouse/百家好慵懒风毛线衣女冬季立领拉链针织开衫百搭外套"

# (商品标题, 文案标题, 正文, 话题, 应当放行?)
CASES = [
    # —— 该拦：面料写错 / 漏「仿」——
    (FLEECE, "复古提花羊羔毛外套 冬日暖洋洋", "", [], False),
    (FLEECE, "冬日外套", "软糯厚实的羊羔毛质感", [], False),
    (FLEECE, "冬日外套", "", ["#羊羔毛外套"], False),
    (FAKE_LAMB, "秋冬松弛感拉满！这件羊羔毛夹克太绝了", "", [], False),
    (FAKE_LAMB, "复古夹克", "麂皮质感很高级", [], False),
    ("Basic House/百家好兔毛立领毛绒马甲女秋冬无袖保暖背心马夹外套", "秋冬松弛感皮草马甲", "", [], False),
    ("Basic House/百家好韩版圆领撞色针织开衫女长袖宽松显瘦气质毛衣", "软糯显瘦撞色扣羊毛开衫", "", [], False),
    ("Basic House/百家好轻薄羽绒马甲女短款", "轻盈保暖鹅绒马甲", "", [], False),
    ("Basic House/百家好高腰加绒弯刀裤女秋冬阔腿显瘦", "复古灯芯绒阔腿裤", "", [], False),
    (DRESS, "百搭羊毛连衣裙", "", [], False),
    (DRESS, "连衣裙", "这条百搭羊毛裙子很显瘦", [], False),
    ("Basic House/百家好仿真皮夹克女", "真皮夹克超显瘦", "", [], False),
    ("用户评价·100+", "秋冬羽绒服", "", [], False),
    ("BasicHouse/百家好莱赛尔立领派克棉服女冬宽松毛绒保暖棉衣外套", "冬日松弛感美学 羊羔毛工装风外套", "", [], False),
    # —— 该拦：品类不对（2026-12-19 素材大师按主图写成假发文案，面料词一个都没有）——
    ("Basic House/百家好90鹅绒羽绒服女冬季简约纯色宽松显瘦保暖外套",
     "法式微卷层次短发 减龄修颜利器",
     "慵懒又高级的微卷弧度，轻松修饰脸型线条。轻薄透气的自然刘海，头顶蓬松不扁塌，佩戴服帖无痕。",
     ["#法式卷发", "#蓬松短发", "#造型好物", "#气质发型"], False),
    ("Basic House/百家好90鹅绒羽绒服女冬季简约纯色宽松显瘦保暖外套",
     "随性法式微卷发 轻松拿捏氛围感", "告别繁琐卷发打理，自带微卷纹理与灵动层次感。", [], False),
    ("Basic House/百家好90鹅绒羽绒服女冬季简约纯色宽松显瘦保暖外套",
     "轻薄透气微卷发套 打造高颅顶轮廓", "立体剪裁贴合头型，佩戴舒适透气。", ["#假发推荐"], False),
    # 标题中性、只在正文里大谈头发，也算跑题（≥2 个头发属性词）
    ("Basic House/百家好90鹅绒羽绒服女冬季简约纯色宽松显瘦保暖外套",
     "冬日羽绒服", "轻薄透气的自然刘海，头顶蓬松不扁塌，发丝轻盈灵动。", [], False),
    ("Basic House/百家好简约通勤外套女", "通勤外套", "戴上美瞳、涂个口红，拍照更出片。", [], False),
    # —— 该放行 ——
    (FLEECE, "软乎乎像裹着云朵 冬日复古抓绒开衫", "", [], True),            # 摇粒绒属于抓绒
    (FAKE_LAMB, "这件仿羊羔毛夹克太绝了", "仿麂皮拼接很耐看", [], True),
    ("Basic House/百家好简约小羊提花毛衣女装圆领宽松套头针织衫上衣", "软糯小羊毛衣，点亮冬日", "", [], True),
    ("Basic House/百家好极简立领轻薄鹅绒马甲女短款排骨无袖保暖外套", "轻盈保暖羽绒马甲", "", [], True),
    ("Basic House/百家好天鹅绒连衣裙女", "天鹅绒连衣裙", "", [], True),
    ("用户评价·100+", "秋冬必备外套", "软糯好穿", [], True),                  # 没提面料
    # 搭配语境 / 说的是别的衣服
    (DRESS, "秋冬必备连衣裙", "配短款羽绒服再踩双短靴，日常出门配阔腿牛仔裤。", [], True),
    (HOODIE, "慵懒卫衣", "随便配一条黑色阔腿裤或牛仔裤，出门逛街", [], True),
    (HOODIE, "慵懒卫衣", "配一副黑框眼镜与直筒牛仔裤，秒变清冷", [], True),
    (HOODIE, "慵懒卫衣", "下半身随手套条牛仔裤就能利落出门", [], True),
    (HOODIE, "慵懒卫衣", "搭配针织裤、牛仔裤或半裙，都很好看", [], True),
    (HOODIE, "慵懒卫衣", "不管是搭复古西装裤还是休闲牛仔，都满满慵懒", [], True),
    (CARDIGAN, "慵懒开衫", "室内单穿或天冷套大衣羽绒服都不显臃肿", [], True),
    (CARDIGAN, "慵懒开衫", "摆脱厚重羽绒服的束缚，这件刚刚好", [], True),
    # 正文里两个以上头发属性词 → 也拦（宁可退到本地文案，也别把假发文案发出去）
    ("Basic House/百家好90鹅绒羽绒服女冬季简约纯色宽松显瘦保暖外套",
     "这件羽绒服很惊喜", "模特的微卷短发配这件刚刚好，上身很轻。", [], False),
    # 正文只提一句头发（一个属性词）→ 放行，不算跑题
    ("Basic House/百家好90鹅绒羽绒服女冬季简约纯色宽松显瘦保暖外套",
     "这件羽绒服很惊喜", "领口的刘海刚好露出来，上身很轻。", [], True),
]

WRITER_TITLES = [
    FLEECE, FAKE_LAMB, HOODIE, CARDIGAN,
    "BasicHouse/百家好巴恩风菱格翻领羽绒服短款轻薄保暖白鸭绒外套",
    "BasicHouse/百家好高腰加绒弯刀裤女秋冬阔腿显瘦遮肉垂感休闲裤",
    "BasicHouse/百家好亮片毛呢半身裙女A字中长裙百搭通勤优雅半裙",
    "百家好莱赛尔白色衬衫领短袖连衣裙女夏季收腰宽松2026新款衬衫裙",
    "BasicHouse/百家好兔毛立领毛绒马甲女秋冬无袖保暖背心马夹外套",
    "百家好高级感气质小香风套装女德绒长袖打底马甲半裙美拉德三件套",
    "BasicHouse/百家好复古仿麂皮短外套女秋冬保暖仿羊羔毛夹克上衣",
    "百家好棉服B1476H52382",
]


def main() -> int:
    bad = 0
    for product, title, body, topics, expect_ok in CASES:
        found = problems(product, title, body, topics)
        ok = not found
        if ok != expect_ok:
            bad += 1
        print(("✅" if ok == expect_ok else "❌"), "放行" if ok else "拦下", "|", title, "|", body[:24],
              "|", "；".join(found)[:80])
    print(f"\n{len(CASES) - bad}/{len(CASES)} 符合预期")
    # 本地文案生成器：自己写出来的文案必须过面料检查，标题 ≤ 20 字，同一商品三条标题不重复
    writer_bad = 0
    for product in WRITER_TITLES:
        variants = copy_writer.write(scene_planner.profile_from_title(product), [], 3, seed="test")
        titles = [variant["title"] for variant in variants]
        for variant in variants:
            found = problems(product, variant["title"], variant["body"], variant["topics"])
            if found or len(variant["title"]) > copy_writer.TITLE_LIMIT or "门襟与走线" in variant["body"]:
                writer_bad += 1
                print("❌ 文案生成", product[:30], "|", variant["title"], "|", "；".join(found))
        if len(set(titles)) < len(titles):
            writer_bad += 1
            print("❌ 标题重复", product[:30], titles)
        print("  ", product[13:40], "→", " / ".join(titles))
    print(f"文案生成：{len(WRITER_TITLES)} 个商品，{writer_bad} 处不合格")
    return 1 if bad or writer_bad else 0


if __name__ == "__main__":
    sys.exit(main())
