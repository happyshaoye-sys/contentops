import io
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

import workflow
from contentops import buyershow, generation_reference
from tests.test_buyershow import make_connection


DARK = (118, 99, 73)
LIGHT = (185, 167, 137)
ITEM = "100000000001"
BAD_ITEM = "100000000002"
SHOP = "test_shop"


def garment(color=DARK, *, banner=False, model=False, back=False):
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


def closeup():
    image = Image.new("RGB", (400, 500), LIGHT)
    ImageDraw.Draw(image).ellipse((-430, -190, 315, 740), fill=DARK)
    return image


def with_price_tag(image):
    """模拟 12-26 起的新促销版式：白底横条 + 左下红色价签。"""
    out = image.copy()
    draw = ImageDraw.Draw(out)
    draw.rectangle((0, 420, 399, 499), fill=(245, 245, 245))
    draw.rectangle((8, 440, 160, 495), fill=(185, 32, 35))
    return out


class ReferenceSelectionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(workflow, "DATA", self.root))
        self.enterContext(patch.object(workflow, "CATALOG", self.root / "missing.csv"))

    def save_materials(self, product, mains, details=()):
        images = {}
        urls = []
        for i, image in enumerate([*mains, *details]):
            url = f"https://img.alicdn.com/imgextra/photo-{i}.jpg"
            urls.append(url)
            output = io.BytesIO()
            image.save(output, "JPEG", quality=93)
            images[url] = output.getvalue()
        with patch.object(workflow, "read_request", side_effect=lambda url, **kwargs: images[url]):
            counts = workflow.save_browser_materials({
                "shop_id": SHOP, "product_id": product,
                "page_url": f"https://detail.tmall.com/item.htm?id={product}",
                "main_images": urls[:len(mains)], "detail_images": urls[len(mains):],
            })
        return counts, urls

    def test_full_scan_keeps_clean_front_of_cover_color(self):
        blank = Image.new("RGB", (400, 500), "white")
        dark = garment()
        mains = [blank, garment(banner=True), garment(LIGHT), garment(LIGHT, back=True),
                 closeup(), closeup().transpose(Image.Transpose.FLIP_LEFT_RIGHT),
                 Image.new("RGB", (400, 500), (225, 225, 225)), dark]
        counts, urls = self.save_materials(ITEM, mains, [garment((88, 125, 153))])
        self.assertEqual({key: counts[key] for key in ("main_count", "detail_count")},
                         {"main_count": 8, "detail_count": 1})
        self.assertEqual(len(workflow.load_browser_materials(ITEM, SHOP)["images"]), 6)
        self.assertEqual(buyershow.resolve_main_image(ITEM, SHOP), urls[7])

    def test_use_early_complete_front_and_prefer_it_over_matching_back(self):
        _, urls = self.save_materials(ITEM, [garment(), garment(back=True), closeup()])
        self.assertEqual(buyershow.resolve_main_image(ITEM, SHOP), urls[0])

    def test_prefer_the_earlier_front_even_when_the_back_is_slightly_more_textured(self):
        """2026-12-22 运营：「参考图选错了，选成裤子的背面了」（商品 1101759629364）。

        真实情形：白底正面在第 5 张、白底背面在第 6 张，背面多了个贴袋 + 松紧腰头，
        中心纹理只高出 11%（3.093 → 3.443）。旧口径按纹理取大 → 选中背面 →
        出图把后袋画到正面。现在同档里主图顺序优先，细节要高出 ≥1.5 倍才越位。
        """
        front = garment()
        back = garment(back=True)
        draw = ImageDraw.Draw(back)       # 后袋：中心区域的高频纹理（随机噪点，中值滤波压不掉）
        seed = 12345
        for x in range(150, 210):         # 60×60：纹理只比正面高 ~18%（1.397 → 1.649），够不上 1.5 倍
            for y in range(240, 300):
                seed = (seed * 1103515245 + 12345) % (1 << 31)
                shade = 20 + seed % 120
                draw.point((x, y), fill=(shade, shade, shade + 3))
        _, urls = self.save_materials(ITEM, [front, back, closeup()])
        images = workflow.load_browser_materials(ITEM, SHOP)["images"]
        details = [generation_reference._candidate(path, (0, 0)).center_detail for path in images[:2]]
        self.assertGreater(details[1], details[0], "测试前提：背面中心纹理确实更高")
        self.assertLess(details[1] / details[0], generation_reference.DETAIL_MARGIN,
                        "测试前提：差距在 1.5 倍以内，靠顺序决定")
        pair = generation_reference.choose_pair(images)
        self.assertEqual(pair["a"]["index"], 1)
        self.assertEqual(buyershow.resolve_main_image(ITEM, SHOP), urls[0])

    def test_a_much_sharper_later_image_can_still_beat_order(self):
        """细节真的高出一大截（≥1.5 倍）时，靠后的图仍然可以越过靠前的。"""
        sharp = generation_reference.Candidate((1, 1, 1), False, False, 6.0)
        soft = generation_reference.Candidate((1, 1, 1), False, False, 3.0)
        near = generation_reference.Candidate((1, 1, 1), False, False, 3.4)
        self.assertEqual(generation_reference._pick_front([("f", 1, soft), ("b", 2, near)])[0], "f")
        self.assertEqual(generation_reference._pick_front([("f", 1, soft), ("s", 2, sharp)])[0], "s")
        self.assertEqual(generation_reference._pick_front([("f", 1, soft)])[0], "f")
        self.assertIsNone(generation_reference._pick_front([]))

    def test_use_model_photo_when_it_shows_the_garment(self):
        _, urls = self.save_materials(ITEM, [closeup(), garment(model=True)])
        self.assertEqual(buyershow.resolve_main_image(ITEM, SHOP), urls[1])

    def test_fallback_selects_complete_pale_garment_without_changing_normal_choice(self):
        pale = garment((255, 255, 255), back=True)
        cropped = pale.crop((100, 147, 335, 340))
        blank = Image.new("RGB", (400, 500), (246, 246, 246))
        _, urls = self.save_materials(ITEM, [blank, cropped, pale])
        self.assertEqual(buyershow.resolve_main_image(ITEM, SHOP), urls[2])
        _, urls = self.save_materials(BAD_ITEM, [pale, garment()])
        self.assertEqual(buyershow.resolve_main_image(BAD_ITEM, SHOP), urls[1])

    def test_reject_unusable_reference_for_only_one_item(self):
        self.save_materials(BAD_ITEM, [closeup()])
        _, urls = self.save_materials(ITEM, [garment()])
        with closing(make_connection()) as connection:
            self.enterContext(patch.object(buyershow, "_origin_token", return_value=("https://test", "test")))
            self.enterContext(patch.object(buyershow.db, "log"))
            collect = self.enterContext(patch.object(buyershow, "_enqueue_collect_once"))
            upload = self.enterContext(patch.object(buyershow.client, "upload_image", return_value="uploads/test"))
            run = buyershow.create_run(connection, SHOP, [{"product_id": BAD_ITEM}, {"product_id": ITEM}], count=1)
            posts = {row["product_id"]: row for row in connection.execute(
                "SELECT product_id, status, error FROM buyershow_posts WHERE run_id=?", (run["run_id"],))}
        upload.assert_called_once_with("https://test", "test", urls[0])
        collect.assert_not_called()
        self.assertEqual(posts[BAD_ITEM]["status"], "failed")
        self.assertIn(buyershow.UNUSABLE_REFERENCE_HINT, posts[BAD_ITEM]["error"])
        self.assertEqual(posts[ITEM]["status"], "new")

    def test_reuse_only_model_photo_as_person_reference(self):
        """只有一张同色模特图时（960249452950 / 1085449063485），B 用同一张，别退回生成的中模。"""
        _, urls = self.save_materials(ITEM, [garment(model=True), closeup()])
        materials = workflow.load_browser_materials(ITEM, SHOP, all_main_images=True)
        pair = generation_reference.choose_pair(materials["images"])
        self.assertEqual(pair["a"]["index"], 1)
        self.assertEqual(pair["b"]["index"], 1)
        self.assertEqual(pair["b"]["digest"], pair["a"]["digest"])
        self.assertIn("人物沿用同一张", pair["b"]["reason"])

    def test_reject_corrupt_and_cropped_images(self):
        corrupted = self.root / "invalid.jpg"
        corrupted.write_bytes(b"invalid")
        detail = self.root / "cropped.jpg"
        closeup().save(detail)
        self.assertIsNone(generation_reference.choose([corrupted, detail]))

    def test_new_white_promo_bar_is_not_used_as_model_reference(self):
        """2026-12-29：12-26 起的新促销条（白底 + 红价签）旧检测漏掉了，B 会把价签抄进成图。"""
        clean = garment()
        promo_model = with_price_tag(garment(model=True))
        self.assertFalse(generation_reference._has_price_tag(clean))
        self.assertTrue(generation_reference._has_price_tag(promo_model))
        self.save_materials(ITEM, [clean, promo_model])
        materials = workflow.load_browser_materials(ITEM, SHOP, all_main_images=True)
        pair = generation_reference.choose_pair(materials["images"])
        self.assertEqual(pair["a"]["index"], 1)
        self.assertIsNone(pair["b"], "带新促销价的模特图不能再当 B；宁可走生成人设")

    def test_output_that_is_the_reference_itself_is_flagged(self):
        """2026-12-29：1078050608644-p3-4 与参考图 B 的 MAE 只有 7.75；正常生成图是 84–100。"""
        same = self.root / "reference.jpg"
        different = self.root / "generated.jpg"
        garment().save(same)
        garment(LIGHT).save(different)
        self.assertLessEqual(buyershow._reference_similarity(same, [same]),
                             buyershow.REFERENCE_COPY_MAE)
        self.assertGreater(buyershow._reference_similarity(different, [same]),
                           buyershow.REFERENCE_COPY_MAE)


