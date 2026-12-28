# -*- coding: utf-8 -*-
"""交付自检：把 2026-12-09 这一批改动逐项验证，一次给出 PASS/FAIL。

为什么有这个脚本：
    改完代码无法由助手自己运行验证（其执行通道在 win32 上不可用），
    只能靠人跑一条命令确认「导入是否通过 / 路由是否注册 / 前端标记是否到位」。
    与其反复口头确认，不如跑这个。

用法：
    python tools/verify_delivery.py
退出码：全部通过 0，有失败 1。
"""
from __future__ import annotations

import io
import sqlite3
import subprocess
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

DB = ROOT / "data" / "jobs.sqlite3"
results: list[tuple[bool, str, str]] = []


def record(ok: bool, name: str, detail: str = "") -> None:
    results.append((ok, name, detail))
    print(f"  {'✅' if ok else '❌'} {name}" + (f" — {detail}" if detail and not ok else ""))


def main() -> int:
    print("=" * 62)
    print("一、后端模块能否导入（语法 + 循环依赖 + 缺失 import）")
    print("=" * 62)
    modules = ["contentops.api", "contentops.videos", "contentops.image_lab",
               "contentops.archive", "contentops.face_cover", "contentops.buyershow"]
    for name in modules:
        try:
            __import__(name)
            record(True, f"import {name}")
        except Exception as error:  # noqa: BLE001
            record(False, f"import {name}", f"{type(error).__name__}: {error}")
            print("\n--- 完整报错 ---")
            traceback.print_exc()
            return 1

    print("\n" + "=" * 62)
    print("二、Flask 路由是否注册")
    print("=" * 62)
    try:
        import server  # noqa: PLC0415
        app = server.create_app()
        rules = {str(rule.rule) + " " + ",".join(sorted(rule.methods - {"HEAD", "OPTIONS"}))
                 for rule in app.url_map.iter_rules()}
        joined = "\n".join(rules)
        for path, method in (("/api/videos/sync-guanghe", "POST"),
                             ("/api/videos/sync-guanghe/state", "GET"),
                             ("/api/video-flywheel", "GET"),
                             ("/api/video-flywheel/policy", "POST"),
                             ("/api/video-flywheel/plan", "POST"),
                             ("/api/video-flywheel/run", "POST"),
                             ("/api/funnel/detail", "GET"),
                             ("/api/overview", "GET")):
            record(path in joined and method in joined, f"路由 {method} {path}")
    except Exception as error:  # noqa: BLE001
        record(False, "构建 app 并读取路由", f"{type(error).__name__}: {error}")
        traceback.print_exc()

    print("\n" + "=" * 62)
    print("三、数据库结构")
    print("=" * 62)
    try:
        connection = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ("buyershow_posts", " buyershow_items".strip(), "video_targets",
                      "video_assets", "rpa_queue"):
            record(table in tables, f"表 {table}")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(video_targets)")}
        for column in ("status", "rpa_id", "message"):
            record(column in columns, f"video_targets.{column}")
        connection.close()
    except Exception as error:  # noqa: BLE001
        record(False, "读取数据库结构", f"{type(error).__name__}: {error}")

    print("\n" + "=" * 62)
    print("四、前端标记（文件里是否真的写进去了）")
    print("=" * 62)
    frontend_checks = [
        ("web/js/views/videos.js", "vs-sync-guanghe", "「回采光合状态」按钮"),
        ("web/js/views/videos.js", "vs-check-target", "批量勾选坑位"),
        ("web/js/views/videos.js", "shiftKey", "shift 区间选择"),
        ("web/js/views/videos.js", "published: \"已发布\"", "published 状态标签"),
        ("web/js/views/videos.js", "vi-filter", "扫描结果名称筛选"),
        ("web/js/views/buyershow.js", "bs-batch-runs-soutui", "多批次排队搜推按钮"),
        ("web/js/views/buyershow.js", "data-bs-run", "批次勾选框"),
        ("web/js/views/buyershow.js", "总篇数", "套数/总篇数分列"),
        ("web/js/api.js", "videosSyncGuanghe", "回采接口封装"),
        ("web/js/views/overview.js", "内容产出分层", "总览分层面板"),
        ("product-page-extension/background.js", "质量预检", "搜推质量预检（自检也报角标）"),
        ("web/js/views/buyershow.js", "parseCounts", "每个商品各自的套数（前端解析/展示）"),
        ("web/js/views/buyershow.js", "parsePreviewText", "开批前实时解析预览（几套/几篇）"),
        ("web/js/views/buyershow.js", "真人穿着（模特上身，默认）", "风格默认真人穿着"),
        ("contentops/buyershow.py", "def count_of", "每个商品套数取值函数"),
        ("contentops/api.py", "attention_buyershow_detail", "横幅「需要人工处理」按类型拆开"),
        ("web/js/app.js", "跨批次找篇」点对应按钮看", "横幅指路到跨批次找篇"),
        ("contentops/buyershow.py", "soutui_slot_full", "坑位已满判定（只重出不自动重发）"),
        ("contentops/buyershow.py", "def archive_posts", "归档（标记为不再处理）"),
        ("web/js/views/buyershow.js", "bs-find-archive", "跨批次找篇的归档按钮"),
        ("contentops/scene_planner.py", "RACK_PLACE_WORDS", "衣架动作只能落在有衣架的地点"),
        ("contentops/const.py", "flywheel_min_gmv", "图文飞轮：GMV 门槛走设置项"),
        ("contentops/const.py", "flywheel_gmv_days", "图文飞轮：GMV 滚动窗口天数走设置项"),
        ("contentops/flywheel.py", "def _gmv_window", "图文飞轮：滚动窗口求和"),
        ("contentops/flywheel.py", "def slot_candidates", "图文飞轮：按门槛挑坑位探测商品"),
        ("contentops/flywheel.py", "def write_slots", "图文飞轮：坑位快照落成 slots.csv"),
        ("contentops/engine.py", "flywheel.tick()", "图文飞轮：挂在调度循环里"),
        ("contentops/engine.py", "def finish_flywheel_slots", "图文飞轮：坑位快照回执处理器"),
        ("product-page-extension/background.js", "runFlywheelSlots", "图文飞轮：扩展批量读坑位接口"),
        ("web/js/views/textFlywheel.js", "fw-categories", "图文飞轮：页面「拉素材分类」按钮"),
        ("contentops/flywheel_inputs.py", "allow_same_slots", "图文飞轮：坑位直接读分类快照的空余坑位列"),
        ("web/js/views/settings.js", "flywheel_gmv_days", "图文飞轮：设置页有两个参数"),
        ("contentops/db.py", "flywheel_gmv", "图文飞轮：每日 GMV 落库表"),
        ("web/js/views/textFlywheel.js", "filePayload", "图文飞轮：上传按 base64 交给中台解析"),
        ("contentops/flywheel_inputs.py", "def read_gmv_bytes", "图文飞轮：CSV/xlsx/xls 上传解析"),
        ("contentops/flywheel_inputs.py", "def _xls_products", "图文飞轮：老式 .xls 也能读"),
        ("web/js/views/textFlywheel.js", "读不到这个文件", "图文飞轮：文件引用失效给中文提示"),
        ("web/js/views/textFlywheel.js", "选完立刻试读一次", "图文飞轮：选完文件当场试读"),
        ("web/js/views/buyershow.js", 'data-bs-pid', "生图中心：放大图信息带商品ID（图墙/表格两处）"),
        ("web/js/views/buyershow.js", "商品信息一律带上", "生图中心：放大图兜底补商品信息"),
        # 图文飞轮（原「业务飞轮」，2026-12-19 改名）
        ("web/js/app.js", 'code: "text-flywheel"', "图文飞轮：一级菜单 code（旧链接 #flywheel 走别名）"),
        ("web/js/app.js", 'label: "图文飞轮"', "图文飞轮：菜单显示名"),
        ("web/js/app.js", 'flywheel: "text-flywheel"', "图文飞轮：旧链接 #flywheel 别名"),
        # 光合话题不重复（2026-12-19）：正文只给纯正文，话题只走 task.tags
        ("contentops/engine.py", "buyershow.strip_topics(str(post[\"body\"] or \"\"))",
         "光合正文不带话题（话题只走 tags）"),
        ("product-page-extension/background.js", "正文里已经带的话题别再拼一遍",
         "扩展：正文里已有的话题不再追加"),
        # 帽子动作守卫（2026-12-19）：商品不是帽子就不许排「抬手整理帽子」
        ("contentops/scene_planner.py", "def sanitize_headwear", "帽子守卫：老场景兜底替换"),
        ("contentops/buyershow.py", "sanitize_headwear", "帽子守卫：拼提示词时替换"),
        ("contentops/buyershow.py", "参考图没有帽子就不要加帽子或帽兜", "商品锁定：没有帽子不许加帽子/帽兜"),
        # 视频飞轮（2026-12-19）：一级菜单 + 款号/商品ID/GMV 匹配 + 自动发光合
        ("contentops/video_flywheel.py", "def match_style_code", "视频飞轮：文件名认款号（长款号优先）"),
        ("contentops/video_flywheel.py", "def pick_product", "视频飞轮：一对多按近 7 日 GMV 选商品"),
        ("contentops/video_flywheel.py", "def tick", "视频飞轮：每天到点跑一次"),
        ("contentops/engine.py", "video_flywheel.tick()", "视频飞轮：挂在调度循环里"),
        ("web/js/app.js", 'code: "video-flywheel"', "视频飞轮：一级菜单（生产下）"),
        ("web/js/views/videoFlywheel.js", "data-video-flywheel", "视频飞轮：独立页面"),
        ("web/js/views/videoFlywheel.js", "vf-run", "视频飞轮：「立即跑一次」按钮"),
        ("web/js/views/videoFlywheel.js", "guard(root", "视频飞轮：交互走 ui.guard（点完按钮会还原）"),
        ("web/js/views/videoFlywheel.js", "vf-run-picked", "视频飞轮：「发布勾选」按钮"),
        ("contentops/style_catalog.py", "def read_jst", "款号目录：读聚水潭商品资料"),
        ("contentops/style_catalog.py", "def read_sycm", "款号目录：读生意参谋商品表"),
        # 生意参谋「商品-整体」里本来就有支付金额，原来读到就丢 → 图文飞轮 GMV 只能手工传（2026-12-21）
        ("contentops/style_catalog.py", "def sync_gmv", "图文飞轮：生意参谋的支付金额自动补进 GMV"),
        ("contentops/video_flywheel.py", "paths=None", "视频飞轮：只发勾选的文件"),
        # 扫描目录「手动改不了」（2026-12-21）：目录框只从保存值渲染，任何一次重画都冲掉刚敲的内容
        ("web/js/views/videoFlywheel.js", "dirsDraft", "视频飞轮：扫描目录改动静下来存草稿"),
        ("web/js/views/videoFlywheel.js", "data-vf-dirs-dirty", "视频飞轮：目录改了没保存会明说"),
        ("contentops/video_flywheel.py", "def _clean_dirs", "视频飞轮：扫描目录可改（校验绝对路径）"),
        # 拉素材分类改成 mtop 整表翻页（2026-12-21）：不再点页面上的四个分类勾选框
        ("product-page-extension/background.js", "mtop.taobao.feeds.material.item.config",
         "素材分类：分类 code 从 config 接口读"),
        ("product-page-extension/background.js", "function flywheelCategoryRow",
         "素材分类：按 itemCateList 归类 + 坑位"),
        ("product-page-extension/background.js", "function collectFlywheelCategories",
         "素材分类：按四个分类筛选收集（备急用）"),
        ("product-page-extension/background.js", "function flywheelCategoryListPage",
         "素材分类：页面 mtop 批量翻页"),
        ("product-page-extension/background.js", "function flywheelCategoryFilters",
         "素材分类：四个分类各自的筛选条件（照抓包抄的真参数）"),
        ("product-page-extension/background.js", "statWindow", "素材分类：请求带 statWindow=30d"),
        ("product-page-extension/background.js", "flywheelCategoryExpect",
         "素材分类：和平台自己报的条数对账"),
        # 全量商品池（2026-12-21）：整表翻页拿全店商品 + 标签 + 坑位，页面按分类选池子
        ("product-page-extension/background.js", "function collectFlywheelInventory",
         "素材分类：整表翻页收集全店商品（限速）"),
        ("product-page-extension/background.js", "function flywheelInventoryRow",
         "素材分类：没进四个分类的行也留（全量池靠它）"),
        ("contentops/flywheel.py", "def pool_of", "图文飞轮：候选池按商品分类选（全量 / 标签）"),
        ("contentops/flywheel_inputs.py", "include_all", "图文飞轮：分类表能返回全量行"),
        ("contentops/flywheel.py", "def category_snapshot", "图文飞轮：快照状态报全量行数与带标签数"),
        # 执行记录状态不联动（2026-12-21）：批次一旦写成「需核对」就不再重算
        ("contentops/flywheel.py", "def settle", "图文飞轮：执行记录状态按帖子状态自动收尾"),
        # 下装特判（2026-12-21）：裤子以前和上衣同一套机位/提示词，半身机位把裤子裁掉了
        ("contentops/scene_planner.py", "def is_bottom", "下装：裤/裙判定"),
        ("contentops/scene_planner.py", "def sanitize_bottom", "下装：老场景的半身/领口特换掉"),
        ("contentops/buyershow.py", "PRODUCT_LOCK_BOTTOM_ZH", "下装：锁定段换成腰头/裤脚"),
        ("contentops/buyershow.py", "BOTTOM_FRAMING_ZH", "下装：要求全身入镜"),
        # 4 张里 1 张劣质 AI、剩 3 张能用 → 只去掉坏图重发，不重生图（2026-12-21）
        ("contentops/buyershow.py", "enough = len(good) >= SOUTUI_MIN_IMAGES",
         "搜推：剩 3 张能用就不重新生图"),
        # 一键发布光合（2026-12-21）
        ("web/js/views/buyershow.js", "bs-guanghe-all", "生图中心：一键发布光合（整批）"),
        # Shift+点击区间多选（2026-12-22）：和视频仓库那套一致，所有带勾选框的页面都用同一个 helper
        ("web/js/ui.js", "export function shiftRange", "全局：Shift+点击区间多选 helper"),
        ("web/js/views/buyershow.js", 'shiftRange(root, "input[data-bs-pick]")', "生图中心：篇勾选支持 Shift 区间"),
        ("web/js/views/buyershow.js", 'shiftRange(root, "input[data-bs-run]")', "生图中心：批次勾选支持 Shift 区间"),
        ("web/js/views/buyershow.js", 'shiftRange(root, "input[data-bs-find]")', "生图中心：跨批次找篇支持 Shift 区间"),
        ("web/js/views/buyershow.js", 'shiftRange(root, "input[data-bs-img]", { group: "data-key" })',
         "生图中心：同一篇的图按 data-key 分组区间"),
        ("web/js/views/textFlywheel.js", 'shiftRange(section, "input[data-fw-pick]")', "图文飞轮：预览勾选支持 Shift 区间"),
        ("web/js/views/videoFlywheel.js", 'shiftRange(root, "input[data-vf-pick]")', "视频飞轮：预览勾选支持 Shift 区间"),
        ("web/js/views/tasks.js", 'shiftRange(root, "[data-pick]")', "视频成片任务：勾选支持 Shift 区间"),
        ("web/js/views/modules.js", 'shiftRange(panel, "[data-pick]")', "内容任务：勾选支持 Shift 区间"),
        ("web/js/views/materials.js", 'shiftRange(root, "[data-local-pick]")', "素材中心：本地素材勾选支持 Shift 区间"),
        ("web/js/views/videos.js", 'shiftRange(scanner, "[data-vi-pick]")', "视频仓库：本地导入勾选支持 Shift 区间"),
        # 套头款门襟（2026-12-22 领口被加扣子）＋ 页面加载慢（GMV 同步挪到后台）
        ("contentops/scene_planner.py", "def has_placket", "套头款：门襟判定"),
        ("contentops/scene_planner.py", "def sanitize_placket", "套头款：老场景的「领口与门襟特写」换掉"),
        ("contentops/buyershow.py", "套头款不加门襟、纽扣、拉链", "套头款：条件式防加件（有的照原样、没有才不许加）"),
        ("contentops/buyershow.py", "def _fit_prompt", "提示词长度预算：超长先丢重复的英文块"),
        ("contentops/jimeng_image.py", "PROMPT_LIMIT = 3000", "prompt 上限 3000 字（2026-12-22 运营要求）"),
        ("contentops/buyershow.py", "def product_lock_pair", "商品锁定段拆中英两半（英文可降级）"),
        # 「电梯里装空调」（2026-12-22 运营发图）：封闭小空间不排家电和家具
        ("contentops/scene_planner.py", "def is_spartan_place", "封闭小空间判定（电梯/车厢/楼道…）"),
        ("contentops/scene_planner.py", "SPARTAN_BANNED_LIGHT_WORDS", "光线：空调/暖气/落地灯不排进电梯车厢"),
        ("contentops/scene_planner.py", "SPARTAN_BANNED_MARK_WORDS", "当季痕迹：暖气/空调/窗帘不排进电梯车厢"),
        ("contentops/scene_planner.py", "ACTION_NEEDS_PLACE", "动作：窗台/柜台/台阶/栏杆/户外椅要求现场真有"),
        ("contentops/scene_planner.py", "ACTION_BANNED_PLACE", "动作：露天不靠墙、电梯里不翻书"),
        ("contentops/scene_planner.py", "def sanitize_action_props", "老场景：道具不成立的动作换成安全动作"),
        ("contentops/scene_planner.py", "SPARTAN_CAMERA_BANNED", "小空间：不排长焦/贴地机位"),
        ("contentops/scene_planner.py", "def sanitize_place_fixtures", "老场景：按地点换掉空调房/暖气这类光线痕迹"),
        ("contentops/buyershow.py", "sanitize_place_fixtures", "拼提示词时修老场景的房间专属光线/痕迹"),
        # 参考图 A 选成了裤子背面（2026-12-22）：同档改为主图顺序优先
        ("contentops/generation_reference.py", "def _pick_front", "参考图 A：同档主图顺序优先（取正面）"),
        ("contentops/generation_reference.py", "DETAIL_MARGIN", "参考图 A：细节要高出 1.5 倍才越过顺序"),
        ("contentops/generation_reference.py", "def _tier", "参考图 A：档次（无促销条 > 单人 > 白底平铺）"),
        # 图案款背面全是图案（2026-12-22）：机位/地点不拍看不到的后背 + 尾部写明背面素面
        ("contentops/scene_planner.py", "def has_motif", "图案款判定（提花/绣/印花/卡通/撞色）"),
        ("contentops/scene_planner.py", "def sanitize_backview", "图案款：老场景的过肩/镜面机位换成正面"),
        ("contentops/buyershow.py", "ONLY_FRONT_PLAIN_ZH", "图案款：尾部写明背面是素面、别重复正面图案"),
        # 场景池扩容（2026-12-23 运营：韩系简约、只增不改）：地点 54→88、锚点、家族去重、质感词 6→18
        ("contentops/scene_planner.py", "LOCATION_ANCHORS", "场景：88 个地点各带视觉锚点"),
        ("contentops/scene_planner.py", "LOCATION_FAMILIES", "场景：视觉家族（同款不落同一家族）"),
        ("contentops/scene_planner.py", "GENERIC_LIGHTS", "场景：通用棚光降权（排到池子末尾）"),
        ("contentops/buyershow.py", "iPhone 11 人像模式", "质感词：iPhone XR/XS Max/11 韩系手感"),
        ("tests/test_scene_expansion.py", "test_one_product_never_reuses_the_same_visual_family",
         "单测：同款 4 篇不撞同一视觉家族"),
        ("contentops/engine.py", "def _sync_sycm_gmv", "生意参谋 GMV 改在调度循环里同步（不卡页面）"),
        ("contentops/db.py", "PRAGMA journal_mode", "数据库连接不再每次抢写锁"),
        # 整表翻页 807 页被千牛打断（2026-12-21）：拉素材分类改成只查 GMV 达标商品（10 个/请求）
        ("contentops/flywheel.py", "def gmv_pool_ids", "图文飞轮：候选只取 GMV 达标的商品"),
        ("product-page-extension/background.js", "collectFlywheelByIds", "素材分类：按商品 ID 查标签+坑位"),
        ("contentops/api.py", "gmv_pool_ids", "图文飞轮：拉素材分类按 GMV 达标商品排队"),
        ("contentops/flywheel.py", "def _settled_state", "图文飞轮：完成/需核对/进行中的判定"),
        ("contentops/api.py", "flywheel.settle(connection)", "图文飞轮：打开页面顺手重算执行记录状态"),
        ("web/js/views/textFlywheel.js", "data-fw-label", "图文飞轮：页面「商品分类」多选（全量 + 四个标签）"),
        # 连点「拉素材分类」把千牛打到「访问太频繁」（2026-12-21）：加 30 分钟冷却 + 页面显示快照状态
        ("contentops/flywheel.py", "CATEGORY_COOLDOWN", "图文飞轮：拉素材分类 30 分钟冷却"),
        ("contentops/flywheel.py", "def category_snapshot", "图文飞轮：分类快照状态（几点拉的、多少行）"),
        ("web/js/views/textFlywheel.js", "data-fw-source", "图文飞轮：页面显示当天快照 / 所选本地文件"),
        ("web/js/views/textFlywheel.js", "cooldown_minutes", "图文飞轮：冷却中按钮置灰并倒计时"),
        # 素材中心又撞「亲，访问太频繁」（2026-12-22）：失败也冷却 + 撞限流立刻停手 + 降速
        ("contentops/flywheel.py", "FAILURE_COOLDOWN", "图文飞轮：拉取失败后 45 分钟冷却"),
        ("contentops/flywheel.py", "def record_category_pull", "图文飞轮：记录每次拉取结果（成功/失败）"),
        ("contentops/flywheel.py", "blocked_minutes", "图文飞轮：快照状态带失败冷却"),
        ("web/js/views/textFlywheel.js", "data-fw-online-status", "图文飞轮：页面显示上次拉取失败原因"),
        ("web/js/views/textFlywheel.js", "blocked_minutes", "图文飞轮：失败冷却也在按钮倒计时里"),
        ("product-page-extension/background.js", "FLYWHEEL_BLOCK_PATTERNS",
         "扩展：识别「访问太频繁」限流并立刻停手"),
        ("product-page-extension/background.js", "flywheelBlockedMessage",
         "扩展：限流时给出可读的停止原因"),
        # 2026-12-23：素材中心「导出数据」走 download.task.create/status 两个接口，不碰会被限流的
        # item.list。按钮放在「商品分类和坑位」的可见区（原来藏在折叠面板里，运营找不到）
        ("contentops/flywheel.py", "EXPORT_CONDITIONS", "图文飞轮：导出 5 张表（高价值/优选/重点/新品/全量）"),
        ("contentops/flywheel.py", "def merge_export_dir", "图文飞轮：导出表按分类前缀合并成当天快照"),
        ("contentops/engine.py", "def enqueue_flywheel_export", "图文飞轮：导出任务入队"),
        ("contentops/engine.py", "def finish_flywheel_export", "图文飞轮：导出回执下载落盘"),
        ("contentops/api.py", '@bp.post("/api/flywheel/export")', "图文飞轮：导出数据接口"),
        ("product-page-extension/background.js", "flywheelExportPage", "扩展：导出数据注入脚本"),
        ("web/js/views/textFlywheel.js", 'data-act="fw-export"', "图文飞轮：页面导出数据按钮"),
        ("web/js/views/textFlywheel.js", "旧方式：逐个商品拉取分类和坑位",
         "图文飞轮：旧拉取面板降级为折叠的「旧方式」"),
        # 2026-12-23 实测：4/5 张表到达，合并时「超级新品」空表抛错 → 回执 500、事务回滚、
        # 任务永远停在「执行中」。空表跳过 + 回执必须给终态 + 缺全量不覆盖当天快照。
        ("contentops/flywheel_inputs.py", "skipped=None", "导出：空表跳过，不拖垮整轮合并"),
        ("contentops/engine.py", "kept_existing",
         "导出：缺「全量」那张时不覆盖当天已有快照"),
        ("contentops/engine.py", "跳过空表", "导出回执写明跳过的空表和没拿到的表"),
        # 2026-12-23 用户拍板：发布类动作一律串行（搜推图文并入 lane=video）
        ("contentops/engine.py", '"soutui": ("soutui_video", "soutui_image")',
         "发布通道：搜推图文与光合发布串行"),
        ("product-page-extension/background.js", "chrome.debugger.getTargets()",
         "扩展：不关掉别的通道正在驱动的标签页"),
        # 2026-12-23：「怎么知道导出是否成功」——状态块 + 页面实时等待提示 + 命令行工具
        ("contentops/flywheel.py", "def export_status", "导出：页面/命令行都能看到成没成"),
        ("web/js/views/textFlywheel.js", "data-fw-export-status", "导出：按钮下方显示上次导出结果"),
        ("web/js/views/textFlywheel.js", "导出中…已等", "导出：等待期间显示已等多久"),
        ("tools/flywheel_export_status.py", "export_status", "导出：命令行查询工具"),
        # 2026-12-23 两次实测：串行等法把时间吃光，全量两次都「等生成超时」→ 改成一起建、轮着查
        ("product-page-extension/background.js", "先把 5 个导出任务一次性全建起来",
         "导出：5 张表一起建任务、轮着查"),
        ("product-page-extension/background.js", "轮询 ${record.polls} 次",
         "导出：超时回执写清轮询次数与最后状态"),
        ("tests/test_extension_flywheel_export.cjs", "轮着查",
         "单测：导出 5 张表并行建任务 + 超时诊断"),
        # 2026-12-23 用户：不限制每天只排一次，人工可以反复排；顺便治「页面加载慢」
        ("contentops/flywheel.py", '"seq": seq', "图文飞轮：同一业务日可以排多批"),
        ("contentops/bootstrap.py", "_migrate_flywheel_day_seq",
         "迁移：flywheel_days 主键加批次号（一天多批）"),
        ("web/js/views/textFlywheel.js", "再排一批", "图文飞轮：页面允许同一天多次排期"),
        ("web/js/views/textFlywheel.js", "第 ${row.seq || 1} 批", "图文飞轮：执行记录显示第几批"),
        ("contentops/api.py", "_SETTLE_AT", "图文飞轮：打开页面 60 秒内不重复重算执行记录"),
        ("server.py", "slow.log", "慢请求记账（超过 0.8 秒的接口写 data/slow.log）"),
        ("tests/test_flywheel.py", "test_manual_plans_can_repeat_in_one_day",
         "单测：人工一天可排多批，自动排期仍一天一次"),
        # 2026-12-24 抓包实证：「全量」那张页面发的是 30d，定死 1d 会一直卡在生成中
        ("contentops/flywheel.py", '"全量", "{}", "30d"',
         "导出：全量用 30 天窗口（照页面原样发）"),
        ("contentops/engine.py", '"statWindow": stat_window', "导出：每张表带自己的统计窗口"),
        ("web/js/views/videos.js", "光合标题：", "视频仓库：商品/篇列显示发光合的标题"),
        ("contentops/videos.py", "submitted_title", "视频仓库：回传发布任务里的光合标题"),
        # 2026-12-24 用户：自动排期时刻要能在页面上定；自动排过的商品 ID 人工预览要能看见
        ("contentops/flywheel.py", "def auto_hour", "自动排期时刻可配置（默认北京 19 点）"),
        ("contentops/api.py", 'if "hour" in payload', "接口：保存自动排期时刻"),
        ("web/js/views/textFlywheel.js", "data-fw-auto-hour", "页面：自动排期时刻下拉"),
        ("contentops/flywheel.py", "def scheduled_today", "预览：列出今天已排过/已提交的商品"),
        ("web/js/views/textFlywheel.js", "data-fw-already", "页面：预览里的「今天已排过」清单"),
        ("tests/test_flywheel.py", "test_auto_schedule_hour_is_configurable",
         "单测：自动排期时刻可配置"),
        ("tests/test_flywheel.py", "test_preview_lists_products_already_scheduled_today",
         "单测：预览列出今天已排过的商品 ID"),
        # 2026-12-24：通用词库里不许混带季节的条目（春日冬日正午…）+ 视频文案不能全用同一套
        ("contentops/scene_planner.py", "SEASON_ONLY_MODIFIERS",
         "场景：带季节的修饰词只在对应季节用"),
        ("contentops/scene_planner.py", "只有冬天用得到",
         "场景：冬日光从通用光线池挪进 winter 专属"),
        ("contentops/videos.py", "used_titles",
         "视频仓库：同商品多条视频轮换文案、避开已用标题"),
        ("tests/test_season_pools.py", "test_spring_scenes_never_say_winter",
         "单测：春季场景不出现冬日字样"),
        ("tests/test_video_copy_rotation.py", "test_twelve_videos_get_twelve_titles",
         "单测：同商品 12 条视频 12 个标题"),
        # 2026-12-24：视频仓库里提示「点按钮重写文案」，但按钮只在视频飞轮页 —— 补上入口
        ("contentops/videos.py", "def rewrite_blocked_copy",
         "视频仓库：按商品标题重写被拦文案"),
        ("contentops/api.py", '@bp.post("/api/videos/rewrite-copy")',
         "接口：视频仓库重写被拦文案"),
        ("web/js/views/videos.js", "vs-rewrite-copy", "页面：视频仓库加「按商品标题重写被拦文案」按钮"),
        ("web/js/api.js", "videosRewriteCopy", "前端接口：videosRewriteCopy"),
        ("tests/test_video_rewrite_blocked.py", "test_blocked_copy_is_listed_and_rewritten",
         "单测：被拦文案可重写并退回可选"),
        # 2026-12-24：本地文案撞句优化（池子扩容 + 引导/收尾两级组合 + 跨商品句子级避重）
        ("contentops/copy_writer.py", "MATERIAL_TAILS", "文案：面料句 × 收尾池两级组合"),
        ("contentops/copy_writer.py", "DETAIL_LEADS", "文案：细节/卖点句引导语池"),
        ("contentops/copy_writer.py", "def _expand", "文案：主句 × 引导/收尾 展开成候选"),
        ("contentops/buyershow.py", "def recent_batch_lines",
         "文案：近 30 天同店句子级避重"),
        ("tests/test_copy_variety.py", "test_avoid_lines_keeps_another_product_out",
         "单测：同材质两商品句子不撞"),
        # 2026-12-24：视频仓库「待核对」（填充完成但发布未确认）要有人工退出口
        ("contentops/videos.py", "def reset_target", "视频仓库：待核对坑位可退回重试"),
        ("contentops/api.py", '/api/videos/targets/reset', "接口：退回待核对坑位"),
        ("web/js/views/videos.js", "vs-reset-target",
         "页面：待核对坑位「核实没发出去 → 退回重试」按钮"),
        ("web/js/api.js", "videosResetTarget", "前端接口：videosResetTarget"),
        ("tests/test_video_reset_target.py", "test_review_target_is_not_publishable_until_reset",
         "单测：待核对不可发布、退回后可发布"),
        # 2026-12-24 17:2x：缺图重排上传主图抛 URLError → 穿出 tick → 买家秀流水线整条停摆
        ("contentops/buyershow.py", "上传主图失败",
         "缺图重排：上传主图失败只记这一条，不带停流水线"),
        ("tests/test_recover_missing_upload.py", "test_upload_urlerror_is_contained",
         "单测：上传主图 URLError 被兜住"),
        # 2026-12-24：运营反馈「张嘴巴这个动作太诡异了」——打哈欠那条动作换成中性动作
        ("tests/test_no_yawn_action.py", "test_yawn_action_is_gone", "单测：动作池里没有打哈欠"),
        ("contentops/scene_planner.py", "抬眼看向镜头", "场景：打哈欠动作已换成抬眼看向镜头"),
        # 2026-12-24：出租车里「靠着墙 + 白墙反光」→ 把人画到车外
        ("contentops/scene_planner.py", '("靠着墙", "门框")',
         "场景：封闭小空间（车厢/电梯…）不排「靠着墙 / 门框」动作"),
        ("contentops/scene_planner.py", "even bounce light off a white wall",
         "场景：老场景的白墙反光在车里换成车厢里成立的光"),
        ("tests/test_vehicle_action_props.py", "test_batch_axes_never_pair_car_with_wall",
         "单测：车厢不配「靠着墙 / 白墙」"),
        # 2026-12-25：1035236906287 第 6 篇「出租车后排 + 边走边回头」→ 人站在车里
        ("contentops/scene_planner.py", "VEHICLE_BANNED_ACTION_WORDS",
         "场景：车厢里不排「站着 / 走路 / 蹲下 / 伸懒腰」类动作"),
        ("tests/test_vehicle_action_props.py", "test_walk_stand_actions_not_allowed_in_vehicles",
         "单测：车内不配站立/走路动作"),
        # 2026-12-25：韩国明洞 +6 个地点（88 → 94），各带 2 个视觉锚点、挂进现有家族/户外清单
        ("contentops/scene_planner.py", "明洞圣堂的红砖墙前",
         "场景：韩国明洞 6 个地点（橱窗/小吃摊/买手店/地下商街/圣堂/咖啡店）"),
        ("tests/test_myeongdong_scenes.py", "test_new_locations_in_pool",
         "单测：明洞 6 个地点在池子里且带锚点/家族"),
        # 2026-12-25：模特参考图 B 带促销大字/横幅没被认出来 → 生成图整套照搬促销信息
        ("contentops/generation_reference.py", "往上把同一块大字",
         "参考图B：宽行兜底 + 往上收，认出促销大字/横幅并裁掉"),
        # 2026-12-25：中台直接删搜推帖（只对新发布：发布成功时记 contentId）
        ("contentops/engine.py", "soutui_content_id", "搜推：新发布记 contentId（soutui_content_id）"),
        ("contentops/engine.py", "def enqueue_soutui_delete", "搜推：删整篇排队"),
        ("product-page-extension/background.js", "async function runSoutuiDelete", "扩展：soutui_delete 调 material.delete"),
        ("web/js/views/buyershow.js", "bs-soutui-delete", "页面：删除搜推帖按钮 + deleted 状态"),
        # 2026-12-25：/api 一刀切 no-store 把缩略图缓存冲掉 → 生图中心 3 分钟 3468 次图片请求把服务拖死
        ("server.py", "if not response.headers.get(\"Cache-Control\"):", "性能：保留图片接口自己的 Cache-Control（缩略图缓存）"),
        # 2026-12-25：本地扫描默认 800 → 昨天 2937 张扫不全；素材中心请求 limit 5000 + 截断提示
        ("web/js/views/materials.js", "limit: 5000", "本地扫描：素材中心请求最多 5000 个文件"),
        ("web/js/views/materials.js", "local-truncated", "本地扫描：达到上限时提示"),
        # 2026-12-25：出图结果图注加商品ID；本地扫描结果改成同样的图墙（bs-wall / bs-item）
        ("web/js/views/buyershow.js", "商品 ${esc(post.product_id)} · ${esc(postLabel(post))}", "出图结果：图注带商品ID"),
        ("web/js/views/materials.js", "data-local-row", "素材中心本地扫描：bs-wall 图墙"),
        # 2026-12-25：素材中心本地扫描图墙点开同页灯箱（← → 翻页，Esc 关闭），图注同出图结果
        ("web/js/views/materials.js", "function openLocalLightbox", "素材中心：本页灯箱 + 方向键翻页"),
        ("contentops/api.py", "size = max(64, min(1400", "本地缩略图支持 size（灯箱大图）"),
        # 2026-12-25：买家秀 copies 只有 1 条 → _auto_copy 把同一句标题复用给了该商品 22 条视频
        ("contentops/videos.py", "买家秀文案用完/只有一条时改走本地生成器", "视频文案：买家秀文案用完就换本地生成器，不再复读"),
        ("tests/test_video_copy_rotation.py", "test_single_buyershow_copy_is_not_repeated_for_every_video", "单测：单条买家秀文案不再复读"),
        # 2026-12-26：素材ID抓错（list 接口的 contentId 被当成本篇的）、画面四类回归
        ("product-page-extension/background.js", "publishIds", "搜推素材ID：只认 material.publish 响应里的 contentId"),
        ("contentops/scene_planner.py", "侧后方视角", "图案款机位禁「侧后方视角」（别把正面图案画到后背）"),
        ("contentops/scene_planner.py", "汗渍这个痕迹一律不用", "季节痕迹：删掉「皮肤微汗」"),
        ("contentops/generation_reference.py", "同色候选都带促销条 → 改用同色", "参考图 A 带促销条时改用干净的同色模特图"),
        # 2026-12-28：视频飞轮 scan_files 用 localfiles.scan 默认 800 上限 → 官旗主号 1301 个视频把 12月26-28日 全截掉
        ("contentops/video_flywheel.py", "SCAN_LIMIT = 5000", "视频飞轮扫描上限 800→5000 + 截断写 problems"),
        ("tests/test_scene_guards_1226.py", "SceneGuards1226Test", "单测：叠穿/汗渍/侧后方机位约束"),
        # 2026-12-24：slow.log 抓到一次 31.73 秒的 /api/flywheel —— 慢请求里拆开三段记账
        ("contentops/db.py", "def slow_note", "慢请求：db.slow_note 追加排查信息"),
        ("contentops/api.py", "flywheel 分段", "图文飞轮：慢的时候记「连接等待/settle/组装」三段"),
    ]
    for path, marker, label in frontend_checks:
        target = ROOT / path
        try:
            text = target.read_text(encoding="utf-8")
            record(marker in text, label, f"{path} 里找不到 {marker}")
        except OSError as error:
            record(False, label, f"读不到 {path}：{error}")

    # 图文飞轮：三个已经没用的控件要一直保持「没有」（2026-12-21）
    #   ① 「拉坑位快照」按钮 ② 搜推坑位快照文件框 ③ 可选日期的快照日期下拉
    #   坑位现在随分类快照一起读回来（categories.csv 的空余坑位列），启动也只认当天。
    flywheel_view = ROOT / "web/js/views/textFlywheel.js"
    try:
        view_text = flywheel_view.read_text(encoding="utf-8")
        for marker, label in (
            ('data-act="fw-slots"', "图文飞轮：坑位快照按钮（已删）"),
            ('data-fw-file="slots"', "图文飞轮：坑位快照文件框（已删）"),
            ("data-fw-day", "图文飞轮：快照日期下拉（已改成只读业务日）"),
        ):
            record(marker not in view_text, label, f"textFlywheel.js 里还有 {marker}")
    except OSError as error:
        record(False, "图文飞轮：没用的控件已删", f"读不到 {flywheel_view}：{error}")

    print("\n" + "=" * 62)
    print("五、前端模块能否整体加载（一个模块语法错 → 整个 SPA 卡在「调度引擎连接中…」）")
    print("=" * 62)
    try:
        completed = subprocess.run(
            ["node", str(ROOT / "tools" / "verify_web_modules.mjs")],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        broken = [line.strip() for line in completed.stdout.splitlines() if line.startswith("FAIL")]
        record(not broken, "web/js 全部模块能 import",
               "；".join(broken[:3]) or (completed.stderr or completed.stdout)[-200:])
    except Exception as error:  # noqa: BLE001
        record(False, "web/js 全部模块能 import", f"{type(error).__name__}: {error}")

    print("\n" + "=" * 62)
    passed = sum(1 for ok, _, _ in results if ok)
    failed = [(name, detail) for ok, name, detail in results if not ok]
    print(f"结果：{passed} 项通过，{len(failed)} 项失败")
    if failed:
        print("\n失败清单：")
        for name, detail in failed:
            print(f"  · {name}　{detail}")
        return 1
    print("全部通过 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
