"""本地场景规划器：替代素材大师的 `/api/buyer-show/scene-plan`。

素材大师的做法（实测反推）：
  1. 先出「商品画像」：features(英文材质+品类+细节)、wearer(人群)、is_intimate、for_children；
  2. 再按 4~5 个轴组合出 N 条场景：location / action / camera / light（模特款多一个 person）；
  3. 每条给中文描述 + 英文描述（英文才是喂给生图模型的）+ axes 明细；
  4. 用户给的 prompts 会被当成 location 锚点，其余轴仍然轮换。

本实现与它的差别：
  - 画像只用商品标题（不依赖图像理解）；
  - 每个轴都是**中英成对**，中英句子各自独立生成，避免中英混写；
  - 同一批次内 location 不重复，axes 与句子措辞严格一致（素材大师自己会不一致）。

对外入口：plan(profile, count, style, prompts, seed) -> {"scenes":[...], "product":{...}}
"""

from __future__ import annotations

import hashlib
import random
import re
from typing import Iterable

# ----------------------------------------------------------------- 商品画像词表
# (标题里出现的关键词, 中文名, 英文名) —— 越靠前优先级越高
CATEGORIES = (
    ("针织开衫", "针织开衫", "knit cardigan"),
    ("开衫", "开衫", "cardigan"),
    ("毛衣", "毛衣", "sweater"),
    ("羊毛衫", "羊毛衫", "wool sweater"),
    ("针织衫", "针织衫", "knit top"),
    ("卫衣", "卫衣", "hoodie"),
    ("羽绒服", "羽绒服", "down jacket"),
    ("棉服", "棉服", "padded jacket"),
    ("大衣", "大衣", "wool coat"),
    ("外套", "外套", "jacket"),
    ("马甲", "马甲", "vest"),
    ("连衣裙", "连衣裙", "dress"),
    ("半身裙", "半身裙", "midi skirt"),
    ("裤", "长裤", "trousers"),
    ("衬衫", "衬衫", "shirt"),
    ("T恤", "T恤", "t-shirt"),
    ("套装", "套装", "two-piece set"),
    ("包", "手提包", "handbag"),
    ("鞋", "鞋", "shoes"),
)
MATERIALS = (
    ("花纱", "花纱针织", "heathered knit"),
    ("针织", "针织", "knit"),
    # 2026-12-19：商品 1085102977848 标题「毛茸茸马甲」没被「毛绒」匹配到 → 商品锁定里没有质感，
    # 模型把毛茸茸画成了毛呢（P0 出图不符）。「毛茸茸」单独列一条，排在「毛绒」前面。
    ("毛茸茸", "毛绒", "fluffy plush"),
    ("毛绒", "毛绒", "fuzzy fleece"),
    ("羊绒", "羊绒", "cashmere"),
    ("羊毛", "羊毛", "wool"),
    ("棉", "棉质", "cotton"),
    ("麻", "亚麻", "linen"),
    ("真丝", "真丝", "silk"),
    ("雪纺", "雪纺", "chiffon"),
    ("牛仔", "牛仔", "denim"),
    ("皮革", "皮革", "leather"),
    ("抓绒", "抓绒", "sherpa"),
    ("混纺", "混纺", "blended"),
)
COLLARS = (
    ("翻领", "翻领", "spread collar"),
    ("高领", "高领", "turtleneck"),
    ("半高领", "半高领", "mock neck"),
    ("V领", "V领", "v-neck"),
    ("圆领", "圆领", "crew neck"),
    ("立领", "立领", "stand collar"),
    ("连帽", "连帽", "hooded"),
    ("方领", "方领", "square neck"),
    ("一字领", "一字领", "boat neck"),
)
FITS = (
    ("宽松", "宽松版型", "relaxed fit"),
    ("oversize", "oversize 版型", "oversized cut"),
    ("直筒", "直筒版型", "straight cut"),
    ("修身", "修身版型", "slim fit"),
    ("收腰", "收腰版型", "waist-defining cut"),
    ("A字", "A 字版型", "a-line cut"),
)
STYLES = (
    ("美拉德", "美拉德色系", "caramel-toned palette"),
    ("法式", "法式复古", "french retro"),
    ("复古", "复古", "retro"),
    ("简约", "简约", "minimalist"),
    ("通勤", "通勤", "office-ready"),
    ("甜美", "甜美", "sweet"),
    ("韩版", "韩系", "korean casual"),
    ("学院", "学院", "preppy"),
    ("运动", "运动", "sporty"),
    ("度假", "度假", "resort"),
    ("慵懒", "慵懒", "laid-back"),
)
PATTERNS = (
    ("撞色", "撞色", "color-blocked"),
    ("条纹", "条纹", "striped"),
    ("格纹", "格纹", "checked"),
    ("碎花", "碎花", "floral"),
    ("提花", "提花", "jacquard"),
    ("纯色", "纯色", "solid"),
    ("拼接", "拼接", "paneled"),
)
DETAILS = (
    ("纽扣", "排扣", "button front"),
    ("拉链", "拉链门襟", "zip front"),
    ("抽绳", "抽绳收腰", "drawstring hem"),
    ("系带", "系带", "tie waist"),
    ("口袋", "口袋", "patch pockets"),
    ("荷叶边", "荷叶边", "ruffled trim"),
    ("开衩", "开衩", "side slits"),
    ("长袖", "长袖", "long sleeves"),
)

