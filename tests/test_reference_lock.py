"""参考图锁定与人物模式（任务书 §2 / §3）。"""

import json
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contentops import buyershow, generation_reference, jimeng_image  # noqa: E402

DARK = (118, 99, 73)
LIGHT = (185, 167, 137)
PRODUCT = "1068905091417"


def garment(color=DARK, *, banner=False, model=False, back=False):
    """和 tests/test_generation_reference.py 同一个夹具画法。"""
    image = Image.new("RGB", (400, 500), (246, 246, 246))
    draw = ImageDraw.Draw(image)
    if model:
        draw.ellipse((173, 35, 227, 116), fill=(190, 135, 108))
        draw.rectangle((182, 103, 218, 135), fill=(190, 135, 108))
        draw.rectangle((151, 278, 249, 500), fill=(28, 30, 35))
        shoulders, cuffs, hem = 125, 262, 315
        left, right = 95, 305
    else:
        shoulders, cuffs, hem = 115, 365, 345
        left, right = 55, 345
    draw.polygon([(left, cuffs), (left + 45, shoulders + 40), (162, shoulders),
                  (238, shoulders), (right - 45, shoulders + 40), (right, cuffs),
                  (right - 28, cuffs + 10), (255, hem - 25), (255, hem),
                  (145, hem), (145, hem - 25), (left + 28, cuffs + 10)], fill=color)
    if not back:
        for y in range(shoulders + 35, hem - 20, 39):
            draw.ellipse((196, y, 209, y + 13), fill=(35, 30, 28))
    if banner:
        draw.rectangle((0, 436, 399, 499), fill=(120, 10, 20))
        draw.rectangle((0, 385, 77, 436), fill=(150, 15, 22))
    return image


def busy_model_photo():
    """街景背景 + 半身模特（人物贴边）：完整商品规则会拒，人像规则应该认。"""
    image = Image.new("RGB", (400, 500), (214, 208, 198))
    draw = ImageDraw.Draw(image)
    for y in range(0, 500, 25):                     # 背景做杂（浅色街景），模拟真实场景
        draw.rectangle((0, y, 400, y + 12), fill=(226, 220, 210))
        draw.rectangle((y * 3 % 400, y, y * 3 % 400 + 60, y + 25), fill=(196, 188, 176))
    draw.ellipse((160, 30, 240, 130), fill=(212, 160, 130))      # 脸
    draw.rectangle((120, 120, 280, 500), fill=DARK)              # 同色马甲，贴到底边
    return image


