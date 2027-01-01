"""中台常量：状态机、模块、内容位置、通道、错误类型与阈值。"""

from __future__ import annotations

REVISION = "V2.4"
DEFAULT_SHOP = "local"
# 执行端最低版本：低于这个版本不认识新动作（分析匹配/批量提报），会被当成发布任务
EXTENSION_MIN_VERSION = "3.78.77"

# ---------------------------------------------------------------- 任务状态机
# 文档 6.1：待获取/生成中待检查待发布已发布失败/已熔断FAILED_NEEDS_ATTENTION
STATUSES = (
    ("pending", "待获取"),
    ("fetching", "查找素材"),
    ("generating", "生成中"),
    ("credit_required", "待确认积分"),
    ("review", "待检查"),
    ("ready", "待发布"),
    ("publishing", "发布中"),
    ("submitted", "已提交待审核"),
    ("published", "已发布"),
    ("removed", "已下线"),
    ("failed", "失败"),
    ("circuit_open", "已熔断"),
    ("needs_attention", "需人工处理"),
    ("unknown", "待核对"),
    ("cancelled", "已取消"),
)
STATUS_LABEL = dict(STATUSES)
STATUS_ORDER = {code: index for index, (code, _) in enumerate(STATUSES)}

# 队列可领取状态
QUEUE_ACTIVE = ("pending", "fetching", "generating")
# 仍在流转中（看板“进行中”）
ACTIVE = ("pending", "fetching", "generating", "credit_required", "review", "ready", "publishing", "submitted", "unknown")
# 终态
TERMINAL = ("published", "removed", "failed", "circuit_open", "needs_attention", "cancelled")

# 合法流转：只允许单向推进与受控重试，避免状态漂移
TRANSITIONS = {
    "pending": {"fetching", "generating", "failed", "needs_attention", "cancelled", "unknown"},
    "fetching": {"generating", "failed", "needs_attention", "cancelled", "unknown", "pending"},
    "generating": {"review", "credit_required", "failed", "needs_attention", "cancelled", "unknown", "generating"},
    "credit_required": {"generating", "failed", "needs_attention", "cancelled"},
    "review": {"ready", "generating", "failed", "needs_attention", "cancelled"},
    "ready": {"publishing", "generating", "failed", "needs_attention", "cancelled"},
    "publishing": {"submitted", "published", "failed", "circuit_open", "needs_attention", "unknown"},
    "submitted": {"published", "removed", "failed", "needs_attention", "unknown"},
    "unknown": {"ready", "failed", "needs_attention", "generating", "publishing", "cancelled", "unknown"},
    "failed": {"pending", "cancelled", "needs_attention"},
    "needs_attention": {"pending", "ready", "cancelled"},
    "circuit_open": {"pending", "needs_attention", "cancelled"},
    # 已发布的内容可能被平台运营删除或下架，台账要能如实反映
    "published": {"removed"},
    "removed": set(),
    "cancelled": set(),
}

# ---------------------------------------------------------------- 五大业务模块
MODULES = (
    ("soutui", "搜推素材运营", "content.guanghe.taobao.com", "曝光 · 点击 · 精选标识"),
    ("content", "内容中心", "creator.guanghe.taobao.com", "播放 · 互动 · 商品引流"),
    ("follow", "关注运营", "qn.taobao.com", "打开率 · 进店率 · 转化"),
    ("opportunity", "商机发现", "myseller.taobao.com", "趋势提报审核状态"),
    # 新品运营已下线：平台自带「批量报名」（上传清单式）已够用，中台不再仿做
)
MODULE_LABEL = {code: label for code, label, *_ in MODULES}
MODULE_CODES = tuple(code for code, *_ in MODULES)

