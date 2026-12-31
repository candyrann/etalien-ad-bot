"""安全层：界面分类、危险控件识别、下载/安装防护。

原则：**只有确认是自己的主页才允许点击业务按钮**；
在广告页只允许点「跳过 / 关闭 / 残忍离开」；
在安装器、下载器、浏览器、外部应用里一律不点，只退出。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# ---------------- 界面状态 ----------------
S_MAIN = "MAIN"          # 自家的 看广告 主页
S_AD = "AD"              # 广告页（允许极窄的关闭操作）
S_APP_OTHER = "APP"      # 自家应用但不在主页
S_DANGER = "DANGER"      # 安装器 / 下载器 / 浏览器 / 外部应用
S_UNKNOWN = "UNKNOWN"    # 认不出来

# 广告 Activity 特征（命中即按广告页处理，只做关闭）
# 2026-12-31 补：之前只认 rewardvideo/adactivity 等，漏掉了穿山甲 stub、倍孜、章鱼等页面，
# 导致广告已显示却被当成「超时未出现广告」而重启应用（ad_timeout）。
AD_HINTS = (
    "rewardvideo", "adactivity", "ad_activity", "sigmob", "kwad", "pangle",
    "bytedance", "byazt", "csj", "adn", "mintegral", "gdt", "adky", "bdad",
    "interstitial", "playable", "splashad", "openadsdk",
    "portrait",          # PortraitAdActivity / PortraitTransparentAdActivity / Stub_Standard_Portrait_Activity / WMPortraitActivity
    "transparentad", "stub_standard",
    "beizi", "bzdp",     # 倍孜广告页（BZDpActivity 等）
    "octopus", "stopover",  # 章鱼广告（StopoverDialogActivity 停留页）
    "mobreward", "ttreward", "ksreward", "wmportrait", "appsdkdex",
)

# 绝不允许出现"点一下"的外部界面：安装器、下载器、应用市场、浏览器、支付类
DANGER_PKGS = (
    "com.android.packageinstaller",
    "com.google.android.packageinstaller",
    "com.android.providers.downloads",
    "com.android.documentsui",
    "com.android.intentresolver",
    "com.android.settings",
    "com.android.permissioncontroller",
    "com.android.vending",
    "com.tencent.android.qqdownloader",   # 应用宝
    "com.huawei.appmarket",
    "com.xiaomi.market",
    "com.oppo.market",
    "com.bbk.appstore",
    "com.android.browser",
    "com.android.chrome",
    "com.UCMobile",
    "com.tencent.mtt",
    "com.eg.android.AlipayGphone",        # 支付宝
    "com.taobao.taobao",
    "com.jingdong.app.mall",
    "com.xunmeng.pinduoduo",
)
# 自家应用里属于"下载/安装/分发"的页面，同样禁止点击
APP_DANGER_ACT = (
    "PlayBoxPackageOpen", "PlayBoxPackageOpenRouter", "LocalSelfInstall",
    "installer", "download", "Dlopt", "ApkFile",
)

# 广告页上允许点的控件（按 content-desc 精确匹配）
SAFE_CLOSE_DESC = (
    "skip_button", "close_button", "closeBtn", "close_btn", "skip_view",
    "dislike_btn", "ad_close", "tt_splash_skip_btn", "tt_reward_close",
)
# 广告页上允许点的文字（精确匹配）
SAFE_CLOSE_TEXT = ("跳过", "关闭", "关闭广告", "跳过广告", "×", "X")
# 挽留弹窗里"放弃奖励离开"
LEAVE_TEXT = ("残忍离开", "放弃奖励", "仍要离开", "确认离开", "直接退出", "放弃领取")

# 危险文字：出现这些的控件一律不点（会跳转/下载/唤起第三方）
DANGER_TEXT = re.compile(
    r"下载|安装|立即获取|跳转|体验|去逛逛|查看详情|了解更多|拨打|"
    r"唤起|打开应用|详情页|第三方|安装包|购买|下单|咨询|客服|测保费"
)

# 主页"加载中"文案：不可点，只等待
LOADING_TEXT = re.compile(r"加载中|请稍等|正在加载|加载失败正在重试")

# 主页业务标记：必须同时满足"自家主页 Activity + 出现这些文字"才算主页
MAIN_MARKERS = ("可暂停时长", "看广告 免费玩", "阶段一", "阶段二", "加油包", "UID:")

# 今日额度用尽
DONE_MARKERS = (
    "今日已领完", "明天再来", "明日再来", "已达上限", "次数已用完", "已全部领完",
    "今日广告已看完", "广告已看完", "今日额度已用完", "今日已达上限", "请明日再来",
)


@dataclass
class Scene:
    state: str
    pkg: str
    act: str
    reason: str = ""


def split_focus(focus: str) -> tuple[str, str]:
    if not focus or "/" not in focus:
        return "", ""
    pkg, _, act = focus.partition("/")
    return pkg, act


def classify(focus: str, own_pkg: str, own_main_act: str) -> Scene:
    pkg, act = split_focus(focus)
    if not pkg:
        return Scene(S_UNKNOWN, pkg, act, "拿不到前台界面")

    low_pkg, low_act = pkg.lower(), act.lower()

    # 1) 外部危险界面优先判定
    if pkg in DANGER_PKGS:
        return Scene(S_DANGER, pkg, act, f"外部界面 {pkg}")
    for bad in APP_DANGER_ACT:
        if bad.lower() in low_act and pkg == own_pkg:
            return Scene(S_DANGER, pkg, act, f"应用的下载/安装页 {act}")

    # 2) 广告页
    for h in AD_HINTS:
        if h in low_act or h in low_pkg:
            return Scene(S_AD, pkg, act, f"广告 {act}")

    # 3) 自家主页：包名 + Activity 都要对上
    if pkg == own_pkg and act.endswith(own_main_act.lstrip(".")):
        return Scene(S_MAIN, pkg, act, "")
    if pkg == own_pkg and act.split(".")[-1] == own_main_act.split(".")[-1]:
        return Scene(S_MAIN, pkg, act, "")

    # 4) 自家其它页面
    if pkg == own_pkg:
        return Scene(S_APP_OTHER, pkg, act, f"应用内其它页 {act}")

    return Scene(S_UNKNOWN, pkg, act, f"未知界面 {pkg}/{act}")


def has_main_markers(texts) -> bool:
    joined = " ".join(t for t in texts if t)
    return any(m in joined for m in MAIN_MARKERS)


def is_danger_text(s: str) -> bool:
    return bool(s) and bool(DANGER_TEXT.search(s))


def is_loading(s: str) -> bool:
    return bool(s) and bool(LOADING_TEXT.search(s))


def is_done(texts) -> bool:
    joined = " ".join(t for t in texts if t)
    return any(m in joined for m in DONE_MARKERS)


def safe_close_node(nodes):
    """只在广告页调用：返回允许点击的关闭控件，找不到返回 None。"""
    for d in SAFE_CLOSE_DESC:
        for n in nodes:
            if d.lower() in (n.desc or "").lower():
                return n.clickable_self_or_parent() or n
    for t in SAFE_CLOSE_TEXT:
        for n in nodes:
            if (n.text or "").strip() == t:
                return n.clickable_self_or_parent() or n
    return None


def leave_node(nodes):
    for t in LEAVE_TEXT:
        for n in nodes:
            if t in (n.text or ""):
                return n.clickable_self_or_parent() or n
    return None