# ----------------------------------------------------------------- 场景轴词表（中英成对）
# location: (中文状语, 英文状语) —— 英文以介词开头，句子直接拼接
LOCATIONS_PRODUCT = (
    ("公园木质长椅上", "on a wooden park bench"),
    ("浅灰色料理台上", "on a light-grey kitchen counter"),
    ("衣帽间挂杆上", "on the rail of a walk-in closet"),
    ("飘窗木格子上", "on a wooden window grid"),
    ("麻布沙发垫上", "on a linen sofa cushion"),
    ("藤编矮几上", "on a rattan side table"),
    ("琴叶榕旁的地板上", "on the floor beside a fiddle-leaf fig"),
    ("窗台石面上", "on a windowsill slab"),
    ("楼梯转角处", "at a stair landing corner"),
    ("洗衣房收纳台", "on a laundry room shelf"),
    ("开放式书架格子里", "in an open bookshelf cubby"),
    ("水泥质感台面上", "on a concrete-textured surface"),
    ("阳台木架上", "on a wooden balcony rack"),
    ("素色床头柜上", "on a plain bedside cabinet"),
    ("玄关置物架旁", "on an entryway shelf"),
    ("飘窗坐垫上", "on a bay-window cushion"),
    ("木质餐桌一角", "on the corner of a wooden dining table"),
    ("浅色地毯上", "on a light-colored rug"),
    ("布艺沙发扶手上", "over the arm of a fabric sofa"),
    ("衣柜隔板旁", "beside a wardrobe shelf"),
    ("书桌旁的椅背", "over a chair back by the desk"),
    ("浴室置物椅上", "on a bathroom stool"),
    ("露营折叠桌上", "on a camping table"),
    ("厨房石英石台面上", "on a quartz kitchen counter"),
    ("庭院木矮凳上", "on a rustic courtyard stool"),
    ("铺着纯棉被褥的床上", "across a soft cotton quilt on the bed"),
    ("原木斗柜台面上", "on a light-oak chest of drawers"),
)
# 道具库：给场景一点生活痕迹（素材大师的句子都有「旁边放着…」这种锚点）
PROPS = (
    ("一只白瓷水杯", "a simple porcelain mug"),
    ("一叠旧杂志", "a small stack of magazines"),
    ("一小束干花", "a bunch of dried flowers"),
    ("一只草编收纳篮", "a woven storage basket"),
    ("一方亚麻布巾", "a folded linen cloth"),
    ("一只木质衣架", "a wooden hanger"),
    ("一杯冰美式", "a glass of iced americano"),
    ("一只牛皮纸袋", "a paper shopping bag"),
    ("两团毛线", "two balls of yarn"),
    ("一只藤编托盘", "a rattan tray"),
    ("一把木质发梳", "a wooden comb"),
    ("一本翻开的书", "an open book"),
)
LOCATIONS_MODEL = (
    ("公寓阳台", "on an apartment balcony"),
    ("老居民楼楼道口", "at the entrance of an old residential building"),
    ("城市天桥护栏边", "by the railing of a city footbridge"),
    ("写字楼一层大堂", "in a downtown office tower lobby"),
    ("社区花园石板路", "on the stone path of a community garden"),
    ("沿街橱窗前", "in front of a street shop window"),
    ("艺术展白色展厅", "inside a white-walled art gallery"),
    ("露台绿植旁", "beside the plants on a rooftop terrace"),
    ("菜市场门口", "outside a morning food market"),
    ("地铁车厢里", "inside a subway car"),
    ("江边步道栏杆旁", "along a riverside walkway"),
    ("面包店靠窗位", "at the window seat of a bakery"),
    ("小区快递柜旁", "beside the parcel lockers in a compound"),
    ("咖啡店靠墙长桌", "at a long communal table in a cafe"),
    ("小区广场石凳旁", "beside a bench in a community square"),
    ("居民街区", "on a residential street"),
    ("地铁站出入口旁", "near a busy subway entrance"),
    ("卧室窗边", "by a bedroom window"),
    ("街边咖啡店门口", "outside a streetfront coffee shop"),
    ("图书馆书架前", "in front of the library shelves"),
    ("公园长椅旁", "beside a bench in the park"),
    ("电梯间里", "inside a small elevator"),
    ("便利店门口", "outside a convenience store"),
    ("校园长廊", "along a campus corridor"),
    # 2026-12-06 扩容：买家秀要像真实买家随手拍，运营反馈「场景太单调」。
    # 补的都是普通消费者家里/通勤/商场里真实会拍照的地方（参考小红书买家秀常见取景）。
    ("家里玄关换鞋处", "in the entryway of a home by the shoe cabinet"),
    ("衣柜前的镜子", "in front of a wardrobe mirror"),
    ("卫生间镜子前", "in front of the bathroom mirror"),
    ("卧室床边地毯上", "on the rug beside the bed"),
    ("客厅沙发上", "on the living-room sofa"),
    ("飘窗上坐着", "sitting on a bay window seat"),
    ("厨房操作台旁", "by the kitchen counter"),
    ("阳台上晾衣杆下", "under the drying rack on the balcony"),
    ("楼道台阶上", "on the stairwell steps"),
    ("小区楼下花坛边", "by the flower bed downstairs"),
    ("停车场出口旁", "near the parking garage exit"),
    ("公交车后排", "on the back seat of a city bus"),
    ("出租车后排", "on the back seat of a taxi"),
    ("网约车副驾", "in the passenger seat of a ride-hailing car"),
    ("楼道拐角处", "on the landing of a residential stairwell"),
    ("小区门口石阶上", "on the stone steps at a community gate"),
    ("书店靠墙书架边", "beside the shelves in a bookstore"),
    ("奶茶店店内座位", "at a seat inside a milk tea shop"),
    ("快餐店靠窗座位", "at a window seat in a fast-food restaurant"),
    ("公司工位旁", "beside a desk in the office"),
    ("办公室茶水间", "in the office pantry"),
    ("快递驿站门口", "outside a parcel pickup station"),
    ("超市冷柜前", "in front of the supermarket freezer aisle"),
    ("健身房更衣区", "in the gym changing area"),
    ("小区门口快递柜旁", "beside the parcel lockers at the compound gate"),
    ("学校图书馆自习区", "at a study table in a school library"),
    ("地铁站台候车线后", "on a subway platform behind the waiting line"),
    ("斑马线旁等红灯", "beside a crosswalk waiting for the light"),
    ("朋友家的客厅", "in a friend's living room"),
    ("酒店房间落地窗前", "by the floor-to-ceiling window of a hotel room"),
    # 2026-12-23 扩容（运营：韩系简约风，只增不改，老 54 个全部保留）：
    # 实测最近 3 个批次 718 个场景里 54 个地点平均每个被用 3.7 次、同款 4 篇里 60% 撞同一个
    # 「视觉家族」（家居/店铺/楼内/街道/公共室内/交通）→ 池子不够，按韩系简约加 34 个，
    # 每个配 2 组「视觉锚点」（见 LOCATION_ANCHORS），把模型眼里的背景真正拉开。
    ("阳台落地窗前的藤椅", "beside a rattan chair by the balcony floor-to-ceiling window"),
    ("白墙客厅角落的落地灯旁", "beside a floor lamp in the corner of a white-walled living room"),
    ("卧室里的落地镜前", "in front of a full-length mirror in the bedroom"),
    ("木质楼梯上", "on a wooden staircase"),
    ("储物间门口", "at the doorway of a storage room"),
    ("天台栏杆边", "by the railing on a rooftop"),
    ("厨房水槽前", "at the kitchen sink"),
    ("窗台上摆着绿植", "by a windowsill full of plants"),
    ("书房地毯上", "on the rug in a study"),
    ("洗衣房白色洗衣机旁", "beside the white washing machine in the laundry room"),
    ("床头柜旁开着台灯", "beside a bedside table with the lamp on"),
    ("玄关鞋凳上", "on the shoe bench in the entryway"),
    ("自习室窗边桌", "at a window seat in a study room"),
    ("图书馆两排书架间的窄过道", "in the narrow aisle between two rows of library shelves"),
    ("教学楼楼梯转角", "at the corner of a teaching-building stairwell"),
    ("操场看台上", "on the bleachers of the campus field"),
    ("校园林荫路", "on a tree-lined campus path"),
    ("教室后排靠窗", "by the window in the back row of a classroom"),
    ("安静巷子里的砖墙", "by a brick wall in a quiet alley"),
    ("老居民楼防盗门前", "in front of a security door of an old apartment building"),
    ("地铁出入口玻璃雨棚下", "under the glass canopy of a subway entrance"),
    ("江边步道的台阶上", "on the steps along a riverside walkway"),
    ("公园木栈道上", "on a wooden boardwalk in the park"),
    ("公交站候车亭里", "inside a bus shelter"),
    ("阴天的天桥桥面上", "on a footbridge under an overcast sky"),
    ("老街区转角的邮筒旁", "beside a mailbox on an old street corner"),
    ("小巷尽头的水泥台阶", "on the concrete steps at the end of a narrow alley"),
    ("屋顶停车区边的栏杆", "by the railing of a rooftop parking area"),
    ("美术馆的白墙走廊", "in a white-walled corridor of an art museum"),
    ("书店的窄通道", "in a narrow aisle of a bookstore"),
    ("咖啡店靠窗木桌", "at a wooden window table in a cafe"),
    ("咖啡店磨砂玻璃门前", "in front of the frosted glass door of a cafe"),
    ("地铁车厢靠窗", "by the window in a subway car"),
    ("电梯厅走廊", "in an elevator lobby corridor"),
    # 韩国明洞（2026-12-25 运营：昨天一批场景丰富度不错，加一些明洞的场景；先加 6 个）
    ("明洞主街的化妆品店橱窗前", "in front of a cosmetics shop window on the Myeongdong main street, Seoul"),
    ("明洞步行街的街头小吃摊旁", "beside a street food stall on the Myeongdong pedestrian street, Seoul"),
    ("明洞的韩系服装买手店里", "inside a small Korean fashion boutique in Myeongdong, Seoul"),
    ("明洞地下商街的通道里", "in the underground shopping arcade in Myeongdong, Seoul"),
    ("明洞圣堂的红砖墙前", "by the red-brick wall of Myeongdong Cathedral, Seoul"),
    ("明洞小巷里的咖啡店门口", "outside a small cafe in a Myeongdong back alley, Seoul"),
)
# ---------------------------------------------------------------- 视觉锚点（2026-12-23）
# 运营：54 个地点名字在模型眼里是同一个背景 —— 因为场景句只有「类别词」，没有具体物件。
# 这里给每个地点配 2 组锚点（中英），排场景时按 index 轮换一组、写进场景句：
#   中文：{光线}，{地点}，{锚点}，一位…
#   英文：{location} {with …} under {light}, …
# 老 54 个也一起补（运营：锚点既给新地点带也改老的）。
LOCATION_ANCHORS = {
    "公寓阳台": (("细金属栏杆和远处的楼群", "a thin metal railing and distant apartment blocks"),
             ("角落里的折叠晾衣架", "a folding drying rack in the corner")),
    "阳台落地窗前的藤椅": (("藤编椅面和落地玻璃的反光", "a rattan chair and the reflection on the glass door"),
                   ("窗边垂下的米色窗帘", "a beige curtain hanging by the glass")),
    "白墙客厅角落的落地灯旁": (("白墙和一盏落地灯的光斑", "a blank white wall and a warm pool from the floor lamp"),
                     ("浅木地板上的走线", "the grain of pale wooden floorboards")),
    "卧室里的落地镜前": (("落地镜和米色地毯", "a full-length mirror and a beige rug"),
                ("半掩的卧室门", "a half-open bedroom door")),
    "木质楼梯上": (("木扶手和楼梯转角", "a wooden handrail and the stair turn"),
              ("墙上的旧画框", "an old picture frame on the wall")),
    "储物间门口": (("半开的木门和门内昏黄的灯", "a half-open wooden door with dim light inside"),
              ("墙边的收纳纸箱", "storage boxes stacked by the wall")),
    "天台栏杆边": (("细金属栏杆和远处天空", "a thin metal railing and open sky"),
              ("楼顶水箱和水泥地面", "a rooftop water tank and concrete floor")),
    "厨房水槽前": (("不锈钢水槽和白砖墙", "a stainless sink and white tiled wall"),
              ("木砧板和抹布", "a wooden cutting board and a cloth")),
    "窗台上摆着绿植": (("一排小盆绿植和磨砂玻璃", "a row of small potted plants and frosted glass"),
                ("窗台石面上的水痕", "water marks on the stone sill")),
    "书房地毯上": (("素色地毯和矮书架", "a plain rug and a low bookshelf"),
              ("门口露出的一点灯光", "a sliver of light from the doorway")),
    "洗衣房白色洗衣机旁": (("白色滚筒洗衣机", "a white front-loading washing machine"),
                  ("编织洗衣篮和瓷砖墙", "a woven laundry basket and tiled wall")),
    "床头柜旁开着台灯": (("开着的台灯和亚麻床品", "a lit table lamp and linen bedding"),
                ("白墙上的柔和光影", "soft shadows on the white wall")),
    "玄关鞋凳上": (("木鞋凳和墙上的挂衣钩", "a wooden shoe bench and hooks on the wall"),
              ("素色地垫和全身镜边缘", "a plain mat and the edge of a full-length mirror")),
    "自习室窗边桌": (("素木桌和摊开的笔记本", "a plain wooden desk and an open notebook"),
              ("百叶窗投下的条状光", "striped light through the blinds")),
    "图书馆两排书架间的窄过道": (("两侧高高的书架和过道尽头的窗", "tall shelves on both sides and a window at the aisle end"),
                      ("书脊的彩色书脊", "rows of colourful book spines")),
    "教学楼楼梯转角": (("水泥台阶和铁扶手", "concrete steps and an iron handrail"),
                 ("窗外透进来的光", "light coming through the window")),
    "操场看台上": (("水泥看台和栏杆", "concrete bleachers and a railing"),
              ("跑道和远处的教学楼", "the running track and a distant teaching building")),
    "校园林荫路": (("树影和路面", "tree shadows across the path"),
              ("路边的长椅和落叶", "a bench and fallen leaves by the path")),
    "教室后排靠窗": (("课桌椅和黑板一角", "desks and a corner of the blackboard"),
              ("窗外的树和走廊声", "trees outside the window")),
    "安静巷子里的砖墙": (("灰砖墙和卷帘门", "a grey brick wall and a roll-up shutter"),
                 ("墙边的空调外机和电线", "an outdoor AC unit and cables along the wall")),
    "老居民楼防盗门前": (("蓝色防盗门和门铃", "a blue security door and a doorbell"),
                 ("门口的台阶和地垫", "steps and a mat at the door")),
    "地铁出入口玻璃雨棚下": (("玻璃雨棚和扶手电梯", "a glass canopy and an escalator"),
                   ("地砖上的反光", "reflections on the floor tiles")),
    "江边步道的台阶上": (("江面反光和对岸轮廓", "light on the river and the far bank"),
                 ("石阶和铁栏杆", "stone steps and an iron railing")),
    "公园木栈道上": (("木栈道的板缝和两侧草", "the planks of a boardwalk and grass on both sides"),
              ("远处的树和长椅", "trees and a bench in the distance")),
    "公交站候车亭里": (("玻璃候车亭和站牌", "a glass shelter and the stop sign"),
              ("长条金属座椅", "a long metal bench")),
    "阴天的天桥桥面上": (("桥面栏杆和灰白天空", "bridge railings under a pale grey sky"),
                 ("脚下的车流", "traffic below the bridge")),
    "老街区转角的邮筒旁": (("绿色邮筒和砖墙转角", "a green mailbox and a brick corner"),
                  ("路面的旧标线", "worn markings on the road")),
    "小巷尽头的水泥台阶": (("水泥台阶和墙上的水管", "concrete steps and pipes on the wall"),
                  ("巷子尽头的亮处", "the bright end of the alley")),
    "屋顶停车区边的栏杆": (("停车位标线和栏杆", "parking bay lines and a railing"),
                  ("远处的屋顶和天空", "rooftops and sky beyond")),
    "美术馆的白墙走廊": (("白墙和大理石地面", "white walls and a marble floor"),
                ("墙边一件装置作品", "an installation piece by the wall")),
    "书店的窄通道": (("两侧书架和悬挂的灯带", "shelves on both sides and a strip light overhead"),
              ("过道尽头的窗", "a window at the end of the aisle")),
    "咖啡店靠窗木桌": (("原木桌面和窗外的行人", "a wooden table and passers-by outside the window"),
              ("玻璃杯和一张纸巾", "a glass and a napkin")),
    "咖啡店磨砂玻璃门前": (("磨砂玻璃和门下的一点缝隙", "frosted glass and a thin gap under the door"),
                 ("门口的绿植和地垫", "a plant and a mat at the entrance")),
    "地铁车厢靠窗": (("车窗外的隧道灯和座椅一角", "tunnel lights outside the window and the edge of a seat"),
              ("车厢扶手和地板的接缝", "a grab rail and the seam of the carriage floor")),
    "电梯厅走廊": (("电梯门和楼层显示", "elevator doors and the floor indicator"),
              ("走廊的地砖和壁灯", "floor tiles and a wall lamp in the corridor")),
    "老居民楼楼道口": (("水泥台阶和铁门", "concrete steps and an iron gate"),
                ("墙上的小广告和门牌", "small notices and a doorplate on the wall")),
    "城市天桥护栏边": (("护栏和一排路灯", "the railing and a row of streetlights"),
                ("下方的车流和路牌", "traffic and road signs below")),
    "写字楼一层大堂": (("前台和玻璃幕墙", "a reception desk and a glass wall"),
                ("大理石地面和装饰绿植", "marble floors and a potted plant")),
    "社区花园石板路": (("石板路和低矮灌木", "a stone path lined with low shrubs"),
                ("铸铁长椅和路灯", "a cast-iron bench and a street lamp")),
    "沿街橱窗前": (("玻璃橱窗和倒影", "a shop window and its reflection"),
              ("橱窗里的陈列和门框", "a display inside and the door frame")),
    "艺术展白色展厅": (("白墙和射灯的光斑", "white walls and spots from ceiling lights"),
                ("画框和展厅地面", "a frame and the gallery floor")),
    "露台绿植旁": (("几盆绿植和木地板", "a few potted plants and wooden decking"),
              ("栏杆和远处的楼宇", "a railing and distant buildings")),
    "菜市场门口": (("摊棚和塑料筐", "stall awnings and plastic crates"),
              ("门口的台阶和手写价签", "steps and handwritten price signs")),
    "地铁车厢里": (("车厢扶手和座椅", "grab rails and seats"),
              ("车窗和灯带", "windows and ceiling light strips")),
    "江边步道栏杆旁": (("栏杆和水面", "a railing and the water"),
                ("步道地砖和远处桥体", "paving and a bridge in the distance")),
    "面包店靠窗位": (("窗边木桌和玻璃柜", "a window table and a glass display case"),
              ("纸袋和面包架", "a paper bag and a bread rack")),
    "小区快递柜旁": (("快递柜的格口和屏幕", "the locker slots and their screen"),
              ("旁边的绿化和地砖", "greenery and paving next to it")),
    "咖啡店靠墙长桌": (("长木桌和墙上的挂画", "a long wooden table and a print on the wall"),
                ("桌上的杯子和小盆栽", "a cup and a small plant on the table")),
    "小区广场石凳旁": (("石凳和树荫", "a stone bench and tree shade"),
                ("广场地砖和晾晒的被褥", "plaza paving and bedding hung out to dry")),
    "居民街区": (("老居民楼和晾衣杆", "old apartment blocks and drying poles"),
             ("路边停着的电动车", "scooters parked at the roadside")),
    "地铁站出入口旁": (("出入口的玻璃顶和台阶", "the glass roof and steps of the entrance"),
                ("站牌和下行的人流", "the station sign and people walking down")),
    "卧室窗边": (("半开的窗和纱帘", "a half-open window and a sheer curtain"),
             ("窗台和床角", "the sill and the corner of the bed")),
    "街边咖啡店门口": (("门口的玻璃窗和招牌", "the glass front and signboard of the cafe"),
                ("人行道和一两把户外椅", "pavement and a chair or two outside")),
    "图书馆书架前": (("整排书架和书脊", "a whole row of shelves and book spines"),
              ("过道和窗边的光", "the aisle and light from a window")),
    "公园长椅旁": (("木条长椅和草地", "a slatted wooden bench and the lawn"),
              ("行道树和远处的人", "street trees and distant passers-by")),
    "电梯间里": (("拉丝不锈钢壁和楼层按钮面板", "brushed steel walls and the floor-button panel"),
             ("顶部格栅灯和扶手", "a gridded ceiling light and the handrail")),
    "便利店门口": (("自动门和门口灯箱", "sliding doors and a lit box sign"),
              ("门口的货架和地垫", "a shelf and a mat by the entrance")),
    "校园长廊": (("长廊立柱和公告栏", "corridor columns and a notice board"),
             ("地面砖缝和窗外树影", "the paving joints and tree shadows outside")),
    "家里玄关换鞋处": (("鞋柜和换鞋凳", "a shoe cabinet and a bench"),
                ("挂衣钩和全身镜边缘", "coat hooks and the edge of a mirror")),
    "衣柜前的镜子": (("衣柜门和镜面倒影", "wardrobe doors and a reflection in the mirror"),
               ("地上的一双拖鞋", "a pair of slippers on the floor")),
    "卫生间镜子前": (("镜柜和台面", "a mirror cabinet and the counter"),
               ("瓷砖墙和毛巾", "tiled walls and a towel")),
    "卧室床边地毯上": (("床沿和毛毯", "the edge of the bed and a blanket"),
                ("地板和落在地上的日光", "floorboards and daylight on them")),
    "客厅沙发上": (("沙发靠垫和针织毯", "sofa cushions and a knit throw"),
              ("茶几和落地灯", "a coffee table and a floor lamp")),
    "飘窗上坐着": (("飘窗垫和窗框", "a bay-window cushion and the frame"),
              ("窗外的树影", "tree shadows outside")),
    "厨房操作台旁": (("台面和调味瓶", "the countertop and a few spice bottles"),
               ("吊柜和灯光", "wall cabinets and their light")),
    "阳台上晾衣杆下": (("晾衣杆和衣架", "a drying pole and hangers"),
                ("栏杆和外面的楼群", "a railing and neighbouring blocks")),
    "楼道台阶上": (("水泥台阶和铁扶手", "concrete steps and an iron handrail"),
              ("墙上的信箱和声控灯", "letterboxes and a sensor light on the wall")),
    "小区楼下花坛边": (("花坛石沿和低矮灌木", "the stone edge of a planter and low shrubs"),
                ("地面砖缝和楼体一角", "paving joints and the corner of a building")),
    "停车场出口旁": (("出口坡道和道闸", "an exit ramp and a barrier gate"),
              ("墙上的指示牌和地坪漆", "a wall sign and painted floor lines")),
    "公交车后排": (("后排座椅和车窗", "back-row seats and the windows"),
              ("扶手杆和车厢地板", "grab poles and the carriage floor")),
    "出租车后排": (("后排座椅和车窗", "rear seats and the side window"),
              ("车门内板和一点街景", "the door panel and a glimpse of the street")),
    "网约车副驾": (("副驾座椅和安全带", "the passenger seat and its seatbelt"),
              ("前挡风玻璃外的街景", "the street through the windscreen")),
    "楼道拐角处": (("墙角和水磨石地面", "a wall corner and terrazzo floor"),
              ("扶手和窗台", "a handrail and a windowsill")),
    "小区门口石阶上": (("石阶和门禁柱", "stone steps and an access gate post"),
                 ("旁边的绿化和门牌", "greenery and a gate sign")),
    "书店靠墙书架边": (("靠墙书架和梯子", "a wall bookshelf and a step ladder"),
                ("过道和地板", "the aisle and the floor")),
    "奶茶店店内座位": (("小圆桌和桌上的杯子", "a small round table and a cup on it"),
                ("墙上的菜单和吊灯", "a menu board and a pendant lamp")),
    "快餐店靠窗座位": (("窗边卡座和托盘", "a window booth and a tray"),
                ("窗外的街景", "the street outside")),
    "公司工位旁": (("办公桌和显示器", "a desk and a monitor"),
              ("隔断和绿植", "a divider and a plant")),
    "办公室茶水间": (("茶水台和咖啡机", "a pantry counter and a coffee machine"),
               ("杯子架和高脚凳", "a mug rack and a stool")),
    "快递驿站门口": (("卷帘门和货架", "a roll-up door and shelves"),
              ("门口的取件台", "a pickup counter by the entrance")),
    "超市冷柜前": (("冷柜玻璃和冷柜灯", "the glass and lights of the freezer aisle"),
              ("旁边的货架和价签", "a shelf and price tags beside it")),
    "健身房更衣区": (("更衣柜和长凳", "lockers and a bench"),
              ("瓷砖墙和镜面", "tiled walls and a mirror")),
    "小区门口快递柜旁": (("快递柜和门禁", "parcel lockers and the gate"),
                ("门口的地砖和绿化", "paving and greenery at the gate")),
    "学校图书馆自习区": (("自习长桌和台灯", "a study table and desk lamps"),
                ("两侧书架和窗户", "shelves on both sides and windows")),
    "地铁站台候车线后": (("候车线和屏蔽门", "the waiting line and platform screen doors"),
                 ("站台柱子和灯带", "platform columns and light strips")),
    "斑马线旁等红灯": (("斑马线和信号灯", "zebra crossing and the traffic light"),
                 ("路边护栏和梧桐树", "a roadside railing and plane trees")),
    "朋友家的客厅": (("布艺沙发和落地灯", "a fabric sofa and a floor lamp"),
              ("地毯和电视柜", "a rug and a TV cabinet")),
    "酒店房间落地窗前": (("落地窗和纱帘", "floor-to-ceiling windows and a sheer curtain"),
                ("窗外的城市轮廓", "the city skyline outside")),
    # ---- 韩国明洞（2026-12-25）：锚点用「地点识别符号」（韩文招牌/红棚小吃摊/亮橱窗/地铁牌/红砖墙），
    # 不放银杏樱花这类季节物（一年四季都会抽到），也不写人群/排队（会招来多余的人挡商品）。
    "明洞主街的化妆品店橱窗前": (
        ("韩文促销立牌和明亮的玻璃橱窗", "a Korean promotional sign and a brightly lit cosmetic shop window"),
        ("一排排化妆品陈列和挂着的韩文招牌", "rows of cosmetics on display and hanging Korean shop signs")),
    "明洞步行街的街头小吃摊旁": (
        ("红色棚顶的小吃摊和韩文价目牌", "a red-canopied street food stall and a Korean price board"),
        ("冒着热气的鱼饼锅和韩文招牌", "a steaming pot of fish-cake skewers and a Korean sign")),
    "明洞的韩系服装买手店里": (
        ("一排当季新款衣架和木地板", "a rack of new-season clothes and a wooden floor"),
        ("韩文价格牌和穿衣镜", "a Korean price tag and a fitting mirror")),
    "明洞地下商街的通道里": (
        ("两侧小店的灯箱招牌和瓷砖地面", "lit shop signs on both sides and a tiled floor"),
        ("挂着韩文折扣牌的玻璃橱窗", "a glass storefront with a Korean sale sign")),
    "明洞圣堂的红砖墙前": (
        ("红砖墙和尖顶", "a red-brick wall and a pointed spire"),
        ("石阶和黑色铁门", "stone steps and a black iron gate")),
    "明洞小巷里的咖啡店门口": (
        ("木门和写着韩文的黑板", "a wooden door and a chalkboard with Korean writing"),
        ("玻璃窗里的暖黄灯光", "warm yellow light behind the glass window")),
}

