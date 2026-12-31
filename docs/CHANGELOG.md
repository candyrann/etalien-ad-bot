## 0.22：跨零点刷新 + 各广告源统计 + 失败现场增强 + 延迟到账核对

- **跨零点缓存**：应用进程若跨零点一直开着，页面仍显示「今日广告已看完，请明日再来」。新增 `fresh_app_on_start=true`，启动时先 force-stop 重启一次拿今日状态（实测 2027-01-01 00:13 重启后从 0/9 开始）
- **各广告源统计**：`ad_stats` 按广告 Activity 统计成功/尝试次数，结束时日志打印「各广告源成功/尝试：…」并写入 `summary.json`
- **失败现场增强**：`diag/` 额外保存 `logcat_ads.txt`（只含广告 SDK 日志，避免 chromium 噪声淹没）与 `stack.txt`（Activity 栈）
- **延迟到账核对**：`on_fail` 重启并等主页就绪后，用 `_late_reward` 再核对一次进度；若已推进（实测 00:19:57 `ad_timeout` 的点击重启后阶段二直接解锁），按成功计入 `done`/`ad_stats` 并撤销失败计数
- **验证穿山甲 46s 方案**：2027-01-01 跑局遇到 3 条 `Stub_Standard_Portrait_Activity`，全部「广告已打开 → 停 46s → am start → 到账」
- 2027-01-01 实测：00:14:26–00:29:09（14m44s），21 次点击 21 个广告全部领完（时长 97:04:43 → 103:04:43，+6h），仅 1 次真实无广告超时（ad_timeout）且自动恢复

## 0.21：修复「广告已显示却被判成无广告（ad_timeout）」

- 现象：2026-12-31 会话里 6 次 `ad_timeout`，日志写「超时内未出现广告（无竞价日志）」，但现场截图明明是在播广告
- 根因：`AD_HINTS` 只写了 `pangle/bytedance/csj` 等词，而穿山甲互动激励广告的前台是 `com.byazt.rp.Stub_Standard_Portrait_Activity`，不含这些词 → 被当成「自家其它页面(APP)」；`wait_ad_open` 只认 `AD`，等满 20s 后判 ad_timeout 并 force-stop，把正在展示的广告掐死
- 同批漏判：`com.beizi.ad.v2.activity.BZDpActivity`（倍孜）、`com.octopus.ad.internal.activity.StopoverDialogActivity`（章鱼停留页）、`cj.mobile.wm.appsdkdex.WMPortraitActivity`（wm 广告）
- 修复：
  - `AD_HINTS` 补 `byazt / portrait / stub_standard / transparentad / beizi / bzdp / octopus / stopover / mobreward / ttreward / kskreward / wmportrait / appsdkdex` 等
  - 穿山甲互动激励页面写「再逛45秒后可领奖」，`handle_ad` 对其单独使用 `pangle_wait_sec=46` 再 `am start` 回主界面（其余广告仍是 12s）
  - `on_fail` 的 `recover_app` 改为 `warmup=True`；`step` 在 MAIN 但无主页标记时先 `wait_main_ready(8)` 再判失败 —— 修掉重启后未渲染完导致的 2 次「页面缺主页标记」误报
- 回归：selftest 新增 4 个漏判 Activity 断言（全部 PASS）
- 待验证：下一次出现 `Stub_Standard_Portrait_Activity` 时确认 46s 后能正常到账

## 0.20：长期运行不中断 + 结构化监控与失败现场

- 问题：旧逻辑连续 3 次未到账就 `break` 退出（广告 2 秒闪退/无填充时很常见），且不保存现场、没有会话记录，失败后无法复盘
- 重构 `Bot` 主循环：
  - 默认 `until_done=true`：一直跑到今日额度全部领完（页面出现已看完文案 / 进度停满 4 次检查），或到达硬上限（`max_runtime_min=180`、`max_attempts=120`）
  - 任何失败统一走 `on_fail`：记录失败分类 → 保存现场（`screen.png` / `ui.xml` / `focus.txt` / `logcat.txt` / `meta.json`）→ 重启应用 → 退避（min(2×失败次数, 12)s，连续≥4 次再 +8s）→ 继续
  - ADB 异常自动重连；未预期异常捕获 traceback、保存现场、重启应用后继续
  - `collect_reward` 轮询 `reward_verify_sec=6s` 等奖励写入；识别到「今日额度已全部领完」直接判成功并收尾
  - 新增 `Session` 档案：`logs/runs/session-*/events.jsonl`、`summary.json`、`diag/NNN_<原因>/`
  - CLI：`--until-done/--no-until-done`、`--max-attempts`、`--max-minutes`
