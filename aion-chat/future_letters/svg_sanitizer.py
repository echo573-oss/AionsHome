"""「寄往以后」SVG 插画安全清洗与元信息提取（纯标准库，零外部依赖）。

安全策略：
- 仅允许白名单内的静态 SVG 绘图、滤镜、渐变、纹样、遮罩与内部复用元素。
- 彻底移除脚本、foreignObject、外部资源请求、事件处理器与危险协议。
- 保留原始源码由调用方作为内部创作档案封存；对外展示与下载仅使用本模块产出的安全清洗版本。
"""
from __future__ import annotations

import hashlib
import re
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

from .domain import (
    MAX_ILLUSTRATION_CAPTION_CHARS,
    MAX_ILLUSTRATION_TITLE_CHARS,
    MAX_ILLUSTRATIONS_PER_LETTER,
    MAX_SLOT_KEY_CHARS,
    RAW_ARCHIVE_FILENAME_PREFIX,
)

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
XML_NS = "http://www.w3.org/XML/1998/namespace"

ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

MAX_SVG_RAW_BYTES = 512 * 1024
MAX_SVG_ELEMENTS = 4000
MAX_SVG_DEPTH = 48

ALLOWED_ELEMENTS: frozenset[str] = frozenset({
    # 结构与内部复用
    "svg", "g", "defs", "symbol", "use", "title", "desc", "style",
    # 基础图形与路径
    "path", "circle", "ellipse", "rect", "line", "polyline", "polygon",
    # 文字排版
    "text", "tspan", "textPath",
    # 渐变与纹样
    "linearGradient", "radialGradient", "stop", "pattern",
    # 裁切、遮罩与标记
    "clipPath", "mask", "marker",
    # 滤镜、柔光、阴影与肌理
    "filter",
    "feBlend", "feColorMatrix", "feComponentTransfer",
    "feFuncR", "feFuncG", "feFuncB", "feFuncA",
    "feComposite", "feConvolveMatrix", "feDiffuseLighting",
    "feDisplacementMap", "feDistantLight", "feDropShadow",
    "feFlood", "feGaussianBlur", "feMerge", "feMergeNode",
    "feMorphology", "feOffset", "fePointLight",
    "feSpecularLighting", "feSpotLight", "feTile", "feTurbulence",
})

VISIBLE_ELEMENTS: frozenset[str] = frozenset({
    "path", "circle", "ellipse", "rect", "line", "polyline", "polygon",
    "text", "tspan", "textPath", "use",
})

HREF_ALLOWED_ELEMENTS: frozenset[str] = frozenset({
    "use", "textPath", "linearGradient", "radialGradient", "pattern", "filter",
})

ALLOWED_ATTRIBUTES: frozenset[str] = frozenset({
    # 核心与定位
    "id", "class", "style", "lang", "space", "tabindex",
    "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry",
    "dx", "dy", "width", "height", "viewBox", "preserveAspectRatio",
    "d", "points", "pathLength", "transform", "transform-origin",
    # 内部引用
    "href",
    # 外观与描边
    "fill", "fill-opacity", "fill-rule",
    "stroke", "stroke-width", "stroke-opacity", "stroke-linecap",
    "stroke-linejoin", "stroke-miterlimit", "stroke-dasharray", "stroke-dashoffset",
    "opacity", "color", "visibility", "display", "overflow",
    "mix-blend-mode", "isolation", "paint-order", "shape-rendering",
    "vector-effect",
    # 文字
    "font-family", "font-size", "font-weight", "font-style", "font-variant",
    "letter-spacing", "word-spacing", "text-anchor", "dominant-baseline",
    "alignment-baseline", "baseline-shift", "text-decoration", "writing-mode",
    "glyph-orientation-vertical", "text-rendering", "startOffset", "method",
    "spacing", "side", "textLength", "lengthAdjust",
    # 渐变、纹样、裁切与遮罩
    "gradientUnits", "gradientTransform", "spreadMethod", "fx", "fy", "fr",
    "offset", "stop-color", "stop-opacity",
    "patternUnits", "patternContentUnits", "patternTransform",
    "clip-path", "clip-rule", "clipPathUnits",
    "mask", "maskUnits", "maskContentUnits", "mask-type",
    "marker-start", "marker-mid", "marker-end",
    "markerWidth", "markerHeight", "markerUnits", "refX", "refY", "orient",
    # 滤镜属性
    "filter", "filterUnits", "primitiveUnits", "color-interpolation-filters",
    "color-interpolation", "in", "in2", "result",
    "stdDeviation", "edgeMode", "mode", "type", "values",
    "tableValues", "slope", "intercept", "amplitude", "exponent",
    "operator", "k1", "k2", "k3", "k4",
    "order", "kernelMatrix", "divisor", "bias", "targetX", "targetY", "preserveAlpha",
    "surfaceScale", "diffuseConstant", "specularConstant", "specularExponent",
    "scale", "xChannelSelector", "yChannelSelector",
    "azimuth", "elevation", "z", "pointsAtX", "pointsAtY", "pointsAtZ",
    "limitingConeAngle", "flood-color", "flood-opacity", "lighting-color",
    "radius", "baseFrequency", "numOctaves", "seed", "stitchTiles",
    # 无障碍
    "role", "aria-label", "aria-labelledby", "aria-hidden",
})

