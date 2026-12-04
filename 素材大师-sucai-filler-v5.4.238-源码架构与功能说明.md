# 素材大师 5.4.238 安装包与实现说明

## 1. 版本与阅读范围

| 项目 | 内容 |
| --- | --- |
| 安装包 | `sucai-filler-v5.4.238.zip` |
| 扩展程序 | 素材大师 5.4.238，Chrome Manifest V3 |
| 核对日期 | 2026-11-25 |
| ZIP SHA-256 | `c72ac6cdb0c7387795944826270881ab6ef80b4e72b0e11b8f676985e8abb02b` |
| 包内条目 | 231 个文件、3 个目录。包含 207 个 JS、10 个 CSS、5 个 HTML、2 个 JSON、2 个 TXT 和 5 个图片或字体资源 |
| 完整性 | 所有 ZIP 条目均通过 CRC 检查。`sucai-install.json` 列出的 230 个文件均通过逐文件 SHA-256 比对。清单自身为第 231 个文件，签名真实性需要可信公钥另行验证 |
| 验证方式 | 安装包静态阅读、跨文件调用追踪和文件完整性核对。线上页面行为、实店发布、审核结果及远端服务内部实现需要另外验证 |

文中的 `文件:行号` 对应 ZIP 内原文件，行号从 1 开始。业务脚本按功能、数据和调用链归纳。压缩依赖按暴露能力和实际调用点说明，图片、字体与样式按用途登记。第 13 节列出压缩包全部条目。

**光合一键发布的实际机制**是让操作者在侧栏或素材大师网站发起任务，由扩展打开或复用浏览器里的光合创作页，上传素材、尝试带商品并提交。用户可以省去手动打开光合的操作，扩展仍依赖对应店铺的登录状态、光合页面和发布控件。当前包的成功回执主要来自页面状态，源码链路未见官方作品 ID 回传及审核回查。详见第 7 节。

## 2. 扩展结构

```mermaid
flowchart LR
  Panel["侧栏、设置、图筐、审核与售后页"]
  Worker["扩展后台 Service Worker"]
  Store["扩展本地状态、队列和日志"]
  Merchant["已登录的千牛、素材中心和光合页面"]
  Frames["业务 iframe 与素材选择器"]
  Site["素材大师网站及其服务"]
  Media["素材文件、图片空间和本地下载"]

  Panel <--> Worker
  Worker <--> Store
  Worker <--> Merchant
  Merchant <--> Frames
  Worker <--> Site
  Worker <--> Media
```

| 层 | 职责 | 源码 |
| --- | --- | --- |
| 扩展清单 | 声明权限、46 组页面脚本注入规则、侧栏、设置页、后台及更新来源 | `manifest.json:4`、`:8`、`:24`、`:51`、`:55` |
| 操作侧栏 | 选择模式、输入商品 ID、确认店铺、查看进度和失败 ID、暂停或停止。工具栏按钮打开侧栏 | `popup.html:49`、`:138`、`:194`，`popup.js:258`、`:3499`，`background.js:1539` |
| 设置 | 账户激活、搜推图文与视频、光合、白底与场景图、本地备份、新品孵化、定时挂机、历史日志 | `options.html:67`、`:122`、`:560`、`:728`、`:899`、`:977`、`:1001`、`:1025`、`:1049`、`:1120`，`options.js:239`、`:962` |
| 后台 | 载入渠道模块、分发扩展消息、控制标签页、调度任务、暂存媒体、上传、记账与故障处理 | `background.js:13`、`:95`、`:295`、`:1542`、`:6448` |
| 内容脚本 | 在指定页面读取商品、表单、弹窗、素材槽位和业务状态。必要时路由到具体 iframe | `content.js:3099`，`iframe_helper.js:24`，`soutui_frame_route.js:17`，`guanghe_helper.js:917` |
| 页面主执行环境 | 部分模块在 MAIN 环境读取页面运行时数据或使用该页面已有能力。普通内容脚本负责 UI 和后台消息 | `manifest.json:70`、`:171`、`:222`，`guanghe_inject.js:20`，`xinpin_series_inject.js:13` |
| 独立扩展页 | 图筐管理采集图、买家秀审核后选择发布、补单退款入口操作 | `gallery.html`、`buyer_show_review.html`、`after_sales.html` |

后台与内容脚本通过 Chrome 扩展消息协作。页面内的临时上下文用于把媒体或任务交给正确页面，实际跑批由后台及其渠道模块管理。浏览器标签页、店铺身份、商品 ID 和业务状态构成不同层次的校验条件。部分流程还会持有工作标签页、指定 iframe 或已有任务的继续执行权。

## 3. 店铺、账户、权限与数据

### 店铺身份与授权

千牛店铺识别综合浏览器会话、工作台可读身份和店铺映射。激活服务负责店铺、安装实例及版本档位绑定，客户端定期复检，并针对受限功能检查许可及当前店铺。素材大师网站会话另用于生成、查询点数和上报。切换账号、浏览器配置文件或店铺之后，不同任务可能需要重新核对。 `activation.js:45`、`:63`、`:188`、`:229`、`:310`、`:405`、`:642`、`:723`，`platform_client.js:32`、`:154`

店铺确认组件识别首次使用、店铺变化与近期多店场景，可弹出核对对话框。光合跑批在开始前还会读取店铺和当天用量。主图视频、F88、商品编辑等各自带有前置核对或重新打开任务后的复核逻辑。 `shop_confirm.js:24`、`:36`、`:145`，`popup.js:3812`、`:3830`，`mainvideo_batch.js:125`，`f88_kuaimaitong_bg.js:47`

### 浏览器权限和数据落点