# ---------------------------------------------------------------- 内容任务看板（5 块）
# 「四大模块」升级为按业务链路切的 5 块看板；MODULES 仍保留给任务创建/准入判断使用。
BOARDS = (
    ("piece", "成片", "买家秀出图", "生成 · 审核 · 待发布"),
    ("guanghe", "光合", "creator.guanghe.taobao.com", "上传图片空间 · 光合发布"),
    ("soutui", "搜推", "content.guanghe.taobao.com", "发布 · 坑位 · 审核状态"),
    ("main_video", "主图视频", "qn.taobao.com", "挂载 · 审核状态"),
    ("opportunity", "商机发现", "myseller.taobao.com", "趋势提报审核状态"),
)
BOARD_LABEL = {code: label for code, label, *_ in BOARDS}
BOARD_CODES = tuple(code for code, *_ in BOARDS)
BOARD_HOST = {code: host for code, _label, host, _note in BOARDS}
BOARD_NOTE = {code: note for code, _label, _host, note in BOARDS}

# 需要产出视频素材的模块（走生成管线）；商机发现是批量提报，不产出素材
MATERIAL_MODULES = ("soutui", "content", "follow")
BATCH_MODULES = ("opportunity",)
MODULE_MODE = {
    "soutui": {"mode": "material", "note": "按位置生成素材并发布到搜推/光合，受单品单位置 3–5 条频控"},
    "content": {"mode": "material", "note": "标题 ≤15 字、必须带标签、关联商品 1–6 个"},
    "follow": {"mode": "material", "note": "只用订阅位，同一商品 7 天冷却"},
    "opportunity": {"mode": "batch", "note": "读取商机卡片 → 商品匹配 → 批量提报，审核 2–7 天，每天 200 额度"},
    "newproduct": {"mode": "disabled", "note": "已下线：直接使用平台自带的批量报名（上传清单式）"},
}

# ---------------------------------------------------------------- 内容位置（9.9）
POSITIONS = (
    ("guangguang", "逛逛短视频"),
    ("main", "主图视频"),
    ("detail", "详情页短视频"),
    ("micro_detail", "微详情视频"),
    ("subscription", "订阅视频"),
)
POSITION_LABEL = dict(POSITIONS)
POSITION_LABEL["all"] = "全部位置"
POSITION_CODES = tuple(code for code, _ in POSITIONS)

# 内容位置 → 发布去向（成片最终要提交到的平台位置）。
# 这是「发到哪」，不是「素材从哪来」；素材永远是同一套商品主图/详情图/商品视频。
POSITION_TARGET = {
    "main": {"channel": "basic", "label": "千牛基础素材 · 主图视频", "auto": True,
             "note": "扩展可自动上传到千牛基础素材页"},
    "guangguang": {"channel": "guanghe", "label": "光合视频（逛逛）", "auto": True,
                   "note": "扩展可自动上传到光合创作页"},
    "micro_detail": {"channel": "soutui", "label": "搜推单品素材（微详情）", "auto": False,
                     "note": "搜推素材页发布流程尚未接入执行端，当前只出发布包"},
    "detail": {"channel": "basic", "label": "千牛基础素材 · 详情页短视频", "auto": False,
               "note": "详情页位需在千牛逐商品挂载，当前只出发布包"},
    "subscription": {"channel": "guanghe", "label": "关注/订阅频道", "auto": False,
                     "note": "关注运营原生触达通道未接入，当前只出发布包"},
}
POSITION_DEFAULT_CHANNEL = {code: info["channel"] for code, info in POSITION_TARGET.items()}

# 内容位置 → 默认归属业务模块。建单时不再让运营重复选模块，位置已能唯一决定它：
# 逛逛/详情页属于内容中心，主图/微详情属于搜推素材，订阅属于关注运营。
POSITION_MODULE = {
    "guangguang": "content",
    "detail": "content",
    "main": "soutui",
    "micro_detail": "soutui",
    "subscription": "follow",
}

# ---------------------------------------------------------------- 执行通道
CHANNELS = (
    ("protocol", "协议层"),
    ("rpa", "页面自动化 RPA"),
    ("official_read", "官方读取"),
)
CHANNEL_LABEL = dict(CHANNELS)
CHANNEL_CODES = tuple(code for code, _ in CHANNELS)

CHANNEL_STATES = ("CLOSED", "OPEN", "HALF_OPEN")
STATE_LABEL = {"CLOSED": "正常", "OPEN": "熔断中", "HALF_OPEN": "试探中", "SUSPENDED": "店铺挂起"}