_DOCTYPE_RE = re.compile(r"<!(?:DOCTYPE|ENTITY|ELEMENT|ATTLIST)[^>]*>", re.IGNORECASE | re.DOTALL)
_PI_RE = re.compile(r"<\?(?!xml\b)[^>]*\?>", re.IGNORECASE | re.DOTALL)
_SVG_EXTRACT_RE = re.compile(r"<svg\b[\s\S]*?</svg>", re.IGNORECASE)
_URL_FUNC_RE = re.compile(r"url\(\s*(['\"]?)(.*?)\1\s*\)", re.IGNORECASE)
_LOCAL_ID_REF_RE = re.compile(r"^#[A-Za-z_][A-Za-z0-9_.:-]*$")
_DANGEROUS_SCHEME_RE = re.compile(
    r"(?:javascript|vbscript|data|file|http|https)\s*:|//|expression\s*\(|@import|behavior\s*:",
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))")
_CSS_COMMENT_RE = re.compile(r"/\*[\s\S]*?\*/")
_CSS_AT_RULE_RE = re.compile(r"@(?:import|charset|namespace|font-face)\b[^;{}]*(?:;|\{[^}]*\})", re.IGNORECASE)


@dataclass(frozen=True)
class SanitizedSvgResult:
    sanitized_svg: str
    width: float | None
    height: float | None
    view_box: str
    element_count: int
    warnings: tuple[str, ...] = ()


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _split_attr_name(attr: str) -> tuple[str, str]:
    if attr.startswith("{") and "}" in attr:
        ns, local = attr[1:].split("}", 1)
        return ns, local
    return "", attr


def _parse_positive_length(raw: str | None) -> float | None:
    if not raw:
        return None
    text = str(raw).strip()
    if not text or text.endswith("%"):
        return None
    m = _NUMBER_RE.match(text)
    if not m:
        return None
    try:
        val = float(m.group(1))
    except ValueError:
        return None
    return val if val > 0 else None


def _parse_viewbox(raw: str | None) -> tuple[float, float, float, float] | None:
    if not raw:
        return None
    parts = re.split(r"[\s,]+", str(raw).strip())
    if len(parts) != 4:
        return None
    try:
        nums = tuple(float(p) for p in parts)
    except ValueError:
        return None
    if nums[2] <= 0 or nums[3] <= 0:
        return None
    return nums  # type: ignore[return-value]


def _sanitize_url_refs(value: str) -> tuple[str, bool]:
    """仅保留 url(#localId) 内部引用，剔除所有外部 URL 或危险协议。"""
    changed = False

    def _repl(match: re.Match[str]) -> str:
        nonlocal changed
        target = (match.group(2) or "").strip()
        if _LOCAL_ID_REF_RE.match(target):
            return f"url({target})"
        changed = True
        return "none"

    cleaned = _URL_FUNC_RE.sub(_repl, value)
    if _DANGEROUS_SCHEME_RE.search(cleaned):
        return "", True
    return cleaned, changed


