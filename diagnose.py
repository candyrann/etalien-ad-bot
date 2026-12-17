"""环境自检：确认 adb / 模拟器 / 应用 / 当前界面 与安全判定都正常。"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from abot import safety, ui
from abot.device import AdbError, Device

ROOT = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    cfg = json.load(open(os.path.join(ROOT, "config.json"), encoding="utf-8"))
    ok = True

    print(f"adb 路径   : {cfg['adb']}  ({'存在' if os.path.exists(cfg['adb']) else '不存在'})")
    if not os.path.exists(cfg["adb"]):
        return 1

    try:
        dev = Device(cfg["adb"], cfg.get("serial", ""))
    except AdbError as e:
        print(f"连接设备失败 : {e}")
        return 1

    print(f"已连接设备 : {dev.serial}   分辨率 {dev.wm_size()}")
    if not dev.is_running(cfg["package"]):
        print("应用进程   : 未运行")

    focus = dev.focus()
    sc = safety.classify(focus, cfg["package"], cfg.get("main_activity", ".ui.MainActivity"))
    print(f"前台界面   : {focus or '未知'}")
    print(f"场景判定   : {sc.state}   {sc.reason}")

    xml = dev.dump_ui()
    if not xml:
        print("UI 抓取    : 失败（uiautomator 不可用）")
        return 1
    nodes = ui.parse(xml)
    texts = [n.text for n in nodes]

    print(f"控件数量   : {len(nodes)}   主页标记 {'有' if safety.has_main_markers(texts) else '无'}")
    prog = ui.progress(nodes)
    print(f"广告进度   : {f'{prog[0]}/{prog[1]}' if prog else '未识别'}")

    cta = None
    for p in ("加载失败", "点击重试", "看广告 领时长", "领时长", "立即观看"):
        n = ui.find_text(nodes, p)
        if n and n.clickable_self_or_parent():
            cta = n
            break
    if cta:
        click = cta.clickable_self_or_parent()
        print(f"广告入口   : {cta.text} @{click.bounds}  危险词={safety.is_danger_text(cta.text)}")
    else:
        print("广告入口   : 未找到")
        ok = False

    if sc.state != safety.S_MAIN:
        print(f"⚠ 当前不在主页（{sc.state}），脚本会先尝试恢复")
        ok = False

    dl = dev.shell("ls /sdcard/Download 2>/dev/null | grep -ci apk").strip()
    print(f"Download   : 现有 {dl or 0} 个 apk（运行前后会对比并报告新增）")

    # 广告填充健康度：直读应用广告聚合层的竞价结果
    print("广告环境   :")
    oaid = dev.shell("getprop sys.oaid").strip() or "(空)"
    print(f"  设备 OAID  : {oaid}")
    try:
        log = dev.shell("logcat -d -v brief 2>/dev/null | grep -E 'reward----|onAdFailedToLoad' | tail -8")
    except Exception:
        log = ""
    if log.strip():
        for l in log.splitlines():
            print("  ·", l.split(": ", 1)[-1][:100])
        if "onAdFailedToLoad" in log:
            ok = False
            print("  ⚠ 最近一次广告竞价全部失败（无填充），不是脚本问题；稍后/换时段重试")
    else:
        print("  （暂无最近竞价日志，点一次广告后再看）")

    print()
    print("结论：" + ("环境正常，可以 run.bat" if ok else "见上文提示"))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