| 权限或数据 | 作用及范围 | 代码入口 |
| --- | --- | --- |
| `tabs`、`activeTab`、`scripting`、`webNavigation`、`sidePanel` | 打开或复用任务标签页、识别页面和 frame、加载脚本及打开侧栏 | `manifest.json:8`、`:51`，`background.js:1539`、`:5753` |
| `debugger` | 部分商家页面表单、素材选择器使用浏览器调试接口配合输入和点击 | `manifest.json:13`，`guanghe_helper.js:21`、`:35` |
| `cookies`、主机权限、`webRequest` | 读取适用站点的登录身份和会话或观测特定导航故障。清单包含千牛、淘宝、天猫与自家业务站点，另声明广泛的 `<all_urls>` 权限。脚本注入按各组匹配规则生效 | `manifest.json:17`、`:24`、`:58`，`activation.js:45`，`site_network_diag_bg.js:19` |
| `storage`、`unlimitedStorage` | 本地保存队列、处理状态、暂存媒体、进度、使用历史。部分配置使用 Chrome Sync | `manifest.json:11`、`:18`，`progress_journal.js:214`，`background.js:5790`、`:7207` |
| `alarms`、`notifications`、`power`、`downloads` | 定时挂机、告警通知、运行期电源状态和可选下载备份 | `manifest.json:19`，`background.js:7204`、`:7234`，`keep_awake.js:12`，`local_archive.js:32` |
| 素材大师服务 | 接收生成所需的参考媒体或商品上下文，提供图像、视频、文案、状态查询和点数等。另有渠道统计、运行日志和诊断上报路径 | `platform_client.js:154`、`:183`、`:280`、`:486`、`:582`、`:634`，`background.js:7047` |
| 商家与本地媒体 | 商品回填、图片空间或店铺渠道发布使用商家会话。按配置，部分生成图和视频可下载到本地 | `background.js:295`、`:565`、`:1050`，`space_uploader.js:22`，`local_archive.js:32`、`:58` |

素材大师主站访问失败时，扩展具备用于同一服务的备用入口恢复逻辑，并记录失败原因和切换结果。该逻辑服务于素材大师网站，商家端各渠道仍按其店铺身份和页面工作。 `platform_entry.js:13`、`:20`、`:88`，`site_entry_recovery_bg.js:10`，`site_network_diag.js:143`

## 4. 功能入口一览

| 入口 | 实际业务与结果 |
| --- | --- |
| 商品 → 素材中心 | 白底图、透明图、场景图、搜推图文和视频、商品主图视频补缺与回填，各自按素材位或任务结果收口 |
| 商品 → 商机发现 | 扫描趋势商机和可报名商品，按策略提报，受活动上限、资格和平台状态限制 |
| 商品 → 新品运营 | 新品孵化报名、系列新品内容发布，分别使用报名窗和内容发布抽屉 |
| 店铺 → 关注运营 | 创建多品上新或商品清单，选品、文案、发布与同店去重。内容中心列表也用于观察发布结果 |
| 光合中心 | 光合视频、光合图文，支持独立生成及复用搜推内容的相关入口 |
| F88、快麦通、裂变 | 商品或参考图读取、批量生图、新建副本后铺货或在商品页面回填，涉及素材中心、编辑页和独立任务确认 |
| 图筐与素材工具 | 拾图、批抓、尺寸分组、裁剪、文字处理、放大、套版、上传及店铺场景交接 |
| 买家秀与小红书 | 买家秀可先审核再提交。小红书交接目标为草稿 |
| 卖点维护与素材测试 | 按商品生成或填写卖点，另有按素材比例和批次建测试的辅助流程 |
| 售后 | 按买家和选中订单操作符合条件的售后入口，退款结算由商家系统另行处理 |
| 多任务挂机 | 按设置顺序路由若干自动化任务，支持执行额度、定时和通知 |

上表覆盖安装包发现的业务实现。界面可见性和启动条件还受页面匹配、店铺会话、账户档位、远端配置及任务开关影响。 `manifest.json:58`，`popup.html:73`、`:120`、`:138`，`options.html:1049`，`task_mode_storage.js:34`、`:59`

## 5. 素材生产与商品回填

### 基础图、场景图与卖点

- **白底图**。可按设置从图片空间选图、选择第 N 张商品主图或 SKU 图、由 AI 预生成。页面流程打开目标商品行与素材编辑器，选择输入图、生成并保存。AI 白底另有后台绑定路径，读取并匹配商品和目标槽，上传后回读，校验白底位变化和其他位保持原值。指定故障可以回退页面流程，回读校验失败会结束该分支。 `content.js:1103`、`:1148`、`:1197`、`:1851`、`:1982`，`whitebg_api_util.js:33`、`:78`、`:83`，`background.js:9203`
- **透明图**。在素材中心按商品行定位透明图位，页面制作工具可从白底图取输入并完成生成保存。共享页面入口包含目标行定位、弹窗与失败处理。 `content.js:1103`、`:1197`、`:1222`、`:1267`
- **场景图**。支持素材页及场景营销相关路径，按商品记录和空位处理，商品主图进入生成，成品上传后写入对应场景。特定自定义路径对生成状态不明确的条目保留待确认，对本轮额度和商品资格设闸。 `content.js:1286`、`:2327`，`scene_market.js:89`、`:296`、`:677`、`:864`，`scene_material_adapter.js:39`，`scene_image_util.js:58`、`:73`
- **卖点维护与素材测试**。卖点维护按商品行处理文案并观察保存状态。素材测试有独立的任务参数校验、按比例和批次识别素材、页面建测试和结果判断。 `material_tending.js:438`、`:740`、`:745`，`material_test_util.js:22`、`:41`，`material_test_helper.js:42`、`:66`