- 实测（2026-12-19 00:43–00:51，阶段二 2/3 起步）：7 分 56 秒，10 个奖励全部到账（阶段二 3/3 + 加油包 9/9），点击 12 次，2 次失败（`ad_timeout`×1、`no_reward`×1）均自动重启恢复；时长 48:34:43 → 50:34:43（+2h 正好）；新增安装包 0；结束时 `quota_done`

## 0.19：改用 am start 回主页（不再按返回键），fast_ad_wait_sec 6 → 12

- 反馈：用返回键退出广告会导致奖励不到账（返回会触发广告的「确定退出/放弃奖励」流程）
- 改：`handle_ad` 快速模式 → 停 N 秒后执行 `am start -n com.etalien.booster/.ui.MainActivity` 把主界面拉到前台（不结束广告 Activity，宿主回到前台即满足发奖条件）；`to_main()` 对自家页面也不再按返回键（外部危险界面仍按返回，不点任何按钮）
- 实测：6 秒 am start 时 3 次里 1 次到账（2 次「进度未变」）；`fast_ad_wait_sec=12` 后连续 3 条全部到账（8/9 → 阶段二 0/3 → 1/3 → 2/3，耗时 2 分 02 秒）
- 配置默认 `fast_ad_wait_sec: 12`

## 0.18：全自动 adb 连接（不用再手动 adb connect）

- 问题：`config.json` 填了 `serial`（如 127.0.0.1:16416）时旧代码直接跳过 `_auto_serial()`，根本不会 `adb connect`；adb server 一重启 / 模拟器一重开就报 device not found
- 现在 `Device` 初始化即自动连接：tcp 设备反复 `adb connect` 直到 `device`（最多 `connect_timeout` 45s，处理 offline/unauthorized）；USB 序列号等它出现在 `adb devices`
- serial 留空：优先轮询 MuMu 端口（16384/16416/16448/16480/16512/7555），再退到其它在线设备/USB
- 运行中 `device not found` / `offline`：自动 disconnect+重连一次并重试该命令
- `bot.py` 新增 `--serial 127.0.0.1:16416` 覆盖 config
- 实测：`adb kill-server` 后直接 `python abot/bot.py --max-ads 1` → 1 秒内连上 16416，正常跑完并到账；`diagnose.py` 同样自动连

# 外星人加速器 · 看广告领时长 自动化

在 MuMu 模拟器里自动完成「看广告 免费玩」任务：点入口 → 打开激励广告 → 停留够时长 → 关闭 → 校验奖励到账 → 循环。

纯 Python 标准库 + adb，**不需要装任何第三方包**。

---

## 0.17：模拟器 OAID 根治 —— ZygiskNext + LSPosed + OAID Provider（广告像真机一样出）

- 根因：App 3.19.11 的 OAID SDK（MSA）只会连**真实厂商 OAID 服务**（`com.heytap.openid` / `com.coloros.mcs` / `com.mdid.msa`），模拟器里没有 → `Invalid Android OAID` → 聚合层 5 家全拒 → 只剩兜底渠道，一会儿有一会儿没有。
- 实测「改机型 OnePlus + ksud resetprop 8 个属性 + persist.oaid」**无效**（SDK 照样调 OPPO 服务，找不到）。
- 有效解法：**LSPosed 模块 hook 掉这些服务调用**，给目标 App 直接返回 OAID。
  - 用到的包（已归档在 `tools/oaidfix/`）：`zygisknext.zip`（Zygisk-Next 1.5.3）、`lsposed.zip`（LSPosed v2.2.2）、`oaid-provider.apk`（xiangtailiang/oaid-module v1.2 的 `com.oaidfix`）
  - MuMu Android 15 实例自带 KernelSU（`/data/adb/ksud`，`adb root` 可取 uid=0），不用另装。

### 一次性安装步骤（Android 15 实例 v1，端口 16416）

