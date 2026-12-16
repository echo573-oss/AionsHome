"""「寄往以后」——可独立迁移的时间胶囊与未来信匣模块。"""
from .manifest import MODULE_MANIFEST, get_module_manifest
from .domain import (
    AUDIO_KINDS,
    CATEGORY_LABEL_EXAMPLES,
    ENVELOPE_COLORS,
    PAPER_STYLES,
    UNLOCK_MODES,
    UNLOCK_MODE_LABELS,
    WAX_SEALS,
    WRITING_MODES,
    WRITING_MODE_LABELS,
    LetterError,
    compute_letter_integrity,
    evaluate_unlock_state,
    format_sealed_notice_text,
    resolve_display_category,
    sanitize_category_label,
    sanitize_voice_note_script,
    verify_letter_integrity,
)
from .store import FutureLettersStore
from .svg_sanitizer import (
    SanitizedSvgResult,
    build_svg_illustration_attachments,
    sanitize_svg_illustration,
)
from .transfer import ARCHIVE_FORMAT, export_archive_bytes, import_archive_bytes

__all__ = [
    "ARCHIVE_FORMAT",
    "AUDIO_KINDS",
    "CATEGORY_LABEL_EXAMPLES",
    "ENVELOPE_COLORS",
    "FutureLettersStore",
    "LetterError",
    "MODULE_MANIFEST",
    "PAPER_STYLES",
    "SanitizedSvgResult",
    "UNLOCK_MODES",
    "UNLOCK_MODE_LABELS",
    "WAX_SEALS",
    "WRITING_MODES",
    "WRITING_MODE_LABELS",
    "build_svg_illustration_attachments",
    "compute_letter_integrity",
    "evaluate_unlock_state",
    "export_archive_bytes",
    "format_sealed_notice_text",
    "get_module_manifest",
    "import_archive_bytes",
    "resolve_display_category",
    "sanitize_category_label",
    "sanitize_svg_illustration",
    "sanitize_voice_note_script",
    "verify_letter_integrity",
]
