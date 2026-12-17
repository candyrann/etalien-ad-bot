"""UI 层级解析：按文本/描述定位控件，向上找可点击祖先。"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Iterable, Optional


@dataclass
class Node:
    cls: str
    text: str
    desc: str
    bounds: tuple  # (x1, y1, x2, y2)
    clickable: bool
    parent: Optional["Node"] = None

    @property
    def cx(self) -> int:
        return (self.bounds[0] + self.bounds[2]) // 2

    @property
    def cy(self) -> int:
        return (self.bounds[1] + self.bounds[3]) // 2

    @property
    def w(self) -> int:
        return self.bounds[2] - self.bounds[0]

    @property
    def h(self) -> int:
        return self.bounds[3] - self.bounds[1]

    def clickable_self_or_parent(self) -> Optional["Node"]:
        n: Optional[Node] = self
        while n is not None:
            if n.clickable:
                return n
            n = n.parent
        return None


_BOUNDS = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


def parse(xml_text: str) -> list[Node]:
    root = ET.fromstring(xml_text)
    nodes: list[Node] = []

    def walk(el, parent):
        for ch in list(el):
            if ch.tag != "node":
                continue
            m = _BOUNDS.match(ch.get("bounds", ""))
            b = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))) if m else (0, 0, 0, 0)
            n = Node(
                cls=(ch.get("class") or "").split(".")[-1],
                text=ch.get("text") or "",
                desc=ch.get("content-desc") or "",
                bounds=b,
                clickable=ch.get("clickable") == "true",
                parent=parent,
            )
            nodes.append(n)
            walk(ch, n)

    walk(root, None)
    return nodes


def texts(nodes: Iterable[Node]) -> list[str]:
    out = []
    for n in nodes:
        if n.text:
            out.append(n.text)
        if n.desc:
            out.append(n.desc)
    return out


def find_text(nodes: list[Node], pattern: str, exact: bool = False) -> Optional[Node]:
    rx = re.compile(pattern)
    for n in nodes:
        if not n.text:
            continue
        if (n.text == pattern) if exact else rx.search(n.text):
            return n
    return None


def find_any_text(nodes: list[Node], patterns: Iterable[str]) -> Optional[Node]:
    for p in patterns:
        n = find_text(nodes, p)
        if n:
            return n
    return None


def find_desc(nodes: list[Node], pattern: str) -> Optional[Node]:
    rx = re.compile(pattern)
    for n in nodes:
        if n.desc and rx.search(n.desc):
            return n
    return None


def progress_all(nodes: list[Node]) -> list[tuple[int, int]]:
    """按出现顺序读取所有 'N / M' 形式的进度（多阶段页面会有多个）。"""
    out = []
    for n in nodes:
        m = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", n.text or "")
        if m:
            out.append((int(m.group(1)), int(m.group(2))))
    return out


def progress(nodes: list[Node]) -> Optional[tuple[int, int]]:
    """返回第一个尚未完成的进度；全部完成时返回最后一个。"""
    allp = progress_all(nodes)
    if not allp:
        return None
    for done, total in allp:
        if done < total:
            return done, total
    return allp[-1]
