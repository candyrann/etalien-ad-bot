"""被动监控：记录你手动操作期间的界面切换与广告竞价日志（只读，不点击）。

用法： python monitor.py --seconds 600
输出： logs/watch-YYYYmmdd-HHMMSS.log
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from abot import ui  # noqa: E402
from abot.device import AdbError, Device  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))

KEYS = ("ly_ad", "BeiZis", "cjsdkad", "SigAds", "KSAdSDK", "onAdFailed", "onAdLoaded",
        "onReward", "onErrorResponse", "reward----", "onADLoaded", "onAdShow",
        "onAdClick", "onAdClose", "startReward", "loadReward")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=600)
    ap.add_argument("--config", default=os.path.join(ROOT, "config.json"))
    args = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    cfg = json.load(open(args.config, encoding="utf-8"))
    dev = Device(cfg["adb"], cfg.get("serial", ""))
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = os.path.join(ROOT, "logs", f"watch-{ts}.log")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    f = open(path, "a", encoding="utf-8")

    def log(msg):
        line = f"[{datetime.now():%H:%M:%S}] {msg}"
        print(line, flush=True)
        f.write(line + "\n")
        f.flush()

    try:
        dev.shell("logcat -c")
    except AdbError:
        pass
    seen = 0
    last_focus = None
    last_dump_t = 0.0
    ad_dump_done = False
    log("========== 开始监控手动操作（只读，不点击）==========")
    t0 = time.time()
    try:
        while time.time() - t0 < args.seconds:
            try:
                focus = dev.focus()
            except AdbError:
                time.sleep(1)
                continue

            if focus != last_focus:
                log(f"界面变化 → {focus.split('/')[-1] if focus else '(空)'}")
                last_focus = focus

            # 进入非主页 / 主页 时抓一次控件文字与截图，便于还原当时画面
            if focus and "MainActivity" not in focus and "Launcher" not in focus and not ad_dump_done:
                ad_dump_done = True
                log("  → 进入广告/非主页，抓取页面文字")
                try:
                    nodes = ui.parse(dev.dump_ui())
                    txts = [n.text for n in nodes if n.text][:30]
                    descs = [n.desc for n in nodes if n.desc][:12]
                    log(f"     文本: {txts}")
                    log(f"     描述: {descs}")
                    shot = os.path.join(ROOT, "logs", "shots", f"watch_{ts}_{int(time.time()-t0)}s.png")
                    dev.screencap(shot)
                    log(f"     截图: {shot}")
                except Exception as e:
                    log(f"     抓取失败: {e}")

            # 抓新增的广告相关日志
            try:
                out = dev.shell(
                    "logcat -d -v brief 2>/dev/null | tail -n 400", timeout=12)
            except AdbError:
                out = ""
            lines = [l for l in out.splitlines() if any(k in l for k in KEYS) and "OADIDSDKHelper" not in l]
            if len(lines) > seen:
                for line in lines[seen:]:
                    log(f"  logcat: {line[:160]}")
                seen = len(lines)
            elif len(lines) < seen:
                seen = len(lines)

            time.sleep(0.7)
    finally:
        log("========== 监控结束 ==========")
        f.close()


if __name__ == "__main__":
    main()