# 4.6.1 通道分工：动作类型 → 首选通道 / 备用通道（单向）
ACTION_ROUTING = {
    "material_read": ("protocol", "rpa"),
    "status_query": ("protocol", "rpa"),
    "opportunity_submit": ("protocol", "rpa"),
    "newproduct_query": ("protocol", "rpa"),
    "video_upload": ("rpa", "protocol"),
    "cover_crop": ("rpa", "protocol"),
    "tag_select": ("rpa", "protocol"),
    "dialog_interact": ("rpa", "protocol"),
    "publish_submit": ("rpa", "protocol"),
}

# 默认冷却期（秒）：协议通道 30 分钟、RPA 15 分钟
DEFAULT_COOLDOWN = {"protocol": 1800, "rpa": 900, "official_read": 1800}

# 错误类型（8.5）
ERROR_TYPES = (
    ("", "无"),
    ("locate_failed", "定位失败"),
    ("captcha", "验证码"),
    ("signature_rejected", "签名被拒"),
    ("readback_failed", "回查异常"),
    ("login_expired", "登录失效"),
    ("spec_mismatch", "规格不匹配"),
    ("quota_blocked", "频控阻断"),
    ("materials_missing", "素材缺失"),
    ("collecting", "采集中"),
    ("rpa_offline", "扩展未连接"),
    ("timeout", "超时"),
    ("switch_exhausted", "切换后失败"),
)
ERROR_LABEL = dict(ERROR_TYPES)

# ---------------------------------------------------------------- 阈值与默认值
DEFAULTS = {
    "spec_version": REVISION,
    "daily_target": 100,                 # 100 条/天目标
    "product_daily_safe": 3,             # 单商品单位置 3 条安全线
    "product_daily_cap": 5,              # 5 条硬上限
    "shop_switch_budget": 10,            # 店铺每小时通道切换上限
    "dedupe_warn": 0.50,                 # 查重预警阈值
    "dedupe_block": 0.80,                # 查重拦截阈值
    "dedupe_frames": 6,                  # 每条成片抽取的比对帧数
    "max_retry": 2,                      # 生成重试上限
    "auto_approve": 1,                   # 预检通过自动放行（1 = 100% 人工抽检）
    "auto_publish": 0,                   # 预检通过后自动排队发布（仅对有执行端通路的放置生效）
    "autopublish_positions": "main,guangguang",  # 允许自动发布的放置
    "daily_budget": 300.0,               # 单日模型成本上限（元）
    "render_height": 1440,               # 主图 3:4 默认输出高度 1080×1440
    "render_fps": 24,
    "rpa_heartbeat_timeout": 120,        # 扩展心跳超时（秒）
    "publish_daily_cap": 5,
    "opportunity_daily_quota": 200,
    "opportunity_daily_max": 150,        # 自己设定的每日提报件数上限（低于平台额度）
    "opportunity_per_trend": 10,         # 未逐行手填时的默认件数（页面默认填满可提报，可手改）
    "opportunity_batch_max": 50,         # 平台接口单批最多提报50 件
    "opportunity_auto": 0,               # 商机每天自动读取清单并排候选提报（1=开，0=关）
    "opportunity_auto_hour": 9,          # 自动提报的北京时间整点（0–23）
    "opportunity_match_mode": "platform",  # platform=直接采用平台抽屉给出的配对；strict/loose=按标题再筛一遍
    "opportunity_loose_threshold": 0.7,  # 宽松模式下要求的字组命中比例
    "newproduct_window_days": 30,
    "newproduct_daily_max": 50,          # 新品报名每天最多提报多少条（平台单日也有额度，超了会提示换日期）
    "follow_cooldown_days": 7,
    "flywheel_min_gmv": 500.0,           # 图文飞轮：滚动 GMV 门槛（元），超过才排图
    "flywheel_gmv_days": 7,              # 图文飞轮：GMV 滚动窗口天数（1 = 只看当天）
    "buyershow_copy_wait": 45,           # 素材大师文案等待预算（秒），到点用本地稿补缺
    # 参考图喂法：dual=白底图 A 锁商品 + 模特图 B 锁人物（默认，两张一起传）｜product=只传白底图 A
    "buyershow_reference_mode": "dual",
    "buyershow_persona_style": "cn:70,eu:30",   # 没有 B 时的生成人物设定权重（只统计实际分配到的）
}