class TempCase(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def save(self, name, image):
        path = self.root / name
        image.save(path, "JPEG", quality=93)
        return str(path)


class PortraitFallbackTest(TempCase):
    def test_model_photo_rejected_by_product_rule_is_used_as_b(self):
        paths = [self.save("flat.jpg", garment()), self.save("street.jpg", busy_model_photo())]
        self.assertIsNone(generation_reference._candidate(paths[1], (0, 0)))
        pair = generation_reference.choose_pair(paths)
        self.assertEqual(pair["a"]["index"], 1)
        self.assertIsNotNone(pair["b"], "贴边的模特上身图应该被按人像认成 B")
        self.assertEqual(pair["b"]["index"], 2)
        self.assertIn("模特上身图", pair["b"]["reason"])

    def test_promo_bar_is_cropped_before_b_is_used(self):
        # 2026-12-19：带促销条的模特图不是弃用，而是**裁掉底部条幅**再用（1085102977848 的 #2
        # 带着「双12狂欢节 279.9」，当成 B 传进去 → 成图把促销条也画出来了）
        paths = [self.save("flat.jpg", garment()), self.save("promo.jpg", garment(model=True, banner=True))]
        pair = generation_reference.choose_pair(paths)
        self.assertIsNotNone(pair["b"], "裁掉促销条后仍然要能当 B")
        self.assertGreater(pair["b"]["crop_top"], 0)
        self.assertNotEqual(pair["b"]["path"], pair["b"]["source_path"])
        self.assertIn("已裁掉", pair["b"]["reason"])
        with Image.open(pair["b"]["path"]) as cropped:
            self.assertLess(cropped.height, 500)          # 裁掉底部 14% 的条幅
            # 2026-12-19 修：crop_top 是保留比例，裁完必须留下大半张图（原来算成 1-crop_top，
            # 只剩顶部 15% 的横条 → 1101705636250 整批出图完全不对）
            self.assertGreater(cropped.height, 400)
            self.assertGreater(cropped.width, 380)
            bottom = [cropped.getpixel((x, cropped.height - 1)) for x in range(0, cropped.width, 8)]
            red = [pixel for pixel in bottom
                   if pixel[0] > 90 and pixel[0] - pixel[2] > 60 and pixel[1] < 60]
            self.assertLess(len(red) / len(bottom), 0.5, "裁完底部不该还是促销条")


class ChoosePairTest(TempCase):
    def test_a_and_b_are_locked_with_position_digest_and_reason(self):
        paths = [self.save("white.jpg", Image.new("RGB", (400, 500), "white")),
                 self.save("banner.jpg", garment(banner=True)),
                 self.save("front.jpg", garment()),
                 self.save("model.jpg", garment(model=True)),
                 self.save("light.jpg", garment(LIGHT))]
        pair = generation_reference.choose_pair(paths)
        self.assertEqual((pair["a"]["role"], pair["a"]["index"], pair["a"]["model"]),
                         ("A", 3, False))
        self.assertEqual((pair["b"]["role"], pair["b"]["index"], pair["b"]["model"]), ("B", 4, True))
        self.assertTrue(pair["a"]["digest"].startswith("sha256:"))
        self.assertEqual(len(pair["a"]["color"]), 3)
        self.assertIn("正面完整", pair["a"]["reason"])
        self.assertIn("模特图", pair["b"]["reason"])
        self.assertEqual(pair["candidates"], 4)
        # 备选里不会再出现 A / B
        self.assertNotIn(3, [entry["index"] for entry in pair["alternates"]])

    def test_b_is_none_without_any_model_photo(self):
        paths = [self.save("front.jpg", garment()), self.save("back.jpg", garment(back=True))]
        pair = generation_reference.choose_pair(paths)
        self.assertIsNotNone(pair["a"])
        self.assertIsNone(pair["b"])

    def test_choose_returns_the_same_a_as_before(self):
        paths = [self.save("front.jpg", garment()), self.save("light.jpg", garment(LIGHT))]
        pair = generation_reference.choose_pair(paths)
        self.assertEqual(str(generation_reference.choose(paths)), pair["a"]["path"])


def make_connection():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS rpa_queue (
            rpa_id TEXT PRIMARY KEY, task_id TEXT, shop_id TEXT, action TEXT, payload TEXT,
            status TEXT, claimed_by TEXT, claimed_at TEXT, result TEXT,
            created_at TEXT, updated_at TEXT);
    """)
    buyershow.ensure_tables(connection)
    return connection


class LockReferenceTest(TempCase):
    def setUp(self):
        super().setUp()
        self.connection = make_connection()
        self.connection.execute(
            "INSERT INTO buyershow_items(run_id, product_id, input_oss_key, scenes, product_meta, copies,"
            " image_provided, updated_at) VALUES ('bs-1', ?, 'k', '[]', '{}', '[]', 0, '')", (PRODUCT,))
        self.paths = [self.save("front.jpg", garment()), self.save("model.jpg", garment(model=True))]
        # load_browser_materials 的形状：images 是本地已下载主图，browser_references 是 本地→原始 URL
        self.materials = {
            "images": [Path(path) for path in self.paths],
            "browser_references": {str(path): f"https://img.alicdn.com/{Path(path).name}"
                                   for path in self.paths},
        }

    def test_lock_saves_a_b_and_reuses_it(self):
        with patch("workflow.load_browser_materials", return_value=self.materials):
            locked = buyershow.lock_reference(self.connection, "bs-1", PRODUCT, "shop")
        self.assertEqual(locked["a"]["index"], 1)
        self.assertEqual(locked["b"]["index"], 2)
        self.assertEqual(locked["a"]["local"], self.paths[0])
        self.assertTrue(locked["a"]["url"].startswith("https://img.alicdn.com/"))
        self.assertEqual(locked["scope"], "主图最多 10 张")
        with patch("workflow.load_browser_materials", side_effect=AssertionError("不该重选")):
            again = buyershow.lock_reference(self.connection, "bs-1", PRODUCT, "shop")
        self.assertEqual(again["a"]["digest"], locked["a"]["digest"])

    def test_old_batch_without_reference_keeps_working(self):
        item = self.connection.execute(
            "SELECT * FROM buyershow_items WHERE run_id='bs-1' AND product_id=?", (PRODUCT,)).fetchone()
        self.assertEqual(buyershow._item_reference(item), {})

    def test_no_materials_returns_none_instead_of_raising(self):
        with patch("workflow.load_browser_materials", return_value={}):
            self.assertIsNone(buyershow.lock_reference(self.connection, "bs-1", PRODUCT, "shop"))


class PersonaTest(unittest.TestCase):
    def setUp(self):
        self.connection = make_connection()

    def tearDown(self):
        self.connection.close()

    def test_persona_is_stable_and_follows_weights(self):
        counts = {"cn": 0, "eu": 0}
        for index in range(1, 201):
            first = buyershow.persona_of(self.connection, "bs-1", PRODUCT, index)
            self.assertEqual(first, buyershow.persona_of(self.connection, "bs-1", PRODUCT, index))
            counts[first] += 1
        self.assertGreater(counts["cn"], counts["eu"])
        self.assertGreater(counts["eu"], 30)          # 30% 权重下 eu 也要分到
        buyershow.db.set_setting(self.connection, "buyershow_persona_style", "eu:100")
        self.assertEqual({buyershow.persona_of(self.connection, "bs-1", PRODUCT, index)
                          for index in range(1, 11)}, {"eu"})

    def test_reference_mode_defaults_to_dual(self):
        # 2026-12-19 运营定调：双参考是常态（白底图 A 锁商品 + 模特图 B 锁人物），
        # 单传模特图会把商品画改（1085102977848），旧的 model 值一律按 dual 处理
        self.assertEqual(buyershow.reference_mode(self.connection), "dual")
        buyershow.db.set_setting(self.connection, "buyershow_reference_mode", "model")
        self.assertEqual(buyershow.reference_mode(self.connection), "dual")
        buyershow.db.set_setting(self.connection, "buyershow_reference_mode", "product")
        self.assertEqual(buyershow.reference_mode(self.connection), "product")
        buyershow.db.set_setting(self.connection, "buyershow_reference_mode", "乱写")
        self.assertEqual(buyershow.reference_mode(self.connection), "dual")


class DualReferenceCliTest(unittest.TestCase):
    def test_two_refs_are_passed_in_order(self):
        captured = {}

        def fake_cli(*arguments, **kwargs):
            captured["arguments"] = list(arguments)
            return {"submission": {"state": "succeeded",
                                   "resources": [{"resourceId": "out-1"}], "submitId": "s"},
                    "quote": {"maxCredits": 1}}

        with patch.object(jimeng_image, "_cli", fake_cli):
            jimeng_image.generate("prompt", "res-A", count=1, project="proj", refs=["res-A", "res-B"])
        arguments = captured["arguments"]
        refs = [arguments[i + 1] for i, item in enumerate(arguments) if item == "--ref"]
        self.assertEqual(refs, ["res:res-A", "res:res-B"])
        self.assertEqual(arguments[arguments.index("--mode") + 1], "i2i")

    def test_single_ref_and_text_only_are_unchanged(self):
        captured = []

        def fake_cli(*arguments, **kwargs):
            captured.append(list(arguments))
            return {"submission": {"state": "succeeded",
                                   "resources": [{"resourceId": "out-1"}], "submitId": "s"},
                    "quote": {"maxCredits": 1}}

        with patch.object(jimeng_image, "_cli", fake_cli):
            jimeng_image.generate("p", "res-A", count=1, project="proj")
            jimeng_image.generate("p", "", count=1, project="proj")
        self.assertEqual(captured[0].count("--ref"), 1)
        self.assertEqual(captured[1].count("--ref"), 0)
        self.assertEqual(captured[1][captured[1].index("--mode") + 1], "t2i")


class PersonaPromptTest(unittest.TestCase):
    def build(self, **kwargs):
        return buyershow.build_prompt(
            "run-x", PRODUCT, 1, "model",
            {"en": "A street under soft overcast light, a young Chinese woman in her twenties with a slim "
                   "build, shoulder-length hair and a calm vibe walks forward. A 50mm lens captures the coat."},
            "", features_en="wool coat", features_zh="羊毛外套", wardrobe="", **kwargs)

    def test_european_persona(self):
        prompt = self.build(persona="eu")
        self.assertIn("年轻欧美女性", prompt)
        self.assertIn("European woman", prompt)
        self.assertNotIn("年轻中国女性", prompt)

    def test_person_from_reference_b_clears_fixed_woman(self):
        prompt = self.build(person_from_reference=True)
        self.assertNotIn("年轻中国女性", prompt)
        self.assertNotIn("young Chinese woman", prompt)
        self.assertNotIn("shoulder-length hair", prompt)
        self.assertIn("参考图 B", prompt)
        self.assertIn("walks forward", prompt)          # 动作和机位留着

    def test_dual_reference_spells_out_roles(self):
        prompt = self.build(person_from_reference=True, dual_reference=True)
        self.assertIn("参考图 A 是商品图（白底图或实拍图）", prompt)
        self.assertIn("只**用于锁定商品", prompt)
        self.assertIn("参考图 B 是模特图", prompt)
        self.assertIn("Reference A (product shot) defines the GARMENT ONLY", prompt)
        self.assertIn("Reference B (model shot) defines the PERSON ONLY", prompt)
        # 双参考时不能同时说「不沿用参考图的人物」，也不能把角色段落写两遍
        self.assertNotIn("不沿用参考图的人物", prompt)
        self.assertEqual(prompt.count("Reference A (product shot)"), 1)
        # 场景/风格/镜头/动作由文字决定
        self.assertIn("场景、光线、机位、动作和整体风格全部按下面这段文字执行", prompt)
        # 商品结构不能改（毛绒不要画成毛呢、无袖不能加袖子）
        self.assertIn("不要改材质", prompt)
        self.assertIn("无袖不能加袖子", prompt)

    def test_face_matte_rule_and_reference_b_caveat(self):
        """2026-12-21 面部油光：哑光要求中英都要有；双参考还要写明别照搬参考图 B 的油光。"""
        plain = self.build()
        self.assertIn(buyershow.SKIN_MATTE_ZH, plain)
        self.assertIn(buyershow.SKIN_MATTE_EN, plain)
        self.assertIn("额头、鼻梁、鼻头和颧骨、下巴", plain)
        self.assertNotIn("脸上的油光不要照搬", plain)      # 没有参考图 B 时不该出现
        self.assertIn("不要塑料油光肤质", plain)            # 老那句留着做同向加强
        dual = self.build(person_from_reference=True, dual_reference=True)
        self.assertIn(buyershow.SKIN_REF_ZH, dual)
        self.assertIn(buyershow.SKIN_REF_EN, dual)

    def test_unseen_surfaces_continue_in_same_colour(self):
        """2026-12-21 后背凭空多一块深灰拼块：参考图没拍到的部位要按同色延续。"""
        prompt = self.build()
        self.assertIn("参考图没拍到的部位（背面、侧面、里侧）", prompt)
        self.assertIn("不要自己加拼色块、横向拼接、轭部、条纹或口袋", prompt)
        self.assertIn("撞色只出现在参考图已有的部位和位置", prompt)
        self.assertIn("no invented colour-block panels, yokes, stripes, patterns", prompt)


if __name__ == "__main__":
    unittest.main()
