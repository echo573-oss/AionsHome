"""分离可跨段继承的说话方式与只在原地演出的动作。"""

import re

PERSISTENT_DIRECTIVES = frozenset("""
softly whisper whispers whispering breathy gently warmly teasing playfully quietly
tenderly excitedly sadly calmly sleepily slowly happily angrily nervously shyly
cheerfully seriously soft gentle warm calm tender playful quiet slow excited sad happy
angry sleepy shy
""".split())
TRANSIENT_DIRECTIVES = frozenset("""
laugh laughs laughing chuckle chuckles chuckling sigh sighs sighing breath breathing
inhale inhales exhale exhales gasp gasps gasping cough coughs coughing yawn yawns
yawning giggle giggles giggling sniff sniffs snort snorts groan groans pant pants
kiss mwah clear-throat throat-clearing hmm emm mm
""".split())
_ALIASES = {
    "轻声": "softly", "耳语": "whispers", "气声": "breathy", "温柔": "gently", "慢声": "slowly",
    "轻笑": "chuckles", "笑": "laughs", "叹气": "sighs", "吸气": "breath",
}
_KNOWN = PERSISTENT_DIRECTIVES | TRANSIENT_DIRECTIVES
_TAG = re.compile(r"\[([^\[\]\r\n]*)\]")


def _tokens(raw_tag: str) -> list[tuple[str, str]]:
    words = (part.strip() for part in raw_tag.replace("，", ",").split(","))
    return [(word, _ALIASES.get(word, word.lower())) for word in words if word]


def classify_directive_tag(raw_tag: str) -> tuple[list[str], list[str]]:
    tokens = [token for _, token in _tokens(raw_tag.strip().removeprefix("[").removesuffix("]"))]
    return ([token for token in tokens if token in PERSISTENT_DIRECTIVES],
            [token for token in tokens if token in TRANSIENT_DIRECTIVES])


def strip_unsupported_directives(text: str) -> str:
    changed = False

    def strip_tag(match: re.Match) -> str:
        nonlocal changed
        tokens = _tokens(match[1])
        if not any(token in _KNOWN for _, token in tokens):
            return match[0]
        changed = True
        remaining = [original for original, token in tokens if token not in _KNOWN]
        return "[" + ", ".join(remaining) + "]" if remaining else ""

    stripped = _TAG.sub(strip_tag, text)
    return re.sub(r"[ \t]{2,}", " ", stripped).strip() if changed else text


class DirectiveCarryState:
    def __init__(self) -> None:
        self.active_directive = ""

    def apply_to_segment(self, segment: str, *, voice: str = "") -> str:
        if not str(voice or "").startswith("elevenlabs:"):
            return strip_unsupported_directives(segment)

        latest = ""

        def normalize_tag(match: re.Match) -> str:
            nonlocal latest
            tokens = _tokens(match[1])
            if not any(token in _KNOWN for _, token in tokens):
                return match[0]
            persistent = [token for _, token in tokens if token in PERSISTENT_DIRECTIVES]
            if persistent:
                latest = ", ".join(persistent)
            return "[" + ", ".join(token if token in _KNOWN else original for original, token in tokens) + "]"

        segment = _TAG.sub(normalize_tag, segment)
        if latest:
            self.active_directive = latest
        elif self.active_directive and segment.strip():
            segment = f"[{self.active_directive}] {segment.lstrip()}"
        return segment