# 视觉家族（2026-12-23）：同一个家族的地点，模型画出来是同一类背景。
# 目标：同一款商品的几篇尽量不落同一家族（实测原来 47 款里 28 款撞了）。
LOCATION_FAMILIES = {
    "家居": ("公寓阳台", "阳台落地窗前的藤椅", "白墙客厅角落的落地灯旁", "卧室里的落地镜前",
           "卧室窗边", "卧室床边地毯上", "客厅沙发上", "飘窗上坐着", "厨房操作台旁",
           "厨房水槽前", "窗台上摆着绿植", "书房地毯上", "洗衣房白色洗衣机旁",
           "床头柜旁开着台灯", "玄关鞋凳上", "家里玄关换鞋处", "衣柜前的镜子", "卫生间镜子前",
           "阳台上晾衣杆下", "木质楼梯上", "储物间门口", "朋友家的客厅", "酒店房间落地窗前",
           "露台绿植旁", "天台栏杆边"),
    "店铺": ("沿街橱窗前", "面包店靠窗位", "咖啡店靠墙长桌", "咖啡店靠窗木桌",
           "咖啡店磨砂玻璃门前", "街边咖啡店门口", "便利店门口", "奶茶店店内座位",
           "快餐店靠窗座位", "书店靠墙书架边", "书店的窄通道", "超市冷柜前", "菜市场门口",
           "明洞主街的化妆品店橱窗前", "明洞的韩系服装买手店里", "明洞小巷里的咖啡店门口"),
    "楼内通道": ("写字楼一层大堂", "美术馆的白墙走廊", "艺术展白色展厅", "校园长廊",
             "楼道台阶上", "楼道拐角处", "老居民楼楼道口", "电梯间里", "电梯厅走廊",
             "公司工位旁", "办公室茶水间", "教学楼楼梯转角", "明洞地下商街的通道里"),
    "街道户外": ("居民街区", "城市天桥护栏边", "阴天的天桥桥面上", "江边步道栏杆旁",
             "江边步道的台阶上", "斑马线旁等红灯", "小区广场石凳旁", "社区花园石板路",
             "公园长椅旁", "公园木栈道上", "小区门口石阶上", "小区楼下花坛边",
             "安静巷子里的砖墙", "老居民楼防盗门前", "老街区转角的邮筒旁",
             "小巷尽头的水泥台阶", "屋顶停车区边的栏杆", "操场看台上", "校园林荫路",
             "明洞步行街的街头小吃摊旁", "明洞圣堂的红砖墙前"),
    "公共室内": ("图书馆书架前", "图书馆两排书架间的窄过道", "学校图书馆自习区", "自习室窗边桌",
             "教室后排靠窗", "健身房更衣区", "小区快递柜旁", "小区门口快递柜旁",
             "快递驿站门口", "停车场出口旁"),
    "交通": ("地铁车厢里", "地铁车厢靠窗", "地铁站台候车线后", "地铁站出入口旁",
           "地铁出入口玻璃雨棚下", "公交车后排", "出租车后排", "网约车副驾", "公交站候车亭里"),
}
_LOCATION_FAMILY = {name: family for family, names in LOCATION_FAMILIES.items()
                    for name in names}


def location_family(location_zh: str) -> str:
    """地点属于哪个视觉家族（不认识的原样返回，用来去重）。"""
    text = str(location_zh or "")
    if text in _LOCATION_FAMILY:
        return _LOCATION_FAMILY[text]
    for name, family in _LOCATION_FAMILY.items():
        if name and name in text:
            return family
    return text


def anchor_for(location_zh: str, index: int = 0):
    """这个地点的一组视觉锚点（(中文, 英文)），按 index 轮换；没有就返回空对。"""
    rows = LOCATION_ANCHORS.get(str(location_zh or ""))
    if not rows:
        return "", ""
    zh, en = rows[int(index) % len(rows)]
    return zh, en


ACTIONS_PRODUCT = (
    ("平铺展开", "lies neatly spread out"),
    ("自然折叠", "is folded naturally"),
    ("斜放展示", "is laid out at a slight angle"),
    ("局部展开", "is unfolded just enough to show the cut"),
    ("叠放整齐", "rests in a tidy stack"),
    ("袖子自然收拢", "is arranged with the sleeves loosely gathered"),
    ("衣襟自然垂落", "hangs with the front placket falling naturally"),
    ("半展开成扇形", "is fanned open like a display"),
    # 2026-12-03 扩容：原来只有 8 条，80 篇里每个动作重复 10 次
    ("挂在衣架上垂着", "hangs from a hanger"),
    ("搭在扶手边沿", "is draped over an armrest"),
    ("卷起一角露出内里", "is rolled at one corner to show the lining"),
    ("堆成一团随意压着", "is bunched up loosely"),
    ("被一只手轻轻提起", "is lifted slightly by one hand"),
    ("立起来靠着墙", "stands upright leaning against the wall"),
    ("正面朝上摊平", "lies face-up and flat"),
    ("从袋子里露出一截", "peeks out of a bag"),
    ("对折后搭在矮几上", "is folded in half over a side table"),
    ("和配件一起摆成一组", "is arranged as a small group with accessories"),
    ("垂在椅背外侧", "hangs over the outside of a chair back"),
    ("细节部位朝向镜头", "is turned so the detailed part faces the camera"),
)
ACTIONS_MODEL = (
    ("转身望向窗外", "turns toward the window"),
    ("抬手整理帽子", "reaches up to touch her hat"),
    ("低头回消息", "looks down to answer a text"),
    ("抱着手臂站着", "stands with her arms loosely folded"),
    ("撩起一缕头发", "tucks a strand of hair behind one ear"),
    ("边走边回头", "walks on while glancing back"),
    ("在台阶上坐下", "takes a seat on the steps"),
    ("靠着栏杆远望", "leans on the railing and looks out"),
    ("蹲下系鞋带", "crouches to tie a shoelace"),
    ("捧着咖啡杯", "holds one takeaway coffee cup in both hands"),
    ("对镜整理衣摆", "checks the hem in a mirror"),
    ("伸懒腰转身", "stretches and turns around"),
    ("坐下整理衣襟", "sits down and adjusts the front placket"),
    ("迈步出门", "steps out for the day"),
    ("短暂停留", "pauses for a moment"),
    ("回眸看镜头", "looks back over one shoulder"),
    ("落座户外椅", "settles into an outdoor chair"),
    ("低头翻书", "flips through a book"),
    ("侧身靠着墙", "leans against the wall"),
    ("拎着纸袋走出", "walks out with a paper bag"),
    # 2026-12-03：室内动作原来只有 3 条，和"室内光线"配对后重复度飙到 15×
    ("对着镜子转身", "turns in front of the mirror"),
    ("把外套搭在手臂上", "drapes the jacket over one arm"),
    ("坐在窗台上看手机", "sits on the windowsill scrolling her phone"),
    ("整理衣架上的外套", "tidies the coat on the rack"),
    ("靠着柜台看手机", "leans on the counter checking her phone"),
    ("把袖子往上推了推", "pushes her sleeves up"),
    # 2026-12-23 扩容（韩系简约，只增不改）：补居家/学生感的自然动作。
    ("用手指理了理刘海", "tucks her fringe with a finger"),
    ("把头发拨到一侧", "sweeps her hair to one side"),
    ("抱膝坐着", "sits hugging her knees"),
    ("单手托着脸", "rests her cheek on one hand"),
    ("站在窗前发呆", "stands by the window lost in thought"),
    ("低头整理袖口", "looks down and straightens her cuffs"),
    ("抱着一本书", "holds a book against her chest"),
    ("坐在台阶上曲腿", "sits on the steps with her legs bent"),
    ("靠着门框回头看", "leans on the door frame and looks back"),
    ("边走边低头看手机", "looks down at her phone while walking"),
    # 2026-12-24 运营反馈「张嘴巴这个动作太诡异了」（1009397636228 第 6 篇被画成张着嘴）。
    # 原来的「打着哈欠伸懒腰 / stretches with a small yawn」会把嘴画得很大 —— 换成中性动作。
    ("抬眼看向镜头", "lifts her eyes and looks at the camera"),
    ("蹲下看鞋", "crouches to look at her shoes"),
    ("举起手机对着光", "raises her phone toward the light"),
    ("用手挡了一下阳光", "shades her eyes with one hand"),
)
# ---------------------------------------------------------------- 配饰动作（2026-12-19）
# 商品 1101705636250 是「浅蓝棒球领棉服，没有帽子」，同一篇连续两次重出图都变成了**带帽**：
# 场景里抽到了「抬手整理帽子 / reaches up to touch her hat」，模型就顺手给她戴了顶帽子
# （侧面看就像连帽），衣服的领型和轮廓全变了。
# 规则：动作里点名的配饰，商品标题里没有 → 这条动作不许用；生成新场景时过滤，老场景在拼提示词时替换。
HEADWEAR_TITLE_WORDS = ("帽",)
HEADWEAR_ACTION_TEXT = ("帽",)
HEADWEAR_ACTION_SAFE_ZH = "撩起一缕头发"
HEADWEAR_ACTION_SAFE_EN = "tucks a strand of hair behind one ear"
HEADWEAR_ACTION_PAIRS = (
    ("抬手整理帽子", HEADWEAR_ACTION_SAFE_ZH),
    ("reaches up to touch her hat", HEADWEAR_ACTION_SAFE_EN),
)


def needs_headwear(action_zh: str) -> bool:
    """这条动作是不是要求人物头上戴着帽子。"""
    return any(word in str(action_zh or "") for word in HEADWEAR_ACTION_TEXT)


def headwear_ok(title: str) -> bool:
    """商品本身是不是帽子（标题里有「帽」）。"""
    return any(word in str(title or "") for word in HEADWEAR_TITLE_WORDS)


def sanitize_headwear(text: str, title: str) -> str:
    """商品标题里没有帽子：把场景/提示词里的「整理帽子」换成「撩头发」。

    老批次里已经落库的场景（scenes）也要兜住 —— 只改规划器的话，重出本篇仍会用带帽的旧场景。
    """
    out = str(text or "")
    if not out or headwear_ok(title):
        return out
    for old, new in HEADWEAR_ACTION_PAIRS:
        out = out.replace(old, new)
    return out


def safe_action(action_zh: str, action_en: str, title: str):
    """动作要帽子但商品没有帽子 → 换成安全动作（中英一起换）。

    2026-12-23 又加了三条「动作 × 商品」规则，见 ACTION_SAFE_MAP。
    """
    if needs_headwear(action_zh) and not headwear_ok(title):
        return HEADWEAR_ACTION_SAFE_ZH, HEADWEAR_ACTION_SAFE_EN
    if action_blocked(action_zh, title):
        for zh, _en, safe_zh, safe_en in ACTION_SAFE_MAP:
            if action_zh == zh:
                return safe_zh, safe_en
        return ACTION_SAFE_FALLBACK_ZH, ACTION_SAFE_FALLBACK_EN
    return action_zh, action_en


# ---------------------------------------------------------------- 动作 × 商品（2026-12-23 四个返工案例）
# ① 1026876223060「绵羊毛圆领短款绞花上衣」（套头、has_placket=False）抽到
#    「坐下整理衣襟 / sits down and adjusts the front placket」——句子里自带 placket，
#    模型就给套头衫画了带门襟扣子的开襟。
# ② 1079385463186「韩式小猫印花长袖T恤」抽到「把袖子往上推了推 / pushes her sleeves up」
#    → 长袖被推成短袖。
# ③ 1089832261643「中长款毛呢大衣」抽到「蹲下系鞋带 / crouches to tie a shoelace」
#    → 蹲下露出腿，画出光腿（另外加一句「下身穿长裤」兜底，见 buyershow.LEGS_COVERED_ZH）。
# ④ 1013983863482「针织开衫」抽到「边走边回头 + 低角度斜侧半身」→ 走路配半身机位，画成顺拐。
PLACKET_ACTION_TEXT = ("整理衣襟",)
SLEEVE_PUSH_TEXT = ("把袖子往上推",)
CROUCH_ACTION_TEXT = ("蹲下",)
WALK_ACTION_TEXT = ("边走边", "迈步出门", "拎着纸袋走出")
LONG_GARMENT_TITLE_WORDS = ("大衣", "长款", "中长款", "连衣裙", "半身裙", "长裙", "风衣", "长外套",
                            "羽绒", "棉服", "棉衣")
HALF_BODY_CAMERA_WORDS = ("半身",)
ACTION_SAFE_FALLBACK_ZH = "撩起一缕头发"
ACTION_SAFE_FALLBACK_EN = "tucks a strand of hair behind one ear"
ACTION_SAFE_MAP = (
    ("坐下整理衣襟", "sits down and adjusts the front placket",
     "撩起一缕头发", "tucks a strand of hair behind one ear"),
    ("把袖子往上推了推", "pushes her sleeves up",
     "低头整理袖口", "looks down and straightens her cuffs"),
    ("蹲下系鞋带", "crouches to tie a shoelace",
     "回眸看镜头", "looks back over one shoulder"),
)
WALK_ACTION_EN = ("walks on while glancing back", "steps out for the day",
                  "walks out with a paper bag", "looks down at her phone while walking")
HALF_BODY_CAMERA_EN = ("low oblique half-body shot", "three-quarter half-body angle",
                       "half-body eye-level shot", "eye-level front half-body shot",
                       "from the knee up")
WALK_CAMERA_SAFE_EN = "full-body eye-level shot"


def sleeve_pushable(title: str) -> bool:
    """「把袖子往上推了推」只给「袖长没写明 + 是外套类」的商品。

    2026-12-23（1079385463186「韩式小猫印花长袖T恤」）：这条动作写的是 pushes her sleeves up，
    长袖被推到手臂 → 出图看着就是短袖。所以：标题里能看出袖长（长袖/短袖/无袖/吊带/背心/
    马甲）的一律不排；只有外套类（可以挽袖子那种）才留。
    """
    text = str(title or "")
    if any(word in text for word in ("长袖", "短袖", "无袖", "吊带", "背心", "马甲", "抹胸")):
        return False
    return any(word in text for word in ("外套", "开衫", "大衣", "夹克", "风衣", "衬衫", "衬衣"))


def is_long_garment(title: str) -> bool:
    """长款商品（大衣/长裙/羽绒…）：蹲下会露腿、下摆拖地。"""
    return any(word in str(title or "") for word in LONG_GARMENT_TITLE_WORDS)


def action_blocked(action_zh: str, title: str) -> bool:
    """这条动作配这个商品会把商品画错。"""
    text = str(action_zh or "")
    if any(word in text for word in PLACKET_ACTION_TEXT) and not has_placket(title):
        return True
    if any(word in text for word in SLEEVE_PUSH_TEXT) and not sleeve_pushable(title):
        return True
    if any(word in text for word in CROUCH_ACTION_TEXT) and is_long_garment(title):
        return True
    return False


def sanitize_actions(text: str, title: str) -> str:
    """老场景兜底：把会画错的动作（和「走路 + 半身机位」）按商品换掉。"""
    out = str(text or "")
    if not out:
        return out
    for zh, en, safe_zh, safe_en in ACTION_SAFE_MAP:
        if not action_blocked(zh, title):
            continue
        out = out.replace(en, safe_en).replace(zh, safe_zh)
    walking = any(phrase in out for phrase in WALK_ACTION_EN) or any(
        word in out for word in WALK_ACTION_TEXT)
    if walking:
        for phrase in HALF_BODY_CAMERA_EN:
            if phrase in out:
                out = out.replace(phrase, WALK_CAMERA_SAFE_EN)
    return out


# ---------------------------------------------------------------- 门襟（2026-12-22）
# 1099703819912「撞色圆领毛衣」是套头款，没有门襟也没有纽扣，生成的图却在领口多出两颗扣子：
# 该篇机位抽到「领口与门襟特写」（close-up of the collar and placket），商品锁定段又写着
# 「领口/门襟/纽扣/袖口/下摆」——模型顺着「门襟+纽扣」给套头衫画了个扣子门襟。
# 规则：标题里没有开襟要素（开衫/外套/衬衫/连衣裙…）也不含「扣/拉链/门襟」的商品，
# 不提门襟和纽扣，机位也不能排「领口与门襟特写」。
PLACKET_TITLE_WORDS = ("开衫", "外套", "大衣", "羽绒", "棉服", "棉衣", "夹克", "风衣", "皮衣", "西装",
                       "马甲", "马夹", "背心", "坎肩", "斗篷", "披肩", "衬衫", "衬衣", "连衣裙",
                       "套装", "扣", "拉链", "门襟", "半身裙", "裤")
PLACKET_SAFE_ZH = "领口与肩线特写"
PLACKET_SAFE_EN = "close-up of the collar and shoulder line"
PLACKET_SCENE_REPLACE = (
    ("close-up of the collar and placket", PLACKET_SAFE_EN),
    ("领口与门襟特写", PLACKET_SAFE_ZH),
)


def has_placket(title: str) -> bool:
    """商品有没有门襟/纽扣（开衫、外套、衬衫、连衣裙…）。套头毛衣/T恤 返回 False。

    标题为空/没传时返回 True（保守：不知道是什么就按有门襟的老口径走，别乱改）。
    """
    text = str(title or "").strip()
    if not text:
        return True
    return any(word in text for word in PLACKET_TITLE_WORDS)


def sanitize_placket(text: str, title: str) -> str:
    """套头款（没有门襟）：老场景里的「领口与门襟特写」换成「领口与肩线特写」。"""
    out = str(text or "")
    if not out or has_placket(title):
        return out
    for old, new in PLACKET_SCENE_REPLACE:
        out = out.replace(old, new)
    return out


