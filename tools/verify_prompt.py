"""出图 prompt 的组成断言：模特款 / 静物款各自「必须包含哪几块」，少一块就红。

为什么要有它：2026-12-08 那次改 prompt 是整段替换，模特款的 9 条质感词（`Look: …`）就这么没了，
814 篇受影响、直到 2026-12-15 用户问起才发现。**改 prompt 必须能被机械检查**，不能靠眼睛看。

跑法（普通终端，别加管道）：
    D:\\python\\python.exe tools\\verify_prompt.py
"""
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import buyershow, scene_planner  # noqa: E402
from contentops.jimeng_image import PROMPT_LIMIT as LIMIT  # noqa: E402

SCENE = {"en": "Beside a bedroom window under soft overcast daylight, a Chinese woman with "
               "long hair and an easygoing vibe stretches her arms. A over-the-shoulder "
               "angle captures the knit sweater she is wearing.",
         "zh": "窗边，模特伸懒腰，过肩视角。"}
STYLE_EXTRA = "胶片颗粒感，柔光"

# 2026-12-23：模特款质感词从 6 条扩到 18 条（buyershow.MODEL_LOOKS），静物款还是 9 条，
# 这里合起来当断言池（原来只列了静物那 9 条，模特款抽到新词就判不出来了）。
LOOKS_PRODUCT = ("手机随手拍，轻微噪点，不是棚拍", "胶片质感，颗粒感明显，轻微漏光",
                 "生活抓拍，抓拍感强，允许轻微手抖", "干净的数码直出，锐度高，色彩克制",
                 "前置摄像头自拍的轻微广角畸变", "旧手机拍的，肤色略暖，暗部有噪点",
                 "长焦压缩感，主体边缘干净", "对焦略浅，前景轻微失焦", "高快门定格，布料褶皱清晰")
LOOKS = tuple(dict.fromkeys((*buyershow.MODEL_LOOKS, *LOOKS_PRODUCT)))

# 通用块：两个款式都必须有
COMMON = [
    # 2026-12-30 运营：背身机位保留（丰富姿势）
    ("场景句原文在里面（背身机位保留）", SCENE["en"]),
    ("英文否定句", "Not a studio render, no text overlay, no watermark."),
    ("中文否定清单（去文字/水印/促销贴纸）", "画面中不要出现任何文字、字母、品牌字样"),
    # 2026-12-15 加：商品锁定段（颜色/图案位置/版型/细节与参考图一致）
    ("商品锁定段（中文）", "商品锁定：衣服必须就是参考图里这一件"),
    ("商品锁定段（英文）", "The garment must be exactly the reference item"),
]
# 只有模特款必须有的块（12-08 之后新增的中文摄影说明）
MODEL_ONLY = [
    ("参考图只还原商品、不沿用人物/背景/灯光",
     "参考图只用于还原商品的版型、颜色、面料和工艺，不沿用参考图的人物、背景或灯光"),
    ("用场景里已有的光源打光", "用场景里已有的光源照亮人物和衣服"),
    ("避免摄影棚式正面补光", "避免摄影棚式的正面补光"),
    ("场景：后缀", "\n\n场景："),
    # 2026-12-21 面部油光：正面写哑光 + 具体部位，中英都要有
    ("面部哑光（中文）", "脸部是哑光干爽的妆面，像扑了散粉"),
    ("面部哑光（英文）", "Matte, dry skin on the face: no oily shine"),
]
# 只有静物款必须有的块
PRODUCT_ONLY = [
    ("静物款说明", "只拍商品本身，不出人，静物摆放"),
    ("只拍商品本身的英文句", "Realistic casual snapshot of this exact product."),
]

results = []


def check(ok, label, detail=""):
    results.append((bool(ok), label, detail))
    print(f"  {'✅' if ok else '❌'} {label}{f'｜{detail}' if detail and not ok else ''}")