### 素材选择与生成

商品图片来源包括商家页当前商品或 SKU 图片、商品详情、图片空间、图筐及人工选择的参考图。不同入口分别做身份、比例、槽位、是否有图和是否可读校验。通用图筐抓取会扫描整页图片与背景，结果可能包含推荐图。商品专用读取从对应主图区或 SKU 区取图。视频参考图有比例优先和主图序号轮替，选中的位置不可用时按规则回退。 `video_ref_images.js:11`、`:46`、`:54`，`options.html:600`、`:607`、`:609`，`fission_grab_reader.js:28`、`:47`，`content.js:1233`，`page_grabber.js:20`

素材大师服务承担 AI 生图、复刻、图生视频、提示词或文案等能力，客户端上传参考图、保存任务 ID、轮询、获取媒体结果，并按渠道送往图片空间、素材槽或发布页。Banana 模块管理待提交、进行中、已完成和失败任务，可对部分产物继续分配槽位，并在停止时给已提交任务排空机会。客户端有服务中断、提交结果不明、点数及校验失败的处置分支。 `platform_client.js:280`、`:307`、`:358`、`:398`、`:448`、`:486`、`:585`，`banana_pipeline.js:10`、`:35`、`:86`、`:128`，`content.js:5092`、`:5610`

## 6. 搜推、千牛视频与素材复用

| 路径 | 输入与执行 | 回执与约束 |
| --- | --- | --- |
| 搜推图文 | 在素材中心筛商品和可用槽位，支持自定义 ID、类目和批次。按配置取商品图或 AI 生图，处理成待填图文，再在素材窗口选图、填文案并提交 | 有槽位数量、素材识别、空位、图片上传和提交账本检查。部分配置只生成并保存到图片空间。商品主图模式不足 3 张会跳过。结果可进入其他已启用渠道 |
| 搜推视频 | 可用商品已有主图视频、生成视频，或先找已有视频再补 AI。参考主图、模型、时长和比例可配置 | 受商品可用槽、素材与模型可用性限制。配置可以把已成功的片同步给主图视频通道 |
| 千牛商品主图视频 | 自定义 ID 批次需要出售中商品和可用参考图。生成和上传可并行，回填前校验店铺，进入商品视频槽确认 | 平台可能处于转码或审核。提交结果不明时保留素材、等待核对，部分分支避免重复上传 |
| 快速 AI 视频补缺 | 素材相关页面的另一入口，优先处理同店已有待发布的生成任务，再选缺视频商品和图片，逐条生成或发布 | 识别平台生成额度与发布上限。与自定义主图视频批次分别调度 |
| 搜推清理与日报 | 按清理策略和商品范围操作既有内容，记录条目与状态。日报采集搜推统计 | 清理会改变商家内容。日志记录处理结果、失败原因及部分未知状态 |

搜推图文证据为 `content.js:3977`、`:4182`、`:5092`、`:10587`、`:11084`，`soutui_helper.js:92`，`soutui_ledger_util.js:23`。搜推视频证据为 `options.html:560`、`:607`、`:717`，`content.js:9208`、`:10257`，`soutui_video_pipe.js:29`、`:55`。主图视频证据为 `mainvideo_batch.js:199`、`:261`、`:298`、`:394`、`:426`，`sucai_video_slot_main.js:842`、`:943`、`:1006`。快速视频见 `quick_video_helper.js:106`、`:456`、`:514`、`:573`。清理和日报见 `soutui_cleanup.js` 和 `soutui_daily_report.js:51`。

这份包的时长、比例和参考图是渠道和模型设置。比如搜推选项包含 8 秒与 10 秒文案，客户端还加载模型时长和比例策略。报告里的实现说明只适用于该扩展版本，工作台此前确定的“商品图剪辑 8 秒、取 4 张主图”仍应由工作台自己的生成配置执行。 `options.html:607`、`:631`、`:633`，`options.js:149`、`:453`，`video_runtime_policy.js:18`、`:75`

## 7. 光合一键发布

### 视频主链路

```mermaid
flowchart LR
  A["侧栏选店与选品<br/>或接收已有视频"] --> B["核对店铺、候选与额度"]
  B --> C["下载或生成视频<br/>暂存媒体与发布文案"]
  C --> D["打开或复用光合创作页<br/>等待发布表单"]
  D --> E["上传、填文案<br/>尝试关联商品"]
  E --> F["点击发布并观察页面结果"]
  F --> G["已提交、失败或待核对"]
```

1. **选品与配额**。从已登录的千牛商品列表读取现场数据，按日期或指定商品 ID 筛选。批次会核对店铺、商品信息、可用主图和光合当天额度。
2. **准备媒体**。可生成新片或复用搜推素材。生成路径挑选参考图，准备文案和任务，轮询后下载 MP4。包内还提供基于 WebCodecs 的本地 MP4 处理模块。
3. **投递发布页**。后台复用或创建光合创作页，等待发布框架就绪，再交给页面助手。当前批次的可见调用路径是对就绪视频逐条调用同一发布函数。源码另有多视频表单部分，未观察到当前跑批从该入口调用。
4. **填写与提交**。页面助手上传暂存视频、填写标题和描述，尝试带商品。部分配置还涉及话题、音乐与声明。提交之后观察页面提示、跳转或表单重置。
5. **统计与回执**。扩展按店铺保存本地处理记录，可回报成功数及读当天额度。图文和视频共享额度计算，缺远端配额时按本地记录及默认额度估算。当前包观察到的回执字段不足以当作光合官方作品 ID、审核通过或公开可见状态。 `guanghe_pic_util.js:121`、`:191`

