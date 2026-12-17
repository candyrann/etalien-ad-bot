"""ADB 设备封装：自动连接（adb connect / 等待上线）、点击、UI 抓取、前台判断。

设计目标：用户只需要「开机 + 双击 run.bat」，不用先手动 adb connect。
- 填了 serial（如 127.0.0.1:16416）：自动反复 adb connect 直到 device；USB 序列号则等它出现在 adb devices
- 留空：先看已有在线设备（USB 优先），再轮询 MuMu 常见端口（16384/16416/16448/…）直到上线
- 运行中掉线（device not found / offline）：自动重连一次并重试该条命令
"""
from __future__ import annotations

import os
import re
import subprocess
import time

# MuMu 多开的 ADB 端口：第一个实例 16384，之后每多一个 +32（也有 7555 的老版本）
MUMU_PORTS = (16384, 16416, 16448, 16480, 16512, 7555)
_TCP_RE = re.compile(r"^[A-Za-z0-9_.\-]+:\d+$")


class AdbError(RuntimeError):
    pass


class Device:
    def __init__(self, adb_path: str, serial: str = "", dry: bool = False,
                 connect_timeout: float = 45.0):
        self.adb_path = adb_path
        self.dry = dry
        self.connect_timeout = float(connect_timeout)
        self._reconnecting = False
        self.serial = self._ensure_connected((serial or "").strip())

    # ---------- 底层 ----------
    def _host(self, args, timeout=15) -> str:
        """不带 -s 的 adb 调用（connect / devices / start-server 这类主机命令）。"""
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            p = subprocess.run([self.adb_path, *args], capture_output=True,
                               timeout=timeout, creationflags=flags)
        except subprocess.TimeoutExpired:
            raise AdbError(f"adb 超时: {' '.join(args)}")
        except FileNotFoundError:
            raise AdbError(f"找不到 adb：{self.adb_path}（检查 config.json 的 adb 路径）")
        out = p.stdout.decode("utf-8", "replace").strip()
        err = p.stderr.decode("utf-8", "replace").strip()
        return (out + "\n" + err).strip() if err else out

    def _devices(self) -> dict:
        """解析 adb devices -> {serial: state}。"""
        res = {}
        try:
            out = self._host(["devices"], timeout=12)
        except AdbError:
            return res
        for line in out.splitlines():
            line = line.strip()
            if not line or line.startswith(("List of", "*")):
                continue
            parts = line.split()
            if len(parts) >= 2:
                res[parts[0]] = parts[1]
        return res

    def _run(self, args, timeout=25, binary=False):
        cmd = [self.adb_path]
        if self.serial:
            cmd += ["-s", self.serial]
        cmd += args
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            p = subprocess.run(
                cmd, capture_output=True, timeout=timeout, creationflags=flags
            )
        except subprocess.TimeoutExpired:
            raise AdbError(f"adb 超时: {' '.join(args)}")
        except FileNotFoundError:
            raise AdbError(f"找不到 adb：{self.adb_path}（检查 config.json 的 adb 路径）")
        if p.returncode != 0 and not binary:
            err = p.stderr.decode("utf-8", "replace").strip()
            low = err.lower()
            if ("device" in low and "not found" in low) or "offline" in low or "no devices" in low:
                # 运行中掉线：自动重连一次并重试这条命令
                if self.serial and not self._reconnecting:
                    self._reconnecting = True
                    try:
                        ok = self._reconnect()
                    finally:
                        self._reconnecting = False
                    if ok:
                        return self._run(args, timeout, binary)
                raise AdbError("设备已断开：" + err)
        return p.stdout if binary else p.stdout.decode("utf-8", "replace")

    # ---------- 自动连接 ----------
    def _connect_tcp(self, addr: str) -> str:
        """发起一次 adb connect，返回其输出文本；不抛异常（失败也算输出）。"""
        try:
            return self._host(["connect", addr], timeout=8)
        except AdbError as e:
            return str(e)

    def _wait_tcp(self, addr: str, timeout: float) -> bool:
        """反复 adb connect 直到 addr 在 adb devices 里状态为 device。"""
        t0 = time.time()
        last = ""
        while True:
            if self._devices().get(addr) == "device":
                return True
            out = self._connect_tcp(addr).strip()
            last = out.splitlines()[-1] if out else ""
            st = self._devices().get(addr)
            if st == "device":
                return True
            if st == "unauthorized":
                raise AdbError(f"{addr} 未授权：请在设备屏幕上点「允许 USB 调试」后重试")
            if st == "offline":
                # 卡在 offline：断开重连一次
                try:
                    self._host(["disconnect", addr], timeout=5)
                except AdbError:
                    pass
            if time.time() - t0 >= timeout:
                break
            time.sleep(1.5)
        raise AdbError(
            f"adb connect {addr} 未成功（等了 {timeout:.0f}s）：{last or '无输出'}；"
            "请确认模拟器已开机、ADB 调试开启"
        )

    def _wait_usb(self, serial: str, timeout: float) -> bool:
        """等 USB 序列号出现在 adb devices 且状态为 device。"""
        t0 = time.time()
        while True:
            st = self._devices().get(serial)
            if st == "device":
                return True
            if st == "unauthorized":
                raise AdbError(f"设备 {serial} 未授权：请在手机屏幕上点「允许 USB 调试」并勾选「一律允许」")
            if time.time() - t0 >= timeout:
                break
            time.sleep(1.5)
        raise AdbError(
            f"USB 设备 {serial} 不在线：请确认数据线已连接、手机已开启 USB 调试；"
            "或把 config.json 的 serial 留空改走模拟器"
        )

    def _auto_serial(self) -> str:
        """serial 留空：优先 MuMu 的 127.0.0.1:<adb端口>（按 16384/16416/… 顺序），
        找不到再退而求其次用其它在线设备（USB 真机等）。"""
        deadline = time.time() + max(self.connect_timeout, 6)
        while True:
            devs = self._devices()
            # 1) 已有在线 tcp 设备（例如之前连过）→ 直接用
            for s, st in devs.items():
                if st == "device" and _TCP_RE.match(s):
                    return s
            # 2) 逐个尝试 MuMu 常见端口
            for port in MUMU_PORTS:
                addr = f"127.0.0.1:{port}"
                self._connect_tcp(addr)
                if self._devices().get(addr) == "device":
                    return addr
            # 3) 没有 MuMu 端口在线：若有 USB 等其它在线设备，直接用
            devs = self._devices()
            for s, st in devs.items():
                if st == "device" and not s.startswith("emulator-"):
                    return s
            if time.time() >= deadline:
                # 4) 最后退一步：任何在线设备（含 emulator-xxxx）
                for s, st in devs.items():
                    if st == "device":
                        return s
                break
            time.sleep(1.5)
        raise AdbError(
            "没有找到已连接的设备：请确认 MuMu 已启动并开启 ADB 调试（或手机已插 USB 并授权调试）；"
            f"也可以在 config.json 里把 serial 填成 127.0.0.1:<实例ADB端口>（等了 {self.connect_timeout:.0f}s）"
        )

    def _ensure_connected(self, serial: str) -> str:
        if not serial:
            return self._auto_serial()
        if _TCP_RE.match(serial):
            self._wait_tcp(serial, self.connect_timeout)
            return serial
        self._wait_usb(serial, self.connect_timeout)
        return serial

    def _reconnect(self) -> bool:
        """掉线后的自愈：tcp 设备重新 connect，USB 设备等它回来。"""
        try:
            if _TCP_RE.match(self.serial):
                try:
                    self._host(["disconnect", self.serial], timeout=5)
                except AdbError:
                    pass
                return self._wait_tcp(self.serial, timeout=min(self.connect_timeout, 20))
            return self._wait_usb(self.serial, timeout=min(self.connect_timeout, 20))
        except AdbError:
            return False

    # ---------- 基础操作 ----------
    def shell(self, cmd: str, timeout=25) -> str:
        return self._run(["shell", cmd], timeout=timeout)

    def tap(self, x: int, y: int):
        if self.dry:
            print(f"    [dry-run] tap {x},{y}")
            return
        self.shell(f"input tap {int(x)} {int(y)}")

    def back(self):
        if self.dry:
            return
        self.shell("input keyevent KEYCODE_BACK")

    def screencap(self, path: str):
        data = self._run(["exec-out", "screencap", "-p"], binary=True, timeout=30)
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
            return True
        return False

    def dump_ui(self, retries: int = 2) -> str:
        """返回当前界面的 uiautomator XML 文本（单次 adb 调用，约 3s）。"""
        for _ in range(retries + 1):
            xml = self.shell(
                "uiautomator dump /sdcard/_wd.xml >/dev/null 2>&1; cat /sdcard/_wd.xml",
                timeout=30,
            )
            if xml.lstrip().startswith("<?xml"):
                return xml
            time.sleep(0.6)
        return ""

    def focus(self) -> str:
        """返回当前前台 Activity，形如 com.x.y/.ui.MainActivity。"""
        out = self.shell("dumpsys window 2>/dev/null | grep -E 'mCurrentFocus|mFocusedApp'")
        m = re.search(r"([\w.]+)/([\w.$]+)", out)
        return f"{m.group(1)}/{m.group(2)}" if m else ""

    def start_app(self, pkg: str):
        if self.dry:
            return
        self.shell(f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1", timeout=20)

    def is_running(self, pkg: str) -> bool:
        return bool(self.shell(f"pidof {pkg}").strip())

    def wm_size(self):
        out = self.shell("wm size")
        m = re.search(r"(\d+)x(\d+)", out)
        return (int(m.group(1)), int(m.group(2))) if m else (0, 0)