# ---------------------------------------------------------------- 带图案的商品不拍背面（2026-12-22）
# 运营：「1104034788322 重出的图背面还是全都有图案」。
# 该商品 10 张主图全是正面（胸口、袖口、下摆各几只小羊），背面一张都没有；
# 但那篇机位抽到「过肩视角」（over-the-shoulder），地点又是「衣柜前的镜子」——
# 画面主体是后背 + 镜子里的后背，参考图看不到的东西，模型只能把正面的小羊铺满后背。
# 规则：带散点图案（提花/绣/印花/卡通/字母/撞色…）的商品，**别让镜头对着看不到的背面**：
# 机位不排「过肩 / 镜面自拍」，地点不排带镜子那两处（镜子里照样会露出后背）。
MOTIF_TITLE_WORDS = ("提花", "印花", "刺绣", "绣花", "图案", "卡通", "动物", "花纹", "花朵",
                     "字母", "logo", "涂鸦", "贴布", "徽章", "满印", "撞色", "拼色")
BACKVIEW_CAMERAS = ("过肩视角", "镜面自拍视角", "侧后方视角")  # 2026-12-26 加：侧后方也会把正面图案画到后背
BACKVIEW_LOCATION_WORDS = ("镜",)                       # 衣柜前的镜子 / 卫生间镜子前
BACKVIEW_SAFE_ZH = "正面平视"
BACKVIEW_SAFE_EN = "straight-on eye-level shot"
BACKVIEW_SCENE_REPLACE = (
    ("over-the-shoulder angle", BACKVIEW_SAFE_EN),
    ("Over-the-shoulder angle", "Straight-on eye-level shot"),
    ("过肩视角", BACKVIEW_SAFE_ZH),
    ("mirror selfie angle", BACKVIEW_SAFE_EN),
    ("Mirror selfie angle", "Straight-on eye-level shot"),
    ("镜面自拍视角", BACKVIEW_SAFE_ZH),
    # 2026-12-26：小狗图案毛衣（1074298614645）抽到「侧后方视角」→ 后背被画上黑色小狗。
    ("three-quarter view from behind", BACKVIEW_SAFE_EN),
    ("Three-quarter view from behind", "Straight-on eye-level shot"),
    ("侧后方视角", BACKVIEW_SAFE_ZH),
    # 地点里带镜子：镜子里会露出参考图没拍到的后背（场景句首会大写，两种写法都要换）
    ("in front of a wardrobe mirror", "in front of the wardrobe"),
    ("In front of a wardrobe mirror", "In front of the wardrobe"),
    ("in front of the bathroom mirror", "in the bathroom"),
    ("In front of the bathroom mirror", "In the bathroom"),
    ("衣柜前的镜子", "衣柜前"),
    ("卫生间镜子前", "卫生间里"),
    # 动作里的镜子
    ("turns in front of the mirror", "turns to face the camera"),
    ("Turns in front of the mirror", "Turns to face the camera"),
    ("checks the hem in a mirror", "checks the hem"),
    ("Checks the hem in a mirror", "Checks the hem"),
)


def has_motif(title: str) -> bool:
    """商品是不是「带散点图案」（正面有提花/绣/印花/卡通，参考图常常没拍背面）。"""
    return any(word in str(title or "") for word in MOTIF_TITLE_WORDS)


def sanitize_backview(text: str, title: str = "") -> str:
    """老场景里的「过肩视角 / 镜面自拍 / 镜子地点」换成正面机位（别对着看不到的背面）。

    2026-12-29：原来是「只有标题带图案词的款才换」。1097360813803 的标题是
    「休闲圆领毛衣…」没有任何图案词，但实物正面有大朵雏菊+Pourt toi 字母 → 没被识别成图案款，
    被排到「侧后方视角」后模型把正面的花和字抄到了后背。标题不可靠 → 所有款都换。
    """
    out = str(text or "")
    if not out:
        return out
    for old, new in BACKVIEW_SCENE_REPLACE:
        out = out.replace(old, new)
    return out


# ---------------------------------------------------------------- 下装（2026-12-21）
# 裤子和半身裙以前走的是和上衣一模一样的机位/动作池：机位会排到「半身平视」「过肩视角」
# （从膝盖往上裁，裤子根本看不见），近景还排「领口与门襟特写」「袖口与下摆特写」——
# 裤子没有领口袖口，模型只能瞎编；动作也全是「整理衣襟」「把袖子往上推」这种上装动作。
# 文案侧早有 BOTTOM_CATEGORIES 特判，图这边一直没做。
BOTTOM_TITLE_WORDS = ("裤", "半身裙", "长裙", "短裙", "A字裙", "百褶裙", "包臀裙", "伞裙", "鱼尾裙")
BOTTOM_CAMERA_BANNED = ("半身", "过肩")               # 会裁掉下半身的机位
BOTTOM_CLOSE_BANNED = ("领口与门襟特写", "袖口与下摆特写")   # 下装没有领口袖口
BOTTOM_ACTION_BANNED = ("坐下整理衣襟", "把袖子往上推了推", "把外套搭在手臂上",
                        "整理衣架上的外套", "对镜整理衣摆")     # 上装动作
BOTTOM_ACTIONS = (
    ("手插口袋站着", "stands with her hands in her pockets"),
    ("迈步走上台阶", "walks up a few steps"),
    ("侧身站立看镜头", "stands sideways facing the camera"),
)
# 老场景（已经落库的）里这些机位/近景说法要换成看得见裤子的说法
BOTTOM_SCENE_REPLACE = (
    ("half-body eye-level shot", "full-body eye-level shot"),
    ("three-quarter half-body angle", "full-body eye-level shot"),
    ("low oblique half-body shot", "low-angle full-body shot"),
    ("over-the-shoulder angle", "full-body eye-level shot"),
    ("close-up of the collar and placket", "close-up of the trouser leg and hem"),
    ("close-up of the cuff and hem", "close-up of the trouser leg and hem"),
    ("半身平视", "全身平视"),
    ("斜 45° 半身", "全身平视"),
    ("低角度斜侧半身", "低角度全身"),
    ("过肩视角", "全身平视"),
    ("领口与门襟特写", "裤脚与裤腿特写"),
    ("袖口与下摆特写", "裤脚与裤腿特写"),
)


def is_bottom(title: str) -> bool:
    """商品是不是下装（裤 / 半身裙）。连衣裙是一件的，不算下装。"""
    text = str(title or "")
    if "连衣裙" in text or "连体" in text:
        return False
    return any(word in text for word in BOTTOM_TITLE_WORDS)


def sanitize_bottom(text: str, title: str) -> str:
    """下装：把老场景/提示词里「半身、过肩、领口特写、袖口特写」换成看得见下半身的说法。"""
    out = str(text or "")
    if not out or not is_bottom(title):
        return out
    for old, new in BOTTOM_SCENE_REPLACE:
        out = out.replace(old, new)
    return out


# 时段/天气修饰：接在地点后面，让同一地点在不同篇里也不一样
LOCATION_MODIFIERS = (
    ("清早时分", "in the early morning"),
    ("周末午后", "on a weekend afternoon"),
    ("下班之后", "after work hours"),
    ("刚下过小雨", "just after a light rain"),
    ("傍晚时分", "at dusk"),
    ("早春时节", "in early spring"),
    ("起风的下午", "on a breezy afternoon"),
    ("临近节日", "around the holidays"),
)
# 这几个修饰词自带季节，只有对应季节才允许用（2026-12-24）
SEASON_ONLY_MODIFIERS = {"早春时节": "spring"}

CAMERAS = (
    ("正面平视", "straight-on eye-level shot"),
    ("过肩视角", "over-the-shoulder angle"),
    ("贴地从下往上", "low ground-level upward shot"),
    ("斜 45° 半身", "three-quarter half-body angle"),
    ("长焦压缩背景", "long-lens shot with compressed background"),
    ("手持轻微倾斜", "slightly tilted handheld frame"),
    ("微俯近景", "close-up from slightly above"),
    ("微距质感特写", "macro close-up of the material"),
    ("侧面平视", "side-on eye-level shot"),
    ("侧向中景", "medium shot from the side"),
    ("半身平视", "half-body eye-level shot"),
    ("低角度斜侧半身", "low oblique half-body shot"),
    ("手臂长度随手拍", "casual arm-length handheld shot"),
    ("俯拍平铺", "flat-lay shot from above"),
    ("全身平视", "full-body eye-level shot"),
    ("镜面自拍视角", "mirror selfie angle"),
    # 2026-12-03 扩容：近景只有 2 个机位时，20 条近景必然各重复 10 次
    ("领口与门襟特写", "close-up of the collar and placket"),
    ("袖口与下摆特写", "close-up of the cuff and hem"),
    ("面料纹理贴面特写", "skin-close shot of the fabric texture"),
    # 2026-12-21 下装专用近景（裤/裙没有领口袖口）
    ("裤脚与裤腿特写", "close-up of the trouser leg and hem"),
    ("腰头与口袋特写", "close-up of the waistband and pocket"),
    # 2026-12-22 套头款专用近景（没有门襟，别给模型递「门襟」这个词）
    ("领口与肩线特写", "close-up of the collar and shoulder line"),
    # 2026-12-23 扩容（韩系简约，只增不改）：实测 top5 机位占 62%，全是中景/半身，
    # 补 10 个「构图/近景」机位把画面拉开。
    ("平视正面半身", "eye-level front half-body shot"),
    ("侧后方视角", "three-quarter view from behind"),
    ("高角度俯看人物", "slightly high angle looking down at her"),
    ("门框构图", "framed through a doorway"),
    ("镜子边缘入画", "shot with the mirror edge in frame"),
    ("手部与袖口特写", "close-up of the hands and cuffs"),
    ("肩线特写", "close-up of the shoulder line"),
    ("逆光半身剪影", "backlit half-body silhouette"),
    ("人在画面一侧的远景", "wide shot with her to one side"),
    ("膝以上半身", "from the knee up"),
)
LIGHTS = (
    ("正午明亮树荫光", "bright midday light filtered through leaves"),
    ("玻璃反射的斑驳光", "dappled light bounced off glass"),
    ("黄昏金色侧光", "golden hour side light"),
    ("室内冷白日光灯", "cool white fluorescent indoor light"),
    ("阴雨天的灰调光", "flat grey light of a rainy day"),
    ("台灯与窗光混合光", "mixed desk-lamp and window light"),
    ("阴天漫射光", "soft overcast diffuse light"),
    ("清晨柔和日光", "soft morning daylight"),
    ("温暖午后阳光", "warm late-afternoon sunlight"),
    ("暮色温柔光影", "gentle twilight light"),
    ("室内暖黄灯光", "warm indoor tungsten light"),
    ("上午柔光", "gentle mid-morning light"),
    ("傍晚逆光", "backlight at dusk"),
    ("柔和顶光", "soft overhead light"),
    ("霓虹夜光", "neon night light"),
    # 2026-12-03：室内光原来只有 4 条，和"室内地点"配对后一批里重复十几遍
    ("窗边漫射的室内白光", "diffused indoor daylight by the window"),
    ("柜台上的暖色射灯", "warm spotlights over the counter"),
    ("镜前灯的均匀白光", "even vanity mirror light"),
    ("顶灯与柜下灯带的混合光", "ceiling light mixed with under-cabinet strips"),
    ("落地灯的单点暖光", "a single warm pool from a floor lamp"),
    ("窗边自然光（阴天散射）", "soft overcast daylight from the window"),
    ("空调房里冷白灯的清晰光", "crisp light under cool air-conditioner tubes"),
    # 2026-12-23 扩容（韩系简约，只增不改）：偏阴天/散射/低饱和，避开霓虹射灯一类。
    ("阴天窗边的柔白散光", "soft white overcast light by the window"),
    ("上午十点的清爽日光", "crisp mid-morning daylight"),
    ("午后斜穿过窗帘的柔光", "soft afternoon light slanting through curtains"),
    ("傍晚六点的低饱和暖光", "low-saturation warm light at six in the evening"),
    ("白墙反射的均匀漫射光", "even bounce light off a white wall"),
    ("阴天户外的冷调散射光", "cool diffuse light outdoors under overcast"),
    ("楼间缝隙落下的条状光", "striped light falling through the gap between buildings"),
    ("阴天傍晚的灰蓝光", "grey-blue light on an overcast evening"),
    ("台灯与屏幕混合的柔光", "soft mixed light of a desk lamp and a screen"),
    ("楼道里明亮的冷白散光", "bright cool diffuse light in a corridor"),
    # 2026-12-24：原来这里有一条「冬日正午的低角度暖光」。它是**通用**光线池，任何季节都会抽到 →
    # 春季款试排时出过「春日冬日正午的低角度暖光」这种病句（前缀春日 + 光线自带冬日）。
    # 已挪进 SEASON_LIGHTS["winter"]：只有冬天用得到。
    ("雨前的灰白漫射光", "flat grey diffuse light before rain"),
    ("水面反射上来的白光", "white light reflected up from the water"),
    ("室内靠窗的柔和侧光", "soft side light from a window indoors"),
    # 2026-12-24：补一条季节中性光，通用池维持 36 条（挪走的那条冬日光进了 winter）
    ("临窗的午后散射光", "soft scattered afternoon light by the window"),
)
DETAIL_CLAUSES = (    ("细腻的纱线纹理与门襟细节", "the fine yarn texture and placket detail"),
    ("蓬松的绒感与领口走线", "the fluffy surface and collar stitching"),
    ("利落的剪裁与暗色纽扣", "the clean cut and dark buttons"),
    ("清晰的织纹与袖口收边", "the visible weave and finished cuffs"),
    ("柔和的垂坠感与面料光泽", "the soft drape and fabric sheen"),
    ("整齐的缝线与口袋位置", "the even stitching and pocket placement"),
)
PERSONS = (
    ("苗条", "短直发", "简约", "slim build", "short straight hair", "minimalist"),
    ("娇小", "波波头", "干净", "petite build", "a neat bob haircut", "clean-cut"),
    ("匀称", "长发", "随性", "average build", "long hair", "easygoing"),
    ("高挑", "利落短发", "干练", "tall build", "a short crop", "polished"),
    # 2026-12-17 运营反馈「模特太丰腴」：原来的「微胖 / curvy build」换成匀称偏瘦
    ("匀称", "齐肩卷发", "亲和", "slim build", "shoulder-length waves", "friendly"),
    ("纤细", "低马尾", "温柔", "slender build", "a low ponytail", "gentle"),
)
# 用户 prompts 里的常见地点 → 英文状语
PROMPT_PLACES = {
    "卧室窗边": "by a bedroom window", "卧室": "in a bedroom", "客厅": "in a living room",
    "阳台": "on a balcony", "浴室": "in a bathroom", "厨房": "in a kitchen",
    "玄关": "in an entryway", "衣柜": "in front of a wardrobe", "飘窗": "on a bay window seat",
    "沙发": "on a sofa", "床上": "on the bed", "地毯": "on a rug", "书桌": "at a desk",
    "咖啡店": "outside a streetfront coffee shop", "咖啡馆": "outside a streetfront cafe",
    "便利店": "outside a convenience store", "街头": "on a city street",
    "街边": "on a residential street", "地铁": "near a subway entrance",
    "公园": "in a park", "图书馆": "in a library", "校园": "along a campus corridor",
    "商场": "in a mall", "电梯": "inside an elevator", "门口": "at a doorway",
    "窗边": "by the window", "户外": "outdoors", "露营": "at a campsite",
    "健身房": "in a gym", "办公室": "in an office", "教室": "in a classroom",
    "楼梯": "on a staircase", "走廊": "in a hallway",
}


def _pick(table, title: str):
    for row in table:
        if row[0] in title:
            return row
    return None


JUNK_TITLE_MARKS = ("用户评价", "评价", "买家秀", "问大家", "详情", "参数", "规格")


def title_ok(title: str) -> bool:
    """判断素材库里拿到的标题是不是真的商品名（有些商品存成了「用户评价·100+」）。"""
    text = str(title or "").strip()
    if len(text) < 8:
        return False
    if any(mark in text for mark in JUNK_TITLE_MARKS):
        return False
    return any(row[0] in text for row in CATEGORIES + MATERIALS + COLLARS + STYLES)


VEST_WORDS = ("马甲", "马夹", "坎肩", "背心", "vest")
VEST_WINTER_WORDS = ("羽绒", "棉", "羊羔", "抓绒", "摇粒绒", "加厚", "夹棉", "毛绒", "毛茸",
                     "羊毛", "毛呢", "灯芯绒", "保暖", "棉服", "冬季", "秋冬")
VEST_UNDERWEAR_WORDS = ("内衣", "文胸", "bra", "打底衫", "胸垫", "塑身", "吊带背心")


def vest_kind(title: str = "") -> str:
    """冬季外穿马甲 → "winter"；其它马甲/背心（夏季背心、内衣、西装马甲）→ "other"；不是马甲 → ""。

    2026-12-18：冬季马甲不套袖子，模型会自己给人物穿短袖/无袖内搭，露出上臂——
    手臂一旦裸着，马甲的版型就不可信。只有羽绒/棉/绒/毛/加厚这类**冬装证据**才触发这条规则，
    仅凭「背心」二字不算（夏季背心、内衣沿用原品类规则）。
    """
    text = str(title or "")
    if not any(word in text for word in VEST_WORDS):
        return ""
    folded = text.casefold()
    if any(word.casefold() in folded for word in VEST_UNDERWEAR_WORDS):
        return "other"
    return "winter" if any(word in text for word in VEST_WINTER_WORDS) else "other"