def _sanitize_css_text(css_text: str) -> tuple[str, bool]:
    """清洗 <style> 或内联 style 属性，禁止 @import、外链 url(...) 与危险表达式。"""
    if not css_text:
        return "", False
    original = css_text
    cleaned = _CSS_COMMENT_RE.sub("", css_text)
    cleaned = _CSS_AT_RULE_RE.sub("", cleaned)

    changed = cleaned != original

    def _repl_url(match: re.Match[str]) -> str:
        nonlocal changed
        target = (match.group(2) or "").strip()
        if _LOCAL_ID_REF_RE.match(target):
            return f"url({target})"
        changed = True
        return "none"

    cleaned = _URL_FUNC_RE.sub(_repl_url, cleaned)
    # 按声明/规则行过滤仍残留危险关键字的片段
    if _DANGEROUS_SCHEME_RE.search(cleaned):
        safe_lines: list[str] = []
        for line in cleaned.splitlines():
            if _DANGEROUS_SCHEME_RE.search(line):
                changed = True
                continue
            safe_lines.append(line)
        cleaned = "\n".join(safe_lines)
        if _DANGEROUS_SCHEME_RE.search(cleaned):
            return "", True
    return cleaned.strip(), changed


def extract_svg_fragment(raw_text: str) -> str:
    """从原始文本中提取第一个完整闭合的 <svg ...>...</svg> 片段。"""
    text = str(raw_text or "").strip()
    if not text:
        return ""
    m = _SVG_EXTRACT_RE.search(text)
    return m.group(0).strip() if m else ""