源码见 `guanghe_inject.js:20`、`:139`，`content.js:12690`，`popup.js:3830`、`:3861`，`guanghe_video_grok.js:60`，`guanghe_video.js:13`，`background.js:436`、`:5704`、`:5753`、`:5790`、`:6073`，`guanghe_helper.js:917`、`:993`，`guanghe_storage.js:23`、`:39`，`platform_client.js:183`、`:238`。

### 图文、跨页面交接和接口边界

- 光合图文支持复用搜推素材与独立生成。按额度和配置安排生成、文案与图组，进入光合图文表单。停止时可保留已经生成的待发条目供续跑，复用资产时可以跳过重复生图。 `options.html:728`、`:775`，`guanghe_pic_batch.js:72`、`:164`、`:264`，`guanghe_pic_helper.js`，`guanghe_pic_util.js:35`
- 既有视频可通过扩展内部的页面交接进入单品光合路径。这一入口包含本地暂存和去重。安装包还在自家站点和本机地址注入裂变相关桥接，扫描结果未发现可供任意外部工作台直接调用的公共光合发布入口。 `manifest.json:302`、`:439`，`guanghe_video_slot_main.js:43`、`:86`，`background.js:8940`、`:8959`，`fission_grab_bridge.js:51`、`:188`
- “协议”在本包涉及不同操作。千牛列表读取包含页面运行时数据通道，素材大师服务接收生成、额度查询和成功统计。在本版本的实际光合发布链路，最终提交发生在已登录的创作页面。未找到官方 TOP 光合发布网关、相应授权调用及通用外部扩展消息入口。 `manifest.json`，`guanghe_inject.js:20`、`:139`，`platform_client.js:183`、`:238`，`background.js:5753`，`guanghe_helper.js:917`

### 需要实店验证的分支

| 观察 | 依据与对回执的影响 |
| --- | --- |
| 商品关联失败后仍可进入提交步骤 | 部分选品候选和关联核验根据页面变化与标题判断，关联异常被捕获后继续。带货场景需要在提交前核对目标商品是否已关联。 `guanghe_helper.js:368`、`:458`、`:923` |
| 一键触发后可能出现光合标签页 | 后台在缺页时创建活跃标签页，并等待所需发布框架。 `background.js:5753`、`:5787` |
| 页面交接中的自动提交标记有断点 | 发起侧读取并传出提交偏好，接收侧的可见调用直接进入单品发布。静态证据不足以保证该入口能仅填表或存草稿。 `guanghe_video_slot_main.js:69`、`:86`，`background.js:8959`、`:8969` |
| “成功”以页面结果为准 | 普通单品发布通过成功提示、跳转或表单状态推断结果。此处没有验证出作品 ID、审核状态或公开链接。 `guanghe_helper.js:993`、`:1023` |

## 8. 商机发现、新品与店铺运营

| 功能 | 主流程 | 状态与边界 |
| --- | --- | --- |
| 趋势提报 | 扫描趋势卡片，打开抽屉，按商品资格和策略选品。支持逐行、批次处理与精细商品匹配 | 页面提示、审核中或已通过可作为对应提报结果。活动额度满、商品无资格或列表不稳定时退出或记录失败。 `trend_submit.js:197`、`:254`、`:568`、`:805`、`:1204`、`:1337`、`:1647` |
| 新品孵化 | 遍历可报名商品，按开始日期偏移选择日期，配额满后按配置换日期或跳过 | 有日期、分页与批次安全上限。成功提示或报名窗关闭会走成功分支，长时间无结果有待确认信息。 `options.html:1025`，`xinpin_incubate.js:624`、`:649`、`:668`、`:744` |
| 系列新品 | 在新品行打开“发布系列新品内容”抽屉，生成短标题、使用原商品标题作为文案并只带当前商品 | 提交后用页面回执及商品状态复核，区分成功、待确认、失败和跳过。 `xinpin_series.js:231`、`:371`、`:396`、`:468`、`:558`、`:618` |
| 关注运营 | 多品上新、商品清单，可按当前店铺选品或自定义 ID，按组生成内容并在发布前复核 | 维护本店当日处理与点击记录，发布后缺强回执的条目归未确认。 `popup.js:4359`、`:4436`，`follow_ops.js:199`、`:348`、`:454`、`:540`，`follow_ops_util.js:53`、`:82` |
| 多任务挂机 | 将启用模块折叠成若干阶段，各自路由到素材、卖点、趋势或新品页面。支持手动与定时 | 累计成功、失败、跳过和额度，已有一轮运行时会跳过新定时。依据配置和店铺授权起跑。 `task_mode_storage.js:59`，`background.js:6381`、`:6405`、`:6448`、`:7204`、`:7234` |

## 9. 商品裂变、主图推送与 F88

