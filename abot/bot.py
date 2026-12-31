"""外星人加速器 —— 看广告领时长 自动执行器

设计目标：长期稳定运行，不因偶发失败中断；任何一个失败都能自愈并留下现场证据。

安全模型：
  1. 只有确认前台是「自家应用 + MainActivity + 出现主页标记文字」时才允许点业务按钮。
  2. 广告页只允许点白名单控件：跳过 / 关闭 / 残忍离开。
  3. 安装器、下载器、应用市场、浏览器、支付宝等外部界面一律不点击，只退出。
  4. 每次运行前后审计安装包；关闭广告用 am start 拉回主界面（不按返回键）。
  5. 模拟器默认 60 秒熄屏会让视频解码暂停，启动时自动关闭。

可靠性模型（2026-12-19 重构）：
  - 不再「连续失败 3 次就停」：失败 → 保存现场（截图/UI/日志）→ 重启应用 → 退避 → 继续，
    直到今日额度全部领完 / 达到硬上限（默认 180 分钟或 120 次点击）。
  - ADB 掉线、UI 抓取失败、应用崩溃等异常都在主循环内捕获并自愈，不会让脚本退出。
  - 每次运行生成 logs/runs/session-*/events.jsonl 与 summary.json，失败现场在 diag/ 下。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import sys
import time
import traceback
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


class Session:
    """一次运行的结构化档案：events.jsonl + diag 现场 + summary.json。"""

    def __init__(self, log: Log):
        self.log = log
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.dir = os.path.join(ROOT, "logs", "runs", f"session-{stamp}")
        self.diag_dir = os.path.join(self.dir, "diag")
        os.makedirs(self.dir, exist_ok=True)
        self.events_path = os.path.join(self.dir, "events.jsonl")
        self._f = open(self.events_path, "a", encoding="utf-8")
        self.t0 = time.time()
        self.seq = 0
        self.counts: dict[str, int] = {}

    def event(self, kind: str, **data):
        self.counts[kind] = self.counts.get(kind, 0) + 1
        rec = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "t": round(time.time() - self.t0, 1),
            "event": kind,
        }
        rec.update(data)
        try:
            self._f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
            self._f.flush()
        except Exception:
            pass

    def next_diag_dir(self, tag: str) -> str:
        self.seq += 1
        safe = re.sub(r"[^0-9A-Za-z_\-]+", "_", tag)[:40] or "diag"
        d = os.path.join(self.diag_dir, f"{self.seq:03d}_{safe}")
        os.makedirs(d, exist_ok=True)
        return d

    def finish(self, summary: dict):
        summary = dict(summary)
        summary["session_dir"] = os.path.relpath(self.dir, ROOT)
        summary["counts"] = self.counts
        summary["duration_sec"] = round(time.time() - self.t0, 1)
        try:
            with open(os.path.join(self.dir, "summary.json"), "w", encoding="utf-8") as f:
                json.dump(summary, f, ensure_ascii=False, indent=2, default=str)
        except Exception:
            pass
        try:
            self._f.close()
        except Exception:
            pass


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
        self.session = Session(log)
        self.done = 0
        self.attempts = 0
        self.fail_streak = 0
        self.stage_full = 0
        self.danger_count = 0
        self.app_fresh = False
        self.quota_done = False
        self.stop_reason = ""
        self.last_progress = None
        self.fail_reasons: dict[str, int] = {}
        self.ad_stats: dict[str, dict] = {}
        self.current_ad: str | None = None
        self._screen = (0, 0)
        self.apk_before: set[str] = set()

    def event(self, kind: str, **data):
        base = dict(attempts=self.attempts, done=self.done,
                    fail_streak=self.fail_streak, progress=self.last_progress)
        base.update(data)
        self.session.event(kind, **base)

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
            try:
                if self.scene().state == safety.S_MAIN:
                    if ui.progress(self.dump()):
                        return True
            except AdbError:
                pass
            time.sleep(1.5)
        return False

    # ============ 场景 ============
    def scene(self) -> safety.Scene:
        return safety.classify(self.dev.focus(), self.pkg, self.main_act)

    def dump(self):
        xml = self.dev.dump_ui()
        if not xml:
            return []
        try:
            return ui.parse(xml)
        except Exception:
            return []

    def shot(self, tag):
        if self.cfg.get("save_shots", True):
            try:
                self.dev.screencap(os.path.join(self.shot_dir, f"{datetime.now():%H%M%S}_{tag}.png"))
            except Exception:
                pass

    @staticmethod
    def label(nodes, click) -> str:
        x1, y1, x2, y2 = click.bounds
        for n in nodes:
            if n.text and x1 <= n.cx <= x2 and y1 <= n.cy <= y2:
                return n.text
        return click.text or "按钮"

    def capture_diag(self, tag: str, extra: dict | None = None):
        """保存失败现场：截图 + UI 树 + 前台 + logcat 尾部 + meta。"""
        if self.dry:
            return None
        d = self.session.next_diag_dir(tag)
        try:
            self.dev.screencap(os.path.join(d, "screen.png"))
        except Exception:
            pass
        try:
            xml = self.dev.dump_ui()
            with open(os.path.join(d, "ui.xml"), "w", encoding="utf-8") as f:
                f.write(xml or "")
        except Exception:
            pass
        try:
            focus = self.dev.focus()
        except Exception:
            focus = ""
        try:
            with open(os.path.join(d, "focus.txt"), "w", encoding="utf-8") as f:
                f.write(focus)
        except Exception:
            pass
        try:
            tail = self.dev.shell("logcat -d -v time 2>/dev/null | tail -400", timeout=20)
            with open(os.path.join(d, "logcat.txt"), "w", encoding="utf-8", errors="replace") as f:
                f.write(tail or "")
        except Exception:
            pass
        try:
            # 广告 SDK 相关日志单独存一份（全量 tail 常被 chromium/系统噪声淹没）
            ads = self.dev.shell(
                "logcat -d -v time 2>/dev/null | grep -iE 'KSAd|kwad|sigmob|SigAds|BeiZis|octopus|"
                "byazt|csj|pangle|ly_ad|OADID|oaid|onAdFailed|onReward|TTAd|reward----' | tail -300",
                timeout=20,
            )
            with open(os.path.join(d, "logcat_ads.txt"), "w", encoding="utf-8", errors="replace") as f:
                f.write(ads or "")
        except Exception:
            pass
        try:
            stack = self.dev.shell(
                "dumpsys activity activities 2>/dev/null | grep -E 'ResumedActivity|topResumedActivity|mFocusedApp' | head -10",
                timeout=15,
            )
            with open(os.path.join(d, "stack.txt"), "w", encoding="utf-8", errors="replace") as f:
                f.write(stack or "")
        except Exception:
            pass
        meta = {
            "tag": tag,
            "time": datetime.now().isoformat(timespec="seconds"),
            "focus": focus,
            "attempts": self.attempts,
            "done": self.done,
            "fail_streak": self.fail_streak,
            "progress": self.last_progress,
        }
        if extra:
            meta.update(extra)
        try:
            with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2, default=str)
        except Exception:
            pass
        rel = os.path.relpath(d, ROOT)
        self.log(f"   📁 现场已保存：{rel}")
        self.event("diag_saved", dir=rel, tag=tag)
        return d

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
            try:
                self.dev.shell("input keyevent KEYCODE_WAKEUP", timeout=15)
            except AdbError:
                pass

    def list_apks(self) -> set[str]:
        """扫描可能落安装包的位置：Download（含穿山甲 .csj 等隐藏缓存）+ 各应用数据目录。"""
        out = self.dev.shell(
            "find /sdcard/Download /sdcard/Android/data -name '*.apk' 2>/dev/null",
            timeout=40,
        )
        return {x.strip() for x in out.splitlines() if x.strip().lower().endswith(".apk")}

    def report_apks(self):
        try:
            now = self.list_apks()
        except AdbError:
            return []
        new = sorted(now - self.apk_before)
        if not new:
            return []
        self.log(f"⚠ 本次运行期间新增 {len(new)} 个安装包：")
        for p in new:
            size = ""
            try:
                size = self.dev.shell(f"du -h '{p}' 2>/dev/null | cut -f1").strip()
            except AdbError:
                pass
            self.log(f"    {p}  ({size})")
        self.event("new_apks", files=new)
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
            self.log(f"   → 当前 {sc.state}（{sc.act}），用 am start 拉回主页（不按返回键）")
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
        self.event("danger_blocked", pkg=sc.pkg, act=sc.act)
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
        """点击前再确认一次场景符合预期，避免界面切换瞬间点错。"""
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
            try:
                self.dev.shell("logcat -c")
            except AdbError:
                pass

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
        """等广告出现。返回 (结果, 原因列表)。结果: ad / danger / nofill / timeout。"""
        t0 = time.time()
        first_fail = None
        reasons = []
        last_note = 0.0
        while time.time() - t0 < timeout:
            if self.dry:
                return "ad", []
            sc = self.scene()
            if sc.state == safety.S_AD:
                self.log(f"   广告已打开（等待 {time.time() - t0:.0f}s，{sc.act.split('.')[-1]}）")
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
                        f"（最长 {timeout:.0f}s）"
                    )
                if first_fail is not None and time.time() - last_note > 10:
                    last_note = time.time()
                    self.log(f"   ⏳ 仍在等待广告（已等 {time.time() - t0:.0f}s）")
            time.sleep(1.2)
        return ("nofill" if reasons else "timeout"), reasons

    def recover_app(self, why: str = "复位状态", warmup: bool = False):
        """关闭应用并重新打开。warmup=True 时等待主页渲染就绪（上限 fresh_app_warmup_sec）。"""
        self.log(f"   ↻ 重启应用（{why}）")
        if not self.dry:
            try:
                self.dev.shell(f"am force-stop {self.pkg}")
            except AdbError:
                pass
            time.sleep(1.0)
            try:
                self.dev.start_app(self.pkg)
            except AdbError:
                pass
            if warmup:
                t0 = time.time()
                ok = self.wait_main_ready(self.cfg.get("fresh_app_warmup_sec", 20))
                self.log(f"   ⏲ 主页就绪 {time.time() - t0:.0f}s" + ("" if ok else "（超时，仍继续）"))
        self.to_main()
        self.app_fresh = True

    def ensure_app(self) -> bool:
        try:
            if not self.dev.is_running(self.pkg):
                self.log("应用未运行，重新启动…")
                self.dev.start_app(self.pkg)
                time.sleep(5)
        except AdbError:
            raise
        return self.to_main()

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
        self.event("ad_handle_start", act=sc.act, target=target)
        self.current_ad = sc.act.split(".")[-1]
        self.log(f"   广告需停留约 {target}s（{self.current_ad}）")

        if self.cfg.get("fast_ad_exit", True):
            # ⚠ 不要按返回键退出广告：返回会触发广告的「确定退出/放弃奖励」流程，奖励可能不到账。
            # 发奖判定只看「广告 Activity 存活够时间 + 宿主主界面回到前台」，
            # 所以用 am start 把 MainActivity 拉到前台即可（不结束广告 Activity）。
            fast = float(self.cfg.get("fast_ad_wait_sec", 12))
            act_low = sc.act.lower()
            if any(k in act_low for k in ("byazt", "stub_standard", "pangle")):
                # 穿山甲互动激励（Stub_Standard_Portrait_Activity）页面上写「再逛45秒后可领奖」，
                # 12 秒就拉走很可能拿不到奖励，单独等够再退出
                fast = float(self.cfg.get("pangle_wait_sec", 46))
            self.log(f"   ⏩ 快速模式：停 {fast:.0f}s 后用 am start 拉回主界面（不按返回键）")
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
                    self.event("ad_self_closed", after_sec=round(time.time() - t0, 1))
                    return "auto"
            self.reveal_main()
            if self.scene().state == safety.S_AD:
                self.log("   ! am start 未切走，再试一次")
                time.sleep(1.5)
                self.reveal_main()
            self.event("ad_fast_exit", waited=fast)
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
                self.event("ad_self_closed", after_sec=round(time.time() - t0, 1))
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

    # ============ 失败处理（自愈，不终止） ============
    def _late_reward(self, before) -> bool:
        """失败重启后核对：有些「超时未出现广告/进度未变」的点击其实延迟到账了。"""
        if not before or self.dry:
            return False
        try:
            nodes = self.dump()
        except Exception:
            return False
        texts = [n.text for n in nodes if n.text]
        if safety.is_done(texts):
            self.quota_done = True
            self.log("   ✓ 上一轮奖励延迟到账：今日额度已全部领完")
            return True
        after = ui.progress(nodes)
        if not after:
            return False
        if after[1] != before[1] or after[0] > before[0]:
            self.log(f"   ✓ 上一轮奖励延迟到账（{before[0]}/{before[1]} → {after[0]}/{after[1]}）")
            self.last_progress = after
            return True
        return False

    def on_fail(self, reason: str, extra: dict | None = None):
        before = self.last_progress
        act = self.current_ad
        self.current_ad = None
        self.fail_streak += 1
        self.fail_reasons[reason] = self.fail_reasons.get(reason, 0) + 1
        if act:
            self.ad_stats.setdefault(act, {"ok": 0, "fail": 0})["fail"] += 1
        self.log(f"   ✖ 本轮未成：{reason}（连续失败 {self.fail_streak} 次，累计点击 {self.attempts} 次）")
        self.event("attempt_failed", reason=reason, extra=extra)
        self.capture_diag(reason, extra=extra)
        # 自愈：重启应用（新进程）→ 退避（递增，封顶）
        base = float(self.cfg.get("retry_base_delay_sec", 2))
        cap = float(self.cfg.get("retry_max_delay_sec", 12))
        delay = min(base * self.fail_streak, cap)
        # warmup=True：重启后等主页真正渲染完（避免还没渲染就判「页面缺主页标记」再白重启一次）
        self.recover_app(f"失败恢复：{reason}", warmup=True)
        # 重启后再核对一次：奖励可能延迟结算（实测 00:19 ad_timeout 的点击在重启后阶段直接推进）
        if self._late_reward(before):
            self.done += 1
            self.fail_streak = 0
            n = self.fail_reasons.get(reason, 0) - 1
            if n > 0:
                self.fail_reasons[reason] = n
            else:
                self.fail_reasons.pop(reason, None)
            if act:
                st = self.ad_stats.setdefault(act, {"ok": 0, "fail": 0})
                st["fail"] = max(0, st["fail"] - 1)
                st["ok"] += 1
            self.log(f"   ✓ 第 {self.done} 个奖励到账（延迟结算）")
            self.event("late_reward", reason=reason, act=act)
            return
        if self.fail_streak >= 4:
            extra_wait = float(self.cfg.get("retry_long_delay_sec", 8))
            self.log(f"   ⏳ 连续失败较多，额外等待 {extra_wait:.0f}s 再继续")
            delay += extra_wait
        self.log(f"   ⏳ 等待 {delay:.0f}s 后自动继续")
        time.sleep(delay)

    def on_reward(self, reward, before, source: str):
        if reward is True:
            self.done += 1
            self.fail_streak = 0
            self.stage_full = 0
            if self.current_ad:
                self.ad_stats.setdefault(self.current_ad, {"ok": 0, "fail": 0})["ok"] += 1
                self.current_ad = None
            self.log(f"   ✓ 第 {self.done} 个奖励到账（本次会话累计）")
            self.event("reward_ok", source=source)
            time.sleep(0.8)
        else:
            kind = "reward_unreadable" if reward is None else "no_reward"
            self.on_fail(kind, {"before": before, "source": source})

    # ============ 单步 ============
    def step(self):
        cfg = self.cfg
        self.current_ad = None
        sc = self.scene()

        if sc.state == safety.S_DANGER:
            self.exit_danger(sc)
            return

        if sc.state == safety.S_AD:
            before = self.last_progress
            self.handle_ad()
            reward = self.collect_reward(before)
            self.on_reward(reward, before, "residual_ad")
            return

        if sc.state != safety.S_MAIN:
            self.log(f"— 非主页（{sc.state} {sc.act}），恢复")
            if not self.to_main():
                self.on_fail(f"无法回主页_{sc.state}")
            return

        nodes = self.dump()
        if not nodes:
            self.on_fail("读不到界面")
            return
        texts = [n.text for n in nodes]
        if not safety.has_main_markers(texts):
            # 冷启动/切换瞬间可能还没渲染出主页内容：先等几秒再看，别急着判失败
            if self.wait_main_ready(8):
                nodes = self.dump()
                texts = [n.text for n in nodes]
        if not safety.has_main_markers(texts) and not safety.is_done(texts):
            self.on_fail("页面缺主页标记")
            return

        if safety.is_done(texts):
            self.quota_done = True
            self.log("✓ 页面提示今日额度已全部领完")
            self.event("quota_done", by="page_text")
            return

        prog = ui.progress(nodes)
        if prog:
            self.last_progress = prog

        if prog and prog[0] >= prog[1]:
            self.stage_full += 1
            if self.stage_full >= 4:
                self.quota_done = True
                self.log(f"✓ 进度停在 {prog[0]}/{prog[1]} 且无下一阶段，判定今日完成")
                self.event("quota_done", by="stage_full")
                return
            self.log(f"✓ 本阶段已满 {prog[0]}/{prog[1]}，等待下一阶段出现（{self.stage_full}/4）")
            time.sleep(2.0)
            return
        self.stage_full = 0

        cta, why = self.find_cta(nodes)
        if not cta:
            self.on_fail(f"找不到入口：{why}")
            return
        label = self.label(nodes, cta)

        if safety.is_loading(label):
            self.log(f"   ⏳ 页面在「加载中」，等广告出现（最多 {cfg['ad_open_timeout']}s），不重复点击")
            res, reasons = self.wait_ad_open(cfg["ad_open_timeout"])
            if res == "ad":
                self.handle_ad()
                reward = self.collect_reward(prog)
                self.on_reward(reward, prog, "loading_wait")
            elif res == "danger":
                pass
            else:
                self.log_nofill(reasons)
                self.on_fail("loading_no_ad", {"reasons": reasons})
            return

        # ---- 正常点击 ----
        self.attempts += 1
        pstr = f"{prog[0]}/{prog[1]}" if prog else "?"
        self.log(f"— {pstr} → 点击「{label[:14]}」（第 {self.attempts} 次点击）")
        self.event("click", progress=pstr, label=label)
        if cfg.get("fresh_app_each_ad", False) and not self.app_fresh:
            self.recover_app("新进程首次点击才有兜底渠道广告")
            self.attempts -= 1
            return
        self.logcat_clear()
        if not self.tap_guarded(cta.cx, cta.cy, label):
            self.attempts -= 1
            time.sleep(1)
            return
        self.app_fresh = False

        res, reasons = self.wait_ad_open(cfg["ad_open_timeout"])
        if res == "danger":
            self.attempts -= 1
            return
        if res != "ad":
            self.log_nofill(reasons)
            self.shot(f"no_ad_{res}")
            self.event("ad_not_open", result=res, reasons=reasons)
            self.on_fail(f"ad_{res}", {"reasons": reasons})
            return

        self.handle_ad()
        reward = self.collect_reward(prog)
        self.on_reward(reward, prog, "click")

    def log_nofill(self, reasons):
        if reasons:
            self.log("   ⛔ 广告平台未返回广告：")
            for r in reasons:
                self.log(f"      · {r}")
        else:
            self.log("   ⛔ 超时内未出现广告（无竞价日志）")

    # ============ 主流程 ============
    def run(self) -> int:
        cfg = self.cfg
        self.log("=" * 62)
        self.log(f"设备 {self.dev.serial}  {self.dev.wm_size()}")
        self.log(f"会话档案 {os.path.relpath(self.session.dir, ROOT)}")
        self.event("session_start", serial=self.dev.serial, cfg={k: cfg.get(k) for k in (
            "fast_ad_exit", "fast_ad_wait_sec", "ad_open_timeout", "max_attempts", "max_runtime_min", "until_done")})
        self.prepare()
        if cfg.get("keep_foreground"):
            self.log("置前模拟器：" + ("成功" if _raise_mumu() else "跳过"))
        self.apk_before = self.list_apks()

        # 跨零点场景：应用进程若一直开着，页面会缓存昨天的「今日广告已看完」，
        # 启动时先重启一次拿服务端最新的今日任务状态
        if not self.dry and cfg.get("fresh_app_on_start", True):
            self.log("启动前重启应用（刷新今日任务状态）")
            try:
                self.dev.shell(f"am force-stop {self.pkg}")
                time.sleep(1.0)
                self.dev.start_app(self.pkg)
                time.sleep(4)
            except AdbError:
                pass

        if not self.dev.is_running(self.pkg):
            self.log("应用未运行，启动中…")
            self.dev.start_app(self.pkg)
            time.sleep(6)
        if not self.to_main():
            self.log("   ! 首次未回到主页，交给主循环自愈")

        if not self.wait_main_ready(30):
            self.log("   ! 30s 内页面内容仍未加载完，继续等待")
        nodes = self.dump()
        p0 = ui.progress(nodes) or (0, 0)
        self.last_progress = p0 if p0 != (0, 0) else None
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
            self.event("dry_run", state=self.scene().state)
            self.session.finish({"result": "dry-run", "start": p0})
            return 0

        until_done = bool(cfg.get("until_done", True))
        max_attempts = int(cfg.get("max_attempts", 120))
        deadline = time.time() + float(cfg.get("max_runtime_min", 180)) * 60
        self.log(
            "运行策略：%s，最多点击 %d 次，最长 %s 分钟；失败自动重启/退避/继续"
            % ("直到今日额度全部领完" if until_done else f"最多成功 {cfg.get('max_ads')} 个",
               max_attempts, cfg.get("max_runtime_min", 180))
        )

        while True:
            if self.quota_done:
                self.stop_reason = "quota_done"
                break
            if time.time() > deadline:
                self.stop_reason = "deadline"
                self.log("× 到达最长运行时间上限")
                break
            if not until_done and self.done >= int(cfg.get("max_ads", 9)):
                self.stop_reason = "max_ads"
                break
            if self.attempts >= max_attempts:
                self.stop_reason = "max_attempts"
                self.log(f"× 到达最大点击次数上限（{max_attempts}）")
                break
            try:
                self.step()
            except KeyboardInterrupt:
                raise
            except AdbError as e:
                self.log(f"⚠ ADB 异常：{e} —— 尝试重连后继续")
                self.event("adb_error", error=str(e))
                try:
                    self.capture_diag("adb_error", extra={"error": str(e)})
                except Exception:
                    pass
                try:
                    self.dev._reconnect()
                except Exception:
                    pass
                time.sleep(4)
            except Exception as e:
                tb = traceback.format_exc()
                self.log(f"⚠ 未预期异常：{type(e).__name__}: {e} —— 记录现场后重启应用继续")
                self.event("exception", error=str(e), traceback=tb[-1500:])
                try:
                    self.capture_diag("exception", extra={"error": str(e)})
                except Exception:
                    pass
                try:
                    self.recover_app("异常后恢复")
                except Exception:
                    pass
                time.sleep(3)

        final = None
        try:
            final = ui.progress(self.dump())
        except Exception:
            pass
        final = final or self.last_progress or (0, 0)
        new_apks = self.report_apks()
        if self.danger_count:
            self.log(f"⚠ 本次共拦截 {self.danger_count} 次外部/安装界面")
        self.log("-" * 62)
        self.log(
            f"结束（{self.stop_reason}）：成功 {self.done} 个，进度 {p0[0]}/{p0[1]} → "
            f"{final[0]}/{final[1]}，点击 {self.attempts} 次，新增安装包 {len(new_apks)}"
        )
        if self.fail_reasons:
            parts = ", ".join(f"{k}×{v}" for k, v in sorted(self.fail_reasons.items(), key=lambda x: -x[1]))
            self.log(f"失败分类：{parts}")
        if self.ad_stats:
            parts = ", ".join(
                f"{k} {v['ok']}/{v['ok'] + v['fail']}"
                for k, v in sorted(self.ad_stats.items(), key=lambda x: -(x[1]['ok'] + x[1]['fail']))
            )
            self.log(f"各广告源成功/尝试：{parts}")
        self.log(f"会话档案：{os.path.relpath(self.session.dir, ROOT)}")
        self.event("session_end", reason=self.stop_reason, done=self.done, final=final)
        self.session.finish({
            "result": self.stop_reason,
            "done": self.done,
            "attempts": self.attempts,
            "start": list(p0),
            "final": list(final),
            "fail_reasons": self.fail_reasons,
            "ad_stats": self.ad_stats,
            "todo": bool(self.quota_done),
        })
        return 0

    def collect_reward(self, before):
        """回主页核对进度。轮询等待奖励写入；读不到返回 None（不计成功）。"""
        if not self.to_main():
            return None
        verify = float(self.cfg.get("reward_verify_sec", 6))
        deadline = time.time() + verify
        last_after = None
        while True:
            nodes = self.dump()
            texts = [n.text for n in nodes if n.text]
            if safety.is_done(texts):
                self.quota_done = True
                self.log("   ✓ 今日额度已全部领完")
                self.event("quota_done", by="reward_check")
                return True
            after = ui.progress(nodes)
            if after:
                last_after = after
                if before and after[1] != before[1]:
                    self.log(f"   ✓ 阶段推进并到账（{before[0]}/{before[1]} → {after[0]}/{after[1]}）")
                    self.last_progress = after
                    return True
                if before and after[0] > before[0]:
                    self.log(f"   ✓ 奖励到账 {before[0]} → {after[0]}/{after[1]}")
                    self.last_progress = after
                    return True
                # 同阶段未变：奖励可能延迟写入，继续轮询到超时
            if time.time() >= deadline:
                break
            time.sleep(1.5)
        if last_after:
            self.log(f"   ! 进度未变 {last_after[0]}/{last_after[1]}")
            self.event("reward_missing", before=before, after=last_after)
            return False
        self.log("   ! 进度读不到（界面异常）")
        self.shot("no_progress")
        self.event("reward_unreadable", before=before)
        return None


def main(argv=None) -> int:
    _utf8()
    ap = argparse.ArgumentParser(description="外星人加速器 看广告领时长 自动化")
    ap.add_argument("--config", default=os.path.join(ROOT, "config.json"))
    ap.add_argument("--max-ads", type=int, help="最多成功多少个（配合 --no-until-done）")
    ap.add_argument("--until-done", action="store_true", default=None, help="一直跑到今日额度全部领完（默认）")
    ap.add_argument("--no-until-done", dest="until_done", action="store_false", help="按 max_ads 数量停止")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--foreground", action="store_true")
    ap.add_argument("--clean-apk", action="store_true", help="清理本次运行新增的安装包")
    ap.add_argument("--nofill-retries", type=int, help="保留参数（无填充现在会自动无限重试）")
    ap.add_argument("--nofill-wait", type=int, help="无填充重试间隔秒数")
    ap.add_argument("--max-attempts", type=int, help="最大点击次数")
    ap.add_argument("--max-minutes", type=float, help="最长运行分钟数")
    ap.add_argument("--serial", help="设备序列号或 主机:端口，覆盖 config.json 的 serial")
    args = ap.parse_args(argv)

    cfg = json.load(open(args.config, encoding="utf-8"))
    if args.serial:
        cfg["serial"] = args.serial
    if args.max_ads:
        cfg["max_ads"] = args.max_ads
    if args.until_done is not None:
        cfg["until_done"] = args.until_done
    if args.foreground:
        cfg["keep_foreground"] = True
    if args.clean_apk:
        cfg["clean_apk"] = True
    if args.nofill_wait is not None:
        cfg["nofill_retry_wait_sec"] = args.nofill_wait
    if args.max_attempts is not None:
        cfg["max_attempts"] = args.max_attempts
    if args.max_minutes is not None:
        cfg["max_runtime_min"] = args.max_minutes

    log = Log(os.path.join(ROOT, "logs", f"run-{datetime.now():%Y%m%d}.log"))
    bot = None
    try:
        bot = Bot(cfg, log, dry=args.dry_run)
        return bot.run()
    except AdbError as e:
        log(f"× ADB 错误：{e}")
        return 3
    except KeyboardInterrupt:
        log("已手动中断")
        if bot is not None:
            try:
                bot.session.finish({"result": "interrupted", "done": bot.done, "attempts": bot.attempts})
            except Exception:
                pass
        return 130
    finally:
        log.close()


if __name__ == "__main__":
    sys.exit(main())
