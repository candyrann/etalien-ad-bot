"""ADB 设备封装：连接、点击、UI 抓取、前台判断。"""
from __future__ import annotations

import os
import re
import subprocess
import time


class AdbError(RuntimeError):
    pass


class Device:
    def __init__(self, adb_path: str, serial: str = "", dry: bool = False):
        self.adb_path = adb_path
        self.dry = dry
        self.serial = serial or self._auto_serial()

    # ---------- 底层 ----------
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
        if p.returncode != 0 and not binary:
            err = p.stderr.decode("utf-8", "replace").strip()
            if "device" in err and "not found" in err:
                raise AdbError("设备已断开：" + err)
        return p.stdout if binary else p.stdout.decode("utf-8", "replace")

    def _auto_serial(self) -> str:
        # 先确保已连上 MuMu 的 ADB 端口，再从 adb devices 里挑一个可用设备
        for port in (16384, 16416, 16448, 7555):
            try:
                self.serial = ""
                self._run(["connect", f"127.0.0.1:{port}"], timeout=8)
            except AdbError:
                continue
            out = self._run(["devices"], timeout=10)
            for line in out.splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 2 and parts[1] == "device":
                    return parts[0]
        raise AdbError(
            "没有找到已连接的设备。请确认 MuMu 已启动，并在 MuMu 设置里开启 ADB 调试。"
        )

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