- **商品裂变**从商品详情或商家编辑会话读取商品身份、主图、详情和可用 SKU 数据，组织交给素材生成与后续发布页的资料。天猫和淘宝各有发布页助手，处理目标商品核对、标题、款号、图片与 SKU 回填、详情图等，并依据表单响应或后续页面报告结果。单条任务有独立监视记录。 `fission_grab_reader.js:28`、`:47`，`fission_grab_orch.js:10`、`:101`、`:145`，`push_pusher.js:41`、`:79`，`push_pusher_taobao.js:31`，`fission_publish_util.js:26`、`:41`，`single_fission_monitor.js:30`
- **主图推送与 SKU 回填**按当前商家和商品定位目标比例或颜色。主图推送根据第二次读取的槽位变化核对替换是否生效，设有自动提交条件。SKU 流程使用颜色、尺码及条目映射，包含上传、保存和回读路径，需核对页面目标与写入范围。 `tmall_main_image_pusher.js:105`、`:153`、`:195`，`fission_sku_backfill.js:12`、`:26`，`sku_backfill_util.js:32`、`:42`，`sku_backfill_api.js:31`、`:42`，`sku_backfill_orch.js:12`、`:61`
- **F88 素材流程**有试穿装修和搜推页面分支。读取商品或 SKC 素材、参考图与选定方案，生成图文并填入当前任务；后台和侧栏跟踪各阶段产物与失败。 `f88_tryon.js`，`f88_tryon_util.js:17`、`:56`，`f88_soutui.js:39`，`f88_soutui_util.js:13`，`f88_seeding_util.js:16`、`:34`
- **F88 快麦通**有独立的表单、后台编排、页面适配、接口封装和任务回查。预检确定来源商品和账号、套次、目标店铺及运费模板。标准图组产齐后创建副本，按套组填图、保存和铺货。客户端可回读副本图片和铺货任务，给缺图、保存失败及结果未知分别赋状态。副本或铺货结果未知时保留记录供回查。 `f88_kuaimaitong_popup.js:14`、`:25`，`f88_kuaimaitong_bg.js:47`、`:94`、`:103`、`:121`、`:211`、`:386`，`f88_kuaimaitong_api.js:258`、`:351`，`f88_kuaimaitong_publish.js:27`、`:36`、`:45`，`f88_kuaimaitong_query.js:10`

## 10. 图筐、买家秀、小红书和售后

| 功能 | 实际工作方式 | 源码 |
| --- | --- | --- |
| 图筐 | 从当前页拾取或批抓图片，按尺寸或比例入槽，保留溢出项。支持裁剪、图片加字、放大、图套布局与交给图片空间或生成工具 | `page_grabber.js:13`、`:20`，`gallery.js:71`、`:87`、`:108`、`:322`，`gallery_logic.js:12`、`:38`，`gallery_suite_bg.js:50`、`:160`、`:345`，`edit-template.js:51` |
| 买家秀 | 配置商品和每品篇数，处理参考图与场景规划，生成四图和文案，上传到图片空间。支持直接提交或先在扩展审核页挑选篇与图片再发布，区分未知与失败 | `buyer_show_util.js:23`、`:146`、`:174`，`buyer_show_batch.js:165`、`:202`、`:465`、`:501`、`:599`、`:652`，`buyer_show_review.js`，`seed_pic_helper.js` |
| 小红书 | 从网页结果入队，在同一浏览器的已登录千帆店铺逐条填写图片、标题、正文和话题并保存草稿。成功交接后更新任务与计费，停止或连续失败保留尚未处理的素材 | `fission_grab_orch.js:970`、`:1031`，`xhs_note_batch.js:20`、`:86`，`xhs_note_helper.js:61`、`:124`、`:140`，`xhs_note_util.js:28` |
| 补单退款入口 | 按买家查询并列出符合条件的交易，操作者选择后逐单检查交易与条目仍有效，逐项打开仅退款和退货退款入口，并观察平台结果 | `after_sales_panel.js:47`、`:116`，`after_sales_orders.js:14`，`after_sales_runner.js:47`、`:51`，`after_sales_dom.js:79`、`:85` |

## 11. 任务状态、恢复与诊断

| 机制 | 行为与适用范围 |
| --- | --- |
| 工作归属和去重 | 素材中心任务争用时校验执行归属。不同流程结合当前页、商品、日期、任务或提交标识去重。页面刷新或恢复后按渠道重新校验，避免跨店接续。 `material_worker_owner.js:34`、`:44`，`dispatch_once.js:12`、`:28`，`guanghe_storage.js:15`、`:23`，`soutui_ledger_util.js:23` |
| 暂停、结束与排空 | 面板区分停止阶段，支持传递停止请求。部分生成队列会保留已发往生成服务的任务并等待完成，把可复用结果留到后续阶段。 `popup.js:3472`、`:3499`，`content.js:6641`、`:6651`、`:6674`，`banana_pipeline.js:35`、`:44` |
| 需人工核对 | 检测验证码或弹出校验时记录现场与状态，部分运行等待人工处理后恢复。强回执缺失、页面只能确认提交、商品身份变化和平台审核是不同情形，后续状态由各渠道判据决定。 `captcha_watcher.js:65`、`:107`、`:122`，`background.js:7133`、`:7185`，`mainvideo_batch.js:394` |
| 页面可靠性 | 监测页面心跳、掉线、标签页加载及运行状态，根据条件等待、重新连接或恢复工作页，部分流程保护上传中的标签页。 `freeze_watchdog.js:46`、`:68`、`:214`，`tab_revive_util.js:16`，`soutui_watchdog.js:17`，`tab_load_diag_util.js:39` |
| 日志与上报 | 侧栏提供常规日志、进度和失败 ID，可导出诊断。部分日志分段归档，诊断和运营上报经素材大师服务。扩展也有按配置发送异常告警的路径。 `popup.html:209`、`:222`，`progress_journal.js:214`、`:496`，`run_log_archive.js:30`、`:85`，`diag_report_util.js:61`、`:94`，`background.js:7047`、`:7103`，`wx_alert.js:38` |

各渠道的“生成完成”“已填入”“已提交”“审核通过”和“发布可见”可能来自不同系统、不同回执。查问题时，先确认当前任务使用的入口和店铺，再沿对应日志看最后一条有明确证据的状态。

## 12. 依赖、更新与工作台对照