# 变体矩阵（文档 4.4）
VARIANT_DIMENSIONS = (
    ("script", "脚本结构", ("pain", "scene", "selling", "compare"),
     ("痛点开场", "场景开场", "卖点罗列", "对比展示")),
    ("selling_order", "卖点顺序", ("main_first", "sub_first", "mixed"),
     ("主卖点前置", "次卖点前置", "组合顺序")),
    ("composition", "画面组成", ("main_rotation", "detail_slice", "mixed", "cover_first"),
     ("主图轮播", "详情图切片", "图文混排", "首帧参考")),
    ("copy", "配音文案", ("dense", "soft", "short"),
     ("信息密度高", "语气柔和", "短句直给")),
    ("rhythm", "节奏", ("fast", "medium", "slow"),
     ("快剪", "中速", "慢展示")),
    ("audio", "音频", ("bgm_light", "bgm_warm", "silent"),
     ("轻快 BGM", "温暖 BGM", "无音轨")),
)

# 模型通道（成本档位）
MODEL_CHANNELS = (
    ("template", "商品图剪辑", 0.0, "本机 FFmpeg 合成，零模型费用"),
    ("jimeng", "即梦图生视频", 3.5, "按积分折算，短版约 2–5 元"),
    ("seedance", "火山方舟 Seedance", 4.0, "按秒计费，中长版线性放大"),
)
MODEL_LABEL = {code: label for code, label, _cost, _note in MODEL_CHANNELS}

GENERATORS = tuple(code for code, *_ in MODEL_CHANNELS)

# 素材获取降级链（4.3）
SOURCE_LEVELS = (
    ("L1", "taobao.item.get.pro 增强接口"),
    ("L2", "基础接口 taobao.item.get + item_video"),
    ("L3", "页面采集 / 协议拉取"),
    ("L4", "人工补充队列"),
)
SOURCE_LEVEL_LABEL = dict(SOURCE_LEVELS)

# 准入检查六项（11.1）
READINESS_ITEMS = (
    (1, "数据能不能读取"),
    (2, "是否有正式授权"),
    (3, "能不能执行目标操作"),
    (4, "是否能查询操作结果"),
    (5, "额度和频率是多少"),
    (6, "权限失效后如何处理"),
)
READINESS_RESULTS = ("通过", "降级", "未通过", "未验证")

