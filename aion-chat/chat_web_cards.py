"""即兴可点互动 SVG 小动画的识别、安全清洗与独立附件落盘。

与 chat_svg_attachments.py 配合实现智能分流：
- 含动画或点击互动特征的 <svg> → 独立落盘为 uploads/svg_anim_<hash>.svg，生成轻量 web_card 附件；
- 普通静态插画 <svg> → 继续走 chat_svg_attachments 的图片附件与大图查看器。
"""
from __future__ import annotations

import hashlib
import html
import re
from pathlib import Path
from uuid import uuid4
import xml.etree.ElementTree as ET

import config

MAX_SVG = 16_000

GUIDE = (
    '用 <title> 起个短标题，设好 viewBox，画面会按比例缩放进手机聊天气泡（约 360px 宽）。'
    '动画用 animate、animateTransform、animateMotion、set 或 <style> 里的 @keyframes；'
    '互动用 begin="元素id.click" 触发，可以连锁、延时、藏彩蛋，可点的地方在画面里给个小提示。'
    f'不写脚本，不引用外部图片和字体，最多 {MAX_SVG:,} 字符。'
    '题材和玩法自由发挥，简单有趣就好：一个小场景、一两处互动，元素别太多，少用模糊滤镜。'
)
PROMPT = '可偶尔在正文中直接写一段带动画或点击互动的 <svg>…</svg>，即兴画一个能点着玩的小动画。' + GUIDE
EDIT_PROMPT = '按要求修改这个小动画，保留原来的互动。只返回完整的 <svg>…</svg>。' + GUIDE
EDIT_REQUEST = re.compile(r'(?:改|修|换|调|加|变成|改成|点不动|打不开|没反应|不能玩|玩不了|动不了)', re.I)

_INTERACTIVE_SVG_RE = re.compile(
    r'<(?:\w+:)?(?:animate|animateTransform|animateMotion|set)\b'
    r'|@keyframes\b'
    r'|begin\s*=\s*["\'][^"\']*\.click\b'
    r'|\banimation(?:-name)?\s*:',
    re.IGNORECASE,
)

_ALLOWED_TAGS = {
    'svg', 'g', 'defs', 'symbol', 'use', 'title', 'desc', 'style',
    'path', 'rect', 'circle', 'ellipse', 'line', 'polyline', 'polygon',
    'text', 'tspan', 'textPath',
    'linearGradient', 'radialGradient', 'stop', 'pattern', 'clipPath', 'mask', 'marker',
    'filter', 'feBlend', 'feColorMatrix', 'feComponentTransfer', 'feComposite',
    'feDropShadow', 'feFlood', 'feFuncA', 'feFuncB', 'feFuncG', 'feFuncR',
    'feGaussianBlur', 'feMerge', 'feMergeNode', 'feMorphology', 'feOffset',
    'feTurbulence', 'feDisplacementMap',
    'animate', 'animateMotion', 'animateTransform', 'set', 'mpath',
}
_ALLOWED_TAGS_LOWER = {name.lower(): name for name in _ALLOWED_TAGS}
_DRAWABLE_TAGS = {
    'path', 'rect', 'circle', 'ellipse', 'line', 'polyline', 'polygon',
    'text', 'use', 'g',
}
_ANIMATION_TAGS = {'animate', 'animateMotion', 'animateTransform', 'set'}
_EXTERNAL_REF_RE = re.compile(r'url\((?!\s*[\'"]?\s*#)|image-set\(|src\(|javascript:|\\', re.I)
_CSS_ESCAPE_RE = re.compile(r':host|::slotted|@font-face|@import', re.I)
_DISALLOWED_ATTR_NAME_RE = re.compile(r'^(?:on|xmlns:)', re.I)
_SVG_EXTRACT_RE = re.compile(r'<svg\b[\s\S]*?</svg>', re.I)


def is_interactive_svg(source: str) -> bool:
    """判断 SVG 是否包含动画或点击互动特征。"""
    return bool(source and _INTERACTIVE_SVG_RE.search(source))


def _local_name(tag: str) -> str:
    if '}' in tag:
        return tag.rsplit('}', 1)[1]
    return tag


def _clean_css(css_text: str) -> str:
    if not css_text:
        return ''
    # 去掉 @import / @font-face / 含外链的声明，避免越权加载或样式逃逸
    cleaned = re.sub(r'@import\b[^;]*;', '', css_text, flags=re.I)
    cleaned = re.sub(r'@font-face\s*\{[^}]*\}', '', cleaned, flags=re.I | re.S)
    if _EXTERNAL_REF_RE.search(cleaned) or _CSS_ESCAPE_RE.search(cleaned):
        # 逐条过滤含危险模式的规则行
        safe_lines = [
            line for line in cleaned.splitlines()
            if not _EXTERNAL_REF_RE.search(line) and not _CSS_ESCAPE_RE.search(line)
        ]
        cleaned = '\n'.join(safe_lines)
    return cleaned.strip()