def profile_from_title(title: str, wearer: str = "women") -> dict:
    """只用商品标题做画像（不依赖图像理解）。"""
    text = str(title or "")
    category = _pick(CATEGORIES, text)
    material = _pick(MATERIALS, text)
    collar = _pick(COLLARS, text)
    fit = _pick(FITS, text)
    style = _pick(STYLES, text)
    pattern = _pick(PATTERNS, text)
    detail = _pick(DETAILS, text)
    if detail and detail[0] in ("长袖", "开衩"):
        # 袖长/开衩当「细节」太弱，退回兜底细节
        detail = None

    category_zh = category[1] if category else "单品"
    category_en = category[2] if category else "item"
    sleeveless = ("无袖" in text) or ("背心" in text and "无袖" not in text)
    zh_bits = [row[1] for row in (pattern, style, material, fit, collar) if row]
    en_bits = [row[2] for row in (pattern, style, material, fit, collar) if row]
    features_en = " ".join(en_bits + [category_en]).strip()
    if detail:
        features_en += f" with {detail[2]}"
    features_zh = "".join(zh_bits) + category_zh if zh_bits else category_zh
    if sleeveless:
        # 无袖是硬特征：参考图里是马甲，模型很容易「顺手加袖子」（2026-12-19 P0）
        features_zh += "（无袖，不要加袖子）"
        features_en += ", sleeveless — no sleeves at all"
    # 句子里的短名：材质+品类，太长的主体句会显得像参数播报。
    # 材质词已经包含在品类里就别重复（针织 + 针织衫 → 别写成「针织针织衫」/「knit knit top」）
    material_zh = material[1] if material else ""
    material_en = material[2] if material else ""
    short_zh = category_zh if material_zh and material_zh in category_zh else (
        f"{material_zh}{category_zh}" or category_zh)
    short_en = " ".join([row for row in [
        (material_en if material_en and material_en.lower() not in category_en.lower() else ""),
        category_en] if row])
    return {
        "title": text,
        "category_zh": category_zh,
        "category_en": category_en,
        "features_zh": features_zh,
        "features_en": features_en,
        "short_zh": short_zh,
        "short_en": short_en,
        "collar_zh": collar[1] if collar else "",
        "collar_en": collar[2] if collar else "",
        "fit_zh": fit[1] if fit else "",
        "fit_en": fit[2] if fit else "",
        "material_zh": material[1] if material else "",
        "material_en": material[2] if material else "",
        "style_zh": style[1] if style else "",
        "style_en": style[2] if style else "",
        "pattern_zh": pattern[1] if pattern else "",
        "pattern_en": pattern[2] if pattern else "",
        "wearer": wearer or "women",
        "is_intimate": False,
        "for_children": "童" in text,
        "sleeveless": sleeveless,
        "vest_kind": vest_kind(text),
        "detail_zh": detail[1] if detail else "门襟与走线",
        "detail_en": detail[2] if detail else "front placket and stitching",
    }


def _seed(*parts) -> random.Random:
    key = "|".join(str(part) for part in parts)
    return random.Random(int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:12], 16))


# ----------------------------------------------------------------- 季节推断
WINTER_WORDS = ("羽绒", "棉服", "加厚", "加绒", "抓绒", "羊羔绒", "毛呢", "大衣", "冬季", "秋冬", "冬")
SUMMER_WORDS = ("短袖", "雪纺", "真丝", "吊带", "夏季", "夏", "薄款", "冰丝", "清凉")
SPRING_WORDS = ("早春", "春季", "春款", "春装", "春夏", "春")
AUTUMN_WORDS = ("秋季", "秋款", "秋装", "深秋", "初秋", "春秋", "秋")


def season_of(title: str = "", when=None, default: str = "") -> str:
    """定季节：**先看商品标题的厚薄/季节词，标题没信息才按批次日期**。

    以前是按批次月份定季、标题只在月份窗口内修正，结果 12 月给「夏季短袖T恤」拍买家秀
    会被判成冬季：短袖配上光秃行道树、厚外套围巾、室内暖气（2026-12-06 运营反馈
    「太假」就出在这）。买家秀要像收到货当场拍的，商品的季节比批次月份更该说话。
    when 传 datetime/日期字符串都行；拿不到就用当前时间。
    """
    from datetime import datetime

    text = str(title or "")
    if any(word in text for word in WINTER_WORDS):
        return "winter"
    has_spring = any(word in text for word in SPRING_WORDS)
    has_autumn = any(word in text for word in AUTUMN_WORDS)
    if has_spring or has_autumn:
        # 「春秋款」两季共穿：按后一季（秋）处理，避免出现刚开花的花枝配落叶
        return "autumn" if has_autumn else "spring"
    if any(word in text for word in SUMMER_WORDS):
        return "summer"

    month = None
    if when is not None:
        try:
            month = int(str(getattr(when, "month", "") or str(when)[5:7]))
        except (TypeError, ValueError):
            month = None
    if not month:
        month = datetime.now().month
    if month in (12, 1, 2):
        season = "winter"
    elif month in (3, 4, 5):
        season = "spring"
    elif month in (6, 7, 8):
        season = "summer"
    else:
        season = "autumn"
    return season or default or "autumn"


def _camera_pool(kind: str, style: str = "", bottom: bool = False, placket: bool = True,
                 motif: bool = False):
    """按机位距离取候选，并排掉跟拍摄风格不搭的机位。

    「俯拍平铺」是静物机位，放在人物款上会变成拍地板；「镜面自拍视角」是人物机位，
    放在静物平铺款上不成立。这类硬冲突以前没人管，会直接喂给模型。
    bottom=True（裤/裙）：再排掉「半身/过肩」这类裁掉下半身的机位，以及「领口与门襟特写」
    「袖口与下摆特写」这两种只有上衣才有的近景（2026-12-21）。
    placket=False（套头款没有门襟）：排掉「领口与门襟特写」——不然模型会给套头衫加扣子门襟（2026-12-22）。
    motif=True（带图案）：排掉「过肩视角 / 镜面自拍视角」——参考图只有正面，
    对着后背拍模型只能编图案（2026-12-22）。
    """
    banned = set({"model": {"俯拍平铺"}, "product": {"镜面自拍视角"}}.get(str(style), set()))
    if bottom:
        banned |= {row[0] for row in CAMERAS if any(word in row[0] for word in BOTTOM_CAMERA_BANNED)}
        if kind == "close":
            banned |= set(BOTTOM_CLOSE_BANNED)
    if not placket:
        banned.add("领口与门襟特写")
    if motif:
        banned |= set(BACKVIEW_CAMERAS)
    rows = [row for row in CAMERAS
            if CAMERA_KIND.get(row[0], "mid") == kind and row[0] not in banned]
    if not rows:
        rows = [row for row in CAMERAS
                if CAMERA_KIND.get(row[0], "mid") == kind and row[0] not in banned] or list(CAMERAS)
    return rows


INDOOR_MARKS = ("室内", "展厅", "大堂", "车厢", "图书馆", "商场", "电梯", "店", "室", "房",
                "厨房", "玄关", "衣帽间", "餐厅")
# 明确在户外的地点：靠关键词猜不准（"街边咖啡店门口" 含"咖啡"，但它明明在门外），
# 所以人物/静物两套地点表各列一份户外清单，其余的按室内处理。
OUTDOOR_LOCATIONS = {
    # 人物款（户外）
    "公寓阳台", "老居民楼楼道口", "城市天桥护栏边", "社区花园石板路", "沿街橱窗前",
    "露台绿植旁", "菜市场门口", "江边步道栏杆旁", "小区快递柜旁", "小区广场石凳旁",
    "居民街区", "地铁站出入口旁", "街边咖啡店门口", "公园长椅旁", "便利店门口",
    "校园长廊", "小区楼下花坛边", "停车场出口旁", "小区门口石阶上", "快递驿站门口",
    "小区门口快递柜旁", "楼道台阶上", "楼道拐角处",
    "斑马线旁等红灯", "地铁站台候车线后", "城市街道人行道上", "超市门口推车区",
    # 2026-12-23 扩容里的户外地点（不加进这里会被 _is_indoor 当成室内）
    "天台栏杆边", "屋顶停车区边的栏杆", "校园林荫路", "操场看台上", "安静巷子里的砖墙",
    "老居民楼防盗门前", "地铁出入口玻璃雨棚下", "江边步道的台阶上", "公园木栈道上",
    "公交站候车亭里", "阴天的天桥桥面上", "老街区转角的邮筒旁", "小巷尽头的水泥台阶",
    # 2026-12-25 韩国明洞（户外 4 个；买手店/地下商街是室内，不加）
    "明洞主街的化妆品店橱窗前", "明洞步行街的街头小吃摊旁", "明洞圣堂的红砖墙前",
    "明洞小巷里的咖啡店门口",
    # 静物款（户外/半户外）
    "公园木质长椅上", "阳台木架上", "露营折叠桌上", "庭院木矮凳上",
}
INDOOR_LOCATION_WORDS = ("展厅", "大堂", "车厢", "图书馆", "商场", "电梯", "面包店", "便利店",
                         "咖啡", "菜市场", "影院", "长廊", "楼里", "室内", "房", "馆", "店里")
# 明写着"室内"的光线 / 明写着户外的动作：配错会出现「楼道口 + 室内暖黄灯」
INDOOR_LIGHTS = {
    "室内冷白日光灯", "室内暖黄灯光", "台灯与窗光混合光", "室内暖气暖黄灯映着窗外冷调",
    "窗边漫射的室内白光", "柜台上的暖色射灯", "镜前灯的均匀白光", "顶灯与柜下灯带的混合光",
    "落地灯的单点暖光", "窗边自然光（阴天散射）", "空调房里冷白灯的清晰光",
    # 2026-12-23 扩容里的「室内」光线（不在这个集合里会被当成户外光，只配得到户外地点）
    "阴天窗边的柔白散光", "午后斜穿过窗帘的柔光", "白墙反射的均匀漫射光",
    "台灯与屏幕混合的柔光", "楼道里明亮的冷白散光", "室内靠窗的柔和侧光",
}
# 通用棚光（没有画面特征，谁配都一个样）：排光线时放到池子末尾，同款优先用有特征的光
GENERIC_LIGHTS = ("室内冷白日光灯", "室内暖黄灯光", "柔和顶光")
OUTDOOR_ACTION_WORDS = ("户外", "迈步出门", "拎着纸袋走出", "靠着栏杆远望", "蹲下系鞋带",
                        "台阶上坐下", "靠着栏杆", "等红灯")
INDOOR_ACTION_WORDS = ("对镜", "望向窗外", "坐下整理衣襟", "柜台", "窗台", "衣架",
                       "坐在窗台", "把袖子往上推")
# 需要现场有镜子才成立的动作：地点里没有「镜 / 卫生间 / 衣柜 / 试衣间」就别用
MIRROR_ACTIONS = ("对镜", "对着镜子", "镜前")
# 静物款的动作本来就没有室内外属性，别硬套
PLACE_NEUTRAL_ACTIONS = ("平铺", "折叠", "斜放", "展开", "叠放", "袖子", "衣襟", "挂着",
                         "搭在", "卷起", "堆成", "提起", "立起来", "摊平", "露出", "对折",
                         "垂在", "朝向镜头")

# ---------------------------------------------------------------- 封闭小空间没有家电和家具（2026-12-22）
# 运营发来一张图问「电梯里装空调？」—— 一张电梯对镜自拍里，顶上画了一台壁挂空调 + 天花机。
# 查库确认就是这一句（批次 bs-1797841196-798e7551 / 商品 1100912033122 第 7 篇）：
#   场景：Inside a small elevator under crisp light under cool air-conditioner tubes, … The dry warmth
#         of indoor heating.
# 也就是两条「房间里才有的东西」被配到了电梯上：
#   光线「空调房里冷白灯的清晰光」→ 模型照着画了空调；痕迹「室内暖气烘着的干燥暖意」→ 又画了暖气，
#   空调和暖气还同时在画面里。
# 老规则只挡了「车厢/公交车/出租车/网约车」（light_fits_place 里的 VEHICLE_WORDS），
# 而且从来没管过「当季生活痕迹」和「动作」。这里把「封闭小空间」和「房间专属元素」各列一份，
# 光线 / 痕迹 / 动作三条轴统一按它过滤。
SPARTAN_PLACE_WORDS = ("电梯", "车厢", "公交车", "出租车", "网约车", "长廊", "楼道", "楼梯",
                       "台阶", "更衣", "快递柜", "驿站", "候车", "站台")
# 这些光源要求现场真有：空调、暖气、风扇、窗帘/窗台、落地灯、台灯、柜台射灯、柜下灯带
SPARTAN_BANNED_LIGHT_WORDS = ("空调", "暖气", "风扇", "灯带", "落地灯", "台灯", "射灯", "柜台",
                              "窗边", "窗外", "窗帘", "靠窗",
                              # 2026-12-24：「出租车后排 + 白墙反射的均匀漫射光」→ 车里哪来的白墙
                              "白墙")
# 当季生活痕迹里同样属于「房间」的（电梯里不会有暖气/空调/风扇/窗帘/窗台）
SPARTAN_BANNED_MARK_WORDS = ("暖气", "空调", "风扇", "窗帘", "窗台")
# 动作里点名的家具/台面：现场没有就别排（原来只挡了「衣架」）
# 2026-12-22 二次收紧（运营：「别的轻微不合理……一起收紧」，点名「校园长廊 + 落座户外椅」）：
# 台阶 / 栏杆 / 户外椅 这三种也是**长在地上的道具**，搬不动；翻书和靠墙反过来要求
# 「不是露天/不是服务场所」。
ACTION_NEEDS_PLACE = (
    # 「坐在窗台上」/「转身望向窗外」得真有窗台/窗边 —— 2026-12-23 把裸「窗」收窄了：
    # 新加的「地铁车厢靠窗」也含「窗」，但车厢里没有窗台。
    (("窗台", "望向窗外"), ("飘窗", "窗边", "窗前", "窗台", "靠窗位", "靠窗座位", "落地窗",
                        "后排靠窗")),
    (("柜台",), ("柜台", "店", "超市", "商场", "奶茶", "快餐", "咖啡", "茶水间")),
    (("台阶",), ("台阶", "石阶", "楼梯", "阶梯", "地铁站出入口", "天桥", "楼道")),
    (("栏杆",), ("栏杆", "护栏", "桥", "江边", "阳台", "露台", "楼梯", "楼道")),
    (("户外椅",), ("公园", "花园", "广场", "露台", "庭院", "长椅", "石凳", "草地", "露营",
                "阳台")),
)
# 反之：这些动作在现场「不该有」的东西旁边就不成立
ACTION_BANNED_PLACE = (
    # 露天场所没有墙可靠（公园/花园/广场/江边/天桥/菜市场/斑马线/街区/石阶/花坛/步道/草地）
    (("靠着墙",), ("公园", "花园", "广场", "江边", "天桥", "菜市场", "斑马线", "街区",
                "居民街", "石阶", "花坛", "步道", "草地")),
    # 卫生间/超市/快递驿站/停车场/更衣区/电梯里没人站在那儿翻书
    (("翻书",), ("卫生间", "超市", "菜市场", "快递", "驿站", "停车场", "更衣", "冷柜", "电梯")),
)
# 老场景里动作不成立时换成「不挑地方」的动作（低头回消息：站着就能做）
SAFE_ACTION_ZH = "低头回消息"
SAFE_ACTION_EN = "looks down to answer a text"
# 动作的中文 → 场景英文原句（sanitize 老场景要用）
ACTION_EN_TEXT = {
    "整理衣架上的外套": "tidies the coat on the rack",
    "在台阶上坐下": "takes a seat on the steps",
    "靠着栏杆远望": "leans on the railing and looks out",
    "落座户外椅": "settles into an outdoor chair",
    "侧身靠着墙": "leans against the wall",
    "低头翻书": "flips through a book",
    "坐在窗台上看手机": "sits on the windowsill scrolling her phone",
    "靠着柜台看手机": "leans on the counter checking her phone",
    "转身望向窗外": "turns toward the window",
    "对着镜子转身": "turns in front of the mirror",
    "对镜整理衣摆": "checks the hem in a mirror",
    # 2026-12-25：车厢里站起 / 走路 / 蹲下 / 伸懒腰 的动作（见 VEHICLE_BANNED_ACTION_WORDS）
    "抱着手臂站着": "stands with her arms loosely folded",
    "边走边回头": "walks on while glancing back",
    "边走边低头看手机": "looks down at her phone while walking",
    "迈步出门": "steps out for the day",
    "拎着纸袋走出": "walks out with a paper bag",
    "伸懒腰转身": "stretches and turns around",
    "蹲下系鞋带": "crouches to tie a shoelace",
    "蹲下看鞋": "crouches to look at her shoes",
}
# 2026-12-25 运营发图：「这套图你排查下提示词怎么回事，人在车内站立起来了」
# （1035236906287 第 6 篇：出租车后排 +「边走边回头 walks on while glancing back」→ 人物站在出租车里）。
# 车厢/网约车/公交/地铁这些位置只能坐着：站着、走路、蹲下、伸懒腰的动作一律不排。
VEHICLE_BANNED_ACTION_WORDS = ("站着", "边走边", "迈步出门", "拎着纸袋走出", "蹲下", "伸懒腰")
# 电梯里站着没问题，但走路 / 蹲下 / 伸懒腰同样不成立
TIGHT_PLACE_BANNED_ACTION_WORDS = ("边走边", "迈步出门", "拎着纸袋走出", "蹲下", "伸懒腰")
# 小空间里没有「拉开距离」和「趴地上」的余地（2026-12-22 审计：228 条轴里 65 条）
SPARTAN_CAMERA_BANNED = ("长焦压缩背景", "贴地从下往上")