for style in ("model", "product"):
    print(f"\n=========== style={style} ===========")
    prompt = buyershow.build_prompt("bs-verify", "1097022831204", 1, style, SCENE, STYLE_EXTRA)
    for label, needle in COMMON:
        check(needle in prompt, label)
    for label, needle in (MODEL_ONLY if style == "model" else PRODUCT_ONLY):
        check(needle in prompt, label, f"prompt 里找不到「{needle[:24]}」")
    # 质感词：两个款式都要有（改动前就是两个款式都有）
    hit = [look for look in LOOKS if look in prompt]
    check(len(hit) == 1, "质感词 Look: <9 条之一>（改动前的基线）",
          "prompt 里一条质感词都没有 —— 这就是 12-08 那次删掉的东西")
    check("Look: " in prompt, "Look: 前缀存在")
    # style_extra 必须追加在最后
    check(prompt.rstrip().endswith(STYLE_EXTRA), "style_extra 追加在结尾")
    # 不给 style_extra 时不能多出一个空行
    plain = buyershow.build_prompt("bs-verify", "1097022831204", 1, style, SCENE, "")
    check(not plain.endswith("\n"), "style_extra 为空时结尾没有多余换行")

print("\n=========== 商品特征写进锁定段 ===========")
for style in ("model", "product"):
    locked = buyershow.build_prompt("bs-verify", "1097022831204", 1, style, SCENE, STYLE_EXTRA,
                                    features_en="waist-defining cut hooded down jacket",
                                    features_zh="收腰连帽羽绒服")
    check("（收腰连帽羽绒服）" in locked, f"{style}：中文特征在锁定段里")
    check("(waist-defining cut hooded down jacket)" in locked, f"{style}：英文特征在锁定段里")
    check(locked.rstrip().endswith(STYLE_EXTRA), f"{style}：带特征时 style_extra 仍在结尾")
    check(len(locked) < LIMIT, f"{style}：总长 < {LIMIT}（prompt 上限，超了会被截尾）", f"{len(locked)} 字")
    if style == "model":
        check(locked.index("商品锁定") < locked.index("\n\n场景："), "model：锁定段在「场景：」之前")

print("\n=========== 穿搭约束（2026-12-17：毛衣外面被套大衣+围巾、撞色）===========")
top = buyershow.build_prompt("bs-verify", "1097022831204", 1, "model", SCENE, STYLE_EXTRA,
                             features_en="blue sweater", features_zh="圆领毛衣",
                             wardrobe=buyershow.wardrobe_rule("百家好简约圆领毛衣女"))
check("这件就是最外层" in top and "no coat, jacket" in top, "非外套：要求商品是最外层、不加外套围巾")
check(top.index("穿搭：") < top.index("\n\n场景："), "穿搭段在「场景：」之前")
check(top.rstrip().endswith(STYLE_EXTRA), "加了穿搭段 style_extra 仍在结尾")
check(len(top) < LIMIT, f"加了穿搭段总长 < {LIMIT}", f"{len(top)} 字")
outer = buyershow.wardrobe_rule("复古仿羊羔毛大翻领短外套女")
check("不要再叠穿另一件外套" in outer, "外套：不许再叠一件外套")
check(not buyershow.allows_outerwear("百家好简约高领毛衣女装") and buyershow.allows_outerwear("针织开衫"),
      "外套判定：毛衣不是外套、开衫算外套")

print("\n=========== 面部油光（2026-12-21：双参考要写明别照搬参考图 B 的油光）===========")
dual = buyershow.build_prompt("bs-verify", "1097022831204", 1, "model", SCENE, STYLE_EXTRA,
                              features_en="blue sweater", features_zh="圆领毛衣",
                              wardrobe=buyershow.wardrobe_rule("百家好简约圆领毛衣女"),
                              person_from_reference=True, dual_reference=True)
check("参考图 B 只借脸型、发型、体型和年龄" in dual, "双参考：写明参考图 B 只管人物")
check("脸上的油光不要照搬" in dual, "双参考：写明别照搬参考图 B 的油光")
check("Reference B is not a skin reference" in dual, "双参考：英文也写了别照搬皮肤质感")
check("不要塑料油光肤质" in dual, "老那句「不要塑料油光肤质」放回来做同向加强")
check("no plastic or oily skin" in dual, "英文的同向加强也在")
check("参考图没拍到的部位（背面、侧面、里侧）" in dual, "参考图没拍到的部位按同色延续（防后背凭空多一块）")
single = buyershow.build_prompt("bs-verify", "1097022831204", 1, "model", SCENE, STYLE_EXTRA)
check("脸上的油光不要照搬" not in single, "没有参考图 B 时不出「别照搬油光」这句")
check("脸部是哑光干爽的妆面" in single, "没有参考图 B 时仍然要求哑光")
# 英文那半和中文那段是同一件事：整条超过 PROMPT_LIMIT 时会先丢英文锁定段（_fit_prompt 的降级），
# 所以英文断言放在不至于超长的「单参考」这条上；中文那段任何情况下都不丢（下面有专门一节查）。
single_locked = buyershow.build_prompt("bs-verify", "1097022831204", 1, "model", SCENE, STYLE_EXTRA,
                                      features_en="blue sweater", features_zh="圆领毛衣",
                                      wardrobe=buyershow.wardrobe_rule("百家好简约圆领毛衣女"),
                                      person_from_reference=True)