```bash
adb root && adb wait-for-device
adb push tools/oaidfix/*.zip tools/oaidfix/oaid-provider.apk /data/local/tmp/
adb shell "/data/adb/ksud module install /data/local/tmp/zygisknext.zip"
adb shell "/data/adb/ksud module install /data/local/tmp/lsposed.zip"
adb install -r tools/oaidfix/oaid-provider.apk           # 包名 com.oaidfix
# 重启实例（MuMuManager control -v 1 restart），让 ZygiskNext/LSPosed 启动
# 然后用 root 改 LSPosed 配置库启用模块 + 勾作用域（等价于在 LSPosed 管理器里点）：
#   /data/adb/lspd/config/modules_config.db  （sqlite）
#   insert into modules_state(module_pkg_name,user_id,enabled,scope_request_blocked) values('com.oaidfix',0,1,0);
#   insert into scope(module_pkg_name,app_pkg_name,user_id) values('com.oaidfix','com.etalien.booster',0);
# 再重启实例一次即可生效
```

### 生效后的日志标志

```
I/LSPosedFramework: [OAID] delivered OAID via MSA to com.etalien.booster
D/KSAdSDK: OADIDSDKHelper25:oaid time=27--OAID:xxxxxxxx-...
D/BeiZis : showBeiZiRewardedVideoAd onAdLoaded()
I/OctopusRewardLoader: onRewardVideoAdLoaded
```

### 效果（2026-12-17 21:38–21:45）

- 点击后 **4 秒**出广告（不再等 20/30 秒、不再空窗）
- 9 条广告 **7 分 01 秒**跑完：阶段二 3/3 → 加油包 0→6/9
- 一次「2 秒自行结束」的偶发，脚本自动重点即恢复
- 重启 MuMu 不用重做；重装/清实例数据/换实例才要重做

---

## 0.16：换用 MuMu Android 15 引擎后稳定了 + 快速退出

- 同一账号，**Android 15 引擎实例**（`MuMuPlayer-15.0-1`，adb 端口 16416，900×1600）上实测：
  点击后约 4 秒即出兜底广告（sigmob / 快手），不再有 30 秒等待与批次性无填充。
  - OAID 问题仍在（`Invalid Android OAID`、`OADIDSDKHelper:isSupport oaid sdk not find`），
    但兜底渠道响应快、连续成功：连跑 2 个只花 2m36s，进度 1→2→3/9。
- **快速退出**：黑屏广告页起来后只停 `fast_ad_wait_sec`（默认 6s），直接按返回（最多 3 次，处理挽留弹窗），
  不等 22~40 秒完整播放；实测「即使提示未获奖励也照样结算」：连跑 2 个 1m17s，进度 3→5/9。
  - 配置：`fast_ad_exit: true`、`fast_ad_wait_sec: 6`；如遇不到账可关掉走完整等待。
- 分辨率适配：`find_cta` 兜底定位的 y 带沿用 840~1000（实测两实例 CTA 都在 y≈890~960，不随高度缩放），宽度门槛改为屏宽 55%。
- 多实例：`config.json` 的 `serial` 现在指向 `127.0.0.1:16416`（Android 15 实例）。

---

## 0.15：点击后要耐心等（实测 30 秒才出），别再「3 秒失败 + 15 秒宽限」就重启

实测（2026-12-15 02:58 手动点击日志）：

```
02:58:15.933  ly_ad 开始调用Reward（点击）
02:58:45.940  START KsRewardVideoActivity  ← 整整 30 秒后广告才出现
```

另一次 5 秒（02:47:28→33）。也就是说点击后 **5~30 秒** 才出广告，期间界面就是「广告加载中」。
旧逻辑 3 秒抓 `onAdFailedToLoad`、15 秒宽限 → 18 秒就 force-stop 重启，
正好把 30 秒才到的广告掐死，还让按钮不断回到「看广告 领时长」。

现在：

- `ad_open_timeout` 45 → **90 秒**，期间一直等；每 10 秒打一行「⏳ 仍在等待广告」
- 聚合层的 `onAdFailedToLoad` 只记录、不放弃；兜底渠道来了照常走流程
- 页面本来就在「加载中」时，**先等最多 90 秒**，等满还没广告才重启复位
- `fresh_app_each_ad` 默认改回 false（不需要每次重启；你手动成功那次进程已运行 75 秒）
- 整轮 90 秒都没广告 → 重启应用 → `nofill_retry_wait_sec` 120 秒后重试，最多 3 轮