- **内置依赖**。视频处理由 WebCodecs 配合 MP4Box 提取轨道，mp4-muxer 将编码结果打包，日期选择使用 Flatpickr，另有随包的语言资源和许可文件。不同模型的可用性、比例、时长及动作词还受素材大师服务运行策略管理。 `guanghe_video.js:13`、`:35`、`:70`、`:122`，`background.js:15`、`:16`，`popup.html`，`flatpickr.LICENSE.txt`，`extension_video_catalog.js:19`、`:52`，`video_runtime_policy.js:59`、`:75`
- **更新与许可**。清单声明扩展更新来源，面板内有版本比较和更新说明。安装清单含文件哈希和签名字段。插件许可标明私有软件及授权使用范围，本文记录可观察行为、文件职责和验证结果。 `manifest.json:4`，`popup.js:703`、`:732`，`version_compare.js:9`，`sucai-install.json`，`LICENSE.txt:9`、`:14`、`:19`

对内容运营工作台，最直接的对照是：工作台先生成视频并选择发布店铺，店铺浏览器接手上传与商品关联，创作页提交后把状态回给工作台。该插件可作为此类交互的观察样本。依照本包对光合的静态证据，工作台可把“页面已提交”“待确认”“光合已发布”分开显示。正式作品 ID 或审核结果需要由能验证该字段的渠道补充，待确认时可保留素材和任务编号用于复核。若要覆盖无需显式打开新光合窗口的体验，仍要实测后台页能否独立完成上传、商品绑定和回执读取。

## 13. 安装包完整文件索引

以下为归档内的实际路径。文本行数按解码后拆行统计，大小单位为字节。压缩脚本的行数与功能复杂度无直接对应关系。

### 封装、界面及发行

| 归档路径 | 字节 | 文本行数 |
| --- | ---: | ---: |
| `background.js` | 405411 | 9400 |
| `content.js` | 527905 | 12697 |
| `fonts/` | 0 | — |
| `fonts/SmileySans-ext.woff2` | 126712 | — |
| `icons/` | 0 | — |
| `icons/icon128.png` | 9345 | — |
| `icons/icon16.png` | 653 | — |
| `icons/icon48.png` | 2885 | — |
| `LICENSE.txt` | 3153 | 59 |
| `manifest.json` | 14677 | 598 |
| `optional_max_entry.js` | 2362 | 55 |
| `options.css` | 30672 | 409 |
| `options.html` | 91809 | 1201 |
| `options.js` | 92942 | 2096 |
| `popup.css` | 96154 | 1996 |
| `popup.html` | 20332 | 275 |
| `popup.js` | 277830 | 6092 |
| `sucai-install.json` | 21047 | 1 |
| `update_changelog_util.js` | 1723 | 42 |
| `version_compare.js` | 1043 | 35 |
| `wechat_qr.jpg` | 80318 | — |

### 账户、站点与总览

| 归档路径 | 字节 | 文本行数 |
| --- | ---: | ---: |
| `activation.js` | 34979 | 882 |
| `activation_diagnostics.js` | 3293 | 55 |
| `balance_cache_util.js` | 2076 | 64 |
| `code_purchase_bg.js` | 2167 | 52 |
| `dashboard_flyout.js` | 15835 | 389 |
| `dashboard_util.js` | 1519 | 44 |
| `dashboard_wire.js` | 1517 | 52 |
| `platform_client.js` | 35542 | 782 |
| `platform_entry.js` | 8574 | 111 |
| `shop_confirm.js` | 6712 | 176 |
| `site_entry_recovery_bg.js` | 790 | 13 |
| `site_network_diag.js` | 9111 | 211 |
| `site_network_diag_bg.js` | 2611 | 61 |
| `site_network_evidence.js` | 5547 | 106 |

### 任务编排、恢复与日志

| 归档路径 | 字节 | 文本行数 |
| --- | ---: | ---: |
| `ad_modal_dismisser.js` | 4340 | 129 |
| `beforeunload_bypass.js` | 1468 | 40 |
| `captcha_pause_util.js` | 620 | 16 |
| `captcha_watcher.js` | 6579 | 161 |
| `cleanup_diag_queue.js` | 9502 | 216 |
| `click_viewport_util.js` | 2834 | 75 |
| `cursor.js` | 451 | 8 |
| `diag_report_util.js` | 18863 | 442 |
| `dispatch_once.js` | 2968 | 89 |
| `failed_id_panel.js` | 6746 | 147 |
| `fetch_pool_util.js` | 2443 | 59 |
| `fill_progress_panel.js` | 7180 | 165 |
| `focus_diag.js` | 2993 | 71 |
| `focus_policy.js` | 2149 | 58 |
| `freeze_watchdog.js` | 13534 | 327 |
| `frozen_brake.js` | 3145 | 80 |
| `keep_awake.js` | 2529 | 69 |
| `material_worker_owner.js` | 2827 | 88 |
| `max_status_util.js` | 5963 | 123 |
| `mini_window_util.js` | 1821 | 44 |
| `minimized_antifreeze.js` | 4141 | 118 |
| `mtop_probe.js` | 1512 | 47 |
| `old_kernel_compat.js` | 2466 | 39 |
| `progress_journal.js` | 27201 | 572 |
| `refocus_policy.js` | 2588 | 67 |
| `reset_processed.js` | 2228 | 44 |
| `run_log_archive.js` | 3821 | 121 |
| `sleep_tick_util.js` | 1467 | 41 |
| `slot_banner.js` | 1781 | 48 |
| `stop_button_fsm.js` | 1707 | 45 |
| `stop_eta.js` | 2976 | 66 |
| `tab_load_diag_util.js` | 3692 | 86 |
| `tab_revive_util.js` | 1782 | 55 |
| `task_mode_storage.js` | 3414 | 86 |
| `ui_click_track.js` | 2365 | 60 |
| `video_diag.js` | 1218 | 28 |
| `wx_alert.js` | 5052 | 124 |
| `zoom_fit_util.js` | 2861 | 73 |
| `zoom_mini_wire.js` | 32660 | 758 |

