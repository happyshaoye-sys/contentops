import unittest

from contentops.opp_precision import evaluate


class PrecisionTests(unittest.TestCase):
    def check(self, trend, title, mode, ok, visual=None):
        result = evaluate(trend, title, visual)
        self.assertEqual(result["mode"], mode)
        self.assertEqual(result["ok"], ok, result)
        self.assertTrue(0 <= result["score"] <= 100)
        self.assertEqual(result["score"] >= 80, ok)
        self.assertIsInstance(result["evidence"], list)
        self.assertTrue(result["reason"])
        if ok:
            self.assertTrue(result["evidence"])
        return result

    def test_group_store_category_examples(self):
        trend = "中长款简约立领羽绒服"
        result = self.check(trend, "简约立领中长款连帽羽绒服白鸭绒加厚保暖外套", "category", True)
        self.assertIn("标题属性「立领」", result["evidence"])
        for title in [
            "90白鸭绒圆领短款羽绒服女宽松云朵泡芙防风保暖外套面包服",
            "针织拼接连帽中长款羽绒服宽松白鸭绒保暖外套",
            "中长款简约立领棉服", "中长款简约立领羽绒马甲", "中长款简约立领羽绒半身裙",
        ]:
            with self.subTest(title=title):
                self.check(trend, title, "category", False)

    def test_category_aliases_and_bare_category(self):
        for trend, title in [
            ("高领毛衣", "高领毛衣"), ("高领毛衫", "冬季高领针织开衫"),
            ("高领羊毛马甲", "羊毛高领马夹"), ("高领羊毛马甲", "高领羊毛背心"),
            ("翻边牛仔七分裤", "复古牛仔7分卷边裤"), ("大V领假两件针织衫", "深ｖ领假2件毛衣"),
            ("菱格翻领轻薄羽绒服", "菱格纹翻领轻薄羽绒外套"),
            ("低腰褶皱连衣裙", "法式低腰褶裥连衣裙"),
            ("羊绒长袖打底衫", "秋冬山羊绒长袖打底衫"),
        ]:
            with self.subTest(trend=trend, title=title):
                self.check(trend, title, "category", True)
        for trend in ["羽绒服", "针织衫", "牛仔裤", "皮裤", "毛衣", "长裤"]:
            self.check(trend, "秋冬新款" + trend, "category", False)

    def test_specific_attributes_do_not_match_by_substring(self):
        for trend, title in [
            ("高领羊毛马甲", "羊毛半高领背心"), ("高领毛衣", "高领圆领两穿毛衣"),
            ("高领羊毛马甲", "高领羊毛开衫"), ("羊绒长袖打底衫", "羊毛长袖打底衫"),
            ("羊绒长袖打底衫", "仿羊绒长袖打底衫"), ("羊绒长袖打底衫", "羊绒短袖打底衫"),
            ("长款羽绒服", "中长款羽绒服"), ("白色羽绒服", "白鸭绒黑色羽绒服"),
            ("大v领假两件针织衫", "V领假两件毛衣"), ("浅蓝直筒牛仔裤", "深蓝直筒牛仔裤"),
            ("正红平纹羊毛开衫", "酒红色平纹羊毛开衫"), ("无花果色针织衫", "粉色针织衫"),
            ("阔腿九分皮裤", "九分阔腿牛仔裤"), ("翻边牛仔七分裤", "翻边牛仔九分裤"),
            ("低腰褶皱连衣裙", "高腰褶皱连衣裙"), ("羊毛开衫", "羊毛套头毛衣"),
            ("糖果羽绒服", "短款轻薄羽绒服"), ("印花短款外套", "纯色短款外套"),
            ("菱格翻领轻薄羽绒服", "白鸭绒翻领菱格短款羽绒服女装保暖外套"),
        ]:
            with self.subTest(trend=trend, title=title):
                self.check(trend, title, "category", False,
                           {"features": ["高领", "长袖", "轻薄", "羊绒"], "colors": ["白色", "正红"]})

    def test_style_title_and_supporting_image(self):
        self.check("玩趣学院风", "学院风羊毛针织开衫", "style", True)
        self.check("时髦泡芙穿搭", "云朵泡芙防风保暖羽绒服", "style", True)
        self.check("抗冷空气穿搭", "保暖御寒连帽方格羽绒服灰色中长款加厚外套", "style", True)
        self.check("叠叠乐穿搭", "撞色假两件拼接连帽羽绒服", "style", True)
        for trend, title, feature in [
            ("玩趣学院风", "羊毛针织开衫", "格纹"),
            ("低能量极简风", "简约纯色长袖T恤", "低饱和"),
            ("幻彩格纹美学", "彩色长袖衬衫", "格纹"),
        ]:
            with self.subTest(trend=trend):
                self.check(trend, title, "style", False)
                result = self.check(trend, title, "style", True, {"features": [feature]})
                self.assertIn(f"主图「{feature}」", result["evidence"])

    def test_trend_name_objective_attributes_are_direct_evidence(self):
        """2026-12-30：趋势名明确写了客观特征，标题也写出同一特征时可直接命中。

        这些趋势原先未收录规则，要求完整风格名出现在标题里，导致 0 匹配。
        只接受材质/图案/结构/穿法，不用「风、美学、低饱和」等词外推；
        仍然要求标题有明确证据，命中分数 93，不低于 80。
        """
        for trend, title in [
            ("双排扣穿搭", "撞色双排扣仿羊羔毛短外套"),
            ("费尔岛风", "费尔岛提花针织开衫"),
            ("街头丹宁", "复古宽松牛仔夹克"),
            ("街头丹宁", "高腰直筒丹宁半身裙"),
            ("毛革拼接美学", "仿皮毛一体翻领外套"),
            ("纸片叠穿", "轻薄羽绒马甲叠穿背心"),
            ("轻量叠搭美学", "羊毛针织马甲叠穿"),
        ]:
            with self.subTest(trend=trend, title=title):
                result = self.check(trend, title, "style", True)
                self.assertEqual(result["score"], 93)
        for trend, title in [
            ("双排扣穿搭", "单排扣毛呢外套"),
            ("费尔岛风", "菱格提花针织开衫"),
            ("街头丹宁", "黑色阔腿休闲裤"),
            ("街头丹宁", "非牛仔休闲裤"),
            ("毛革拼接美学", "纯棉拼接卫衣"),
            ("纸片叠穿", "轻薄羽绒半身裙"),
            ("轻量叠搭美学", "宽松长袖T恤"),
            ("轻量叠搭美学", "非叠穿普通马甲"),
        ]:
            with self.subTest(trend=trend, title=title):
                self.check(trend, title, "style", False)

    def test_broad_terms_and_unverified_visuals_do_not_trigger_style(self):
        for trend in ["玩趣学院风", "低能量极简风", "软质通勤风", "高智英气风",
                      "上城西部风", "返潮复古", "抗冷空气穿搭", "未知美学", "", "167726401"]:
            for visual in [None, {}, {"colors": ["米白", "棕色"]}, {"styles": "学院风", "features": None}]:
                with self.subTest(trend=trend, visual=visual):
                    self.check(trend, "米白简约长袖T恤女秋冬内搭宽松打底衫上衣", "style", False, visual)
        self.check("玩趣学院风", "非学院风休闲毛衣", "style", False)
        self.check("玩趣学院风", "百褶裙", "style", False)
        self.check("玩趣学院风", "", "style", False, {"styles": ["学院风"]})
        self.check("玩趣学院风", "宽松白色短袖T恤", "style", False, {"styles": ["学院风"]})
        self.check("玩趣学院风", "针织开衫", "style", True, {"styles": ["学院风"]})