# 各模块六项检查的「去哪看 / 看什么 / 通过判据」，准入检查页直接展示成验证指引
READINESS_GUIDE = {
    "soutui": {
        1: ("千牛素材中心 / 授权接口", "商品主图、详情图、商品视频能否读到；接口返回字段是否完整", "连续 3 个商品读到主图≥3 张"),
        2: ("商家后台授权页", "搜推素材发布权限是否已开通", "能进入发布页且提交按钮可用"),
        3: ("素材中心 → 搜推素材", "上传、封面裁剪、标签选择、提交是否走得通", "完整跑通 1 条"),
        4: ("搜推素材列表", "发布后状态与精选标识是否能查", "能看到审核状态与曝光数据"),
        5: ("平台规则", "单品单位置 3–5 条/天；查重 50%–80% 拦截", "后台有明确计数或提示"),
        6: ("—", "授权失效时任务是否自动暂停", "失效后任务转暂停且不阻塞其他店铺"),
    },
    "content": {
        1: ("光合/内容中心", "主图素材、平台推荐标签、商品关联候选能否读到", "标签与商品候选都能列出"),
        2: ("光合创作中心", "发布权限是否开通", "能创建并提交光合内容"),
        3: ("光合创作页", "上传、标题、标签、关联商品、发布是否走得通", "完整跑通 1 条"),
        4: ("光合作品列表", "审核状态与播放数据回查通道", "能按作品 ID 查到状态"),
        5: ("平台规则", "标题 ≤15 字；关联商品 1–6 个", "提交时平台有对应校验"),
        6: ("—", "标签读取失败、商品关联失败是否安全停止", "失败即停止且留证"),
    },
    "follow": {
        1: ("关注频道 / 专属客服", "买家分群、历史触达记录、上新数据能否读取", "能导出或看到分群与触达历史"),
        2: ("订阅消息 / 专属客服后台", "原生触达通道授权", "账号可发送订阅或客服消息"),
        3: ("触达编排页", "文案生成、分群选择、发送是否走得通", "向测试分群发送 1 条"),
        4: ("触达记录", "打开率、进店率、转化能否回查", "能看到发送后的效果数据"),
        5: ("平台规则", "买家 7 天冷却；单日单店 2 条；跨店 5–10 条", "频控上限有官方口径确认"),
        6: ("—", "触达窗口耗尽是否顺延、频控不通过是否阻断", "不强行发送"),
    },
    "opportunity": {
        1: ("千牛 → 商机发现 / 趋势机会", "近 7 天成交上升前 20 的趋势标签能否稳定读到（注意 AB 实验）", "同一账号两次进入标签数量与内容一致"),
        2: ("商机发现页", "本店是否有商机提报权限、活动是否可报名", "能看到提报入口且可选中商品"),
        3: ("商机发现 → 提报抽屉", "选品、匹配校验、提交是否走得通", "手动提报 1 个不敏感商品成功"),
        4: ("提报记录", "待审核/审核中/通过/驳回是否可查，是否给驳回原因", "能按趋势查到状态"),
        5: ("平台规则", "每天 200 个额度是店铺维度还是账号维度", "后台显示剩余额度或明确规则"),
        6: ("—", "额度耗尽、连续驳回、匹配失败率上升时是否停止", "停止且不无效重试"),
    },
    "newproduct": {
        1: ("千牛 → 新品运营 / 新品孵化", "待孵化可报名商品清单能否稳定查询", "同一账号两次查询结果一致"),
        2: ("新品孵化页", "报名权限是否开通", "能看到可报名商品与报名按钮"),
        3: ("报名窗", "条件校验（发布时间、店铺合规、类目视频要求）与提报是否走得通", "手动报名 1 个商品成功"),
        4: ("报名记录", "报名审核结果能否回查", "能查到审核状态"),
        5: ("平台规则", "商品 30 天窗口；类目主图视频要求", "超窗商品不可报名且后台有提示"),
        6: ("—", "超窗、查询失败、连续失败时是否移出队列/暂停", "不重试"),
    },
}

# 模块页面探测：默认入口与关键词，扩展只做只读读取，不提交任何内容
# 地址是各模块的真实功能页（不是商家中心首页），平台改版时改这里
MODULE_PROBE = {
    "opportunity": {
        "url": "https://myseller.taobao.com/home.htm/trend-product-operation/home",
        "keywords": ["趋势", "提报", "额度", "已提报", "审核", "行业"],
    },
    "newproduct": {
        "url": "https://qn.taobao.com/home.htm/new-product-operation/home?firstTab=grow&secondTab=await",
        "keywords": ["新品", "孵化", "报名", "可报名", "审核", "橱窗"],
    },
    "follow": {
        "url": "https://qn.taobao.com/home.htm/material-center/material-management?tab=recommend",
        "keywords": ["关注", "订阅", "专属客服", "触达"],
    },
    "content": {
        "url": "https://creator.guanghe.taobao.com/page/unify/creation-tool/batch-publish",
        "keywords": ["发布", "标题", "标签", "关联商品", "上传"],
    },
    "soutui": {
        "url": "https://qn.taobao.com/home.htm/material-center/material-management?tab=recommend",
        "keywords": ["搜推", "素材", "视频", "上传"],
    },
}

# 动作清单（用于执行日志与计划）
ACTIONS = (
    ("material_read", "读取商品素材"),
    ("produce", "生成成片"),
    ("dedupe", "查重预检"),
    ("review", "成片检查"),
    ("publish_submit", "发布提交"),
    ("publish_recheck", "发布回查"),
    ("opportunity_submit", "商机提报"),
    ("newproduct_submit", "新品报名"),
)
ACTION_LABEL = dict(ACTIONS)