class MotifBackCopyTest(unittest.TestCase):
    def test_front_pattern_copied_to_back_is_detected_by_reference_match(self):
        """2026-12-30：背身图把参考图正面图案复制到后背时，同源特征内点会明显升高。"""
        import numpy as np

        rng = np.random.default_rng(7)
        noise = rng.integers(0, 255, (900, 900, 3), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            reference = folder / "reference.png"
            copied = folder / "copied.png"
            plain = folder / "plain.png"
            Image.fromarray(noise).convert("RGB").save(reference)
            source = Image.open(reference).convert("RGB")
            source = source.rotate(7, expand=True, resample=Image.Resampling.BICUBIC,
                                   fillcolor=(230, 230, 230)).resize((990, 990))
            canvas = Image.new("RGB", (1350, 1350), (240, 240, 240))
            canvas.paste(source, (50, 50))
            canvas.save(copied)
            Image.new("RGB", (1350, 1350), (200, 180, 160)).save(plain)
            high = generation_reference.motif_inliers(copied, reference)
            low = generation_reference.motif_inliers(plain, reference)
            self.assertEqual(generation_reference.MOTIF_BACK_INLIERS, 25)
            self.assertGreaterEqual(high, generation_reference.MOTIF_BACK_INLIERS)
            self.assertLessEqual(low, 10)
            self.assertGreater(high, low * 4)