def _sanitize_element(src: ET.Element, *, has_drawable: list[bool]) -> ET.Element | None:
    local = _local_name(src.tag)
    canonical = _ALLOWED_TAGS_LOWER.get(local.lower())
    if not canonical:
        return None
    if canonical in _ANIMATION_TAGS:
        attr_name = (src.attrib.get('attributeName') or '').strip()
        if re.match(r'^(?:on|href|xlink:href|style)$', attr_name, re.I):
            return None

    dst = ET.Element(canonical)
    for raw_k, raw_v in src.attrib.items():
        k = _local_name(raw_k)
        k_lower = k.lower()
        val = str(raw_v or '')
        if _DISALLOWED_ATTR_NAME_RE.match(k_lower) or k_lower.startswith('on'):
            continue
        if _EXTERNAL_REF_RE.search(val):
            continue
        if k_lower == 'href':
            if val.strip().startswith('#'):
                dst.set('href', val.strip())
            continue
        if ':' in k:
            continue
        dst.set(k, val)

    if canonical == 'svg':
        dst.set('xmlns', 'http://www.w3.org/2000/svg')

    if canonical in _DRAWABLE_TAGS:
        has_drawable[0] = True

    if canonical == 'style':
        css = _clean_css(src.text or '')
        if not css:
            return None
        dst.text = css
    else:
        if src.text:
            dst.text = src.text
        for child in src:
            clean_child = _sanitize_element(child, has_drawable=has_drawable)
            if clean_child is not None:
                if child.tail:
                    clean_child.tail = child.tail
                dst.append(clean_child)
    return dst


def sanitize_interactive_svg(source: str) -> tuple[str, str]:
    """清洗可互动 SVG，返回 (sanitized_svg, title)。不合法时抛出 ValueError。"""
    text = (source or '').strip()
    if not text or len(text) > MAX_SVG:
        raise ValueError('SVG 为空或超过长度上限')
    match = _SVG_EXTRACT_RE.search(text)
    if not match:
        raise ValueError('未找到完整的 <svg>…</svg>')
    svg_raw = match.group(0)
    try:
        root = ET.fromstring(svg_raw)
    except ET.ParseError as exc:
        raise ValueError(f'SVG XML 解析失败: {exc}') from exc

    if _local_name(root.tag).lower() != 'svg':
        raise ValueError('根节点不是 svg')

    has_drawable = [False]
    clean_root = _sanitize_element(root, has_drawable=has_drawable)
    if clean_root is None or not has_drawable[0]:
        raise ValueError('SVG 缺少可绘制元素')

    title_text = ''
    for elem in clean_root.iter('title'):
        candidate = ''.join(elem.itertext()).strip()
        if candidate:
            title_text = html.unescape(candidate)[:60]
            break

    serialized = ET.tostring(clean_root, encoding='unicode', method='xml')
    if len(serialized) > MAX_SVG:
        raise ValueError('清洗后的 SVG 超过长度上限')
    return serialized, (title_text or '小动画')


def save_interactive_svg_card(
    source: str,
    *,
    card_id: str | None = None,
    title: str | None = None,
    revision: int = 1,
) -> dict:
    """清洗互动 SVG 并落盘为 UPLOADS_DIR 下的独立 .svg 文件，返回轻量 web_card 附件。"""
    sanitized_svg, parsed_title = sanitize_interactive_svg(source)
    payload = sanitized_svg.encode('utf-8')
    digest = hashlib.sha256(payload).hexdigest()[:12]
    filename = f'svg_anim_{digest}.svg'
    uploads_dir = config.UPLOADS_DIR
    uploads_dir.mkdir(parents=True, exist_ok=True)
    dest = uploads_dir / filename
    if not dest.exists():
        dest.write_bytes(payload)
    final_title = (str(title).strip()[:60] if title is not None and str(title).strip() else parsed_title) or '小动画'
    return {
        'type': 'web_card',
        'format': 'svg',
        'id': card_id or uuid4().hex,
        'title': final_title,
        'url': f'/uploads/{filename}',
        'revision': max(1, int(revision)),
    }


def load_card_svg_source(card: dict) -> str:
    """从独立附件文件（优先）或旧内联 html 字段读取卡片 SVG 源码。"""
    if not isinstance(card, dict):
        return ''
    url = str(card.get('url') or '').strip()
    if url.startswith('/uploads/'):
        rel = url[len('/uploads/'):].lstrip('/\\')
        uploads_root = Path(config.UPLOADS_DIR).resolve()
        candidate = (uploads_root / rel).resolve()
        if candidate.is_relative_to(uploads_root) and candidate.is_file():
            try:
                return candidate.read_text(encoding='utf-8')
            except OSError:
                return ''
    inline_html = card.get('html')
    return str(inline_html) if isinstance(inline_html, str) else ''