---

## 0.14：聚合层无填充 ≠ 没广告（兜底渠道 5 秒后才来，之前被自己重启掐死了）

通过监控手动操作拿到的时间线（2026-12-15 02:47）：

```
02:47:28  点击
02:47:28  聚合层 5 家同秒全失败（无广告返回 / 无竞价 / 无填充1010 / Invalid OAID / onAdFailedToLoad:3）
02:47:33  广告出现！→ com.sigmob.sdk.base.common.PortraitAdActivity
          SigAds#f load: placementId=sp104c3f2dc8fd ... REWARD_VIDEO
          SigAds#a getDuration: duration = 22199   ← 22.2 秒激励视频
```

其他成功案例（手动）：02:51:07 聚合失败 → 几秒后 **`com.kwad.sdk.api.proxy.app.AdWebViewActivity`**（快手 WebView 激励）。

结论与改动：

- `onAdFailedToLoad: 3` 只说明**聚合层 5 家没给**，应用自己的兜底渠道（sigmob / kwad webview）几秒后才补上。
- 旧逻辑看到 `onAdFailedToLoad` 就 force-stop 重启 → **正好掐死 5 秒后的兜底广告**。现在改为：记下原因后进入 `nofill_grace_sec`（默认 15s）宽限期继续等，来了就正常走。
- 实测填充是**波动**的：同一台模拟器 02:47、02:51 能出广告；02:50、02:54、02:56 都不出。脚本默认带重试：`nofill_max_retries: 3`、`nofill_retry_wait_sec: 120`（每轮会重启应用再点）。
- 每次点击前先冷启动应用（`fresh_app_each_ad: true`），并预热 `fresh_app_warmup_sec`（默认 25s）——两次手动成功都是冷启动后 27~35 秒才点的。
- 设备侧还会被广告 SDK 识别：`sigmob: find emulator /etc/mumu-configs`、`black ac type 401`、`MdidSdkHelper oaid: 空`；聚合里 `ky` 仍报 `Invalid Android OAID`。这是模拟器硬伤，无法从 adb 侧绕过，只能靠兜底渠道+等窗口。

---

## 0.12 版修复的两个严重问题

上一版有两个真实缺陷，已定位并修掉，均有回归测试兜底（`python selftest.py`）。

### 问题一：广告在加载中被反复点击，看起来「点不开」

实测这次广告**从点击到真正出现花了 24 秒**，而旧配置 `ad_open_timeout` 只有 18 秒。
超时后脚本判定「广告没打开」，于是**又点一次**；此时按钮文案已变成「广告加载中，请稍等」，
再点只会继续等 —— 三个来回后脚本自己退出。

修复：

- `ad_open_timeout` 18s → **45s**
- 新增「加载中」状态识别（`加载中 / 请稍等 / 正在加载`）：**只等不点**，最长 `ad_loading_timeout`（60s）
- 超时后先回主页核对按钮文案，如果还在加载就继续等，而不是重复点击
- 等满一整个加载窗口仍无广告 = 广告池空/被限流，直接干净收尾（不再空转 3 轮）

### 问题二：脚本会点进广告并把支付宝下载下来

根因很具体。旧的主页判定有一条「页面文字里出现『看广告』就算主页」，
而快手联盟的互动试玩广告里恰好有 **「点击跳转免看广告」** 这句话 —— 判定直接命中。