def is_spartan_place(location_zh: str) -> bool:
    """是不是「封闭小空间」：装不了空调/暖气，也没有落地灯、柜台、窗台这类家具。"""
    return any(word in str(location_zh or "") for word in SPARTAN_PLACE_WORDS)


def place_zh_of(location: str) -> str:
    """把场景 axes 里的英文地点（"inside a small elevator"）换回中文地名；找不到就返回空串。

    老场景的动作校验要用中文地名（规则全是按中文关键词写的）；认不出来就别改，
    宁可不换动作也不要按错地点乱换。
    """
    text = str(location or "").strip()
    if not text:
        return ""
    for row in (*LOCATIONS_MODEL, *LOCATIONS_PRODUCT):
        if row[1] == text:
            return row[0]
    return ""


def action_place_ok(action_zh: str, location_zh: str) -> bool:
    """这条动作在这个地点成不成立（道具/家具规则；室内外与镜子另算）。"""
    text = str(action_zh or "")
    place = str(location_zh or "")
    # 2026-12-24 运营发图：「在车内的坐到车外去了」—— 出租车后排 +「侧身靠着墙 leans against the wall」，
    # 模型没墙可靠就让人坐到了车外。封闭小空间（车厢/电梯/楼道/楼梯/候车亭…）没有能靠的墙，
    # 也没有门框可倚。原来 ACTION_BANNED_PLACE 里只挡了公园/广场这类露天场所。
    if is_spartan_place(place) and any(word in text for word in ("靠着墙", "门框")):
        return False
    # 2026-12-25：「人在车内站立起来了」—— 车厢/网约车只能坐着，站着/走路/蹲下/伸懒腰都不成立；
    # 电梯里站着正常，但走路/蹲下/伸懒腰不行。
    if any(word in place for word in VEHICLE_WORDS) and any(word in text for word in VEHICLE_BANNED_ACTION_WORDS):
        return False
    if "电梯" in place and any(word in text for word in TIGHT_PLACE_BANNED_ACTION_WORDS):
        return False
    for words, place_words in ACTION_NEEDS_PLACE:
        if any(word in text for word in words):
            return any(key in place for key in place_words)
    for words, banned in ACTION_BANNED_PLACE:
        if any(word in text for word in words):
            return not any(key in place for key in banned)
    return True


# 2026-12-22 二次（运营：「电梯里面你自己动动脑子，怎么会有这种空调呢？」）：
# 上一条只改了**新排的场景**，可已经落库的场景句子一个字没变——重出同一篇时
# build_prompt 还是把那句「under crisp light under cool air-conditioner tubes」原样发给即梦。
# 查库确认：1100912033122 第 7 篇 12-22 11:50 重出（在修复之后），提示词里依旧是空调 + 暖气。
# 所以这里把老场景里的「房间专属」光线/当季痕迹按地点换掉（封闭小空间才动）。
PLACE_FIXTURE_LIGHT_REPLACE = (
    ("crisp light under cool air-conditioner tubes", "cool white fluorescent indoor light"),
    ("cool white light inside an air-conditioned room", "cool white fluorescent indoor light"),
    ("diffused indoor daylight by the window", "soft indoor light"),
    ("soft overcast daylight from the window", "soft indoor light"),
    ("warm spotlights over the counter", "soft indoor light"),
    ("ceiling light mixed with under-cabinet strips", "cool white fluorescent indoor light"),
    ("a single warm pool from a floor lamp", "warm indoor tungsten light"),
    ("mixed desk-lamp and window light", "warm indoor tungsten light"),
    ("warm indoor heating lamp against a cold window", "warm indoor tungsten light"),
    ("warm indoor lamp against a grey-blue autumn sky", "warm indoor tungsten light"),
    # 2026-12-24：出租车后排里的「even bounce light off a white wall」→ 车里没有白墙
    ("even bounce light off a white wall", "cool white fluorescent indoor light"),
)
# 当季痕迹整句删掉（电梯/车厢里没有暖气、空调、风扇、窗帘、窗台上的绿植）
PLACE_FIXTURE_MARK_REMOVE = (
    "the dry warmth of indoor heating",
    "the cool hum of air-conditioning indoors",
    "the breeze from a small fan indoors",
    "strong light through sun-bleached curtains",
    "fresh shoots on a windowsill plant",
)
PLACE_FIXTURE_LIGHT_ZH = {
    "空调房里冷白灯的清晰光": "室内冷白日光灯",
    "空调房里偏冷的白炽光": "室内冷白日光灯",
    "窗边漫射的室内白光": "室内冷白日光灯",
    "窗边自然光（阴天散射）": "室内冷白日光灯",
    "顶灯与柜下灯带的混合光": "室内冷白日光灯",
    "柜台上的暖色射灯": "室内暖黄灯光",
    "落地灯的单点暖光": "室内暖黄灯光",
    "台灯与窗光混合光": "室内暖黄灯光",
    "室内暖气暖黄灯映着窗外冷调": "室内暖黄灯光",
    "室内暖灯配窗外灰蓝天光": "室内暖黄灯光",
    # 2026-12-24：出租车里「白墙反射的光」→ 换成车厢里成立的光
    "白墙反射的均匀漫射光": "室内冷白日光灯",
}
PLACE_FIXTURE_MARK_ZH = (
    "室内暖气烘着的干燥暖意",
    "室内空调吹出的凉意",
    "屋里风扇吹动的衣角",
    "晒得发白的窗帘透进强光",
    "窗台上绿植刚冒出的新芽",
)


def sanitize_place_fixtures(text: str, location_zh: str) -> str:
    """封闭小空间的老场景：把「空调房/暖气/落地灯/窗帘」这类房间专属光线和当季痕迹换掉。

    只在 is_spartan_place(地点) 时动手；拿不到地点（空串）也不动。
    """
    out = str(text or "")
    place = str(location_zh or "")
    if not out or not place or not is_spartan_place(place):
        return out
    lowered = out.lower()
    for phrase, replacement in PLACE_FIXTURE_LIGHT_REPLACE:
        if phrase in lowered:
            out = re.sub(re.escape(phrase), replacement, out, flags=re.IGNORECASE)
            lowered = out.lower()
    for phrase in PLACE_FIXTURE_MARK_REMOVE:
        if phrase in out.lower():
            out = re.sub(r"\s*" + re.escape(phrase) + r"\.", "", out, flags=re.IGNORECASE)
    for old, new in PLACE_FIXTURE_LIGHT_ZH.items():
        out = out.replace(old, new)
    for phrase in PLACE_FIXTURE_MARK_ZH:
        out = re.sub(r"[，。]?" + re.escape(phrase) + r"[，。]?", "", out)
    return re.sub(r"\s{2,}", " ", out).strip()


def sanitize_action_props(text: str, location_zh: str) -> str:
    """老场景里动作点名的道具现场没有（电梯里整理衣架、公交上靠着柜台、外卖口蹲着翻书…）→ 换成安全动作。

    location_zh 为空时不动（拿不到地点就别乱改）。
    """
    out = str(text or "")
    place = str(location_zh or "")
    if not out or not place:
        return out
    for action_zh, en_phrase in ACTION_EN_TEXT.items():
        if en_phrase not in out or action_place_ok(action_zh, place):
            continue
        out = out.replace(en_phrase, SAFE_ACTION_EN)
    return out


def _is_indoor(location_zh: str) -> bool:
    text = str(location_zh)
    if text in OUTDOOR_LOCATIONS:
        return False
    if any(word in text for word in INDOOR_LOCATION_WORDS):
        return True
    return text not in OUTDOOR_LOCATIONS


def _action_fits(action_zh: str, indoor: bool, location_zh: str = "") -> bool:
    text = str(action_zh)
    if any(word in text for word in PLACE_NEUTRAL_ACTIONS):
        return True
    if any(word in text for word in RACK_ACTION_WORDS):
        # 「整理衣架上的外套」得现场真有衣架：公交车后排/地铁/电梯/图书馆里不可能有
        # （2026-12-18 出过「公交车后排…tidies the coat on the rack」→ 模型在车厢里画了一排衣架）
        return any(key in str(location_zh) for key in RACK_PLACE_WORDS)
    if not action_place_ok(action_zh, location_zh):
        # 2026-12-22「电梯里装空调」同一类：动作点名的家具/道具现场没有就别排
        # （实测出过「电梯间里…sits on the windowsill」「校园长廊…落座户外椅」）
        return False
    if any(word in text for word in MIRROR_ACTIONS):
        # 「对着镜子转身」得现场真有镜子：小区快递柜旁没有
        return any(key in str(location_zh) for key in ("镜", "卫生间", "衣柜", "试衣间"))
    if any(word in text for word in OUTDOOR_ACTION_WORDS):
        return not indoor
    if any(word in text for word in INDOOR_ACTION_WORDS):
        return indoor
    return True


def _light_fits(light_zh: str, indoor: bool) -> bool:
    return (str(light_zh) in INDOOR_LIGHTS) == indoor


def _mark_for(season: str, location_zh: str, index: int):
    """按「室内 / 室外」挑当季生活痕迹，避免出现「地铁车厢里…光秃的行道树」。

    室内没有合适的痕迹时**宁可不加**：以前 pool 为空会退回全量痕迹，结果把
    「阳光把地面晒得发白」塞进了电梯里（2026-12-06 实测）。
    2026-12-22：封闭小空间（电梯/车厢/楼道…）再排掉「房间专属」的痕迹——
    「室内暖气烘着的干燥暖意」落在电梯上，模型就画了暖气片（和空调同框）。
    """
    marks = list(SEASON_MARKS.get(season) or ())
    if not marks:
        return None
    indoor = _is_indoor(location_zh)
    indoor_set = [row for row in marks
                  if any(word in row[0] for word in INDOOR_MARKS)
                  or any(word in row[0] for word in ("暖气", "空调", "风扇", "窗帘"))]
    outdoor_set = [row for row in marks if row not in indoor_set]
    pool = indoor_set if indoor else outdoor_set
    if indoor and is_spartan_place(location_zh):
        pool = [row for row in pool
                if not any(word in row[0] for word in SPARTAN_BANNED_MARK_WORDS)]
    if not pool:
        return None
    return pool[index % len(pool)]


def _is_outerwear_mark(mark) -> bool:
    """这条「当季生活痕迹」是不是把外套/围巾套在人物身上。

    2026-12-06 实测：7 月的短袖 T 恤排在 12 月出图，冬季痕迹里的「厚外套的毛领和围巾」
    直接给人物裹上羽绒服+羊毛围巾，商品本体被挡住。商品本身不是外套时就不该出现这类痕迹。
    """
    if not mark:
        return False
    text = f"{mark[0]} {mark[1] if len(mark) > 1 else ''}".lower()
    return any(word in text for word in ("外套", "羽绒", "大衣", "围巾", "coat", "puffer",
                                         "jacket", "scarf"))


# ---------------------------------------------------------------- 天色冲突（2026-12-15）
# 光线和「当季生活痕迹」是两条独立抽的轴，以前没人管它们配不配：
# 实测拼出过「golden hour side light … bare street trees under a pale grey sky」，
# 出图天是阴的、墙上却打着金色夕阳，一眼假。这里给光线和痕迹各标一个「天色」，配不上就换一条痕迹。
_SKY_OVERCAST = ("阴", "雨", "漫射", "散射", "散光", "灰调", "多云", "雪后")
_SKY_SUN = ("阳光", "金色", "正午", "斑驳", "碎光", "长影", "逆光", "顶光", "清爽日光", "柔和日光", "上午柔光")
_SKY_DUSK = ("暮", "夜", "霓虹", "街灯", "天色发蓝", "傍晚", "黄昏")


def light_sky(light_zh: str) -> set:
    """光线的天色标签：{'overcast' / 'sun' / 'dusk'}，可能同时有两个（如「傍晚逆光」= sun+dusk）。
    室内光、判断不了的返回空集（空集和任何痕迹都不冲突）。"""
    text = str(light_zh or "")
    if text in INDOOR_LIGHTS:
        return set()
    tags = set()
    if any(word in text for word in _SKY_OVERCAST):
        tags.add("overcast")
    elif any(word in text for word in _SKY_SUN):  # 「阴」优先：阴天就不再算晴
        tags.add("sun")
    if any(word in text for word in _SKY_DUSK):
        tags.add("dusk")
    return tags


# 痕迹 → 它不能和哪些天色同时出现
_MARK_SKY_CONFLICT = (
    (("灰白天空",), {"sun"}),                         # 灰白天空 ≠ 晴天直射光
    (("晒得发白", "树影浓密"), {"overcast", "dusk"}),  # 要有大太阳
    (("天色暗得早",), {"sun"}),                       # 傍晚暗天 ≠ 明亮日光（「傍晚逆光」两个标签都有，也排掉）
    (("雨后的水痕",), {"sun"}),
)


def mark_fits_light(mark, light_zh: str) -> bool:
    if not mark:
        return True
    tags = light_sky(light_zh)
    if not tags:
        return True
    text = str(mark[0])
    for words, banned in _MARK_SKY_CONFLICT:
        if any(word in text for word in words) and tags & banned:
            return False
    return True


# ---------------------------------------------------------------- 厚外套 × 地点（2026-12-15）
# 实测：羽绒服被排进「健身房更衣区」、配上哑铃，看着像摆拍。厚外套在家里对镜试穿 / 玄关出门
# 都是真实买家秀，但「窝在沙发上 / 厨房做饭 / 健身房」穿着羽绒服不合常理，这类地点直接不排。
HEAVY_OUTERWEAR_TITLE = ("羽绒", "棉服", "棉衣", "大衣", "毛呢", "派克", "皮草", "冲锋衣", "羊羔毛外套")
HEAVY_OUTERWEAR_BANNED_LOCATIONS = {
    "健身房更衣区", "厨房操作台旁", "客厅沙发上", "卧室床边地毯上", "飘窗上坐着",
    "朋友家的客厅", "公司工位旁", "办公室茶水间", "奶茶店店内座位", "快餐店靠窗座位",
}


# ---------------------------------------------------------------- 机位 / 光源 × 地点（2026-12-15）
# 「镜面自拍视角」得现场有镜子（和 MIRROR_ACTIONS 一个口径；电梯、玄关、更衣室通常都有镜子），
# 实测出过「公交车后排 + 镜面自拍」。车里也不会有落地灯、台灯、柜台射灯这类家具灯。
MIRROR_CAMERAS = ("镜面自拍",)
MIRROR_PLACE_WORDS = ("镜", "卫生间", "衣柜", "试衣间", "电梯", "玄关", "更衣")
VEHICLE_WORDS = ("车厢", "公交车", "出租车", "网约车")
FIXTURE_LIGHT_WORDS = ("落地灯", "台灯", "射灯", "镜前灯", "灯带", "柜台")
# 「整理衣架上的外套」这类动作要求现场有衣架/衣柜，不能落在公交车、地铁、图书馆这种地方
RACK_ACTION_WORDS = ("衣架",)
RACK_PLACE_WORDS = ("衣柜", "晾衣杆", "试衣间", "更衣", "玄关", "卧室", "阳台")


def camera_fits(camera_zh: str, location_zh: str) -> bool:
    text = str(camera_zh or "")
    place = str(location_zh or "")
    if any(word in text for word in MIRROR_CAMERAS):
        return any(word in place for word in MIRROR_PLACE_WORDS)
    if is_spartan_place(place):
        # 2026-12-22：小空间里没有长焦要的距离，也没有趴在地上拍的余地
        # （审计实测：网约车副驾 / 电梯间里 抽到「长焦压缩背景」「贴地从下往上」）
        if any(word in text for word in SPARTAN_CAMERA_BANNED):
            return False
    return True


def light_fits_place(light_zh: str, location_zh: str) -> bool:
    """光线和地点配不配。

    2026-12-15：车里不会有落地灯/台灯/柜台射灯（实测出过「公交车后排 + 镜面自拍」）。
    2026-12-22（运营「电梯里装空调？」）：封闭小空间连**空调/暖气/风扇**和窗边光都不成立——
    电梯间里配「空调房里冷白灯的清晰光」，模型直接画了一台壁挂空调。
    """
    place = str(location_zh or "")
    light = str(light_zh or "")
    if is_spartan_place(place):
        if any(word in light for word in SPARTAN_BANNED_LIGHT_WORDS):
            return False
        # 「镜前灯的均匀白光」要现场真有镜子；电梯有，车厢/楼道没有
        if "镜前灯" in light and not any(key in place for key in MIRROR_PLACE_WORDS):
            return False
    if any(word in place for word in VEHICLE_WORDS):
        return not any(word in light for word in FIXTURE_LIGHT_WORDS)
    return True


