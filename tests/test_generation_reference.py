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