def sanitize_svg_illustration(raw_svg: str) -> SanitizedSvgResult:
    """校验并清洗 SVG 插画源码，返回可安全渲染/下载的 SVG 与尺寸信息。

    无法解析、缺少可见图形或超出安全上限时抛出 ValueError。
    """
    fragment = extract_svg_fragment(raw_svg)
    if not fragment:
        raise ValueError("未找到完整闭合的 <svg> 内容")
    raw_bytes = fragment.encode("utf-8")
    if len(raw_bytes) > MAX_SVG_RAW_BYTES:
        raise ValueError(f"SVG 体积超过限制（上限 {MAX_SVG_RAW_BYTES // 1024} KB）")

    # 剥离 DOCTYPE / ENTITY / 非 xml 处理指令，防止实体注入
    stripped = _DOCTYPE_RE.sub("", fragment)
    stripped = _PI_RE.sub("", stripped)
    if "<!ENTITY" in stripped.upper() or "<!DOCTYPE" in stripped.upper():
        raise ValueError("SVG 包含不允许的文档声明")

    try:
        root = ET.fromstring(stripped)
    except ET.ParseError as exc:
        raise ValueError(f"SVG XML 语法无效：{exc}") from exc

    if _local_name(root.tag) != "svg":
        raise ValueError("SVG 根元素必须为 <svg>")

    warnings: list[str] = []
    elem_count = 0
    visible_count = 0
    used_xlink = False

    def _clean_element(elem: ET.Element, depth: int) -> ET.Element | None:
        nonlocal elem_count, visible_count, used_xlink
        if depth > MAX_SVG_DEPTH:
            warnings.append("depth_limit_exceeded")
            return None
        lname = _local_name(elem.tag)
        if lname not in ALLOWED_ELEMENTS:
            warnings.append(f"removed_element:{lname}")
            return None

        elem_count += 1
        if elem_count > MAX_SVG_ELEMENTS:
            raise ValueError(f"SVG 元素数量超过上限（{MAX_SVG_ELEMENTS}）")
        if lname in VISIBLE_ELEMENTS:
            visible_count += 1

        new_elem = ET.Element(f"{{{SVG_NS}}}{lname}")

        for attr_key, attr_val in list(elem.attrib.items()):
            ns, attr_local = _split_attr_name(attr_key)
            lower_local = attr_local.lower()

            if lower_local.startswith("on"):
                warnings.append(f"removed_event:{attr_local}")
                continue
            if ns and ns not in (SVG_NS, XLINK_NS, XML_NS):
                continue
            if attr_local not in ALLOWED_ATTRIBUTES:
                # 允许标准 data-* 以外直接丢弃未知属性
                continue

            val_str = str(attr_val or "").strip()
            if not val_str:
                continue

            if attr_local == "href":
                if lname not in HREF_ALLOWED_ELEMENTS or not _LOCAL_ID_REF_RE.match(val_str):
                    warnings.append(f"removed_href:{lname}")
                    continue
                if ns == XLINK_NS:
                    used_xlink = True
                    new_elem.set(f"{{{XLINK_NS}}}href", val_str)
                    new_elem.set("href", val_str)
                else:
                    new_elem.set("href", val_str)
                continue

            if attr_local == "style":
                cleaned_style, changed = _sanitize_css_text(val_str)
                if changed:
                    warnings.append("sanitized_inline_style")
                if cleaned_style:
                    new_elem.set("style", cleaned_style)
                continue

            cleaned_val, changed = _sanitize_url_refs(val_str)
            if changed:
                warnings.append(f"sanitized_attr:{attr_local}")
            if not cleaned_val:
                continue

            if ns == XML_NS:
                new_elem.set(f"{{{XML_NS}}}{attr_local}", cleaned_val)
            else:
                new_elem.set(attr_local, cleaned_val)

        if lname == "style":
            css_raw = "".join(elem.itertext())
            cleaned_css, changed = _sanitize_css_text(css_raw)
            if changed:
                warnings.append("sanitized_style_block")
            if not cleaned_css:
                return None
            new_elem.text = cleaned_css
            return new_elem

        if elem.text:
            new_elem.text = elem.text

        for child in list(elem):
            cleaned_child = _clean_element(child, depth + 1)
            if cleaned_child is not None:
                if child.tail:
                    cleaned_child.tail = child.tail
                new_elem.append(cleaned_child)

        return new_elem

    cleaned_root = _clean_element(root, 0)
    if cleaned_root is None:
        raise ValueError("SVG 清洗后为空")
    if visible_count <= 0:
        raise ValueError("SVG 不包含可见绘图元素")

    # 规范化尺寸与 viewBox，确保 <img> 渲染保持原始宽高比例
    vb = _parse_viewbox(cleaned_root.get("viewBox"))
    w = _parse_positive_length(cleaned_root.get("width"))
    h = _parse_positive_length(cleaned_root.get("height"))

    if vb is None and w is not None and h is not None:
        vb = (0.0, 0.0, w, h)
        cleaned_root.set("viewBox", f"0 0 {w:g} {h:g}")
    elif vb is not None:
        if w is None:
            w = vb[2]
        if h is None:
            h = vb[3]
        cleaned_root.set("viewBox", f"{vb[0]:g} {vb[1]:g} {vb[2]:g} {vb[3]:g}")
        # 确保独立 <img> 渲染时具备明确的固有宽高
        if not cleaned_root.get("width"):
            cleaned_root.set("width", f"{w:g}")
        if not cleaned_root.get("height"):
            cleaned_root.set("height", f"{h:g}")

    if not cleaned_root.get("preserveAspectRatio"):
        cleaned_root.set("preserveAspectRatio", "xMidYMid meet")

    serialized = ET.tostring(cleaned_root, encoding="unicode")
    # 兜底确保根元素有 xmlns
    if "xmlns=" not in serialized[:220]:
        serialized = serialized.replace("<svg", f'<svg xmlns="{SVG_NS}"', 1)
    if used_xlink and "xmlns:xlink=" not in serialized[:260]:
        serialized = serialized.replace("<svg", f'<svg xmlns:xlink="{XLINK_NS}"', 1)

    dedup_warnings = tuple(dict.fromkeys(warnings))
    return SanitizedSvgResult(
        sanitized_svg=serialized,
        width=w,
        height=h,
        view_box=cleaned_root.get("viewBox") or "",
        element_count=elem_count,
        warnings=dedup_warnings,
    )


_SLOT_KEY_CLEAN_RE = re.compile(r"[^\w\u4e00-\u9fff.-]+", re.UNICODE)


def _clean_slot_key(raw: Any, fallback_idx: int) -> str:
    text = _SLOT_KEY_CLEAN_RE.sub("_", str(raw or "").strip()).strip("_.")
    if not text:
        return f"illus_{fallback_idx}"
    return text[:MAX_SLOT_KEY_CHARS]