### 生成策略、媒体和本地备份

| 归档路径 | 字节 | 文本行数 |
| --- | ---: | ---: |
| `banana_pipeline.js` | 9687 | 223 |
| `extension_video_catalog.js` | 3739 | 88 |
| `image_naming.js` | 2063 | 55 |
| `local_archive.js` | 3227 | 74 |
| `ref_image_file.js` | 1548 | 47 |
| `video_action_words.js` | 4471 | 97 |
| `video_prompt_box_util.js` | 2412 | 66 |
| `video_ref_images.js` | 4767 | 99 |
| `video_runtime_policy.js` | 7922 | 102 |

### 基础图、场景、卖点与素材测试

| 归档路径 | 字节 | 文本行数 |
| --- | ---: | ---: |
| `material_tending.js` | 27318 | 858 |
| `material_tending_util.js` | 4469 | 127 |
| `material_test_helper.js` | 26189 | 517 |
| `material_test_util.js` | 7182 | 141 |
| `scene_image_util.js` | 6225 | 180 |
| `scene_market.js` | 45666 | 1115 |
| `scene_material_adapter.js` | 13718 | 249 |
| `whitebg_api_util.js` | 3336 | 105 |

### 搜推图文、视频与维护

| 归档路径 | 字节 | 文本行数 |
| --- | ---: | ---: |
| `iframe_helper.js` | 61085 | 1515 |
| `slot_check_inject.js` | 1562 | 36 |
| `slot_check_util.js` | 3821 | 104 |
| `soutui_ai_util.js` | 54858 | 1113 |
| `soutui_category_util.js` | 4164 | 109 |
| `soutui_cleanup.js` | 41246 | 822 |
| `soutui_cleanup_inject.js` | 1650 | 48 |
| `soutui_daily_report.js` | 4712 | 108 |
| `soutui_frame_route.js` | 2045 | 57 |
| `soutui_helper.js` | 33435 | 832 |
| `soutui_imgsrc_inject.js` | 2488 | 68 |
| `soutui_ledger_util.js` | 10990 | 213 |
| `soutui_pic_slot.js` | 1080 | 24 |
| `soutui_pic_slot_main.js` | 3605 | 84 |
| `soutui_submission_transport.js` | 8102 | 204 |
| `soutui_video_helper.js` | 19146 | 478 |
| `soutui_video_pipe.js` | 15508 | 425 |
| `soutui_video_slot.js` | 1087 | 24 |
| `soutui_video_slot_main.js` | 4343 | 101 |
| `soutui_watchdog.js` | 3310 | 74 |

### 光合图文和视频

| 归档路径 | 字节 | 文本行数 |
| --- | ---: | ---: |
| `guanghe_helper.js` | 41590 | 1025 |
| `guanghe_inject.js` | 4407 | 156 |
| `guanghe_pic_batch.js` | 13647 | 292 |
| `guanghe_pic_helper.js` | 37347 | 752 |
| `guanghe_pic_slot.js` | 1085 | 24 |
| `guanghe_pic_slot_main.js` | 4960 | 98 |
| `guanghe_pic_util.js` | 8343 | 204 |
| `guanghe_storage.js` | 2361 | 74 |
| `guanghe_video.js` | 4769 | 178 |
| `guanghe_video_grok.js` | 5459 | 122 |
| `guanghe_video_slot.js` | 1092 | 24 |
| `guanghe_video_slot_main.js` | 4913 | 109 |

### 商品视频与视频交接

| 归档路径 | 字节 | 文本行数 |
| --- | ---: | ---: |
| `item_images_mtop.js` | 1470 | 30 |
| `mainvideo_batch.js` | 26652 | 549 |
| `mainvideo_util.js` | 3221 | 79 |
| `quick_mtop_inject.js` | 2289 | 69 |
| `quick_video_helper.js` | 26922 | 608 |
| `sucai_video_frame.js` | 8224 | 207 |
| `sucai_video_slot.js` | 682 | 15 |
| `sucai_video_slot_main.js` | 49060 | 1198 |
| `video_push_payload.js` | 2233 | 63 |

### 趋势、新品与关注运营

| 归档路径 | 字节 | 文本行数 |
| --- | ---: | ---: |
| `follow_ops.js` | 24370 | 568 |
| `follow_ops_bg.js` | 2761 | 63 |
| `follow_ops_dom.js` | 20861 | 463 |
| `follow_ops_util.js` | 13336 | 317 |
| `shelf_product_picker.js` | 7020 | 187 |
| `trend_submit.js` | 67112 | 1716 |
| `xinpin_incubate.js` | 30885 | 853 |
| `xinpin_series.js` | 25468 | 681 |
| `xinpin_series_inject.js` | 1805 | 55 |
| `xinpin_series_util.js` | 4306 | 120 |

### 裂变、主图推送与 SKU