于是在广告页上，脚本按「下半屏最大可点块」去点，点到的是广告自己的
`actionBtn`（190,835)-(531,919）和铺满全屏的 `maskView`，这俩就是「跳转 / 下载」。

而且这个应用本身带应用分发能力（`cj.mobile.adky.dlopt`、`PlayBoxPackageOpenRouterActivity`、
`LocalSelfInstallReceiver`），广告一被点就会走它自己的下载安装链路，
于是出现「下载完弹安装页、安装页不响应」。

修复（安全层 `abot/safety.py`）：

| 措施 | 说明 |
|---|---|
| 主页判定收紧 | 必须同时满足**包名 + MainActivity + 主页标记文字**（可暂停时长/阶段一/加油包/UID）。文字再像也不够 |
| 点击前二次确认 | 每次点击前重新读前台，场景不符就放弃点击（`✋ 放弃点击`） |
| 广告页只点白名单 | 只允许 `skip_button / close_button / 跳过 / 关闭 / 残忍离开`，其它控件一律不碰 |
| 危险词拦截 | 含 `下载/安装/立即获取/跳转/体验/去逛逛/查看详情/拨打/测保费` 的控件拒绝点击 |
| 外部界面零点击 | 安装器、下载器、应用市场、浏览器、支付宝、淘宝，以及应用自己的下载分发页 → **只按返回，一个按钮都不点** |
| 安装包审计 | 运行前后对比 `/sdcard/Download`（递归，含穿山甲 `.csj` 缓存）与 `/sdcard/Android/data`，报告新增 apk；`--clean-apk` 可清理本次新增的 |

---

## 0.13：广告加载不出来 = 广告聚合层全部无填充（脚本已能秒级识别）

现象：点「看广告」后一直停在「广告加载中，请稍等」，没有广告、进度不变，偶尔闪现广告页几秒就被关掉、也不给奖励。

实测：该应用的激励广告走聚合竞价（`ly_ad` / 倍孜），一次点击同时问 5 家，日志结果：

| 广告源 | 返回 |
|---|---|
| 百度 `bd-18180485` | 无广告返回 |
| `wm-1109380` | 需求方广告请求失败（processer is invalid） |
| `fw-900004594` | 无竞价 |
| `blk-33811` (cjsdkad) | 无广告填充 `respondBean.code = 1010` |
| 快手 `ky-b6a59a5147cace` | `10008-10034 Invalid Android OAID` |
| 倍孜聚合 | `showBeiZiRewardedVideoAd onAdFailedToLoad: 3`（全部失败） |

结论：**不是脚本的问题，是广告平台没给广告**。奖励只在 SDK 的激励回调到达时才加，
所以「广告开了几秒被关掉」= SDK 失效/中断、没回调，进度自然不动。

脚本现在会在 3~5 秒内抓到 `onAdFailedToLoad`，把上面明细打出来、重启应用复位后停止，
不再空等 45~60 秒。

其他实测结论：

- 广告请求失败后，应用自己的按钮会**永久卡在「加载中」**；切换标签无效，**只有重启应用能复位**（脚本已自动做）。
- 模拟器有 MuMu 的「虚拟身份ID授权管理」（`com.nemu.oaidmanager`），列表里「外星仔加速器」已允许获取，但快手 SDK 仍报 OAID invalid。
- 设备有 `sys.oaid` 属性值，但 2:00 左右 5 家全部无填充，凌晨库存最低，也可能已被风控降权。

可以做的：

1. 等一段时间/换白天再试（脚本每次只跑几个，失败即停，不会刷坏）。
2. MuMu 设置里开关/重置 OAID 或换机型后重试；或换真机对照（真机 OAID 通常正常）。
3. 每次失败后脚本会自动重启应用，界面不会残留「加载中」。
4. 用 `check.bat` 或 `python diagnose.py` 可直接看到最近一次竞价结果与 OAID。

---

## 为什么这样做（实测结论）

| 现象 | 实测结论 |
|---|---|
| 广告点开后倒计时不走、画面不动 | 模拟器默认 **60 秒熄屏**，息屏后视频解码暂停。启动时自动关掉 |
| 主页按钮文案不固定 | 出现过「看广告 领时长」「广告加载失败，点击重试」「立即观看」，用「主页标记 + 底部大按钮」双重条件识别 |
| 广告来源不固定 | 交替出现 **快手联盟 KWAD**（激励视频 / 互动试玩）、**sigmob**（WebView 试玩 / 强制停留） |
| 广告页点「跳过」没反应 | sigmob 常无响应；但**奖励照样结算**，只是广告页自己不退出 |
| 怎么退出卡住的广告 | `am start` 把 MainActivity 拉回前台。**不要 `force-stop`**，杀进程会丢掉结算回调 |
| 广告本身会「拉下载」 | 互动试玩广告带跳转/下载按钮，全屏可点区域就是陷阱，所以广告页必须零点击 |

---

## 用法

**前提**：MuMu 已启动、外星人加速器已打开并停在「看广告 免费玩」页面。

```bat
check.bat              :: 环境自检：adb / 设备 / 场景判定 / 入口按钮
run.bat                :: 全自动跑（按 config.json，默认最多 9 个）
run.bat --max-ads 3    :: 只跑 3 个
run.bat --dry-run      :: 只看状态不点击
run.bat --clean-apk    :: 跑完清理本次新增的安装包
python selftest.py --live  :: 安全层回归测试（推荐改完代码就跑一次）
```

日志 `logs/run-YYYYMMDD.log`，异常截图 `logs/shots/`。单广告约 60 秒。

日志里值得关注的标记：

- `⛔ 拦截：…` —— 拦掉了一次安装器/下载器/外部应用跳转（这是保护，不是故障）
- `✋ 放弃点击…` —— 界面变化瞬间取消了点击
- `⚠ 本次运行期间 Download 新增 N 个安装包` —— 说明有广告把你带到了下载页

---

## 配置（config.json）

| 字段 | 默认 | 说明 |
|---|---|---|
| `adb` | MuMu 自带 adb | 换安装位置就改这里 |
| `serial` | 空=自动探测 | 留空自动 `connect 127.0.0.1:16384` |
| `package` / `main_activity` | `com.etalien.booster` / `.ui.MainActivity` | 主页判定依据 |
| `max_ads` | 9 | 单次最多看几个 |
| `ad_open_timeout` | 90 | 等广告出现的秒数（0.15 后为 90s，直到兜底最晚出现） |
| `ad_loading_timeout` | 60 | 「加载中」最长等待（等满仍无广告就收工） |
| `ad_min_watch` / `ad_default_watch` | 30 / 40 | 广告停留下限 / 读不到时长时的默认 |
| `max_fail_streak` | 3 | 连续失败几次停 |
| `total_timeout_min` | 45 | 总时长上限 |
| `fresh_app_each_ad` | false | 每次点广告前先冷启动应用（兜底渠道每进程基本只给一次） |
| `fresh_app_warmup_sec` | 25 | 冷启动后预热秒数，再点 |
| `fast_ad_exit` | true | 快速退出：广告起来停几秒直接按返回，不等完整播放 |
| `fast_ad_wait_sec` | 6 | 快速退出的停留秒数 |
| `nofill_max_retries` | 3 | 整轮无填充后等待重试的次数 |
| `nofill_retry_wait_sec` | 45 | 重试间隔秒数 |
| `clean_apk` | false | 是否清理本次新增安装包 |
| `save_shots` | true | 异常/拦截时截图 |

---

## 目录结构

```
abot/safety.py   场景分类、危险包/危险文案、白名单关闭控件（核心）
abot/device.py   adb 封装
abot/ui.py       uiautomator XML 解析
abot/bot.py      状态机主循环
diagnose.py      环境自检
selftest.py      安全层回归测试
config.json / run.bat / check.bat
```

---

## 排查

| 症状 | 处理 |
|---|---|
| `! 加载超时` / 长时间 `加载中` | 广告池空了或网络差，等一会儿再跑；不要靠反复点击 |
| 频繁 `⛔ 拦截` | 说明广告在往下载页带，属正常保护；跑完看 `Download 新增` 清单 |
| `Download 新增` 里出现大文件 | 用 `run.bat --clean-apk` 清理，或手动删 `/sdcard/Download/*.apk` |
| `进度未变` 连续 3 次 | 广告没结算成功，工具会自己停；把 `ad_min_watch` 调到 45 再试 |
| 安装页卡住不动 | 工具会按返回退出；若卡死可手动 `adb shell input keyevent BACK` |
| 换了分辨率 | 不用改配置，控件是动态定位的 |

---

## 风险提示

- 属于模拟真人操作，与应用的正常使用方式不一致，可能违反其服务条款，极端情况有账号风险。
- 该应用**自带应用分发/安装能力**，广告可能推送第三方安装包。工具已做零点击防护并审计下载目录，但请自行留意模拟器里出现的新应用。
- 激励广告按有效曝光计费，建议只跑每日自然额度（本来也只有 9 次），不要 7×24 挂。
- 广告 SDK 与页面结构随时改版；改版后跑 `python selftest.py --live` + `check.bat`，把输出发出来即可定位。
