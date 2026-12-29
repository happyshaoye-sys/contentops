"""2026-12-29 运营：Look 和场景光线/机位是两套独立池子 → 出现「阴天漫射光 + 卡片机闪光灯直闪硬光夜街颗粒」。
这里锁住兼容检查：Look 的强场景假设不成立时要跳过它。"""

import unittest

from contentops import buyershow


class LookSceneConflictTest(unittest.TestCase):
    def test_night_flash_look_requires_night_light(self):
        look = "卡片机闪光灯直闪，硬光，夜街颗粒"
        self.assertFalse(buyershow.look_fits_scene(look, "soft overcast diffuse light"))
        self.assertFalse(buyershow.look_fits_scene(look, "warm late-afternoon sunlight"))
        self.assertTrue(buyershow.look_fits_scene(look, "neon night light"))
        self.assertTrue(buyershow.look_fits_scene(look, "blue-hour twilight on a winter evening"))

    def test_sunny_look_requires_sun(self):
        look = "iPhone XR 后置广角，边缘轻微畸变，阳光高光微溢，韩系街拍"
        self.assertFalse(buyershow.look_fits_scene(look, "soft overcast diffuse light"))
        self.assertFalse(buyershow.look_fits_scene(look, "even vanity mirror light"))
        self.assertTrue(buyershow.look_fits_scene(look, "warm late-afternoon sunlight"))
        self.assertTrue(buyershow.look_fits_scene(look, "golden hour side light"))

    def test_overcast_look_requires_overcast(self):
        look = "阴天手机直出，低对比，冷淡调"
        self.assertFalse(buyershow.look_fits_scene(look, "warm indoor tungsten light"))
        self.assertFalse(buyershow.look_fits_scene(look, "warm late-afternoon sunlight"))
        self.assertTrue(buyershow.look_fits_scene(look, "soft overcast diffuse light"))
        self.assertTrue(buyershow.look_fits_scene(look, "flat grey light of a rainy day"))

    def test_indoor_lamp_look_requires_indoor_light(self):
        look = "iPhone 11 前置室内灯下，肤色偏粉，细节真实不磨皮，韩系学生风"
        self.assertFalse(buyershow.look_fits_scene(look, "soft overcast diffuse light"))
        self.assertTrue(buyershow.look_fits_scene(look, "warm indoor tungsten light"))
        self.assertTrue(buyershow.look_fits_scene(look, "cool white fluorescent indoor light"))

    def test_selfie_look_not_with_behind_camera(self):
        look = "iPhone XR 前置自拍，肤色冷白，轻微噪点，韩系清透滤镜"
        self.assertFalse(buyershow.look_fits_scene(look, "", "three-quarter view from behind"))
        self.assertFalse(buyershow.look_fits_scene(look, "", "over-the-shoulder angle"))
        self.assertTrue(buyershow.look_fits_scene(look, "", "full-body eye-level shot"))

    def test_ultra_wide_look_not_with_long_lens_camera(self):
        look = "手机 0.5 倍超广角，画面轻微变形，街头随手拍"
        self.assertFalse(buyershow.look_fits_scene(look, "", "long-lens shot with compressed background"))
        self.assertTrue(buyershow.look_fits_scene(look, "", "full-body eye-level shot"))

    def test_unknown_light_never_blocks(self):
        self.assertTrue(buyershow.look_fits_scene("卡片机闪光灯直闪，硬光，夜街颗粒", ""))
        self.assertTrue(buyershow.look_fits_scene("阴天手机直出，低对比，冷淡调", "some brand-new light name"))


if __name__ == "__main__":
    unittest.main()