check("no invented colour-block panels, yokes, stripes, patterns" in single_locked,
      "英文的没拍到部位规则也在（单参考不超长时）")
# 双参考是现在的主流写法：2026-12-21 之前 12-21 那批 12 篇全是 2097~2167 字，
# 被 prompt[:2000] 砍掉整段中文否定清单；上限提到 2600（现在是 3000）之后这里改成真判失败。
check(len(dual) < LIMIT, f"双参考 + 穿搭 + 油光 + 未见部位规则总长 < {LIMIT}", f"{len(dual)} 字")

print("\n=========== 下装（2026-12-21：裤/裙要全身入镜，不能沿用上衣的领口袖口）===========")
PANTS = "百家好通勤宽松版型毛呢阔腿裤女"
pants = buyershow.build_prompt("bs-verify", "1099915903971", 1, "model", SCENE, "",
                               features_en="office-ready relaxed fit trousers",
                               features_zh="通勤宽松版型长裤",
                               wardrobe=buyershow.wardrobe_rule(PANTS), product_title=PANTS)
check("必须全身入镜" in pants, "下装：明确要求全身入镜（腰头到裤脚完整可见）")
check("下装必须就是参考图里这一条" in pants, "下装：锁定段换成腰头/裤长/裤腿/裤脚")
check("领口/门襟/纽扣/袖口/下摆" not in pants, "下装：不再出现上衣那套部位清单")
check("over-the-shoulder" not in pants, "下装：老场景里的过肩/半身机位被换成全身")
check(buyershow.WARDROBE_BOTTOM_ZH in pants, "下装：穿搭段是「上衣不盖住腰头」那套")
check(len(pants) < LIMIT, f"下装：总长 < {LIMIT}", f"{len(pants)} 字")
tops = buyershow.build_prompt("bs-verify", "1097022831204", 1, "model", SCENE, STYLE_EXTRA,
                              features_en="blue sweater", features_zh="圆领毛衣",
                              wardrobe=buyershow.wardrobe_rule("百家好简约圆领毛衣女"))
check("必须全身入镜" not in tops, "上衣：不受下装规则影响")
check("领口/门襟/纽扣/袖口/下摆" in tops, "上衣：锁定段还是老的那套")

print("\n=========== 套头款没有门襟（2026-12-22 领口被加了扣子）===========")
# 这条场景带着老批次落库的「领口与门襟特写」，用来看机位名有没有被换掉
PLACKET_SCENE = {"en": "On the stone path under gentle twilight light, a Chinese woman crouches to tie "
                       "a shoelace. A close-up of the collar and placket captures the knit sweater.",
                 "zh": "领口与门襟特写"}
SWEATER = "Basic House/百家好冬季撞色针织宽松版型圆领毛衣"
sweater = buyershow.build_prompt("bs-verify", "1099703819912", 1, "model", PLACKET_SCENE, "",
                                 features_en="color-blocked crew neck sweater",
                                 features_zh="撞色圆领毛衣",
                                 wardrobe=buyershow.wardrobe_rule(SWEATER), product_title=SWEATER)
# 2026-12-22 运营纠正：一致性约束不能删（删了「门襟/纽扣」就等于放过参考图上真有的扣子），
# 防「私自加」只能是条件句「参考图有的一颗不少，没有的才不许加」。
check("领口/门襟/纽扣/袖口/下摆" in sweater, "套头款：一致性约束原样保留（有扣子的参考图照旧被约束）")
check(buyershow.NO_EXTRA_PARTS_ZH in sweater, "套头款：加条件式防加件（有的照原样、没有才不许加）")
check("参考图上没有的门襟、纽扣、拉链、口袋、刺绣也不要自己加" in sweater,
      "防加件的否定半句点名口袋/拉链/刺绣（牛仔裤大腿被加过工装口袋）")
