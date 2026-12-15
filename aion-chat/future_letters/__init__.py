"""「寄往以后」——可独立迁移的时间胶囊与未来信匣模块。"""
from .manifest import MODULE_MANIFEST, get_module_manifest
from .domain import (
    ENVELOPE_COLORS,
    PAPER_STYLES,
    UNLOCK_MODES,
    WAX_SEALS,
    WRITING_MODES,
    WRITING_MODE_LABELS,
    LetterError,
    compute_letter_integrity,
    evaluate_unlock_state,
    verify_letter_integrity,
)
from .store import FutureLettersStore
from .transfer import ARCHIVE_FORMAT, export_archive_bytes, import_archive_bytes

__all__ = [
    "ARCHIVE_FORMAT",
    "ENVELOPE_COLORS",
    "FutureLettersStore",
    "LetterError",
    "MODULE_MANIFEST",
    "PAPER_STYLES",
    "UNLOCK_MODES",
    "WAX_SEALS",
    "WRITING_MODES",
    "WRITING_MODE_LABELS",
    "compute_letter_integrity",
    "evaluate_unlock_state",
    "export_archive_bytes",
    "get_module_manifest",
    "import_archive_bytes",
    "verify_letter_integrity",
]