def _make_svg_filename(title: str, slot_key: str, idx: int) -> str:
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(title or "").strip()).strip(". ")
    if not base:
        base = slot_key or f"illustration_{idx}"
    base = base[:64]
    if not base.lower().endswith(".svg"):
        base = f"{base}.svg"
    return base


def build_svg_illustration_attachments(
    raw_illustrations: Any,
    *,
    max_count: int = MAX_ILLUSTRATIONS_PER_LETTER,
) -> tuple[list[dict[str, Any]], list[str]]:
    """将写信输出的可选插画列表转换为成对封存附件（清洗安全展示版 + 内部原始源码档案）。

    单幅插画无效或清洗失败时仅记录 warning 并跳过，绝不抛出异常阻断信件封存。
    """
    if not isinstance(raw_illustrations, list) or not raw_illustrations:
        return [], []

    attachments: list[dict[str, Any]] = []
    warnings: list[str] = []
    used_keys: set[str] = set()
    accepted = 0

    for idx, item in enumerate(raw_illustrations, start=1):
        if accepted >= max_count:
            warnings.append(f"illustration_limit_reached:{max_count}")
            break
        if isinstance(item, str):
            raw_svg = item
            item_dict: dict[str, Any] = {}
        elif isinstance(item, dict):
            item_dict = item
            raw_svg = str(item.get("svg") or item.get("source") or item.get("content") or "")
        else:
            warnings.append(f"illustration_{idx}:invalid_item")
            continue

        if not raw_svg.strip():
            warnings.append(f"illustration_{idx}:empty_svg")
            continue

        try:
            res = sanitize_svg_illustration(raw_svg)
        except Exception as exc:
            warnings.append(f"illustration_{idx}:sanitize_failed:{type(exc).__name__}")
            continue

        slot_key = _clean_slot_key(
            item_dict.get("key") or item_dict.get("slot_key") or item_dict.get("id"),
            idx,
        )
        if slot_key in used_keys:
            slot_key = f"{slot_key}_{idx}"
        used_keys.add(slot_key)

        title = str(item_dict.get("title") or "").strip()[:MAX_ILLUSTRATION_TITLE_CHARS]
        caption = str(item_dict.get("caption") or item_dict.get("alt") or "").strip()[:MAX_ILLUSTRATION_CAPTION_CHARS]
        placement = str(item_dict.get("placement") or "inline").strip().lower()
        if placement not in ("inline", "end"):
            placement = "inline"

        pub_id = f"fla_{uuid.uuid4().hex[:12]}"
        raw_id = f"flr_{uuid.uuid4().hex[:12]}"
        sanitized_bytes = res.sanitized_svg.encode("utf-8")
        raw_bytes = raw_svg.strip().encode("utf-8")
        raw_sha256 = hashlib.sha256(raw_bytes).hexdigest()

        pub_meta: dict[str, Any] = {
            "kind": "illustration",
            "media_format": "svg",
            "slot_key": slot_key,
            "title": title,
            "caption": caption,
            "placement": placement,
            "width": res.width,
            "height": res.height,
            "view_box": res.view_box,
            "raw_archive_sha256": raw_sha256,
        }
        if res.warnings:
            warnings.extend(f"illustration_{idx}:{w}" for w in res.warnings[:6])

        # 1. 对外展示与下载用的安全清洗版
        attachments.append({
            "id": pub_id,
            "filename": _make_svg_filename(title, slot_key, idx),
            "mime_type": "image/svg+xml",
            "data": sanitized_bytes,
            "meta": pub_meta,
        })
        # 2. 内部受保护的原始创作源码档案（纳入完整性校验与归档迁移，绝不直接对外提供）
        attachments.append({
            "id": raw_id,
            "filename": f"{RAW_ARCHIVE_FILENAME_PREFIX}{pub_id}.svg",
            "mime_type": "image/svg+xml",
            "data": raw_bytes,
            "meta": {
                "role": "raw_archive",
                "kind": "illustration_raw",
                "media_format": "svg",
                "for_attachment_id": pub_id,
                "slot_key": slot_key,
            },
        })
        accepted += 1

    return attachments, warnings
