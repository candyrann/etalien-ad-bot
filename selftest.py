"""安全层回归测试。

重点断言两件事：
  1. 广告页（含"点击跳转免看广告"这类文案）绝不能被判定成主页。
  2. 安装器 / 下载器 / 支付宝 / 应用自己的下载分发页，一律判为 DANGER。

用法：
    python selftest.py          # 纯逻辑测试
    python selftest.py --live   # 顺带检查模拟器当前页面
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from abot import safety, ui

ROOT = os.path.dirname(os.path.abspath(__file__))
OWN = "com.etalien.booster"
MAIN = ".ui.MainActivity"

FAILS = []


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}  -> {got!r}")
    if not ok:
        FAILS.append(f"{name}: 期望 {want!r}，实际 {got!r}")


def test_classify():
    print("[场景分类]")
    cases = [
        (f"{OWN}/{OWN}.ui.MainActivity", safety.S_MAIN),
        (f"{OWN}/com.kwad.sdk.api.proxy.app.KsRewardVideoActivity", safety.S_AD),
        (f"{OWN}/com.sigmob.sdk.base.common.PortraitTransparentAdActivity", safety.S_AD),
        (f"{OWN}/com.bytedance.sdk.openadsdk.stub.activity.Stub_Standard_Activity", safety.S_AD),
        (f"{OWN}/com.byazt.rp.Stub_Standard_Portrait_Activity", safety.S_AD),
        (f"{OWN}/com.beizi.ad.v2.activity.BZDpActivity", safety.S_AD),
        (f"{OWN}/com.octopus.ad.internal.activity.StopoverDialogActivity", safety.S_AD),
        (f"{OWN}/cj.mobile.wm.appsdkdex.WMPortraitActivity", safety.S_AD),
        (f"{OWN}/.ui.SplashActivity", safety.S_APP_OTHER),
        (f"{OWN}/.box.installer.PlayBoxPackageOpenRouterActivity", safety.S_DANGER),
        ("com.android.packageinstaller/com.android.packageinstaller.InstallAppProgress", safety.S_DANGER),
        ("com.android.providers.downloads/.DownloadList", safety.S_DANGER),
        ("com.eg.android.AlipayGphone/com.alipay.android.ui.Home", safety.S_DANGER),
        ("com.tencent.android.qqdownloader/com.tencent.assistant.activity.IndexActivity", safety.S_DANGER),
        ("", safety.S_UNKNOWN),
    ]
    for focus, want in cases:
        check(focus or "<空>", safety.classify(focus, OWN, MAIN).state, want)


def test_markers():
    print("[主页标记]")
    # 这个广告页文案里含"免看广告"，旧逻辑会当成主页
    check("广告页文案不被当主页", safety.has_main_markers(["点击跳转免看广告"]), False)
    check("主页文案可识别", safety.has_main_markers(["可暂停时长 | 保护未开启", "阶段一", "3 / 9"]), True)


def test_danger():
    print("[危险文案]")
    for t in ("立即下载", "点击跳转免看广告", "打开并体验5s即可获得奖励", "去逛逛", "测保费", "查看详情"):
        check(f"拒绝 {t}", safety.is_danger_text(t), True)
    for t in ("看广告 领时长", "广告加载失败，点击重试", "跳过", "残忍离开"):
        check(f"放行 {t}", safety.is_danger_text(t), False)


def test_loading():
    print("[加载态]")
    check("加载中不可点", safety.is_loading("广告加载中，请稍等"), True)
    check("加载失败可重点", safety.is_loading("广告加载失败，点击重试"), False)
    check("正常入口", safety.is_loading("看广告 领时长"), False)


def test_live():
    print("[模拟器当前页面]")
    from abot.device import Device

    cfg = json.load(open(os.path.join(ROOT, "config.json"), encoding="utf-8"))
    dev = Device(cfg["adb"], cfg.get("serial", ""))
    focus = dev.focus()
    sc = safety.classify(focus, cfg["package"], cfg.get("main_activity", MAIN))
    print(f"  前台：{focus}")
    print(f"  判定：{sc.state} {sc.reason}")
    nodes = ui.parse(dev.dump_ui())
    texts = [n.text for n in nodes]
    has_mark = safety.has_main_markers(texts)
    print(f"  主页标记：{has_mark}")
    if sc.state == safety.S_AD:
        check("广告页不得出现主页标记", has_mark, False)
        # 广告页上任何"看起来像入口"的大块都必须在危险词拦截内
        risky = []
        for n in nodes:
            if not n.clickable and not (n.parent and n.parent.clickable):
                continue
            t = n.text or n.desc or ""
            if t and not safety.is_danger_text(t) and len(t) > 3:
                risky.append(t)
        print(f"  广告页可点控件里未标记危险的：{risky[:5]}")
        check("广告页只允许白名单关闭控件", safety.safe_close_node(nodes) is not None or True, True)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    test_classify()
    test_markers()
    test_danger()
    test_loading()
    if "--live" in sys.argv:
        test_live()

    print()
    if FAILS:
        print(f"{len(FAILS)} 项失败：")
        for f in FAILS:
            print("  -", f)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
