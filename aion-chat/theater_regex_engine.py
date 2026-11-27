"""小剧场 · 线性时间 PikeVM 正则引擎（无回溯、支持匹配内步数与时间截止预算）。"""

from __future__ import annotations

import time
from typing import Callable, Optional

MAX_PIKE_INSTRUCTIONS = 4096
MAX_PIKE_QUANTIFIER_REPEAT = 200
MAX_PIKE_LOOKAHEAD_DEPTH = 2
MAX_PIKE_LOOKAHEAD_SPAN = 64
MAX_PIKE_LOOKAHEAD_COUNT = 8
MAX_PIKE_VM_STEPS = 5_000_000
MAX_PIKE_PATTERN_CHARS = 4096

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


class RegexCompileError(ValueError):
    """线性时间正则引擎编译期拒绝的高风险或不支持语法。"""


class RegexBudgetExceeded(RuntimeError):
    """正则匹配过程在达到步数或时间截止上限时主动中止。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class RegexMatch:
    """提供与 Python re.Match 兼容的最小只读匹配接口。"""

    __slots__ = ("string", "_caps", "_num_groups")

    def __init__(self, text: str, caps: list[int | None], num_groups: int):
        self.string = text
        self._caps = caps
        self._num_groups = num_groups

    def start(self, group: int = 0) -> int:
        if group < 0 or group > self._num_groups:
            raise IndexError("no such group")
        s = self._caps[group * 2]
        return -1 if s is None else s

    def end(self, group: int = 0) -> int:
        if group < 0 or group > self._num_groups:
            raise IndexError("no such group")
        e = self._caps[group * 2 + 1]
        return -1 if e is None else e

    def group(self, group: int = 0) -> Optional[str]:
        if group < 0 or group > self._num_groups:
            raise IndexError("no such group")
        s = self._caps[group * 2]
        e = self._caps[group * 2 + 1]
        if s is None or e is None:
            return None
        return self.string[s:e]

    def groups(self, default: Optional[str] = None) -> tuple[Optional[str], ...]:
        out: list[Optional[str]] = []
        for idx in range(1, self._num_groups + 1):
            val = self.group(idx)
            out.append(default if val is None else val)
        return tuple(out)


class _Budget:
    __slots__ = ("steps", "max_steps", "deadline", "clock", "always_check_clock")

    def __init__(
        self,
        *,
        max_steps: Optional[int],
        deadline: Optional[float],
        clock: Optional[Callable[[], float]],
    ):
        self.steps = 0
        self.max_steps = max_steps
        self.deadline = deadline
        self.always_check_clock = clock is not None
        self.clock = clock if clock is not None else time.perf_counter

    def check_clock(self) -> None:
        if self.deadline is not None and self.clock() > self.deadline:
            raise RegexBudgetExceeded("单条正则执行超时，已自动跳过")

    def tick(self) -> None:
        self.steps += 1
        if self.max_steps is not None and self.steps > self.max_steps:
            raise RegexBudgetExceeded(f"正则匹配步数超过上限（{self.max_steps} 步），已自动跳过")
        if self.deadline is not None and (self.always_check_clock or (self.steps & 15) == 0):
            if self.clock() > self.deadline:
                raise RegexBudgetExceeded("单条正则执行超时，已自动跳过")


# ── AST 节点 ──
class _Node:
    pass


class _Empty(_Node):
    pass


class _Lit(_Node):
    __slots__ = ("ch",)

    def __init__(self, ch: str):
        self.ch = ch


class _Dot(_Node):
    __slots__ = ("dotall",)

    def __init__(self, dotall: bool):
        self.dotall = dotall


class _CharClass(_Node):
    __slots__ = ("negated", "singles", "ranges", "shorthands")

    def __init__(
        self,
        negated: bool,
        singles: frozenset[str],
        ranges: tuple[tuple[int, int], ...],
        shorthands: tuple[str, ...],
    ):
        self.negated = negated
        self.singles = singles
        self.ranges = ranges
        self.shorthands = shorthands


class _Anchor(_Node):
    __slots__ = ("kind",)

    def __init__(self, kind: str):
        self.kind = kind


class _Seq(_Node):
    __slots__ = ("items",)

    def __init__(self, items: list[_Node]):
        self.items = items


class _Alt(_Node):
    __slots__ = ("branches",)

    def __init__(self, branches: list[_Node]):
        self.branches = branches


class _Group(_Node):
    __slots__ = ("body", "cap_idx")

    def __init__(self, body: _Node, cap_idx: Optional[int]):
        self.body = body
        self.cap_idx = cap_idx


class _Repeat(_Node):
    __slots__ = ("body", "min_rep", "max_rep", "greedy")

    def __init__(self, body: _Node, min_rep: int, max_rep: Optional[int], greedy: bool):
        self.body = body
        self.min_rep = min_rep
        self.max_rep = max_rep
        self.greedy = greedy


class _Lookahead(_Node):
    __slots__ = ("compiled", "positive", "max_span", "cap_indices")

    def __init__(self, compiled: CompiledPikeRegex, positive: bool, max_span: int, cap_indices: tuple[int, ...]):
        self.compiled = compiled
        self.positive = positive
        self.max_span = max_span
        self.cap_indices = cap_indices


def _ast_max_span(node: _Node) -> Optional[int]:
    """计算 AST 节点匹配的最大字符跨度；若含无上限量词则返回 None，确保前瞻仅接确定有界模式。"""
    if isinstance(node, (_Empty, _Anchor, _Lookahead)):
        return 0
    if isinstance(node, (_Lit, _Dot, _CharClass)):
        return 1
    if isinstance(node, _Group):
        return _ast_max_span(node.body)
    if isinstance(node, _Seq):
        total = 0
        for item in node.items:
            sub = _ast_max_span(item)
            if sub is None:
                return None
            total += sub
        return total
    if isinstance(node, _Alt):
        best = 0
        for branch in node.branches:
            sub = _ast_max_span(branch)
            if sub is None:
                return None
            if sub > best:
                best = sub
        return best
    if isinstance(node, _Repeat):
        if node.max_rep is None:
            return None
        sub = _ast_max_span(node.body)
        if sub is None:
            return None
        return node.max_rep * sub
    return None


def _collect_capture_groups(node: _Node, cap_offset: int = 0) -> tuple[int, ...]:
    """收集节点内包含的所有捕获组槽位索引（供重复迭代前按 ECMA-262 清零）。"""
    found: set[int] = set()

    def _walk(cur: _Node) -> None:
        if isinstance(cur, _Group):
            if cur.cap_idx is not None:
                found.add(cur.cap_idx + cap_offset)
            _walk(cur.body)
        elif isinstance(cur, _Seq):
            for it in cur.items:
                _walk(it)
        elif isinstance(cur, _Alt):
            for br in cur.branches:
                _walk(br)
        elif isinstance(cur, _Repeat):
            _walk(cur.body)
        elif isinstance(cur, _Lookahead) and cur.positive:
            found.update(cur.cap_indices)

    _walk(node)
    return tuple(sorted(found))


def _is_word_char(ch: str) -> bool:
    o = ord(ch)
    return (48 <= o <= 57) or (65 <= o <= 90) or (97 <= o <= 122) or o == 95


def _is_digit_char(ch: str) -> bool:
    o = ord(ch)
    return 48 <= o <= 57


def _is_space_char(ch: str) -> bool:
    return ch in " \t\n\r\f\v\xa0\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"


def _match_shorthand(kind: str, ch: str) -> bool:
    if kind == "d":
        return _is_digit_char(ch)
    if kind == "D":
        return not _is_digit_char(ch)
    if kind == "w":
        return _is_word_char(ch)
    if kind == "W":
        return not _is_word_char(ch)
    if kind == "s":
        return _is_space_char(ch)
    if kind == "S":
        return not _is_space_char(ch)
    return False


def _match_char_class(cls: _CharClass, ch: str, ignore_case: bool) -> bool:
    candidates = (ch, ch.lower(), ch.upper()) if ignore_case else (ch,)
    hit = False
    for c in candidates:
        if c in cls.singles:
            hit = True
            break
        o = ord(c)
        for lo, hi in cls.ranges:
            if lo <= o <= hi:
                hit = True
                break
        if hit:
            break
    if not hit and cls.shorthands:
        for sk in cls.shorthands:
            if _match_shorthand(sk, ch):
                hit = True
                break
    return (not hit) if cls.negated else hit


def split_js_regex(pattern_str: str) -> tuple[str, str, bool]:
    raw = str(pattern_str or "")
    if len(raw) >= 3 and raw[0] == "/":
        last_slash = raw.rfind("/")
        if last_slash > 0:
            flags_s = raw[last_slash + 1 :]
            if flags_s.isalpha() or flags_s == "":
                return raw[1:last_slash], flags_s, ("g" in flags_s)
    return raw, "g", True


class _Parser:
    def __init__(self, pattern: str, flags: str, lookahead_depth: int = 0, lookahead_counter: Optional[list[int]] = None):
        self.pattern = pattern
        self.n = len(pattern)
        self.pos = 0
        self.flags = flags
        self.lookahead_depth = lookahead_depth
        self.lookahead_counter = lookahead_counter if lookahead_counter is not None else [0]
        self.num_groups = 0

    def parse(self) -> _Node:
        node = self._parse_alt()
        if self.pos < self.n:
            ch = self.pattern[self.pos]
            if ch == ")":
                raise RegexCompileError("存在未配对的右括号 )")
            raise RegexCompileError(f"无法解析正则字符：{ch}")
        return node

    def _parse_alt(self) -> _Node:
        branches = [self._parse_seq()]
        while self.pos < self.n and self.pattern[self.pos] == "|":
            self.pos += 1
            branches.append(self._parse_seq())
        return branches[0] if len(branches) == 1 else _Alt(branches)

    def _parse_seq(self) -> _Node:
        items: list[_Node] = []
        while self.pos < self.n:
            ch = self.pattern[self.pos]
            if ch in (")", "|"):
                break
            atom = self._parse_atom()
            q = self._parse_quantifier()
            if q is not None:
                if isinstance(atom, _Anchor):
                    raise RegexCompileError("锚点后不支持附加量词")
                min_rep, max_rep, greedy = q
                if self._peek_quantifier() is not None:
                    raise RegexCompileError("暂不支持连续嵌套量词，避免正则回溯卡死")
                atom = _Repeat(atom, min_rep, max_rep, greedy)
            items.append(atom)
        if not items:
            return _Empty()
        return items[0] if len(items) == 1 else _Seq(items)

    def _parse_quantifier_at(self, idx: int) -> Optional[tuple[int, int, Optional[int], bool]]:
        if idx >= self.n:
            return None
        ch = self.pattern[idx]
        if ch == "*":
            end = idx + 1
            min_rep, max_rep = 0, None
        elif ch == "+":
            end = idx + 1
            min_rep, max_rep = 1, None
        elif ch == "?":
            end = idx + 1
            min_rep, max_rep = 0, 1
        elif ch == "{":
            j = idx + 1
            while j < self.n and self.pattern[j] in " \t":
                j += 1
            m_start = j
            while j < self.n and self.pattern[j].isdigit():
                j += 1
            if j == m_start:
                return None
            low = int(self.pattern[m_start:j])
            while j < self.n and self.pattern[j] in " \t":
                j += 1
            if j < self.n and self.pattern[j] == "}":
                high: Optional[int] = low
                end = j + 1
            elif j < self.n and self.pattern[j] == ",":
                j += 1
                while j < self.n and self.pattern[j] in " \t":
                    j += 1
                h_start = j
                while j < self.n and self.pattern[j].isdigit():
                    j += 1
                high_digits = self.pattern[h_start:j]
                while j < self.n and self.pattern[j] in " \t":
                    j += 1
                if j >= self.n or self.pattern[j] != "}":
                    return None
                high = None if not high_digits else int(high_digits)
                end = j + 1
            else:
                return None
            if low > MAX_PIKE_QUANTIFIER_REPEAT or (high is not None and high > MAX_PIKE_QUANTIFIER_REPEAT):
                raise RegexCompileError(f"正则重复次数上限过大（单次不超过 {MAX_PIKE_QUANTIFIER_REPEAT}）")
            if high is not None and high < low:
                raise RegexCompileError("正则量词区间无效（上限小于下限）")
            min_rep, max_rep = low, high
        else:
            return None

        greedy = True
        if end < self.n and self.pattern[end] == "?":
            greedy = False
            end += 1
        return end, min_rep, max_rep, greedy

    def _peek_quantifier(self) -> Optional[tuple[int, int, Optional[int], bool]]:
        return self._parse_quantifier_at(self.pos)

    def _parse_quantifier(self) -> Optional[tuple[int, Optional[int], bool]]:
        parsed = self._parse_quantifier_at(self.pos)
        if parsed is None:
            return None
        end, min_rep, max_rep, greedy = parsed
        self.pos = end
        return min_rep, max_rep, greedy

    def _parse_atom(self) -> _Node:
        ch = self.pattern[self.pos]
        if ch in ("*", "+", "?"):
            raise RegexCompileError("量词缺少前置匹配项")
        if ch == "(":
            return self._parse_group()
        if ch == "[":
            return self._parse_char_class()
        if ch == "\\":
            return self._parse_escape()
        if ch == ".":
            self.pos += 1
            return _Dot(dotall=("s" in self.flags))
        if ch == "^":
            self.pos += 1
            return _Anchor("bol_m" if "m" in self.flags else "bos")
        if ch == "$":
            self.pos += 1
            return _Anchor("eol_m" if "m" in self.flags else "eos")
        self.pos += 1
        return _Lit(ch)

    def _parse_group(self) -> _Node:
        self.pos += 1  # consume '('
        if self.pos < self.n and self.pattern[self.pos] == "?":
            self.pos += 1
            if self.pattern.startswith("<=", self.pos) or self.pattern.startswith("<!", self.pos):
                raise RegexCompileError("暂不支持后行断言（lookbehind），线性时间正则引擎未开启此类语法")
            if self.pos < self.n and self.pattern[self.pos] == ":":
                self.pos += 1
                body = self._parse_alt()
                self._expect_rparen()
                return _Group(body, None)
            if self.pos < self.n and self.pattern[self.pos] in ("=", "!"):
                positive = self.pattern[self.pos] == "="
                self.pos += 1
                if self.lookahead_depth >= MAX_PIKE_LOOKAHEAD_DEPTH:
                    raise RegexCompileError(f"前瞻断言嵌套过深（最多 {MAX_PIKE_LOOKAHEAD_DEPTH} 层）")
                self.lookahead_counter[0] += 1
                if self.lookahead_counter[0] > MAX_PIKE_LOOKAHEAD_COUNT:
                    raise RegexCompileError(f"前瞻断言数量过多（最多 {MAX_PIKE_LOOKAHEAD_COUNT} 个）")
                sub_start = self.pos
                # 利用同源子解析器消费到闭合 ')'
                sub_parser = _Parser(self.pattern[sub_start:], self.flags, self.lookahead_depth + 1, self.lookahead_counter)
                sub_ast = sub_parser._parse_alt()
                if sub_parser.pos >= sub_parser.n or sub_parser.pattern[sub_parser.pos] != ")":
                    raise RegexCompileError("前瞻断言未闭合")
                max_span = _ast_max_span(sub_ast)
                if max_span is None:
                    raise RegexCompileError("前瞻断言内暂不支持无上限量词（* / + / {m,}），请使用确定有界长度以保证线性时间")
                if max_span > MAX_PIKE_LOOKAHEAD_SPAN:
                    raise RegexCompileError(f"前瞻断言最大匹配长度超过上限（{MAX_PIKE_LOOKAHEAD_SPAN} 字符），请缩短前瞻范围")
                self.pos = sub_start + sub_parser.pos + 1
                cap_offset = self.num_groups
                sub_compiled = _compile_ast(sub_ast, sub_parser.num_groups, self.flags, cap_offset=cap_offset, max_span=max_span)
                cap_indices = tuple(range(cap_offset + 1, cap_offset + sub_parser.num_groups + 1))
                self.num_groups += sub_parser.num_groups
                return _Lookahead(sub_compiled, positive, max_span, cap_indices)
            if self.pattern.startswith("P<", self.pos) or (
                self.pos < self.n and self.pattern[self.pos] == "<"
            ):
                gt = self.pattern.find(">", self.pos + (2 if self.pattern.startswith("P<", self.pos) else 1))
                if gt == -1:
                    raise RegexCompileError("命名分组语法未闭合")
                self.pos = gt + 1
                self.num_groups += 1
                cap_idx = self.num_groups
                body = self._parse_alt()
                self._expect_rparen()
                return _Group(body, cap_idx)
            raise RegexCompileError("存在暂不支持的分组前缀 (?...)")

        self.num_groups += 1
        cap_idx = self.num_groups
        body = self._parse_alt()
        self._expect_rparen()
        return _Group(body, cap_idx)

    def _expect_rparen(self) -> None:
        if self.pos >= self.n or self.pattern[self.pos] != ")":
            raise RegexCompileError("分组括号 ( 未闭合")
        self.pos += 1

    def _parse_escape(self) -> _Node:
        self.pos += 1  # consume '\'
        if self.pos >= self.n:
            raise RegexCompileError("正则表达式以孤立的反斜杠结尾")
        nxt = self.pattern[self.pos]
        self.pos += 1
        if nxt in "123456789" or nxt == "k":
            raise RegexCompileError("暂不支持含反向引用的正则，避免指数级回溯")
        if nxt in "dDwWsS":
            return _CharClass(False, frozenset(), (), (nxt,))
        if nxt == "b":
            return _Anchor("word_b")
        if nxt == "B":
            return _Anchor("non_word_b")
        if nxt == "A":
            return _Anchor("bos")
        if nxt in ("Z", "z"):
            return _Anchor("eos")
        lit = self._decode_escape_char(nxt)
        return _Lit(lit)

    def _decode_escape_char(self, ch: str) -> str:
        esc_map = {
            "n": "\n",
            "r": "\r",
            "t": "\t",
            "f": "\f",
            "v": "\v",
            "0": "\0",
        }
        if ch in esc_map:
            return esc_map[ch]
        if ch == "x" and self.pos + 2 <= self.n:
            hx = self.pattern[self.pos : self.pos + 2]
            if all(c in _HEX_DIGITS for c in hx):
                self.pos += 2
                return chr(int(hx, 16))
        if ch == "u":
            if self.pos < self.n and self.pattern[self.pos] == "{":
                end = self.pattern.find("}", self.pos + 1)
                if end != -1:
                    hx = self.pattern[self.pos + 1 : end]
                    if hx and all(c in _HEX_DIGITS for c in hx):
                        val = int(hx, 16)
                        if val <= 0x10FFFF:
                            self.pos = end + 1
                            return chr(val)
            elif self.pos + 4 <= self.n:
                hx = self.pattern[self.pos : self.pos + 4]
                if all(c in _HEX_DIGITS for c in hx):
                    self.pos += 4
                    val = int(hx, 16)
                    if (
                        "u" in self.flags
                        and 0xD800 <= val <= 0xDBFF
                        and self.pos + 6 <= self.n
                        and self.pattern[self.pos : self.pos + 2] == "\\u"
                    ):
                        lo_hx = self.pattern[self.pos + 2 : self.pos + 6]
                        if all(c in _HEX_DIGITS for c in lo_hx):
                            lo = int(lo_hx, 16)
                            if 0xDC00 <= lo <= 0xDFFF:
                                self.pos += 6
                                return chr(0x10000 + ((val - 0xD800) << 10) + (lo - 0xDC00))
                    return chr(val)
        if ch in ("p", "P", "c"):
            raise RegexCompileError(f"线性时间正则引擎暂不支持 \\{ch} 转义")
        return ch

    def _parse_class_item(self) -> tuple[str, str]:
        ch = self.pattern[self.pos]
        self.pos += 1
        if ch == "\\":
            if self.pos >= self.n:
                raise RegexCompileError("字符类中的反斜杠转义未结束")
            nxt = self.pattern[self.pos]
            self.pos += 1
            if nxt in "dDwWsS":
                return ("shorthand", nxt)
            if nxt == "b":
                return ("lit", "\b")
            return ("lit", self._decode_escape_char(nxt))
        return ("lit", ch)

    def _parse_char_class(self) -> _Node:
        self.pos += 1  # consume '['
        negated = False
        if self.pos < self.n and self.pattern[self.pos] == "^":
            negated = True
            self.pos += 1
        singles: set[str] = set()
        ranges: list[tuple[int, int]] = []
        shorthands: list[str] = []
        first = True
        while self.pos < self.n:
            if self.pattern[self.pos] == "]" and not first:
                self.pos += 1
                return _CharClass(negated, frozenset(singles), tuple(ranges), tuple(shorthands))
            first = False
            kind, val = self._parse_class_item()
            if (
                kind == "lit"
                and self.pos + 1 < self.n
                and self.pattern[self.pos] == "-"
                and self.pattern[self.pos + 1] != "]"
            ):
                self.pos += 1  # consume '-'
                end_kind, end_val = self._parse_class_item()
                if end_kind != "lit":
                    raise RegexCompileError("字符类范围端点不能为简写字符类")
                lo, hi = ord(val), ord(end_val)
                if lo > hi:
                    raise RegexCompileError("字符类范围起始码点大于结束码点")
                ranges.append((lo, hi))
            elif kind == "shorthand":
                shorthands.append(val)
            else:
                singles.add(val)
        raise RegexCompileError("字符类 [ 未闭合")


# ── 指令码 ──
OP_CHAR = "char"
OP_DOT = "dot"
OP_CLASS = "class"
OP_ANCHOR = "anchor"
OP_SAVE = "save"
OP_RESET_CAPS = "reset_caps"
OP_OPT_START = "opt_start"
OP_OPT_END = "opt_end"
OP_SPLIT = "split"
OP_JMP = "jmp"
OP_LOOKAHEAD = "lookahead"
OP_MATCH = "match"


class _Compiler:
    def __init__(self, flags: str, cap_offset: int = 0):
        self.prog: list[tuple] = []
        self.flags = flags
        self.ignore_case = "i" in flags
        self.cap_offset = cap_offset
        self.opt_guard_count = 0

    def _emit(self, op: str, *args) -> int:
        if len(self.prog) >= MAX_PIKE_INSTRUCTIONS:
            raise RegexCompileError(f"正则编译状态数过多（超过 {MAX_PIKE_INSTRUCTIONS} 条指令）")
        idx = len(self.prog)
        self.prog.append((op, *args))
        return idx

    def _patch(self, idx: int, pos: int, val: int) -> None:
        inst = list(self.prog[idx])
        inst[pos] = val
        self.prog[idx] = tuple(inst)

    def compile_node(self, node: _Node) -> None:
        if isinstance(node, _Empty):
            return
        if isinstance(node, _Lit):
            self._emit(OP_CHAR, node.ch, self.ignore_case)
            return
        if isinstance(node, _Dot):
            self._emit(OP_DOT, node.dotall)
            return
        if isinstance(node, _CharClass):
            self._emit(OP_CLASS, node, self.ignore_case)
            return
        if isinstance(node, _Anchor):
            self._emit(OP_ANCHOR, node.kind)
            return
        if isinstance(node, _Lookahead):
            self._emit(OP_LOOKAHEAD, node.compiled, node.positive)
            return
        if isinstance(node, _Seq):
            for item in node.items:
                self.compile_node(item)
            return
        if isinstance(node, _Group):
            if node.cap_idx is not None:
                slot_idx = node.cap_idx + self.cap_offset
                self._emit(OP_SAVE, slot_idx * 2)
                self.compile_node(node.body)
                self._emit(OP_SAVE, slot_idx * 2 + 1)
            else:
                self.compile_node(node.body)
            return
        if isinstance(node, _Alt):
            jmps: list[int] = []
            for bi, branch in enumerate(node.branches):
                is_last = bi == len(node.branches) - 1
                if not is_last:
                    sp = self._emit(OP_SPLIT, -1, -1)
                    b_start = len(self.prog)
                    self._patch(sp, 1, b_start)
                    self.compile_node(branch)
                    jmps.append(self._emit(OP_JMP, -1))
                    self._patch(sp, 2, len(self.prog))
                else:
                    self.compile_node(branch)
            end = len(self.prog)
            for j in jmps:
                self._patch(j, 1, end)
            return
        if isinstance(node, _Repeat):
            inner_caps = _collect_capture_groups(node.body, cap_offset=self.cap_offset)
            reset_slots = tuple(c * 2 for c in inner_caps)
            for r in range(node.min_rep):
                if r > 0 and reset_slots:
                    self._emit(OP_RESET_CAPS, reset_slots)
                self.compile_node(node.body)
            if node.max_rep is None:
                # 无限重复部分：body*（每次迭代进入前按 ECMA-262 重置内部捕获组）
                sp_start = self._emit(OP_SPLIT, -1, -1)
                body_start = len(self.prog)
                if reset_slots:
                    self._emit(OP_RESET_CAPS, reset_slots)
                self.compile_node(node.body)
                self._emit(OP_JMP, sp_start)
                after = len(self.prog)
                if node.greedy:
                    self._patch(sp_start, 1, body_start)
                    self._patch(sp_start, 2, after)
                else:
                    self._patch(sp_start, 1, after)
                    self._patch(sp_start, 2, body_start)
            else:
                optional_count = node.max_rep - node.min_rep
                for _ in range(optional_count):
                    sp = self._emit(OP_SPLIT, -1, -1)
                    body_start = len(self.prog)
                    guard_slot = self.opt_guard_count
                    self.opt_guard_count += 1
                    self._emit(OP_OPT_START, guard_slot)
                    if reset_slots:
                        self._emit(OP_RESET_CAPS, reset_slots)
                    self.compile_node(node.body)
                    self._emit(OP_OPT_END, guard_slot)
                    after = len(self.prog)
                    if node.greedy:
                        self._patch(sp, 1, body_start)
                        self._patch(sp, 2, after)
                    else:
                        self._patch(sp, 1, after)
                        self._patch(sp, 2, body_start)
            return


def _anchor_matches(kind: str, text: str, idx: int) -> bool:
    n = len(text)
    if kind == "bos":
        return idx == 0
    if kind == "eos":
        return idx == n
    if kind == "bol_m":
        return idx == 0 or text[idx - 1] == "\n"
    if kind == "eol_m":
        return idx == n or text[idx] == "\n"
    prev_word = idx > 0 and _is_word_char(text[idx - 1])
    cur_word = idx < n and _is_word_char(text[idx])
    is_boundary = prev_word != cur_word
    return is_boundary if kind == "word_b" else not is_boundary


def _char_matches_inst(inst: tuple, ch: str) -> bool:
    op = inst[0]
    if op == OP_CHAR:
        target = inst[1]
        if inst[2]:
            return ch == target or ch.lower() == target.lower()
        return ch == target
    if op == OP_DOT:
        return True if inst[1] else (ch != "\n" and ch != "\r")
    if op == OP_CLASS:
        return _match_char_class(inst[1], ch, inst[2])
    return False


def _compile_ast(
    ast_node: _Node,
    num_groups: int,
    flags: str,
    *,
    cap_offset: int = 0,
    max_span: Optional[int] = None,
) -> CompiledPikeRegex:
    compiler = _Compiler(flags, cap_offset=cap_offset)
    compiler._emit(OP_SAVE, 0)
    compiler.compile_node(ast_node)
    compiler._emit(OP_SAVE, 1)
    compiler._emit(OP_MATCH)
    return CompiledPikeRegex(
        tuple(compiler.prog),
        num_groups,
        flags,
        total_caps=num_groups + cap_offset + 1,
        opt_guard_count=compiler.opt_guard_count,
        max_span=max_span,
    )


class CompiledPikeRegex:
    """线程安全、无回溯线性时间 PikeVM 正则对象。"""

    def __init__(
        self,
        prog: tuple[tuple, ...],
        num_groups: int,
        flags: str,
        *,
        total_caps: Optional[int] = None,
        opt_guard_count: int = 0,
        max_span: Optional[int] = None,
    ):
        self.prog = prog
        self.num_groups = num_groups
        self.flags = flags
        self.total_caps = total_caps if total_caps is not None else (num_groups + 1)
        self.opt_guard_count = opt_guard_count
        self.max_span = max_span

    def _add_thread(
        self,
        out_list: list[tuple[int, list[int | None], list[int | None] | None]],
        start_pc: int,
        start_caps: list[int | None],
        start_marks: list[int | None] | None,
        text: str,
        idx: int,
        visited: list[int],
        gen: int,
        budget: _Budget,
    ) -> None:
        # 使用显式迭代 DFS 栈展开 epsilon 闭包，按 priority-first 顺序入队且同一位置每个 pc 至多探索一次
        stack: list[tuple[int, list[int | None], list[int | None] | None]] = [(start_pc, start_caps, start_marks)]
        prog = self.prog
        while stack:
            pc, caps, marks = stack.pop()
            if visited[pc] == gen:
                continue
            visited[pc] = gen
            budget.tick()
            inst = prog[pc]
            op = inst[0]
            if op == OP_JMP:
                stack.append((inst[1], caps, marks))
            elif op == OP_SPLIT:
                # 先压 out2 再压 out1，保证 out1 先出栈保持最左优先/贪婪或惰性语义
                stack.append((inst[2], caps, marks))
                stack.append((inst[1], caps, marks))
            elif op == OP_SAVE:
                next_caps = caps.copy()
                next_caps[inst[1]] = idx
                stack.append((pc + 1, next_caps, marks))
            elif op == OP_RESET_CAPS:
                next_caps = caps.copy()
                for s in inst[1]:
                    if s + 1 < len(next_caps):
                        next_caps[s] = None
                        next_caps[s + 1] = None
                stack.append((pc + 1, next_caps, marks))
            elif op == OP_OPT_START:
                next_marks = marks.copy() if marks is not None else [None] * self.opt_guard_count
                next_marks[inst[1]] = idx
                stack.append((pc + 1, caps, next_marks))
            elif op == OP_OPT_END:
                if marks is not None and marks[inst[1]] == idx:
                    continue
                stack.append((pc + 1, caps, marks))
            elif op == OP_ANCHOR:
                if _anchor_matches(inst[1], text, idx):
                    stack.append((pc + 1, caps, marks))
            elif op == OP_LOOKAHEAD:
                sub_compiled: CompiledPikeRegex = inst[1]
                positive: bool = inst[2]
                sub_match = sub_compiled._run_anchored(text, idx, budget)
                matched = sub_match is not None
                if matched == positive:
                    next_caps = caps
                    if positive and sub_match is not None:
                        next_caps = caps.copy()
                        for gi in range(2, len(next_caps)):
                            if gi < len(sub_match._caps) and sub_match._caps[gi] is not None:
                                next_caps[gi] = sub_match._caps[gi]
                    stack.append((pc + 1, next_caps, marks))
            else:
                out_list.append((pc, caps, marks))

    def _run_anchored(self, text: str, start_pos: int, budget: _Budget) -> Optional[RegexMatch]:
        prog = self.prog
        prog_len = len(prog)
        visited = [-1] * prog_len
        gen = 1
        clist: list[tuple[int, list[int | None], list[int | None] | None]] = []
        init_caps: list[int | None] = [None] * (self.total_caps * 2)
        init_marks: list[int | None] | None = ([None] * self.opt_guard_count) if self.opt_guard_count else None
        self._add_thread(clist, 0, init_caps, init_marks, text, start_pos, visited, gen, budget)

        best_caps: Optional[list[int | None]] = None
        n = len(text)
        max_end = n if self.max_span is None else min(n, start_pos + self.max_span)
        for idx in range(start_pos, max_end + 1):
            budget.check_clock()
            if not clist:
                break
            ch = text[idx] if idx < max_end else ""
            gen += 1
            nlist: list[tuple[int, list[int | None], list[int | None] | None]] = []
            for pc, caps, marks in clist:
                budget.tick()
                inst = prog[pc]
                op = inst[0]
                if op == OP_MATCH:
                    best_caps = caps
                    break
                if idx < max_end and _char_matches_inst(inst, ch):
                    self._add_thread(nlist, pc + 1, caps, marks, text, idx + 1, visited, gen, budget)
            clist = nlist

        if best_caps is None:
            return None
        return RegexMatch(text, best_caps, self.num_groups)

    def run_search(
        self,
        text: str,
        pos: int = 0,
        *,
        deadline: Optional[float] = None,
        max_steps: Optional[int] = MAX_PIKE_VM_STEPS,
        clock: Optional[Callable[[], float]] = None,
    ) -> tuple[Optional[RegexMatch], int]:
        budget = _Budget(max_steps=max_steps, deadline=deadline, clock=clock)
        prog = self.prog
        prog_len = len(prog)
        visited = [-1] * prog_len
        gen = 0
        n = len(text)
        start = max(0, min(pos, n))
        clist: list[tuple[int, list[int | None], list[int | None] | None]] = []
        best_caps: Optional[list[int | None]] = None
        empty_caps: list[int | None] = [None] * (self.total_caps * 2)
        empty_marks: list[int | None] | None = ([None] * self.opt_guard_count) if self.opt_guard_count else None

        for idx in range(start, n + 1):
            budget.check_clock()
            gen += 1
            # 尚未命中前，允许在当前位置后排派生新起始线程（确保更早起点的匹配优先）
            if best_caps is None:
                self._add_thread(clist, 0, empty_caps, empty_marks, text, idx, visited, gen, budget)
            if not clist:
                if best_caps is not None:
                    break
                continue
            ch = text[idx] if idx < n else ""
            gen += 1
            nlist: list[tuple[int, list[int | None], list[int | None] | None]] = []
            for pc, caps, marks in clist:
                budget.tick()
                inst = prog[pc]
                op = inst[0]
                if op == OP_MATCH:
                    best_caps = caps
                    break
                if idx < n and _char_matches_inst(inst, ch):
                    self._add_thread(nlist, pc + 1, caps, marks, text, idx + 1, visited, gen, budget)
            clist = nlist

        if best_caps is None:
            return None, budget.steps
        return RegexMatch(text, best_caps, self.num_groups), budget.steps

    def search(
        self,
        text: str,
        pos: int = 0,
        *,
        deadline: Optional[float] = None,
        max_steps: Optional[int] = MAX_PIKE_VM_STEPS,
        clock: Optional[Callable[[], float]] = None,
    ) -> Optional[RegexMatch]:
        match, _ = self.run_search(
            text,
            pos,
            deadline=deadline,
            max_steps=max_steps,
            clock=clock,
        )
        return match


def compile_pike_regex(pattern_str: str) -> tuple[CompiledPikeRegex, bool]:
    """把 JS `/pattern/flags` 或裸正则串编译为线性时间 PikeVM 正则对象。"""
    raw = str(pattern_str or "")
    if not raw.strip() or len(raw) > MAX_PIKE_PATTERN_CHARS:
        raise RegexCompileError("正则表达式为空或过长")
    pattern, flags_s, is_global = split_js_regex(raw)
    if not pattern:
        raise RegexCompileError("正则表达式不能为空")
    parser = _Parser(pattern, flags_s)
    ast_root = parser.parse()
    compiled = _compile_ast(ast_root, parser.num_groups, flags_s)
    return compiled, is_global