check("套头款不加门襟、纽扣、拉链" in sweater, "套头款：括号里点明套头款不加门襟/纽扣/拉链")
check(buyershow.NO_EXTRA_PARTS_EN.strip() in sweater, "套头款：英文条件句也在（不超长时不丢）")
check(buyershow.PULLOVER_FRONT_ZH in sweater, "套头款：明确写「前身是一整片、不是开衫」")
check("胸前正中没有竖向开口" in sweater, "套头款：明确禁止胸前竖向开口")
check("胸前不要出现门襟、纽扣、扣眼或拉链" in sweater, "套头款：直接禁止加门襟/纽扣/扣眼/拉链")
check("collar and placket" not in sweater, "套头款：机位不排「领口与门襟特写」")
check("shoulder line" in sweater, "套头款：换成「领口与肩线特写」")
check("也不要自己补图案、提花、印花、刺绣或 logo" in sweater, "看不见的部位连图案/提花也不许补")
check(len(sweater) <= LIMIT, f"套头款：总长 ≤ {LIMIT}", f"{len(sweater)} 字")
cardigan = buyershow.build_prompt("bs-verify", "1104034788322", 1, "model", PLACKET_SCENE, "",
                                  features_en="jacquard knit cardigan", features_zh="提花针织开衫",
                                  wardrobe=buyershow.wardrobe_rule("百家好提花针织宽松版型针织开衫"),
                                  product_title="百家好提花针织宽松版型针织开衫")
check("领口/门襟/纽扣/袖口/下摆" in cardigan, "开衫：有门襟，锁定段照旧")
check("collar and placket" in cardigan, "开衫：机位照旧（有门襟不需要换）")
check(buyershow.NO_EXTRA_PARTS_ZH in cardigan, "开衫：条件式防加件也加上（不冲突）")
check(buyershow.PULLOVER_FRONT_ZH not in cardigan, "开衫：不误加「套头款不是开衫」约束")

print("\n=========== prompt 长度预算：超长先丢重复的英文块，中文块一个字不删 ===========")
heavy = buyershow.build_prompt(
    "bs-verify", "1099703819912", 1, "model", SCENE, STYLE_EXTRA,
    features_en="quilted winter vest", features_zh="加厚羽绒马甲",
    wardrobe=buyershow.wardrobe_rule("2024冬季加厚羽绒马甲女"), vest=True,
    product_title="2024冬季加厚羽绒马甲女", dual_reference=True, person_from_reference=True)
check(len(heavy) <= LIMIT, f"羽绒马甲 + 双参考 + 穿搭：总长 ≤ {LIMIT}", f"{len(heavy)} 字")
for label, needle in (
        ("商品锁定（中文）", "商品锁定：衣服必须就是参考图"),
        ("防加件（中文）", buyershow.NO_EXTRA_PARTS_ZH),
        ("否定清单（中文）", "画面中不要出现任何文字"),
        ("场景附加词", STYLE_EXTRA)):
    check(needle in heavy, f"超长降级后仍保留{label}")
check("Not a studio render" in heavy, "超长降级后仍保留 Not a studio render")

print("\n=========== 图案款允许背身、背面必须素面（2026-12-30）===========")
MOTIF = "Basic House/百家好韩系小羊提花针织开衫女宽松显瘦百搭毛衣外套"
MOTIF_SCENE = {"en": "In front of a wardrobe mirror under soft overcast daylight from the window, "
                     "the same model as reference image B turns toward the window. A "
                     "over-the-shoulder angle captures the knit cardigan she is wearing.",
               "zh": "衣柜前的镜子，过肩视角。"}
motif_prompt = buyershow.build_prompt(
    "bs-verify", "1104034788322", 5, "model", MOTIF_SCENE, "",
    features_en="sheep jacquard knit cardigan", features_zh="小羊提花针织开衫",
    wardrobe=buyershow.wardrobe_rule(MOTIF), product_title=MOTIF,
    dual_reference=True, person_from_reference=True)
check(buyershow.ONLY_FRONT_PLAIN_ZH in motif_prompt,
      "图案款：明写「可以背对镜头，但正面印花不得出现在后背」")
check("over-the-shoulder" in motif_prompt, "图案款：过肩背身机位保留")
check("wardrobe mirror" in motif_prompt, "图案款：镜子地点保留（背身姿势可用）")
check("人物可以正面、侧面或背对镜头" in motif_prompt, "图案款：明确允许背对镜头")
check("参考图没拍到的背面不要凭空加图案" in motif_prompt, "图案款：锁定段里的未见部位规则仍在")
check(len(motif_prompt) <= LIMIT, f"图案款：总长 ≤ {LIMIT}（中文块一个字不删）", f"{len(motif_prompt)} 字")
plain_prompt = buyershow.build_prompt(
    "bs-verify", "1097022831204", 1, "model", MOTIF_SCENE, "",
    features_en="blue sweater", features_zh="圆领毛衣",
    wardrobe=buyershow.wardrobe_rule("百家好简约圆领针织毛衣女"),
    product_title="百家好简约圆领针织毛衣女")