| 归档路径 | 字节 | 文本行数 |
| --- | ---: | ---: |
| `fission_desc_util.js` | 1875 | 46 |
| `fission_grab_bridge.js` | 9447 | 232 |
| `fission_grab_button.js` | 6263 | 159 |
| `fission_grab_orch.js` | 60748 | 1251 |
| `fission_grab_reader.js` | 3780 | 93 |
| `fission_grab_util.js` | 3585 | 95 |
| `fission_kickoff_util.js` | 930 | 24 |
| `fission_publish_util.js` | 8816 | 168 |
| `fission_sku_backfill.js` | 16487 | 333 |
| `fission_sku_util.js` | 1242 | 35 |
| `kuanhao_util.js` | 2657 | 59 |
| `pic_push_payload.js` | 2552 | 62 |
| `push_pusher.js` | 116035 | 2221 |
| `push_pusher_taobao.js` | 75271 | 1419 |
| `single_fission_monitor.js` | 16081 | 309 |
| `sku_backfill_api.js` | 11032 | 263 |
| `sku_backfill_frame.js` | 7151 | 172 |
| `sku_backfill_inject.js` | 1594 | 36 |
| `sku_backfill_orch.js` | 14935 | 322 |
| `sku_backfill_page.js` | 26783 | 594 |
| `sku_backfill_util.js` | 5915 | 152 |
| `sku_search_util.js` | 2652 | 72 |
| `stdid_util.js` | 1032 | 29 |
| `title_optimizer.js` | 6161 | 215 |
| `tmall_main_image_pusher.js` | 15954 | 424 |

### F88 和快麦通

| 归档路径 | 字节 | 文本行数 |
| --- | ---: | ---: |
| `f88_autofill_util.js` | 2008 | 45 |
| `f88_kuaimaitong_api.js` | 43071 | 374 |
| `f88_kuaimaitong_api_main.js` | 5572 | 35 |
| `f88_kuaimaitong_api_rpc.js` | 1499 | 19 |
| `f88_kuaimaitong_bg.js` | 86134 | 738 |
| `f88_kuaimaitong_client.js` | 10902 | 123 |
| `f88_kuaimaitong_diagnostics.js` | 10799 | 139 |
| `f88_kuaimaitong_dom.js` | 35628 | 332 |
| `f88_kuaimaitong_editor.css` | 4214 | 43 |
| `f88_kuaimaitong_editor.js` | 8955 | 78 |
| `f88_kuaimaitong_page.js` | 12663 | 99 |
| `f88_kuaimaitong_popup.js` | 19688 | 213 |
| `f88_kuaimaitong_progress.js` | 29062 | 175 |
| `f88_kuaimaitong_publish.js` | 7198 | 79 |
| `f88_kuaimaitong_query.js` | 2974 | 37 |
| `f88_kuaimaitong_util.js` | 21809 | 193 |
| `f88_mtop_inject.js` | 1934 | 63 |
| `f88_seeding_util.js` | 4218 | 103 |
| `f88_soutui.js` | 46370 | 1048 |
| `f88_soutui_util.js` | 16453 | 399 |
| `f88_tryon.js` | 117852 | 2626 |
| `f88_tryon_util.js` | 21897 | 535 |

### 图筐与图片编辑

| 归档路径 | 字节 | 文本行数 |
| --- | ---: | ---: |
| `caption_box.css` | 4417 | 54 |
| `caption_box.js` | 6255 | 166 |
| `crop_box.css` | 5429 | 66 |
| `crop_box.js` | 9403 | 210 |
| `crop_geom.js` | 2113 | 66 |
| `edit-template.js` | 21958 | 682 |
| `gallery.css` | 16986 | 209 |
| `gallery.html` | 5736 | 87 |
| `gallery.js` | 26192 | 618 |
| `gallery_logic.js` | 3639 | 94 |
| `gallery_suite_bg.js` | 18645 | 455 |
| `grab_util.js` | 1539 | 51 |
| `page_grabber.js` | 2173 | 51 |
| `pick_overlay.js` | 10043 | 221 |
| `space_uploader.js` | 7771 | 171 |
| `tray_buffer.js` | 983 | 26 |
| `tray_store.js` | 1495 | 43 |
| `upscale_box.css` | 3747 | 49 |
| `upscale_box.js` | 5456 | 113 |

### 买家秀与小红书

| 归档路径 | 字节 | 文本行数 |
| --- | ---: | ---: |
| `buyer_show_batch.js` | 51046 | 874 |
| `buyer_show_popup.js` | 18563 | 304 |
| `buyer_show_review.css` | 6660 | 81 |
| `buyer_show_review.html` | 2699 | 44 |
| `buyer_show_review.js` | 13168 | 231 |
| `buyer_show_util.js` | 19386 | 279 |
| `detail_seed_slot.js` | 1077 | 24 |
| `detail_seed_slot_main.js` | 3899 | 70 |
| `seed_pic_helper.js` | 26449 | 513 |
| `seed_picker_batch.js` | 4009 | 89 |
| `xhs_note_batch.js` | 4465 | 109 |
| `xhs_note_helper.js` | 7146 | 187 |
| `xhs_note_util.js` | 2337 | 71 |

### 售后

| 归档路径 | 字节 | 文本行数 |
| --- | ---: | ---: |
| `after_sales.css` | 2272 | 33 |
| `after_sales.html` | 1766 | 26 |
| `after_sales_dom.js` | 5082 | 120 |
| `after_sales_orders.js` | 3534 | 75 |
| `after_sales_panel.js` | 5878 | 154 |
| `after_sales_runner.js` | 5230 | 124 |

### 随包依赖

| 归档路径 | 字节 | 文本行数 |
| --- | ---: | ---: |
| `flatpickr.LICENSE.txt` | 1084 | 21 |
| `flatpickr.min.css` | 16617 | 21 |
| `flatpickr.min.js` | 51130 | 10 |
| `flatpickr_zh.js` | 2310 | 76 |
| `vendor/` | 0 | — |
| `vendor/mp4-muxer.min.js` | 74372 | 1912 |
| `vendor/mp4box.all.min.js` | 147706 | 12 |
