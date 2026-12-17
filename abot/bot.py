"""外星人加速器 —— 看广告领时长 自动执行器（安全版）

安全模型（这是本工具最重要的部分）：
  1. **只有确认前台是「自家应用 + MainActivity + 出现主页标记文字」时才允许点业务按钮**；
     广告页里出现「免看广告」这类字样绝不会再被误认成主页。
  2. 广告页只允许点白名单控件：跳过 / 关闭 / 残忍离开，其它一律不碰。
  3. 安装器、下载器、应用市场、浏览器、支付宝、以及应用自己的「下载/安装分发」页面，
     一律**不点击**，只按返回退出。
  4. 每次运行前后对比 /sdcard/Download，报告新增安装包（可选清理）。
  5. 模拟器默认 60 秒熄屏会导致视频解码暂停、倒计时冻结，启动时自动关掉。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from abot import safety, ui  # noqa: E402
from abot.device import AdbError, Device  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CTA_PATTERNS = [
    "加载失败", "点击重试", "看广告 领时长", "领时长", "立即观看",
    "点击观看", "观看视频", "看视频", "马上观看",
]


def _utf8():
    for s in ("stdout", "stderr"):
        try:
            getattr(sys, s).reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


class Log:
    def __init__(self, path):
        self.path = path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.f = open(path, "a", encoding="utf-8")

    def __call__(self, msg):
        line = f"[{datetime.now():%H:%M:%S}] {msg}"
        print(line, flush=True)
        self.f.write(line + "\n")
        self.f.flush()

    def close(self):
        self.f.close()


def _raise_mumu():
    if os.name != "nt":
        return False
    try:
        u = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def cb(hwnd, _lp):
            n = u.GetWindowTextLengthW(hwnd)
            if n:
                b = ctypes.create_unicode_buffer(n + 1)
                u.GetWindowTextW(hwnd, b, n + 1)
                if "MuMu" in b.value and u.IsWindowVisible(hwnd):
                    found.append(hwnd)
            return True

        u.EnumWindows(cb, 0)
        for h in found:
            u.ShowWindow(h, 9)
            u.SetForegroundWindow(h)
        return bool(found)
    except Exception:
        return False


class Bot:
    def __init__(self, cfg, log: Log, dry=False):
        self.cfg = cfg
        self.log = log
        self.dry = dry
        self.dev = Device(cfg["adb"], cfg.get("serial", ""), dry=dry)
        self.pkg = cfg["package"]
        self.main_act = cfg.get("main_activity", ".ui.MainActivity")
        self.shot_dir = os.path.join(ROOT, "logs", "shots")
        self.done = 0
        self.fail_streak = 0
        self.stage_full = 0
        self.danger_count = 0
        self.nofill_retries = 0
        self.app_fresh = False
        self._screen = (0, 0)
        self.apk_before: set[str] = set()

    def screen(self):
        """缓存屏幕分辨率（适配不同机型/模拟器实例）。"""
        if not self._screen or not self._screen[0]:
            try:
                self._screen = self.dev.wm_size() or (720, 1280)
            except Exception:
                self._screen = (720, 1280)
        return self._screen

    def wait_main_ready(self, timeout: float = 30) -> bool:
        """冷启动后等主页真正渲染完：场景=MAIN 且能读到「N / M」进度。"""
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.dry:
                return True
            if self.scene().state == safety.S_MAIN:
                if ui.progress(self.dump()):
                    return True
            time.sleep(2)
        return False

    # ============ 场景 ============
    def scene(self) -> safety.Scene:
        return safety.classify(self.dev.focus(), self.pkg, self.main_act)

    def dump(self):
        xml = self.dev.dump_ui()
        return ui.parse(xml) if xml else []

    def shot(self, tag):
        if self.cfg.get("save_shots", True):
            self.dev.screencap(os.path.join(self.shot_dir, f"{datetime.now():%H%M%S}_{tag}.png"))

    @staticmethod
    def label(nodes, click) -> str:
        x1, y1, x2, y2 = click.bounds
        for n in nodes:
            if n.text and x1 <= n.cx <= x2 and y1 <= n.cy <= y2:
                return n.text
        return click.text or "按钮"

    # ============ 环境 ============
    def prepare(self):
        if self.dry:
            return
        self.dev.shell("settings put global stay_on_while_plugged_in 7")
        self.dev.shell("settings put system screen_off_timeout 1800000")
        self.dev.shell("input keyevent KEYCODE_WAKEUP")
        self.log(
            "屏幕常亮：stay_on=%s timeout=%sms"
            % (
                self.dev.shell("settings get global stay_on_while_plugged_in").strip(),
                self.dev.shell("settings get system screen_off_timeout").strip(),
            )
        )

    def wake(self):
        if not self.dry:
            self.dev.shell("input keyevent KEYCODE_WAKEUP")

    def list_apks(self) -> set[str]:
        """扫描可能落安装包的位置：Download（含穿山甲 .csj 等隐藏缓存）+ 各应用数据目录。"""
        out = self.dev.shell(
            "find /sdcard/Download /sdcard/Android/data -name '*.apk' 2>/dev/null"
        )
        return {x.strip() for x in out.splitlines() if x.strip().lower().endswith(".apk")}

    def report_apks(self):
        now = self.list_apks()
        new = sorted(now - self.apk_before)
        if not new:
            return []
        self.log(f"⚠ 本次运行期间新增 {len(new)} 个安装包：")
        for p in new:
            size = self.dev.shell(f"du -h '{p}' 2>/dev/null | cut -f1").strip()
            self.log(f"    {p}  ({size})")
        if self.cfg.get("clean_apk"):
            for p in new:
                self.dev.shell(f"rm -f '{p}'")
                self.log(f"    已删除（clean_apk）: {p}")
        else:
            self.log("    未删除。确认无误后可自行清理，或加 --clean-apk")
        return new

    # ============ 恢复 ============
    def to_main(self) -> bool:
        """把界面拨回自家主页；外部界面只按返回，不点击。"""
        for _ in range(4):
            sc = self.scene()
            if sc.state == safety.S_MAIN:
                return True
            if sc.state == safety.S_DANGER:
                self.exit_danger(sc)
                continue
            if sc.state == safety.S_AD:
                self.log("   → 广告页残留，拉回主页")
                self.reveal_main()
                continue
            self.log(f"   → 当前 {sc.state}（{sc.act}），返回并拉回主页")
            self.dev.back()
            time.sleep(1.2)
            if self.scene().state != safety.S_MAIN:
                self.reveal_main()
        return self.scene().state == safety.S_MAIN

    def reveal_main(self):
        if not self.dry:
            self.dev.shell(f"am start -n {self.pkg}/{self.main_act} 2>/dev/null")
        time.sleep(2.0)

    def exit_danger(self, sc: safety.Scene):
        """安装器/下载器/浏览器/市场/支付：只退出，绝不点任何按钮。"""
        self.danger_count += 1
        self.log(f"   ⛔ 拦截：{sc.reason} —— 不做任何点击，退出")
        self.shot("danger")
        self.dev.back()
        time.sleep(1.5)
        if self.scene().state == safety.S_DANGER:
            self.dev.back()
            time.sleep(1.5)
        if self.scene().state == safety.S_DANGER:
            self.log("   ⛔ 返回无效，直接拉回主页")
            self.reveal_main()

    # ============ 主页 CTA ============
    def find_cta(self, nodes):
        """严格模式：页面必须带主页标记，否则一个都不点。"""
        if not safety.has_main_markers([n.text for n in nodes]):
            return None, "页面缺主页标记"
        for p in CTA_PATTERNS:
            n = ui.find_text(nodes, p)
            if n:
                c = n.clickable_self_or_parent()
                if c and not safety.is_danger_text(self.label(nodes, c)):
                    return c, ""
        best = None
        sw, sh = self.screen()
        if ui.progress(nodes) is None:
            # 冷启动未渲染完时页面只有一个占位可点控件（会读成「按钮」），绝不能当入口点
            return None, "页面内容未加载完（读不到进度），不盲点"
        # 实测：720x1280 与 900x1600 两个实例上 CTA 都在 y≈890~960（未随高度缩放）
        lo, hi = 840, 1000
        minw, minh = int(sw * 0.55), 40
        for n in nodes:
            if not n.clickable or not (lo < n.cy < hi) or n.w < minw or n.h < minh:
                continue
            if safety.is_danger_text(self.label(nodes, n)):
                continue
            if best is None or n.w * n.h > best.w * best.h:
                best = n
        return (best, "") if best else (None, "未找到入口按钮")

    def tap_guarded(self, x, y, what: str, expect: str = safety.S_MAIN) -> bool:
        """点击前再确认一次场景符合预期，避免界面切换瞬间点错。

        主页业务按钮 expect=S_MAIN；广告页关闭控件 expect=S_AD。
        """
        sc = self.scene()
        if sc.state != expect:
            self.log(f"   ✋ 放弃点击「{what}」：场景已变成 {sc.state}")
            return False
        if self.dry:
            self.log(f"   [dry-run] tap {what} @({x},{y})")
            return True
        self.dev.tap(x, y)
        return True

    # ============ 等待 ============
    def wait_loading(self) -> bool:
        """主页显示「加载中」：不点，等它变成可点或广告自己出来。"""
        limit = self.cfg["ad_loading_timeout"]
        t0 = time.time()
        self.log(f"   ⏳ 广告加载中，等待（最多 {limit}s，期间不点击）")
        while time.time() - t0 < limit:
            time.sleep(2.0)
            sc = self.scene()
            if sc.state == safety.S_AD:
                self.log(f"   ✓ 广告已就绪（等待 {time.time() - t0:.0f}s）")
                return True
            if sc.state == safety.S_DANGER:
                self.exit_danger(sc)
                return False
            if sc.state == safety.S_MAIN:
                nodes = self.dump()
                cta, _ = self.find_cta(nodes)
                if cta and not safety.is_loading(self.label(nodes, cta)):
                    return True
        self.log("   ! 加载超时")
        return False

    def logcat_clear(self):
        if not self.dry:
            self.dev.shell("logcat -c")

    def ad_fail_reasons(self) -> list[str]:
        """读取聚合广告(ly_ad)的竞价失败原因，用于判断是「没人给广告」还是单纯慢。"""
        try:
            out = self.dev.shell(
                "logcat -d -v brief 2>/dev/null | grep -E 'reward----|onAdFailedToLoad' | tail -30"
            )
        except AdbError:
            return []
        reasons = []
        for line in out.splitlines():
            msg = line.split(": ", 1)[-1].strip()
            low = msg.lower()
            if any(k in low for k in ("无广告", "无竞价", "填充", "invalid", "无效", "上限", "限制", "频")):
                if msg not in reasons:
                    reasons.append(msg[:110])
            elif "onAdFailedToLoad" in msg and msg not in reasons:
                reasons.append(msg[:110])
        return reasons[:8]

    def wait_ad_open(self, timeout: float) -> tuple:
        """等广告出现。返回 (结果, 原因列表)。结果: ad / danger / nofill / timeout。

        实测（2026-12-15 02:58）：点击 02:58:15.933 → KsRewardVideoActivity 02:58:45.940，
        隔了整整 30 秒；另一次 5 秒（02:47:28→33）、另一次 22s 时长。所以：
        - 看到 onAdFailedToLoad 只代表聚合层 5 家没给，**绝不能放弃/重启**，要一直等兜底渠道；
        - 之前脚本 3s 判失败 + 15s 宽限 = 18s 就 force-stop，正好掐死 30 秒才到的广告。
        """
        t0 = time.time()
        first_fail = None
        reasons = []
        last_note = 0.0
        while time.time() - t0 < timeout:
            if self.dry:
                return "ad", []
            sc = self.scene()
            if sc.state == safety.S_AD:
                self.log(f"   广告已打开（等待 {time.time() - t0:.0f}s）")
                if first_fail is not None:
                    self.log(f"   ✓ 聚合层失败后由兜底渠道补上（失败后等了 {time.time() - first_fail:.0f}s）")
                return "ad", reasons
            if sc.state == safety.S_DANGER:
                self.exit_danger(sc)
                return "danger", reasons
            if time.time() - t0 > 1.2:
                rs = self.ad_fail_reasons()
                if rs and any("onAdFailedToLoad" in r for r in rs) and first_fail is None:
                    first_fail = time.time()
                    reasons = rs
                    self.log(
                        f"   ! 聚合层无填充（{len(rs)} 条）——不重启不放弃，继续等兜底渠道"
                        f"（实测最晚 ~30s 才出）最长 {timeout:.0f}s"
                    )
                if first_fail is not None and time.time() - last_note > 10:
                    last_note = time.time()
                    self.log(f"   ⏳ 仍在等待广告（已等 {time.time() - t0:.0f}s）")
            time.sleep(1.2)
        return ("nofill" if reasons else "timeout"), reasons

    def recover_app(self, why: str = "复位卡死的「加载中」状态", warmup: bool = True):
        """关闭应用并重新打开（复位卡死的加载状态/准备下一次点击）。

        2026-12-17 用户要求：不要长等待。重启后只要主页渲染出来就立刻可以点，
        最多等 fresh_app_warmup_sec（默认 20s）让主页就绪，不再固定死等 25s。
        """
        self.log(f"   ↻ 重启应用（{why}）")
        if not self.dry:
            self.dev.shell(f"am force-stop {self.pkg}")
            time.sleep(1.0)
            self.dev.start_app(self.pkg)
            if warmup:
                t0 = time.time()
                ok = self.wait_main_ready(self.cfg.get("fresh_app_warmup_sec", 20))
                self.log(f"   ⏲ 主页就绪 {time.time() - t0:.0f}s" + ("" if ok else "（超时，仍继续）"))
        self.to_main()
        self.app_fresh = True

    # ============ 广告 ============
    def ad_target(self, nodes) -> int:
        floor = self.cfg["ad_min_watch"]
        cand = []
        for n in nodes:
            for t in (n.text, n.desc):
                if not t:
                    continue
                for pat in (r"强制停留\s*(\d+)", r"(\d+)\s*秒后可领取", r"倒计时\s*(\d+)"):
                    m = re.search(pat, t)
                    if m:
                        v = int(m.group(1))
                        if 5 <= v <= 180:
                            cand.append(v)
        return max(floor, max(cand) + 4) if cand else max(floor, self.cfg["ad_default_watch"])

    def handle_ad(self) -> str:
        sc = self.scene()
        nodes = self.dump()
        if not nodes:
            self.reveal_main()
            return "unknown"
        target = self.ad_target(nodes)
        self.log(f"   广告需停留约 {target}s（{sc.act.split('.')[-1]}）")

        if self.cfg.get("fast_ad_exit", True):
            # 用户实测（Android 15 实例）：黑屏广告起来后等几秒直接按返回退出，
            # 即使提示「未获得奖励」也照样结算 —— 不必等满 22~40 秒
            fast = float(self.cfg.get("fast_ad_wait_sec", 6))
            self.log(f"   ⏩ 快速模式：停 {fast:.0f}s 后按返回退出（不等完整广告）")
            t0 = time.time()
            while time.time() - t0 < fast:
                self.wake()
                time.sleep(min(2.0, max(0.3, fast - (time.time() - t0))))
                sc = self.scene()
                if sc.state == safety.S_DANGER:
                    self.exit_danger(sc)
                    return "danger"
                if sc.state != safety.S_AD:
                    self.log(f"   ✓ 广告自行结束（{int(time.time() - t0)}s）")
                    return "auto"
            for i in range(3):
                if self.scene().state != safety.S_AD:
                    break
                if not self.dry:
                    self.dev.back()
                self.log(f"   ↩ 返回退出广告（{i + 1}/3）")
                time.sleep(1.2)
            if self.scene().state == safety.S_AD:
                self.reveal_main()
            return "fast_exit"

        t0 = time.time()
        while time.time() - t0 < target:
            self.wake()
            time.sleep(min(3.0, max(0.3, target - (time.time() - t0))))
            sc = self.scene()
            if sc.state == safety.S_DANGER:
                self.exit_danger(sc)
                return "danger"
            if sc.state != safety.S_AD:
                self.log(f"   ✓ 广告自行结束（{int(time.time() - t0)}s）")
                return "auto"

        # 到点后仅允许点白名单关闭控件
        for _ in range(2):
            if self.scene().state != safety.S_AD:
                return "closed"
            nodes = self.dump()
            leave = safety.leave_node(nodes)
            if leave:
                self.log(f"   → 挽留弹窗，点「{leave.text}」")
                if self.tap_guarded(leave.cx, leave.cy, "残忍离开", expect=safety.S_AD):
                    time.sleep(2)
                continue
            close = safety.safe_close_node(nodes)
            if close:
                self.log("   → 点跳过/关闭")
                if self.tap_guarded(close.cx, close.cy, "跳过", expect=safety.S_AD):
                    time.sleep(2)
                continue
            self.log("   ! 广告页无白名单关闭控件，不盲点")
            break

        if self.scene().state == safety.S_AD:
            self.log("   → 拉回主页（奖励通常已结算）")
            self.reveal_main()
            return "revealed"
        return "closed"

    # ============ 主流程 ============
    def run(self) -> int:
        cfg = self.cfg
        self.log("=" * 62)
        self.log(f"设备 {self.dev.serial}  {self.dev.wm_size()}")
        self.prepare()
        if cfg.get("keep_foreground"):
            self.log("置前模拟器：" + ("成功" if _raise_mumu() else "跳过"))
        self.apk_before = self.list_apks()

        if not self.dev.is_running(self.pkg):
            self.log("应用未运行，启动中…")
            self.dev.start_app(self.pkg)
            time.sleep(7)
        if not self.to_main():
            self.log("× 回不到主页，停止")
            return 2

        # 冷启动后页面要 15~25 秒才渲染完（期间进度读不到、按钮是占位的）
        if not self.wait_main_ready(30):
            self.log("   ! 30s 内页面内容仍未加载完，继续等待")
        nodes = self.dump()
        p0 = ui.progress(nodes) or (0, 0)
        self.log(f"起始进度 {p0[0]}/{p0[1]}")

        if self.dry:
            cta, why = self.find_cta(nodes)
            self.log(
                "dry-run：状态=%s 入口=%s 停留=%ss %s"
                % (
                    self.scene().state,
                    self.label(nodes, cta) if cta else "未识别",
                    self.ad_target(nodes),
                    why,
                )
            )
            return 0

        deadline = time.time() + cfg["total_timeout_min"] * 60
        while self.done < cfg["max_ads"]:
            if time.time() > deadline:
                self.log("× 到达总时长上限")
                break

            sc = self.scene()

            if sc.state == safety.S_DANGER:
                self.exit_danger(sc)
                continue
            if sc.state == safety.S_AD:
                self.handle_ad()
                self.to_main()
                continue
            if sc.state != safety.S_MAIN:
                self.log(f"— 非主页（{sc.state} {sc.act}），恢复")
                if not self.to_main():
                    self.fail_streak += 1
                    if self.fail_streak >= cfg["max_fail_streak"]:
                        self.log("× 反复回不到主页，停止")
                        break
                continue

            nodes = self.dump()
            if safety.is_done([n.text for n in nodes]):
                self.log("✓ 页面提示今日额度已用完")
                break

            prog = ui.progress(nodes)
            cta, why = self.find_cta(nodes)
            if not cta:
                self.log(f"   ! {why}")
                self.fail_streak += 1
                if self.fail_streak >= cfg["max_fail_streak"]:
                    self.log("× 连续识别不到入口，停止")
                    break
                self.to_main()
                time.sleep(2)
                continue

            label = self.label(nodes, cta)

            if safety.is_loading(label):
                # 关键：「加载中」很可能正是 30 秒等待窗口 —— 先等广告，不能立刻重启把窗口掐掉
                self.log(f"   ⏳ 页面在「加载中」，先等广告（最多 {cfg['ad_open_timeout']}s），不重启")
                res2, _ = self.wait_ad_open(cfg["ad_open_timeout"])
                if res2 == "ad":
                    self.handle_ad()
                    reward = self.collect_reward(prog)
                    if reward is True:
                        self.done += 1
                        self.fail_streak = 0
                        self.nofill_retries = 0
                    elif reward is False:
                        self.fail_streak += 1
                    continue
                if res2 == "danger":
                    self.fail_streak += 1
                    continue
                # 等满一整个超时窗口仍无广告，才认为卡死，重启复位
                self.log("   ! 等满仍无广告，重启应用复位")
                self.recover_app()
                nodes = self.dump()
                cta, _ = self.find_cta(nodes)
                if not cta or safety.is_loading(self.label(nodes, cta)):
                    sc_now = self.scene()
                    # 重启时可能碰到开屏广告/残留广告页或短暂加载，别急停：交回主循环处理，
                    # 连续多次都不行才停（之前这里直接 break，01:26 就这样提前停产了）
                    if sc_now.state == safety.S_AD:
                        self.log("   → 重启后遇到广告页，交给主循环处理")
                    else:
                        self.fail_streak += 1
                        self.log(f"   ! 重启后仍无入口（{sc_now.state}，计 {self.fail_streak}）")
                        if self.fail_streak >= cfg["max_fail_streak"]:
                            self.log("× 连续多次重启后都不可用，停止")
                            break
                        time.sleep(2)
                continue

            if prog and prog[0] >= prog[1]:
                # 阶段完成后应用会自动切到下一阶段；连续几次都没变化就认为今日结束
                self.stage_full += 1
                if self.stage_full >= 3:
                    self.log(f"✓ 进度停在 {prog[0]}/{prog[1]} 不再变化，判定今日额度已用完")
                    break
                self.log(f"✓ 本阶段已满 {prog[0]}/{prog[1]}，等待下一阶段出现（{self.stage_full}/3）")
                time.sleep(2.0)
                continue
            self.stage_full = 0

            self.log(f"— {prog[0] if prog else '?'}/{prog[1] if prog else '?'} → 点击「{label[:14]}」")
            # 实测：聚合层 5 家基本一直失败；真正出广告的是兜底渠道（sigmob / kwad webview），
            # 而兜底渠道每个进程基本只给一次 → 每次点之前先重启应用，保证是"新进程首次点击"
            if cfg.get("fresh_app_each_ad", True) and not getattr(self, "app_fresh", False):
                self.recover_app("新进程首次点击才有兜底渠道广告")
                continue
            self.logcat_clear()
            if not self.tap_guarded(cta.cx, cta.cy, label):
                continue
            self.app_fresh = False  # 这个进程已经消费过一次点击，下次需重新冷启动

            res, reasons = self.wait_ad_open(cfg["ad_open_timeout"])
            if res == "danger":
                self.fail_streak += 1
                continue
            if res == "nofill":
                self.log(f"   ⛔ 等满 {cfg['ad_open_timeout']}s 聚合层无填充且兜底渠道也没来，明细：")
                for r in reasons:
                    self.log(f"      · {r}")
                self.shot("nofill")
                self.recover_app()
                max_r = cfg.get("nofill_max_retries", 0)
                if self.nofill_retries < max_r:
                    self.nofill_retries += 1
                    wait = float(cfg.get("nofill_retry_wait_sec", 0))
                    if wait > 0:
                        self.log(f"   ⏳ 等待 {wait:.0f}s 后重试 [{self.nofill_retries}/{max_r}]")
                        time.sleep(wait)
                    else:
                        self.log(f"   → 立即重试 [{self.nofill_retries}/{max_r}]（重启后直接点）")
                    continue
                self.log("× 多次尝试仍无填充：广告平台没给广告（设备/时段），稍后再跑")
                break
            if res == "timeout":
                # 超时但没抓到失败日志：看按钮是否还在「加载中」
                self.shot("no_ad")
                if not self.to_main():
                    break
                nodes2 = self.dump()
                cta2, _ = self.find_cta(nodes2)
                if cta2 and safety.is_loading(self.label(nodes2, cta2)):
                    self.log("   → 卡在加载中，重启应用复位")
                    self.recover_app()
                    self.fail_streak += 1
                    if self.fail_streak >= cfg["max_fail_streak"]:
                        self.log("× 连续几次都拉不到广告，停止")
                        break
                    continue
                self.fail_streak += 1
                self.log(f"   ! {cfg['ad_open_timeout']}s 未出现广告（计 {self.fail_streak}）")
                if self.fail_streak >= cfg["max_fail_streak"]:
                    self.log("× 广告持续开不出来，停止")
                    break
                time.sleep(2)
                continue

            self.handle_ad()
            reward = self.collect_reward(prog)
            if reward is True:
                self.done += 1
                self.fail_streak = 0
                self.nofill_retries = 0  # 成功后重试额度复位，否则下一轮一超时就误判「次数用完」
            elif reward is False:
                self.fail_streak += 1
                if self.fail_streak >= cfg["max_fail_streak"]:
                    self.log("× 连续未到账，停止")
                    break
            time.sleep(1.0)

        final = ui.progress(self.dump()) or (0, 0)
        new_apks = self.report_apks()
        if self.danger_count:
            self.log(f"⚠ 本次共拦截 {self.danger_count} 次外部/安装界面")
        self.log("-" * 62)
        self.log(f"结束：成功 {self.done} 个，进度 {p0[0]} → {final[0]}/{final[1]}，新增安装包 {len(new_apks)}")
        return 0

    def collect_reward(self, before):
        """回主页核对进度。读不到重试，仍读不到返回 None（不计成功）。"""
        if not self.to_main():
            return None
        for _ in range(3):
            after = ui.progress(self.dump())
            if after:
                # 阶段切换：分母变了（如 阶段二 2/3 → 阶段三 0/9），说明上一阶段完成，算到账
                if before and after[1] != before[1]:
                    self.log(
                        f"   ✓ 阶段推进并到账（{before[0]}/{before[1]} → {after[0]}/{after[1]}）"
                    )
                    return True
                if before and after[0] > before[0]:
                    self.log(f"   ✓ 奖励到账 {before[0]} → {after[0]}/{after[1]}")
                    return True
                self.log(f"   ! 进度未变 {after[0]}/{after[1]}")
                return False
            time.sleep(1.5)
        self.log("   ! 进度读不到（界面异常），本次不计成功")
        self.shot("no_progress")
        return None


def main(argv=None) -> int:
    _utf8()
    ap = argparse.ArgumentParser(description="外星人加速器 看广告领时长 自动化（安全版）")
    ap.add_argument("--config", default=os.path.join(ROOT, "config.json"))
    ap.add_argument("--max-ads", type=int)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--foreground", action="store_true")
    ap.add_argument("--clean-apk", action="store_true", help="清理本次运行新增的安装包")
    ap.add_argument("--nofill-retries", type=int, help="无填充时最多重试几轮")
    ap.add_argument("--nofill-wait", type=int, help="无填充重试间隔秒数")
    ap.add_argument("--serial", help="设备序列号或 主机:端口，覆盖 config.json 的 serial（如 127.0.0.1:16416）")
    args = ap.parse_args(argv)

    cfg = json.load(open(args.config, encoding="utf-8"))
    if args.serial:
        cfg["serial"] = args.serial
    if args.max_ads:
        cfg["max_ads"] = args.max_ads
    if args.foreground:
        cfg["keep_foreground"] = True
    if args.clean_apk:
        cfg["clean_apk"] = True
    if args.nofill_retries is not None:
        cfg["nofill_max_retries"] = args.nofill_retries
    if args.nofill_wait is not None:
        cfg["nofill_retry_wait_sec"] = args.nofill_wait

    log = Log(os.path.join(ROOT, "logs", f"run-{datetime.now():%Y%m%d}.log"))
    try:
        return Bot(cfg, log, dry=args.dry_run).run()
    except AdbError as e:
        log(f"× ADB 错误：{e}")
        return 3
    except KeyboardInterrupt:
        log("已手动中断")
        return 130
    finally:
        log.close()


if __name__ == "__main__":
    sys.exit(main())
