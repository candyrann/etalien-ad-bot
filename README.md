# etalien-ad-bot

**外星仔加速器（`com.etalien.booster`）「看广告 领时长」全自动脚本** —— 纯 Python 标准库 + adb，不需要 Appium / uiautomator2 / root / 任何第三方 Python 包。

一条命令完成：找「看广告」入口 → 点击 → 认出广告页 → 停留约 12 秒 → 用 `am start` 把主界面拉回前台（不按返回键）→ 核对时长到账 → 循环，直到今天三档额度刷满（阶段一 9×20 分钟 + 阶段二 3×30 分钟 + 加油包 9×10 分钟 = **6 小时**可暂停时长，共 21 条）。

> ⚠️ **如果你在模拟器上跑，广告会一直「无填充 / 加载失败」——这不是脚本的问题，是模拟器没有 OAID。**
> 本文档 [⭐ 为什么模拟器上广告加载不出来（与解决方法）](#-为什么模拟器上广告加载不出来与解决方法) 一节给出了完整根因、日志证据和可落地的修复方案（ZygiskNext + LSPosed + OAID Provider），修复后点击 **4 秒出广告**，21 条约 **17 分钟**刷满。

---

## 目录

- [特性](#特性)
- [环境要求](#环境要求)
- [快速开始](#快速开始)
- [⭐ 为什么模拟器上广告加载不出来（与解决方法）](#-为什么模拟器上广告加载不出来与解决方法)
- [运行原理](#运行原理)
- [安全设计（不会误点广告、不会把安装包下载下来）](#安全设计不会误点广告不会把安装包下载下来)
- [配置](#配置configjson)
- [命令行](#命令行)
- [常见问题](#常见问题)
- [目录结构](#目录结构)
- [参考项目](#参考项目)
- [免责声明](#免责声明)

---

## 特性

- **零依赖**：只要 Windows + Python 3.8+ + 模拟器自带的 adb
- **全自动 adb 连接**：不用先手动 `adb connect` —— 启动时自己连（按 `serial` 或轮询 MuMu 端口 16384/16416/16448…），等设备上线再开跑；运行中掉线会自动重连重试
- **全自动**：点击 → 广告识别（不依赖广告长什么样，认 Activity）→ 退出 → 到账校验 → 下一轮
- **快退出模式**：广告页出现后停 `fast_ad_wait_sec`（默认 12 秒），然后**用 `am start` 把 MainActivity 拉回前台**（**不要按返回键**：返回会触发广告的「确定退出/放弃奖励」流程，奖励可能不到账），实测奖励照样到账
- **20 秒原则**：点击后 20 秒内没出广告 → 直接杀掉应用重开再点（不做任何长时间空等）
- **长跑不中断（0.20）**：失败不再「3 次就停」——每轮失败自动保存现场（截图 + UI 树 + logcat）→ 重启应用 → 递增退避 → 继续跑，直到今日额度全部领完（或到硬上限 `max_runtime_min` / `max_attempts`）；ADB 掉线、UI 抓取异常、应用崩溃都在主循环内自愈
- **自动适配**：不写死分辨率，按钮用控件文本 + 屏幕比例兜底定位
- **安全优先**：广告页只点白名单控件（跳过/关闭），绝不点广告正文/下载/跳转；进了安装器、应用商店、浏览器等外部界面一个按钮都不点，只按返回；运行前后审计 `/sdcard/Download` 有没有多出 apk
- **配套工具**：`diagnose.py` 环境自检、`selftest.py` 安全层回归测试、`monitor.py` 只读时间线监控（帮你抓「手动操作到底发生了什么」）

---

## 环境要求

| 项 | 要求 |
|---|---|
| 系统 | Windows 10/11（Git Bash 亦可；Linux/macOS 只需把 `adb` 换成自己的） |
| Python | 3.8+，无第三方依赖 |
| 设备 | MuMu 模拟器（**建议 Android 15 引擎实例**）或一台真机（USB 调试） |
| 应用 | 模拟器/手机里装好「外星仔加速器」并登录；`个人中心 → 设置` 里 **「看视频免费玩」要开启** |
| adb | MuMu 自带（`MuMuPlayer/nx_device/<版本>/shell/adb.exe`） |

> 真机上**不需要** OAID 修复，广告本就能正常加载；真机走 USB 时把 `config.json` 的 `serial` 填成 `adb devices` 里看到的序列号即可。

---

## 快速开始

```bash
git clone https://github.com/candyrann/etalien-ad-bot.git
cd etalien-ad-bot

# 1. 复制配置，改 adb 路径 / 设备序列号（serial 留空会自动找 MuMu 端口）
copy config.example.json config.json

# 2. 自检：adb、设备、当前界面、广告入口、最近竞价结果
python diagnose.py

# 3. 只看不点
python abot/bot.py --dry-run

# 4. 开跑（默认一直跑到今日额度全部领完）
python abot/bot.py
```

懒人方式（Windows 双击）：

- `check.bat` = 环境自检
- `run.bat` = 全自动跑（默认按 `config.json`，可加 `--max-ads 3` 等参数）

日志在 `logs/run-YYYYMMDD.log`；每次运行另有完整档案 `logs/runs/session-YYYYMMDD-HHMMSS/`：
`events.jsonl`（每个事件的结构化记录）、`summary.json`（成功数/失败分类/各广告源成功率/耗时）、`diag/<序号>_<原因>/`（失败现场：`screen.png`、`ui.xml`、`focus.txt`、`logcat.txt`、`logcat_ads.txt`、`stack.txt`、`meta.json`）。

> 跑之前先把模拟器开机、应用装好并登录、停在外星仔首页即可；应用没开会自动启动。

---

## ⭐ 为什么模拟器上广告加载不出来（与解决方法）

### 现象

- 真机：点「看广告」4 秒内出广告，连续成功；
- 模拟器：点完只剩聚合层 5 家全失败的日志，偶尔才蹦出一条广告，时好时坏、经常等 90 秒都空窗：
  - 按钮变成「广告加载失败，点击重试」
  - 有时「广告加载中」卡死，换标签页也没用，只有重启应用才能恢复
  - 偶尔能出的广告几乎都是 `sigmob` / `kwad webview`（应用自己的兜底渠道）

### 日志证据（logcat）

| 日志 | 含义 |
|---|---|
| `ly_ad: reward----ky-... 10008-10034 Invalid Android OAID` | 快手：**OAID 无效** |
| `ly_ad: reward----bd-18180485-无广告返回` | 百度：没出价 |
| `ly_ad: reward----fw-900004594-26-无竞价` | 某家：无竞价 |
| `ly_ad: reward----blk-33811-120-无广告填充 respondBean.code = 1010` | 穿山甲/创量：无填充 |
| `ly_ad: reward----wm-1109380-... processer is invalid` | 某家：请求失败 |
| `showBeiZiRewardedVideoAd onAdFailedToLoad: 3` | 倍孜聚合：全部失败 |
| `KSAdSDK: OADIDSDKHelper:isSupport oaid sdk not find` | 快手 SDK 找不到 OAID 组件 |
| `KSAdSDK: OADIDSDKHelper25:oaid ... Invalid Android OAID` | 快手 OAID 非法 |
| `sigmob: MdidSdkHelper oaid:` 为空 `ErrorCode 1008613` | sigmob 也拿不到 OAID |
| `sigmob: find emulator /etc/mumu-configs` | sigmob 读到 MuMu 的文件 → **识别出模拟器** |
| `sigmob: black ac type 401` | sigmob 风控黑名单命中 |
| `Unable to start service Intent { act=action.com.heytap.openid.OPEN_ID_SERVICE cmp=com.heytap.openid/.IdentifyService } ... not found` | 系统里**没有** OPPO 的 OAID 服务 |
| `Unable to start service Intent { cmp=com.mdid.msa/... } ... not found` | 系统里**没有** MSA（移动安全联盟）服务 |
| `Unable to start service Intent { cmp=com.samsung.android.deviceidservice/.DeviceIdService } ... not found` | 系统里也没有三星的 OAID 服务 |

### 根因（三层，从主到次）

1. **模拟器没有 OAID，这是决定性的**
   广告聚合（ly_ad/倍孜等）要靠 OAID（匿名广告标识）来竞价。App 里的 MSA/OAID SDK 按厂商分支去调**真机系统里的 OAID 服务**：
   - OPPO/OnePlus：`com.heytap.openid` / `com.coloros.mcs`
   - 小米/三星/华为/… 各有各的 service
   - 或统一走 MSA `com.mdid.msa`

   而 MuMu（以及所有 PC 模拟器）里**这些服务一个都没有**。MuMu 自己有一套 `com.nemu.oaidmanager` + `sys.oaid` 属性，但 App 的 SDK 不认它 → 拿到空/非法 OAID → 5 家广告源**全部拒绝出价**。

2. **模拟器指纹**：部分 SDK 还会直接读 `/etc/mumu-configs` 等特征，命中后（`black ac type 401`）进一步降权/不填。

3. **只剩兜底渠道，所以时有时无**
   App 还有自己的直投兜底（sigmob 直投、快手 WebView 等）。这些不靠聚合竞价，所以偶尔能出；但量少、有冷却，会出现「出过一条后接下来 90 秒怎么点都没有」「同进程第二次点必失败」「深夜整段空窗」等现象。这也是为什么**不改环境的话，脚本只能靠重试硬扛**。

### 我们试过但**无效**的方法（别走弯路）

| 尝试 | 结果 |
|---|---|
| MuMu 多开器改机型为 `OnePlus`（`phone_brand/phone_model/phone_miit`）并重启 | 属性生效了，但 SDK 改去调 `com.heytap.openid` 服务 → `not found` → 仍 `Invalid Android OAID` |
| `adb root` + `/data/adb/ksud resetprop` 把 8 个 `ro.product.*` 全刷成 OnePlus + `setprop persist.oaid <uuid>`（社区流传的「伪装一加读 persist.oaid」方案） | 无效：App v3.19.11 的 SDK 只认真实厂商服务，`persist.oaid` 根本没人读；仍无填充。重启后属性自动还原 |
| 换 Android 15 引擎（从 Android 12 引擎换过来） | **有改善**（兜底渠道响应更快、能连续出几条），但 OAID 问题还在，仍然一阵一阵空窗 |
| 换别的模拟器（雷电/夜神/蓝叠/Android Studio AVD） | 原理相同：PC 模拟器都没有真机厂商 OAID 服务，OAID 依旧拿不到。区别只是被哪条特征识别 |

### ✅ 有效解法：用 LSPosed 模块给 App 注入 OAID

思路：既然缺的是「系统 OAID 服务」，就用 **LSPosed 模块 hook 掉 SDK 对这些服务的查询，直接返回一个合法 OAID**。用的是开源模块 **OAID Provider**（`com.oaidfix`，作者在 Android 15 / LineageOS 22 上验证过），配合 **ZygiskNext + LSPosed**。

> 前置好消息：MuMu 的 **Android 15 引擎实例自带 KernelSU**（`/data/adb/ksud`，`adb root` 就能拿 uid=0），不用另装 root。

#### 需要下载的三个包

| 包 | 来源 | 说明 |
|---|---|---|
| `Zygisk-Next-*.zip` | https://github.com/Dr-TSNG/ZygiskNext/releases | Zygisk 实现（KernelSU 可用） |
| `LSPosed-*.zip` | https://github.com/LSPosed/LSPosed/releases | LSPosed v2.x（zygisk 版） |
| `oaid-provider.apk` | https://github.com/xiangtailiang/oaid-module/releases | OAID Provider v1.2，包名 `com.oaidfix` |

#### 安装步骤（以 MuMu Android 15 实例、adb 端口 `16416` 为例）

```bash
ADB=".../MuMuPlayer/nx_device/12.0/shell/adb.exe"
D="127.0.0.1:16416"
$ADB connect $D

# 0) 拿 root（MuMu 15 实例自带 KernelSU）
$ADB -s $D root                # 返回 restarting adbd as root
# 等 adbd 重启回来后再继续：
$ADB -s $D shell id            # 应为 uid=0(root)

# 1) 推送三个包
$ADB -s $D push Zygisk-Next-xxx.zip     /data/local/tmp/zygisknext.zip
$ADB -s $D push LSPosed-vX.Y.Z-release.zip /data/local/tmp/lsposed.zip
$ADB -s $D push oaid-provider.apk        /data/local/tmp/oaid-provider.apk

# 2) 用 KernelSU 装两个模块
$ADB -s $D shell "/data/adb/ksud module install /data/local/tmp/zygisknext.zip"
$ADB -s $D shell "/data/adb/ksud module install /data/local/tmp/lsposed.zip"

# 3) 装 OAID Provider
$ADB -s $D install -r oaid-provider.apk

# 4) 重启实例，让 ZygiskNext / LSPosed 随开机加载
MuMuManager.exe control -v 1 restart
# 等 sys.boot_completed=1
$ADB -s $D root; $ADB -s $D shell id     # 再拿一次 root

# 5) 启用模块 + 勾作用域 = 改 LSPosed 配置库（等价于在 LSPosed 管理器里点开关）
#    库：/data/adb/lspd/config/modules_config.db（SQLite）
#    需要两条记录：
#      modules_state: ('com.oaidfix', user_id=0, enabled=1, scope_request_blocked=0)
#      scope:         ('com.oaidfix', 'com.etalien.booster', user_id=0)
```

第 5 步可以用 python 改库（把库拉到电脑改完推回）：

```bash
$ADB -s $D shell "mkdir -p /data/local/tmp/cfg && cp /data/adb/lspd/config/modules_config.db* /data/local/tmp/cfg/ && chmod 666 /data/local/tmp/cfg/*"
$ADB -s $D pull /data/local/tmp/cfg/modules_config.db     ./cfg_local/
$ADB -s $D pull /data/local/tmp/cfg/modules_config.db-wal ./cfg_local/   # 如果有
```

```python
import sqlite3
con = sqlite3.connect("cfg_local/modules_config.db")
cur = con.cursor()
cur.execute("insert or replace into modules_state(module_pkg_name,user_id,enabled,scope_request_blocked) values('com.oaidfix',0,1,0)")
cur.execute("insert or ignore into scope(module_pkg_name,app_pkg_name,user_id) values('com.oaidfix','com.etalien.booster',0)")
con.commit(); con.close()
```

```bash
$ADB -s $D push cfg_local/modules_config.db /data/local/tmp/cfg/modules_config.db
$ADB -s $D shell "cp /data/local/tmp/cfg/modules_config.db /data/adb/lspd/config/modules_config.db && rm -f /data/adb/lspd/config/modules_config.db-wal /data/adb/lspd/config/modules_config.db-shm && chown 0:0 /data/adb/lspd/config/modules_config.db && chmod 600 /data/adb/lspd/config/modules_config.db && killall lspd"
MuMuManager.exe control -v 1 restart        # 再重启一次，让配置生效
```

> 也可以直接把 LSPosed zip 里的 `manager.apk` 装上用界面勾选，效果一样；**改库法不需要点界面，可脚本化复现**。

#### 怎么确认修好了

启动「外星仔加速器」再点一次广告，`adb logcat` 里应出现：

```
I/LSPosedFramework: (com.etalien.booster)[com.oaidfix,...] [OAID] delivered OAID via MSA to com.etalien.booster
D/KSAdSDK ( nnnn): OADIDSDKHelper25:oaid time=27--OAID:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
D/BeiZis  ( nnnn): showBeiZiRewardedVideoAd onAdLoaded()
I/OctopusRewardLoader( nnnn): onRewardVideoAdLoaded
I/OctopusRewardLoader( nnnn): onRewardVideoCached
```

对照修复前：`Invalid Android OAID`、`isSupport oaid sdk not find`、`onAdFailedToLoad: 3`、`onRewardVideoAdFailedToLoad:80100`。

#### 修复后的实测效果（2026-12-17 晚）

- 点击后 **4 秒**出广告（修复前：等 20~90 秒甚至整段空窗）
- 9 条广告 **7 分 01 秒**跑完（阶段二 3/3 刷满 → 加油包 0→6/9）
- 补完剩余 3 条 **2 分 26 秒**，当天 21 条全满（`今日广告已看完，请明日再来`）
- 全程只有一次「广告 2 秒自行结束、进度未变」，脚本自动重点即恢复
- **重启模拟器不会失效**（模块和配置都在 `/data/adb`）；只有重装模拟器/清实例数据/换实例才需要重做

### 一句话总结

> 模拟器广告加载不出来 = **缺真机厂商的 OAID 服务**（聚合竞价全拒） + **模拟器指纹**（SDK 进一步降权）→ 只剩自带兜底渠道偶尔给量。
> 改机型 / 改 `ro.product.*` / `persist.oaid` 都没用（SDK 只认真实服务）；
> 正解是用 **LSPosed 的 OAID Provider 模块**把 OAID 查询 hook 掉、返回合法 OAID，聚合层立刻恢复正常竞价。

---

## 运行原理

核心判断全部基于「前台 Activity + 主页进度文本」，不依赖广告样式（快手 / 倍孜 / 穿山甲 / sigmob 换哪家都行）：

```
循环：
  读界面 → 确认在外星仔主页（包名 + MainActivity + 主页标记文字）
  读进度 N / M（阶段一 9、阶段二 3、加油包 9；阶段切换时分母会变）
  找入口按钮（文本匹配：看广告 领时长 / 立即观看 / 加载失败 点击重试 …）
  记录 logcat 位置 → 点击
  等广告 Activity 出现（最多 ad_open_timeout=20 秒）：
      出现 → 快速退出：停 fast_ad_wait_sec=12 秒 → am start 把主界面拉回前台（不是按返回键）
      没出现 → 重新打开应用（force-stop → 启动 → 等主页渲染完成）→ 立刻再点
  回主页核对进度：增加了（或阶段推进）→ ✓ 到账；否则记为失败，继续
  连续到账 → 继续下一个；连续 3 次拿不到收益 → 停止
```

几个实测得到的「反直觉」结论（也写进了代码注释）：

| 现象 | 实测结论 |
|---|---|
| 广告页黑屏 / 只有返回箭头 | 正常。视频层 screencap 抓不到；广告 `getDuration=22199` 仍在循环 |
| 广告没播完就切回主界面，有没有奖励？ | **有**。停 12 秒后 `am start` 把主界面拉回前台（**不要按返回键**，返回会触发广告的退出确认/放弃奖励）。实测 6 秒偶发「进度未变」，12 秒稳定到账 |
| 广告 2 秒自己关掉、进度没涨 | 广告/SDK 侧中断，正常偶发；脚本会计一次失败后自动重试 |
| 「加载失败，点击重试」按钮 | 和「看广告 领时长」一样当入口点即可 |
| 卡在「广告加载中」 | 不用等——等 20 秒没广告就重启应用复位（切标签没用，只有重启能复位） |
| 聚合层报失败不等于没广告 | 兜底渠道（sigmob 等）几秒后才来，所以不要看到 `onAdFailedToLoad` 就立刻重启；但这只在没修复 OAID 时才需要纠结，修复后聚合层直接出广告 |

---

## 安全设计（不会误点广告、不会把安装包下载下来）

广告页（尤其是互动试玩广告）表面到处是可点区域，点了会跳转落地页/直接下载安装包。本脚本做了多层防护：

- **主页判定收紧**：必须同时满足 包名 是 `com.etalien.booster` + Activity 是 `MainActivity` + 页面有主页标记（可暂停时长/阶段一/阶段二/加油包/UID），文字再像也不算
- **点击前二次确认**：每次点之前重新看一眼前台场景，不符就放弃（`✋ 放弃点击`）
- **广告页只点白名单**：只允许 `跳过 / 关闭 / 残忍离开 / 关闭广告` 这类关闭控件；找不到就按返回，**绝不乱点**
- **危险词拦截**：「下载 / 安装 / 立即获取 / 跳转 / 体验 / 去逛逛 / 查看详情 / 拨打 / 测保费」等一律拒绝
- **外部界面零点击**：安装器、应用商店、浏览器、支付宝/淘宝/微信等外部前台 → 只按返回，一个按钮都不点
- **安装包审计**：运行前后对比 `/sdcard/Download` 与 `/sdcard/Android/data`，有新增 apk 会列出来，`--clean-apk` 可清
- **`selftest.py`**：安全层回归测试（改代码后建议 `python selftest.py` 跑一遍）

---

## 配置（`config.json`）

| 字段 | 默认 | 说明 |
|---|---|---|
| `adb` | MuMu 自带 adb 路径 | 换安装位置改这里 |
| `serial` | 空 = 自动探测 | 留空：自动轮询 `127.0.0.1:16384/16416/16448/…` 找在线的 MuMu，找不到再用 USB 设备；也可直接填 `127.0.0.1:16416` 指定实例；开了多个实例建议填写 |
| `package` / `main_activity` | `com.etalien.booster` / `.ui.MainActivity` | 主页判定依据 |
| `until_done` | true | 一直跑到今日额度全部领完（页面提示已看完 / 进度停满不再变化） |
| `fresh_app_on_start` | true | 启动时先重启应用，避免跨零点后旧进程仍显示昨天的「今日广告已看完」 |
| `max_ads` | 9 | `until_done=false` 时的成功个数上限 |
| `max_attempts` | 120 | 最大点击次数硬上限 |
| `max_runtime_min` | 180 | 最长运行分钟数硬上限 |
| `reward_verify_sec` | 6 | 广告结束后回主页核对进度的轮询秒数（奖励延迟写入） |
| `retry_base_delay_sec` / `retry_max_delay_sec` | 2 / 12 | 失败重启后的退避时间 = min(base×连续失败次数, max) |
| `retry_long_delay_sec` | 8 | 连续失败 ≥4 次时额外追加的等待秒数 |
| `ad_open_timeout` | 20 | 点击后等广告出现的秒数，超时即重启应用重试 |
| `ad_loading_timeout` | 20 | 页面显示「加载中」时最多等多久 |
| `ad_min_watch` / `ad_default_watch` | 30 / 40 | 非快速模式下的停留秒数 |
| `fast_ad_exit` | true | 快速退出：广告出现后停几秒，用 `am start` 拉回主界面（不按返回键） |
| `fast_ad_wait_sec` | 12 | 快速退出的停留秒数（6 秒时偶尔「进度未变」，12 秒实测稳定到账） |
| `pangle_wait_sec` | 46 | 穿山甲互动激励（`Stub_Standard_Portrait_Activity`，页面写「再逛45秒后可领奖」）的停留秒数，单独等够再拉回主界面 |
| `fresh_app_each_ad` | false | true=每次点广告前都先重启应用（配合 `fresh_app_warmup_sec`） |
| `fresh_app_warmup_sec` | 20 | 重启后等主页就绪的最长秒数 |
| `nofill_retry_wait_sec` | 0 | 兼容旧参数；现在无填充一律自动重启重试 |
| `keep_foreground` | false | 是否把模拟器窗口置前（默认后台操作） |
| `save_shots` | true | 异常/进广告页时截图 |
| `clean_apk` | false | 结束前清理本次运行新增的安装包 |

---

## 命令行

```text
python abot/bot.py                          # 全自动，一直跑到今日额度全部领完
python abot/bot.py --max-ads 3 --no-until-done   # 只成功 3 个就停
python abot/bot.py --max-minutes 60 --max-attempts 60  # 自定义硬上限
python abot/bot.py --dry-run                # 只看状态，不点击
python abot/bot.py --foreground             # 把模拟器窗口置前
python abot/bot.py --clean-apk              # 清理本次新增安装包
python abot/bot.py --serial 127.0.0.1:16416 # 临时指定设备
python diagnose.py                          # 环境自检
python monitor.py --seconds 480             # 只读监控手动操作（记录 focus/广告日志/截图）
python selftest.py                          # 安全层回归测试
```

- `run.bat` = `python abot/bot.py %*`；`check.bat` = `python diagnose.py`
- `monitor.py` 是排查利器：你手动点一次广告，它会把「点击→(几秒)→广告页→日志」整条时间线记下来，用来判断是脚本问题还是广告侧问题

---

## 常见问题

| 症状 | 原因 / 处理 |
|---|---|
| 一直停在「看广告 领时长」不动 | `ad_open_timeout=20`，20 秒没广告就重启应用再点；失败会自动退避继续，不会停 |
| 一直「广告加载失败，点击重试」/ 各来源都无填充 | **没做 OAID 修复**（见上文一节）；先 `adb logcat -d \| grep -i oaid` 看是否 `Invalid Android OAID` |
| 广告页黑屏，只有左上返回 | 正常，视频层截不出来。脚本停 12 秒后用 `am start` 拉回主界面即可，奖励照发 |
| 广告 2 秒自己关掉，进度不涨 | 偶发（广告侧中断）。脚本记为 `no_reward`、保存现场、重启应用后自动继续；实测每 10 条大约遇到 1~2 次，不影响最终领完 |
| 「进度未变」，但时长涨了 | 阶段切换时（分母从 9 变 3 变 9）属正常，脚本按「阶段推进并到账」处理 |
| 今日刷满后 | 页面出现「今日广告已看完，请明日再来」，脚本识别后以 `quota_done` 正常退出；过了 0 点重置 |
| 重启模拟器后又要重新修 OAID 吗 | 不用。LSPosed/模块/配置都在 `/data/adb`，重启自动加载 |
| 模拟器窗口要开着吗 | 要（VM 得跑）；窗口可以最小化。`stay_on_while_plugged_in` 由脚本自动设置防息屏 |
| 需要先手动 `adb connect` 吗 | 不需要。脚本启动时自己连（`serial` 为空则轮询 16384/16416/… 端口，最多等 45s）；运行中掉线会自动重连。`diagnose.py` 也是一样 |
| 换了实例 / 清空了数据 | ZygiskNext、LSPosed、OAID Provider、模块作用域都要按 OAID 那节重做一遍 |

---

## 目录结构

```
abot/
  bot.py         状态机主循环（点击→等广告→退出→核对→失败自愈→循环）+ 会话档案
  safety.py      场景分类、危险词/危险包、白名单关闭控件（核心防护）
  device.py      adb 封装（连接、tap、dump、focus、wm size…）
  ui.py          uiautomator XML 解析
diagnose.py      环境自检（设备、场景、进度、入口、最近竞价日志）
monitor.py       只读监控（手动操作时间线）
selftest.py      安全层回归测试
config.example.json
run.bat / check.bat
docs/CHANGELOG.md   开发过程与每一版踩坑记录
logs/run-YYYYMMDD.log            文本日志
logs/runs/session-*/             结构化会话档案（events.jsonl / summary.json / diag 现场）
```

---

## 参考项目

- [xinyuan-ai-China/waixz-ad-auto](https://github.com/xinyuan-ai-China/waixz-ad-auto) — 同题 App 版 + Python 版，广告页 UI 与节奏参考
- [xiashen180/Waixingzai-Accelerator-Ad-Automation-Script](https://github.com/xiashen180/Waixingzai-Accelerator-Ad-Automation-Script) — 发奖机制、接口校验、环境自检思路
- [xiangtailiang/oaid-module](https://github.com/xiangtailiang/oaid-module) — **OAID Provider**（LSPosed 模块，本项目 OAID 修复的核心）
- [Dr-TSNG/ZygiskNext](https://github.com/Dr-TSNG/ZygiskNext)、[LSPosed/LSPosed](https://github.com/LSPosed/LSPosed)

---

## 免责声明

- 本项目仅供**学习与个人研究**（Android UI 自动化 / adb / LSPosed 调试）。
- 自动化操作**可能违反「外星仔加速器」的服务条款**，存在账号被风控、时长被清的风险，后果自负。
- 激励广告是广告主付费的曝光，请不要高强度刷量或批量账号操作；建议只领取每日自然额度（21 条 = 6 小时）。
- 使用时请遵守所在地区法律法规。若相关方要求，请联系删除。

## License

MIT — 见 [LICENSE](LICENSE)。