# 2026-12-29：标题没图案词的款也按可能带图案保护（1097360813803 简约圆领毛衣正面有雏菊+字母）
check(buyershow.ONLY_FRONT_PLAIN_ZH in plain_prompt, "无图案词款：也加「背面素面」这句")
check("over-the-shoulder angle" in plain_prompt, "无图案词款：背身机位保留")
check("人物可以正面、侧面或背对镜头" in plain_prompt, "无图案词款：也明确允许背对镜头")

print("\n=========== 2026-12-30 五类运营反馈 ===========")
ZIP_TITLE = "Basic House/百家好拉链夹克女短款口袋休闲百搭巨好看美式外套"
zip_prompt = buyershow.build_prompt(
    "bs-verify", "1074431724205", 1, "model", SCENE, "",
    features_en="jacket with zip front", features_zh="短款拉链夹克",
    wardrobe=buyershow.wardrobe_rule(ZIP_TITLE), product_title=ZIP_TITLE)
check(buyershow.ZIP_LOCK_ZH in zip_prompt, "拉链款：拉链必须按参考图闭合、直线")
check("不要额外加第二个拉链头" in zip_prompt, "拉链款：禁止第二个拉链头")
check(buyershow.ZIP_LOCK_ZH not in sweater, "无拉链款：不误加拉链约束")

CROPPED_TITLE = "Basic House/百家好通勤高腰阔腿裤女装宽松多口袋工装风休闲短裤"
cropped_prompt = buyershow.build_prompt(
    "bs-verify", "1093144440517", 1, "model", SCENE, "",
    features_en="office-ready relaxed fit trousers with patch pockets",
    features_zh="通勤宽松版型长裤",
    wardrobe=buyershow.wardrobe_rule(CROPPED_TITLE), product_title=CROPPED_TITLE)
check("通勤宽松版型长裤" not in cropped_prompt, "裤长：画像里的「长裤」不进入锁定段")
check("通勤宽松版型裤装" in cropped_prompt, "裤长：改成中性「裤装」")
check(buyershow.BOTTOM_LENGTH_LOCK_ZH in cropped_prompt, "裤长：以参考图裤脚位置为准")

KNIT_VEST = "Basic House/百家好复古高领针织马甲女日常无袖开衫纽扣背心上衣"
knit_vest_prompt = buyershow.build_prompt(
    "bs-verify", "1109149513371", 2, "model", SCENE, "",
    features_en="retro knit turtleneck vest, sleeveless", features_zh="复古针织高领马甲",
    wardrobe=buyershow.wardrobe_rule(KNIT_VEST),
    vest=buyershow.winter_vest(KNIT_VEST), product_title=KNIT_VEST)
check("穿搭：马甲穿在最外层" in knit_vest_prompt, "针织马甲：走马甲叠穿规则")
check("里面搭一件无图案的中性色长袖内搭" in knit_vest_prompt, "针织马甲：必须有长袖内搭")
check(not any("搭在手臂" in row[0] for row in scene_planner.ACTIONS_MODEL),
      "动作池：不再安排「把外套搭在手臂上」")

print("\n=========== 空场景 ===========")
try:
    buyershow.build_prompt("bs-verify", "1097022831204", 1, "model", {}, "")
    check(False, "空场景必须抛「场景为空」")
except RuntimeError as error:
    check("场景为空" in str(error), "空场景抛「场景为空，无法出图」", str(error))

print("\n=========== 质感词可复现（同一篇重启前后一致）===========")
first = buyershow.build_prompt("bs-verify|1097022831204", "1097022831204", 1, "product", SCENE, "")
second = buyershow.build_prompt("bs-verify|1097022831204", "1097022831204", 1, "product", SCENE, "")
check(first == second, "同参数两次渲染完全一致")
picked = {look for look in LOOKS if look in first}
check(len(picked) == 1, "静物款选出且只选出 1 条质感词", str(picked))

failed = [label for ok, label, _ in results if not ok]
print()
print(f"结果：{len(results) - len(failed)} 项通过，{len(failed)} 项失败")
for label in failed:
    print(f"  ❌ {label}")
sys.exit(1 if failed else 0)