def is_heavy_outerwear(title: str = "", profile: dict | None = None) -> bool:
    text = str(title or "") + str((profile or {}).get("title") or "") \
        + str((profile or {}).get("category_zh") or "")
    return any(word in text for word in HEAVY_OUTERWEAR_TITLE)


def batch_axes(total: int, count: int = 4, style: str = "model", season: str = "winter",
               seed: str = "", need_face: bool = False, outerwear_ok: bool = True,
               heavy_outer: bool = False, title: str = "") -> list[dict]:
    """**整批一次性排好所有场景轴**（洗牌 + 组合去重 + 同款机位有远有近）。

    以前每个轴都是 `index % 表长`，而每个商品的 offset 步长正好等于 count：
    `gcd(4, 8) = 4` → 第 0/2/4/6… 个商品的 4 条动作、天气修饰完全同组，
    这不是巧合而是写死的周期碰撞。这里改成：
      1. 每个轴先用批次种子洗牌（批次之间、重启之间都可复现）；
      2. 按全局序号取，且 (地点, 动作) 组合全批不重复；
      3. 同款第 1 篇必是全身/环境机位、最后一篇必是近景细节，中间用中景。
    返回长度 total 的轴列表，商品 k 取 `[k*count : (k+1)*count]` 这一段。
    """
    total = max(1, int(total))
    count = max(1, int(count))
    rng = _seed("axes", seed, style, season, total, count)
    locations = list(LOCATIONS_MODEL if str(style) == "model" else LOCATIONS_PRODUCT)
    if heavy_outer and str(style) == "model":
        # 厚外套不排「窝沙发 / 厨房 / 健身房」这类穿着它不合常理的地点
        locations = [row for row in locations
                     if row[0] not in HEAVY_OUTERWEAR_BANNED_LOCATIONS] or locations
    actions = list(ACTIONS_MODEL if str(style) == "model" else ACTIONS_PRODUCT)
    if not headwear_ok(title):
        # 商品不是帽子：不许排「抬手整理帽子」——模型会给人戴帽子（见 HEADWEAR_* 注释）
        actions = [row for row in actions if not needs_headwear(row[0])] or actions
    bottom = is_bottom(title)
    placket = has_placket(title)
    # 2026-12-29：图案款判定不再靠标题词（1097360813803 标题没图案词、实物有雏菊印花）。
    # 模型看不到参考图没拍到的背面，背身机位（过肩/侧后方）就会把正面的花/字画到背上。
    # 一律按「可能有图案」处理：不走背身机位、不排带镜子的地点。
    motif = has_motif(title) or str(style) == "model"
    # 2026-12-23：会把这个商品画错的动作直接不排（套头款整理衣襟 / 非长袖推袖子 / 长款蹲下）
    actions = [row for row in actions if not action_blocked(row[0], title)] or actions
    if motif and str(style) == "model":
        # 图案款（参考图只有正面）：地点里不要镜子——镜子里照样会露出看不到的后背
        locations = [row for row in locations
                     if not any(word in row[0] for word in BACKVIEW_LOCATION_WORDS)] or locations
    if bottom and str(style) == "model":
        # 下装：去掉上装动作（整理衣襟/推袖子/搭外套），补几条能看见裤子的动作
        actions = ([row for row in actions if row[0] not in BOTTOM_ACTION_BANNED]
                   + list(BOTTOM_ACTIONS)) or actions
    wide, close, mid = (_camera_pool("wide", style, bottom, placket, motif),
                        _camera_pool("close", style, bottom, placket, motif),
                        _camera_pool("mid", style, bottom, placket, motif))
    if need_face:
        # 口罩/贴纸/涂鸦都要脸在画面里：领口/袖口/面料特写这类机位抽到就白瞎了，
        # 所以这种模式下不再安排 close 机位（用它时一律换成中景）。
        close = list(mid)
    # 季节专用光线排前面：保证一个商品 4 篇里至少 2 篇是当季天色
    lights = list(SEASON_LIGHTS.get(season) or SEASON_LIGHTS["autumn"]) + list(LIGHTS)
    persons = tuple(PERSONS) + tuple(PERSONS_EXTRA)
    marks = list(SEASON_MARKS.get(season) or ())
    for pool in (locations, actions, wide, close, mid, lights):
        rng.shuffle(pool)
    persons = list(persons)
    rng.shuffle(persons)
    rng.shuffle(marks)
    out = []
    used_pairs = set()
    for index in range(total):
        slot = index % count
        if slot == 0:  # 每换一个商品，重置"同款内不许重复"的记录
            slot_actions, slot_lights, slot_families = set(), set(), set()
            camera = wide[(index // count) % len(wide)]
        elif count >= 3 and slot == count - 1:
            camera = close[(index // count) % len(close)]
        else:
            camera = mid[(index + index // count) % len(mid)]
        location = action = None
        # 两轮：先要求「(地点,动作) 全批唯一」且「同款内动作不重复」，
        # 排不满再放宽成只要求全批唯一（池子小的时候才会走到第二轮）。
        # 2026-12-29：全款禁背身机位后要连带去掉 3 个「镜子」地点（池子小了），原来「同款家族不重复 +
        # 全批(地点,动作)不重复」两档不够用，会退回完全放松 → 同款两篇落同一家居。加一档：
        # 宁可(地点,动作)偶尔重复，也要保证同款内家族/动作不重复。
        for strict, strict_pairs in ((True, True), (True, False), (False, False)):
            for attempt in range(len(locations) * len(actions)):
                candidate_loc = locations[(index + attempt) % len(locations)]  # 2026-12-29：原步长7在地点池=91(7×13)时只走13个地点 → 同款家族重复；改步长1
                candidate_indoor = _is_indoor(candidate_loc[0])
                pool = [row for row in actions
                        if _action_fits(row[0], candidate_indoor, candidate_loc[0])] or actions
                # 注意步长：这里必须是 1。用 `index * 3` 这类步长时，步长与池长的
                # 最大公约数会把可选值压缩成 池长/gcd 个（26 条动作配步长 3 只剩 7 个），
                # 这正是原来"动作重复"的同一个坑。
                candidate_act = pool[(index + attempt) % len(pool)]
                if strict_pairs and (candidate_loc[0], candidate_act[0]) in used_pairs:
                    continue
                if strict and candidate_act[0] in slot_actions:
                    continue
                if strict and location_family(candidate_loc[0]) in slot_families:
                    # 2026-12-23：同款几篇不落同一「视觉家族」（家居/店铺/楼内/街道/公共室内/交通）——
                    # 咖啡店 vs 面包店、小区广场 vs 小区快递柜在模型眼里是同一张背景
                    continue
                location, action = candidate_loc, candidate_act
                used_pairs.add((candidate_loc[0], candidate_act[0]))
                break
            if location is not None:
                break
        if location is None:  # 组合用尽的极端情况：退回顺序取
            location = locations[index % len(locations)]
            action = actions[(index * 3) % len(actions)]
        slot_actions.add(action[0])
        slot_families.add(location_family(location[0]))
        if not camera_fits(camera[0], location[0]):
            # 没镜子的地方不用「镜面自拍」：同一档距离里换下一个机位
            same_kind = {"wide": wide, "close": close}.get(CAMERA_KIND.get(camera[0], "mid"), mid)
            start = same_kind.index(camera) if camera in same_kind else 0
            camera = next((row for row in same_kind[start + 1:] + same_kind[:start]
                           if camera_fits(row[0], location[0])), camera)
            if not camera_fits(camera[0], location[0]):
                camera = next((row for row in mid if camera_fits(row[0], location[0])), camera)
        if any(word in action[0] for word in WALK_ACTION_TEXT) and any(
                word in camera[0] for word in HALF_BODY_CAMERA_WORDS):
            # 2026-12-23：走路动作不许配半身机位（1013983863482 出了「顺拐」）——
            # 身体被裁一半还带步伐，模型就把手脚画到同一侧
            camera = next((row for row in wide
                           if not any(word in row[0] for word in HALF_BODY_CAMERA_WORDS)
                           and camera_fits(row[0], location[0])), camera)
        location_indoor = _is_indoor(location[0])
        light_pool = [row for row in lights if _light_fits(row[0], location_indoor)
                      and light_fits_place(row[0], location[0])] or lights
        # 2026-12-23：通用棚光（室内冷白日光灯 / 室内暖黄灯光 / 柔和顶光）排到池子末尾，
        # 同款几篇优先吃「有特征的光」（窗边、台灯、灯带、镜头光）——「光线要跟着场景走」
        light_pool.sort(key=lambda row: row[0] in GENERIC_LIGHTS)
        # 同款内光线也不许重复：从旋转后的池子里挑第一个没用过的
        shift = index % len(light_pool)
        rotated = light_pool[shift:] + light_pool[:shift]
        light = next((row for row in rotated if row[0] not in slot_lights), rotated[0])
        slot_lights.add(light[0])
        mark = None
        if str(style) == "model":
            # 按 index 轮转候选痕迹，挑第一条「和光线天色不冲突、也不给非外套裹外套」的；
            # 一条都配不上就不加（宁缺毋滥，和 _mark_for 的口径一致）
            for step in range(len(SEASON_MARKS.get(season) or ()) or 1):
                candidate = _mark_for(season, location[0], index + step)
                if candidate is None:
                    break
                if _is_outerwear_mark(candidate):
                    # 2026-12-26 运营：「1064449125614 这种叠穿搭配出图效果非常不好」——
                    # 这条「厚外套的毛领和围巾 a heavy coat with a wool scarf」连开衫都被套了一件大外套+围巾，
                    # 把商品遮住了。这个痕迹一律不排（不管商品是不是外套）。
                    continue
                if not mark_fits_light(candidate, light[0]):
                    continue
                mark = candidate
                break
        anchor_zh, anchor_en = anchor_for(location[0], index)
        out.append({
            "location_zh": location[0], "location_en": location[1],
            "action_zh": action[0], "action_en": action[1],
            "camera_zh": camera[0], "camera_en": camera[1],
            "light_zh": light[0], "light_en": light[1],
            "person": persons[index % len(persons)] if str(style) == "model" else None,
            # 人物款才加"当季生活痕迹"（裹外套/哈气）；静物平铺加了会出人物
            "mark": mark,
            "anchor_zh": anchor_zh, "anchor_en": anchor_en,
            "family": location_family(location[0]),
            "season": season,
            "shot": CAMERA_KIND.get(camera[0], "mid"),
        })
    return out


def brief(axes: dict, profile: dict, style: str = "model") -> str:
    """把轴拼成一句**中文场景简述**，交给素材大师当 prompts 用。

    素材大师的 `prompts[篇]` 就是场景锚点：以前我们只在用户手填时才传，
    所以 20 个商品各自独立规划，最后撞成 5 种光线 / 17 个地点。
    现在整批轴在本地排好，用中文简述喂进去，多样性就由中台兜住了。
    """
    season = str(axes.get("season") or "")
    light = str(axes.get("light_zh") or "")
    place = str(axes.get("location_zh") or "")
    camera = str(axes.get("camera_zh") or "")
    mark = axes.get("mark")
    mark_zh = str(mark[0]) if mark else ""
    season_zh = SEASON_ZH_PREFIX.get(season, "")
    # 光线本身已经写了「冬日/盛夏」就别再加季节前缀，否则变成"冬天冬日暮光"
    light_has_season = any(word in light for word in ("冬", "春", "夏", "秋"))
    if str(style) == "model":
        person = axes.get("person") or ("匀称", "长发", "随性", "", "", "")
        body = f"一位{person[1]}、{person[2]}风格的年轻女性{axes.get('action_zh') or ''}"
    else:
        body = f"{profile.get('short_zh') or '单品'}{axes.get('action_zh') or ''}"
    head = light if light_has_season or not season_zh else f"{season_zh}{light}"
    bits = [head, place, body]
    if mark_zh:
        bits.append(mark_zh)
    bits.append(camera)
    return "，".join(bit for bit in bits if bit)


def plan(profile: dict, count: int, style: str = "product", prompts: Iterable[str] = (),
         seed: str = "", offset: int = 0, axes: list[dict] | None = None) -> dict:
    """生成 count 条场景。

    axes：`batch_axes()` 已经排好的整批轴，本商品取自己那一段直接用（推荐路径）。
    不传就按 offset 现算（老调用方式，仍然保持"同一商品内地点不重复"）。
    """
    count = max(1, int(count))
    offset = max(0, int(offset or 0))
    prompts = [str(item).strip() for item in (prompts or []) if str(item or "").strip()]
    rng = _seed(seed or profile.get("title", ""), style, count, *prompts)
    is_model = str(style) == "model"
    maker = _scene_model if is_model else _scene_product
    if axes:
        # 整批轴已排好：直接按轴生成句子，prompt 只影响措辞不改轴
        scenes = []
        for index, row in enumerate(axes[:count]):
            prompt = prompts[index] if index < len(prompts) else None
            scenes.append(maker(rng, profile, index, prompt, axes=row))
        while len(scenes) < count:
            scenes.append(maker(rng, profile, len(scenes), None,
                               axes=axes[len(scenes) % len(axes)]))
        return {
            "scenes": scenes,
            "product": {
                "features": profile["features_en"],
                "wearer": profile.get("wearer") or "women",
                "is_intimate": bool(profile.get("is_intimate")),
                "for_children": bool(profile.get("for_children")),
                "season": (axes[0] or {}).get("season") if axes else "",
            },
            "source": "local",
            "unit_points": 0,
        }
    bank = LOCATIONS_MODEL if is_model else LOCATIONS_PRODUCT
    scenes: list[dict] = []
    used_locations: set[str] = set()
    # 序号只往前走：既保证全批轮转不撞，又保证同一商品内地点不重复。
    # （以前 dedupe 时把 index 改成 index % len(bank)，把轮转打乱了，反而更雷同）
    cursor = offset
    guard = 0
    while len(scenes) < count and guard < len(bank) * 4 + count * 4:
        guard += 1
        prompt = prompts[len(scenes)] if len(scenes) < len(prompts) else None
        scene = maker(rng, profile, cursor, prompt)
        cursor += 1
        if scene["axes"]["location"] in used_locations:
            continue
        used_locations.add(scene["axes"]["location"])
        scenes.append(scene)
    return {
        "scenes": scenes,
        "product": {
            "features": profile["features_en"],
            "wearer": profile.get("wearer") or "women",
            "is_intimate": bool(profile.get("is_intimate")),
            "for_children": bool(profile.get("for_children")),
        },
        "source": "local",
        "unit_points": 0,
    }


def _en_place(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if text in PROMPT_PLACES:
        return PROMPT_PLACES[text]
    # 取最长的命中的地名，剩下没识别的部分保留在中文里（英文不硬塞）
    hits = [(key, value) for key, value in PROMPT_PLACES.items() if key in text]
    if hits:
        hits.sort(key=lambda row: len(row[0]), reverse=True)
        return hits[0][1]
    return "in a natural everyday setting"


EN_PREPOSITIONS = ("in ", "on ", "at ", "by ", "near ", "outside ", "inside ", "under ",
                   "over ", "beside ", "against ", "along ", "across ", "front ")


def _is_english(text: str) -> bool:
    """判断提示词是不是英文（字母为主、几乎没有汉字）。"""
    letters = sum(1 for char in text if char.isascii() and char.isalpha())
    chinese = sum(1 for char in text if "\u4e00" <= char <= "\u9fff")
    return letters >= 3 and chinese == 0


def _prompt_anchor(raw: str) -> dict:
    """把用户提示词变成场景锚点：
    - 中文地名（卧室窗边）→ 用词表翻成英文状语；
    - 英文提示词（bedroom window / sunlit cafe patio）→ **原样**交给模型，不做语法改写；
    - 认不出的中文 → 原样保留。
    """
    text = str(raw or "").strip()
    if not text:
        return {"kind": "none", "zh": "", "en": ""}
    if _is_english(text):
        return {"kind": "en", "zh": text, "en": text}
    en = _en_place(text)
    if en and not en.startswith("in a natural everyday setting"):
        return {"kind": "zh_mapped", "zh": text, "en": en}
    return {"kind": "raw", "zh": text, "en": text}


def _scene_product(rng: random.Random, profile: dict, index: int, prompt: str | None,
                   axes: dict | None = None) -> dict:
    anchor = _prompt_anchor(prompt or "")
    if axes:
        # 整批轴已排好：地点/动作/机位/光线都按轴来，prompt 只作为"额外要求"加一句
        loc_zh, loc_en = axes["location_zh"], axes["location_en"]
        action_zh, action_en = axes["action_zh"], axes["action_en"]
        camera_zh, camera_en = axes["camera_zh"], axes["camera_en"]
        light_zh, light_en = axes["light_zh"], axes["light_en"]
        prop_zh, prop_en = PROPS[index % len(PROPS)]
        use_prop = rng.random() < 0.5
        clause_zh, clause_en = rng.choice(DETAIL_CLAUSES)
        body_zh = profile["short_zh"] if rng.random() < 0.75 else profile["features_zh"]
        body_en = "the " + (profile["short_en"] if rng.random() < 0.7 else profile["features_en"])
        mark = axes.get("mark")
        mark_en = str(mark[1]) if mark else ""
        en = (f"{loc_en[0].upper() + loc_en[1:]}, {body_en} {action_en}"
              + (f" beside {prop_en}" if use_prop else "")
              + f" under {light_en}."
              + (f" {mark_en[0].upper() + mark_en[1:]}." if mark_en else "")
              + f" A {camera_en} captures {clause_en}.")
        zh = (f"{(SEASON_ZH_PREFIX.get(axes.get('season'), ''))}{light_zh}，{loc_zh}，"
              f"{body_zh}{action_zh}"
              + (f"，旁边放着{prop_zh}" if use_prop else "")
              + f"，{camera_zh}拍出{clause_zh}。")
        return {
            "zh": zh,
            "en": re.sub(r"\s+", " ", en).strip(),
            "axes": {"location": loc_en, "action": action_en, "camera": camera_en,
                     "light": light_en, "prop": prop_en, "shot": axes.get("shot"),
                     "season": axes.get("season")},
        }
    if anchor["kind"] == "none":
        loc_zh, loc_en = LOCATIONS_PRODUCT[index % len(LOCATIONS_PRODUCT)]
    else:
        loc_zh, loc_en = anchor["zh"], anchor["en"]
    action_zh, action_en = ACTIONS_PRODUCT[index % len(ACTIONS_PRODUCT)]
    camera_zh, camera_en = CAMERAS[(index * 5) % len(CAMERAS)]
    light_zh, light_en = LIGHTS[(index * 7) % len(LIGHTS)]
    prop_zh, prop_en = PROPS[index % len(PROPS)]
    use_prop = rng.random() < 0.55
    clause_zh, clause_en = rng.choice(DETAIL_CLAUSES)
    body_zh = profile["short_zh"] if rng.random() < 0.75 else profile["features_zh"]
    body_en = "the " + (profile["short_en"] if rng.random() < 0.7 else profile["features_en"])
    if anchor["kind"] == "en":
        # 英文提示词：原样当成「Setting — …」交给模型，绝不改写它的措辞
        zh = (f"场景：{anchor['zh']}。{light_zh}下，{body_zh}{action_zh}"
              + (f"，旁边放着{prop_zh}" if use_prop else "")
              + f"，{camera_zh}拍出{clause_zh}。")
        en = (f"Setting — {anchor['en']}. The {profile['short_en']} {action_en}"
              + (f" beside {prop_en}" if use_prop else "")
              + f" under {light_en}. A {camera_en} captures {clause_en}.")
        return {
            "zh": zh,
            "en": re.sub(r"\s+", " ", en).strip(),
            "axes": {"location": anchor["en"], "action": action_en, "camera": camera_en,
                     "light": light_en, "prop": prop_en, "prompt_mode": "verbatim"},
        }
    style = rng.randrange(3)
    if style == 0:
        zh = (f"{light_zh}下，{loc_zh}，{body_zh}{action_zh}"
              + (f"，旁边放着{prop_zh}" if use_prop else "")
              + f"，{camera_zh}拍出{clause_zh}。")
        en = (f"{loc_en[0].upper() + loc_en[1:]}, {body_en} {action_en}"
              + (f" beside {prop_en}" if use_prop else "")
              + f" under {light_en}. A {camera_en} captures {clause_en}.")
    elif style == 1:
        zh = (f"{loc_zh}，{light_zh}慢慢铺开，{body_zh}{action_zh}，"
              f"{camera_zh}记录下{clause_zh}。")
        en = (f"{loc_en[0].upper() + loc_en[1:]} in {light_en}, {body_en} {action_en}. "
              f"A {camera_en} records {clause_en}.")
    else:
        zh = (f"{light_zh}里，{loc_zh}，{body_zh}{action_zh}"
              + (f"，{prop_zh}就在旁边" if use_prop else "")
              + f"，{camera_zh}对准{clause_zh}。")
        en = (f"Under {light_en}, {body_en} {action_en} {loc_en}"
              + (f" with {prop_en} nearby" if use_prop else "")
              + f". A {camera_en} focuses on {clause_en}.")
    return {
        "zh": zh,
        "en": re.sub(r"\s+", " ", en).strip(),
        "axes": {"location": loc_en, "action": action_en, "camera": camera_en,
                 "light": light_en, "prop": prop_en},
    }


PERSONS_EXTRA = (
    ("高挑", "及腰长直发", "清冷", "tall", "long straight hair", "composed"),
    ("匀称", "齐耳短发", "利落", "slim", "chin-length bob", "neat"),
    ("纤细", "中长卷发", "温柔", "slender", "mid-length curls", "gentle"),
    ("娇小", "高马尾", "活泼", "petite", "a high ponytail", "lively"),
    ("标准", "低丸子头", "知性", "average build", "a low bun", "bookish"),
    ("偏瘦", "微卷短发", "酷感", "lean", "short wavy hair", "edgy"),
    ("高挑", "半扎长发", "清爽", "tall", "half-tied long hair", "fresh"),
    ("匀称", "空气刘海", "甜美", "slim", "wispy bangs", "sweet"),
    # 2026-12-03 扩容：人物轴原来只有 14 种，80 篇里每人重复 6 次
    ("纤细", "黑色长直发", "安静", "slender", "long black hair", "quiet"),
    ("高挑", "侧分短发", "干练", "tall", "side-parted short hair", "crisp"),
    ("匀称", "低双马尾", "灵动", "average build", "low twin ponytails", "playful"),
    ("偏瘦", "蓬松短卷", "随性", "lean", "fluffy short curls", "casual"),
    ("娇小", "齐肩内扣", "温婉", "petite", "shoulder-length inward curl", "soft"),
    ("标准", "中分低马尾", "沉稳", "average build", "a middle-parted low ponytail", "calm"),
)

# 机位分三类：同款的几篇必须「有全身/环境、有近景细节」，不能全是一个距离
CAMERA_KIND = {
    "全身平视": "wide", "侧向中景": "wide", "长焦压缩背景": "wide", "低角度斜侧半身": "wide",
    "过肩视角": "wide", "斜 45° 半身": "wide",
    "微距质感特写": "close", "微俯近景": "close",
    "领口与门襟特写": "close", "袖口与下摆特写": "close", "面料纹理贴面特写": "close",
    "裤脚与裤腿特写": "close", "腰头与口袋特写": "close", "领口与肩线特写": "close",
    # 2026-12-23 扩容的 10 个机位（不写的会落到 mid）：远景/半身归 wide，特写归 close
    "平视正面半身": "mid", "侧后方视角": "wide", "高角度俯看人物": "mid",
    "门框构图": "wide", "镜子边缘入画": "mid", "手部与袖口特写": "close",
    "肩线特写": "close", "逆光半身剪影": "mid", "人在画面一侧的远景": "wide",
    "膝以上半身": "mid",
}

# ----------------------------------------------------------------- 季节轴（2026-12-03 新增）
# 以前 5 种光线全是「时刻」，没有任何季节信息：12 月拍冬装，prompt 里一个「冬」字都没有。
SEASONS_ZH = {"winter": "冬天", "spring": "春天", "summer": "夏天", "autumn": "秋天"}
# 句首用的季节前缀（场景句开头就点明季节，模型才会拍出当季感）
SEASON_ZH_PREFIX = {"winter": "冬日", "spring": "春日", "summer": "盛夏", "autumn": "深秋"}
SEASON_LIGHTS = {
    "winter": (
        ("冬日清晨的冷白散光", "cold pale winter morning light"),
        ("雪后阴天的柔和散射光", "soft diffused light after snow"),
        ("午后低角度暖光拉出长影", "low warm winter afternoon light with long shadows"),
        ("室内暖气暖黄灯映着窗外冷调", "warm indoor heating lamp against a cold window"),
        ("傍晚天色发蓝的冬日暮光", "blue-hour twilight on a winter evening"),
        # 2026-12-24：从通用 LIGHTS 挪过来（原来春季款会抽到「春日冬日正午的…」）
        ("冬日正午的低角度暖光", "low warm winter midday light"),
    ),
    "spring": (
        ("春日雨后湿润的柔光", "soft wet light after a spring shower"),
        ("樱花季斑驳的树影光", "dappled blossom-season light"),
        ("上午通透的清爽日光", "clear bright mid-morning spring light"),
        ("傍晚略带粉调的暖光", "warm pink-tinged spring dusk light"),
        ("阴天散开的漫射光", "flat diffused light under spring overcast"),
    ),
    "summer": (
        ("盛夏正午的强烈顶光", "harsh overhead midsummer light"),
        ("午后雷阵雨后的清凉逆光", "cool backlight after an afternoon thunderstorm"),
        ("空调房里偏冷的白炽光", "cool white light inside an air-conditioned room"),
        ("傍晚街灯刚亮的暖调光", "warm dusk light as streetlights come on"),
        ("树荫下被过滤的碎光", "fragmented light filtered through summer foliage"),
    ),
    "autumn": (
        ("深秋斜照的金色侧光", "golden side light of late autumn"),
        ("落叶时节的暖棕调光", "warm brown-toned light in leaf-fall season"),
        ("秋日清晨微凉的白光", "cool pale light of an autumn morning"),
        ("室内暖灯配窗外灰蓝天光", "warm indoor lamp against a grey-blue autumn sky"),
        ("多云的秋日下午漫射光", "diffused light on a cloudy autumn afternoon"),
    ),
}
# 季节的生活痕迹：不加这条，模型只会拍「干净棚拍感」，看不出季节。
# 2026-12-06 运营反馈「画面里一片雾气太假」：原来的「空气里带冷感的哈气」会被模型画成
# 满屏白雾/柔焦光晕，所以这一条换成不起雾的冬季痕迹。
SEASON_MARKS = {
    "winter": (("背景里光秃的行道树与灰白天空", "bare street trees under a pale grey sky"),
               # 2026-12-26：这条「厚外套的毛领和围巾」连开衫都被套上大外套+围巾，已从池里删掉
               ("室内暖气烘着的干燥暖意", "the dry warmth of indoor heating"),
               # 2026-12-26：这条也被 _is_outerwear_mark 判为「给人物套外套」，选的时候总被跳过，直接删
               ),
    "spring": (("风里有点湿润的凉意", "a damp chill in the breeze"),
               ("背景有刚开的花枝", "freshly blooming branches in the background"),
                              ("地面还留着雨后的水痕", "rain-wet pavement still glistening"),
               ("窗台上绿植刚冒出的新芽", "fresh shoots on a windowsill plant")),
    "summer": (("阳光把地面晒得发白", "sunlight bleaching the pavement"),
               ("手里拿着冰饮", "an iced drink in hand"),
               # 2026-12-26 运营：「1072062939368 这种面部都是水」—— 短袖被季判断成夏天→抽到「皮肤微汗」，
               # 模型把脸画得油光水滑。汗渍这个痕迹一律不用。
               ("树影浓密、蝉声很响", "dense leaf shade and loud cicadas"),
               ("室内空调吹出的凉意", "the cool hum of air-conditioning indoors"),
               ("屋里风扇吹动的衣角", "the breeze from a small fan indoors"),
               ("晒得发白的窗帘透进强光", "strong light through sun-bleached curtains")),
    "autumn": (("风里有凉意", "a cool snap in the breeze"),
               ("地上散着落叶", "fallen leaves scattered on the ground"),
                              ("傍晚天色暗得早", "an early-darkening evening sky")),
}



def _scene_model(rng: random.Random, profile: dict, index: int, prompt: str | None,
                 axes: dict | None = None) -> dict:
    anchor = _prompt_anchor(prompt or "")
    if axes:
        # 整批轴已排好：地点/动作/机位/光线/人物都按轴来
        loc_zh, loc_en = axes["location_zh"], axes["location_en"]
        action_zh, action_en = safe_action(axes["action_zh"], axes["action_en"],
                                           profile.get("title") or "")
        camera_zh, camera_en = axes["camera_zh"], axes["camera_en"]
        light_zh, light_en = axes["light_zh"], axes["light_en"]
        person = axes.get("person") or (tuple(PERSONS) + tuple(PERSONS_EXTRA))[index % 20]
        build_zh, hair_zh, mood_zh, build_en, hair_en, mood_en = person
        mark = axes.get("mark")
        mark_en = str(mark[1]) if mark else ""
        prefix = SEASON_ZH_PREFIX.get(str(axes.get("season") or ""), "")
        # 2026-12-23：视觉锚点（地点里具体有什么物件）——模型靠它把「同一个类别」画出不同画面
        anchor_zh = str(axes.get("anchor_zh") or "")
        anchor_en = str(axes.get("anchor_en") or "")
        anchor_tail = f"，{anchor_zh}" if anchor_zh else ""
        zh = (f"{prefix}{light_zh}，{loc_zh}{anchor_tail}，一位{hair_zh}、{mood_zh}风格的年轻女性{action_zh}，"
              f"{camera_zh}展示这件{profile['short_zh']}的上身效果。")
        build_phrase = build_en if build_en.endswith(("build", "fit")) else f"{build_en} build"
        en = (f"{loc_en[0].upper() + loc_en[1:]}{(' ' + anchor_en) if anchor_en else ''} "
              f"under {light_en}, a young Chinese woman in her twenties with {build_phrase}, "
              f"{hair_en} and a {mood_en} vibe {action_en}."
              + (f" {mark_en[0].upper() + mark_en[1:]}." if mark_en else "")
              + f" A {camera_en} captures the {profile['short_en']} she is wearing.")
        return {
            "zh": zh,
            "en": re.sub(r"\s+", " ", en).strip(),
            "axes": {"location": loc_en, "person": f"{build_zh}、{hair_zh}、{mood_zh}",
                     "action": action_en, "camera": camera_en, "light": light_en,
                     "anchor": anchor_en, "family": axes.get("family"),
                     "shot": axes.get("shot"), "season": axes.get("season")},
        }
    if anchor["kind"] == "none":
        loc_zh, loc_en = LOCATIONS_MODEL[index % len(LOCATIONS_MODEL)]
        # 2026-12-24：带季节的修饰词（「早春时节」）只给对应季节用，别让冬装被写成早春
        season_here = season_of(profile.get("title") or "")
        mods = [one for one in LOCATION_MODIFIERS
                if SEASON_ONLY_MODIFIERS.get(one[0], season_here) == season_here]
        mod_zh, mod_en = (mods or list(LOCATION_MODIFIERS))[index % len(mods or LOCATION_MODIFIERS)]
        loc_zh, loc_en = f"{loc_zh}，{mod_zh}", f"{loc_en} {mod_en}"
    else:
        loc_zh, loc_en = anchor["zh"], anchor["en"]
    action_zh, action_en = ACTIONS_MODEL[index % len(ACTIONS_MODEL)]
    action_zh, action_en = safe_action(action_zh, action_en, profile.get("title") or "")
    camera_zh, camera_en = CAMERAS[(index * 5) % len(CAMERAS)]
    light_zh, light_en = LIGHTS[(index * 7) % len(LIGHTS)]
    persons = tuple(PERSONS) + PERSONS_EXTRA
    build_zh, hair_zh, mood_zh, build_en, hair_en, mood_en = persons[index % len(persons)]
    if anchor["kind"] == "en":
        zh = (f"场景：{anchor['zh']}。{light_zh}里，一位{hair_zh}、{mood_zh}风格的年轻女性{action_zh}，"
              f"{camera_zh}展示这件{profile['short_zh']}的上身效果。")
        en = (f"Setting — {anchor['en']}. In {light_en}, a young Chinese woman in her twenties with {build_en}, "
              f"{hair_en} and a {mood_en} vibe {action_en}. A {camera_en} captures the "
              f"{profile['short_en']} she is wearing.")
        return {
            "zh": zh,
            "en": re.sub(r"\s+", " ", en).strip(),
            "axes": {"location": anchor["en"], "person": f"{build_zh}、{hair_zh}、{mood_zh}",
                     "action": action_en, "camera": camera_en, "light": light_en,
                     "prompt_mode": "verbatim"},
        }
    zh = (f"{light_zh}里，{loc_zh}，一位{hair_zh}、{mood_zh}风格的年轻女性{action_zh}，"
          f"{camera_zh}展示这件{profile['features_zh']}的上身效果。")
    en = (f"{loc_en[0].upper() + loc_en[1:]} in {light_en}, a young Chinese woman in her twenties with {build_en}, "
          f"{hair_en} and a {mood_en} vibe {action_en}. A {camera_en} captures the "
          f"{profile['features_en']} she is wearing.")
    return {
        "zh": zh,
        "en": re.sub(r"\s+", " ", en).strip(),
        "axes": {"location": loc_en, "person": f"{build_zh}、{hair_zh}、{mood_zh}",
                 "action": action_en, "camera": camera_en, "light": light_en},
    }
