/* ══════════════════════════════════════════════════
   小剧场 · SillyTavern 对话预设（中文体检 + 预览）与纯文本正则
   - 展示侧正则只在渲染时执行，绝不修改消息原文、复制、TTS 朗读与导出
   ══════════════════════════════════════════════════ */
window.TheaterPreset = (function () {
  const CATEGORY_ORDER = [
    ['enabled', '已开启'],
    ['all', '全部'],
    ['style', '文风与写作'],
    ['persona_rule', '人称与偏好'],
    ['jailbreak', '破甲与CoT'],
    ['format_tag', '格式与标签'],
    ['nsfw', '限制级描写'],
    ['var_init', '变量与分组'],
  ];

  const state = {
    presets: [],
    modelDefaults: {},
    regexRules: [],
    current: null,
    inspection: null,
    preview: null,
    sampleInput: '',
    dirty: false,
    busy: false,
    tab: 'preset',
    filter: 'enabled',
    search: '',
    regexFilter: 'all',
    regexTestOut: {},
    lastRegexSkipNotices: [],
  };

  const MAX_REGEX_PATTERN_CHARS = 4096;
  const MAX_REGEX_TEXT_CHARS = 100000;
  const MAX_REGEX_REPLACEMENTS_PER_RULE = 500;
  const MAX_REGEX_OUTPUT_CHARS = 120000;
  const MAX_REGEX_RULE_TIME_MS = 50;
  const MAX_REGEX_ROUND_TIME_MS = 200;
  const MAX_REGEX_QUANTIFIER_REPEAT = 1000;
  const MAX_REGEX_GROUP_NESTING = 16;
  const MAX_PIKE_INSTRUCTIONS = 4096;
  const MAX_PIKE_QUANTIFIER_REPEAT = 200;
  const MAX_PIKE_LOOKAHEAD_DEPTH = 2;
  const MAX_PIKE_LOOKAHEAD_SPAN = 64;
  const MAX_PIKE_LOOKAHEAD_COUNT = 8;
  const MAX_REGEX_VM_STEPS = 5000000;

  function nowMs() {
    return (typeof performance !== 'undefined' && typeof performance.now === 'function')
      ? performance.now()
      : Date.now();
  }

  let previewTimer = null;
  let previewSeq = 0;

  function esc(s) {
    return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  async function req(url, method = 'GET', body, isForm = false) {
    const opts = { method, headers: {} };
    if (isForm) opts.body = body;
    else if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${res.status}`);
    return data;
  }

  function toast(msg) { (window.showToast || alert)(msg); }
  function currentConv() { return (typeof conversations !== 'undefined' ? conversations : []).find(c => c.id === currentConvId); }
  function currentModel() {
    const sel = document.getElementById('modelSelect');
    return (sel && sel.value) || currentConv()?.model || '';
  }

  function resolvedPresetIdForCurrent() {
    const conv = currentConv();
    const convPid = conv?.preset_id || '';
    if (convPid === '__none__') return '';
    if (convPid) return convPid;
    const model = currentModel();
    return (model && state.modelDefaults[model]) || '';
  }

  /* ══════════════════════════════════════════════════
     展示侧纯文本正则（严格只改页面展示，不碰消息原文）
     ══════════════════════════════════════════════════ */
  function splitJsRegex(patternStr) {
    const raw = String(patternStr || '');
    const m = raw.match(/^\/([\s\S]+)\/([a-zA-Z]*)$/);
    if (m) return { pattern: m[1], flagsRaw: m[2] };
    return { pattern: raw, flagsRaw: 'g' };
  }

  function parseRegexQuantifier(pattern, pos) {
    if (pos >= pattern.length) return null;
    const ch = pattern[pos];
    let info = null;
    if (ch === '+') {
      info = { end: pos + 1, isVar: true, unbounded: true, ge2: true, ge10: true, minZero: false, maxRep: 0 };
    } else if (ch === '*') {
      info = { end: pos + 1, isVar: true, unbounded: true, ge2: true, ge10: true, minZero: true, maxRep: 0 };
    } else if (ch === '?') {
      info = { end: pos + 1, isVar: false, unbounded: false, ge2: false, ge10: false, minZero: true, maxRep: 0 };
    } else if (ch === '{') {
      const m = pattern.slice(pos).match(/^\{\s*(\d+)\s*(?:,\s*(\d*)\s*)?\}/);
      if (!m) return null;
      const low = Number(m[1]);
      const highRaw = m[2];
      const end = pos + m[0].length;
      if (highRaw === undefined) {
        info = { end, isVar: false, unbounded: false, ge2: low >= 2, ge10: low >= 10, minZero: low === 0, maxRep: low };
      } else if (highRaw === '') {
        info = { end, isVar: true, unbounded: true, ge2: true, ge10: true, minZero: low === 0, maxRep: low };
      } else {
        const high = Number(highRaw);
        info = {
          end,
          isVar: high > low,
          unbounded: high > low && high >= 100,
          ge2: high >= 2,
          ge10: high >= 10,
          minZero: low === 0,
          maxRep: Math.max(low, high),
        };
      }
    } else {
      return null;
    }
    if (info.end < pattern.length && pattern[info.end] === '?') {
      info.end += 1;
    }
    return info;
  }

  function checkRegexSafety(patternStr) {
    const raw = String(patternStr || '');
    if (!raw.trim() || raw.length > MAX_REGEX_PATTERN_CHARS) {
      return '正则表达式为空或过长';
    }
    const { pattern, flagsRaw } = splitJsRegex(raw);
    if (!pattern) return '正则表达式不能为空';
    const ignoreCase = flagsRaw.includes('i');

    const newFrame = () => ({
      hasVarQ: false,
      branches: [],
      curKind: null,
      curChar: '',
      branchAtoms: 0,
      lastAtom: null,
      lastWasGroup: false,
      lastGroupHasVar: false,
      lastGroupBranches: null,
      lastQ: false,
      prevUnboundedAtom: null,
    });

    const recordBranchAtom = (frame, kind, ch = '') => {
      frame.branchAtoms += 1;
      if (frame.curKind === null) {
        frame.curKind = kind;
        frame.curChar = (ignoreCase && kind === 'literal') ? ch.toLowerCase() : ch;
      }
    };

    const finalizeBranch = frame => {
      frame.branches.push([frame.curKind, frame.curChar]);
      frame.curKind = null;
      frame.curChar = '';
      frame.branchAtoms = 0;
      frame.lastAtom = null;
      frame.lastWasGroup = false;
      frame.lastGroupHasVar = false;
      frame.lastGroupBranches = null;
      frame.lastQ = false;
      frame.prevUnboundedAtom = null;
    };

    const isBroadAtom = atom => Boolean(atom && (atom[0] === 'dot' || atom[0] === 'shorthand' || atom[0] === 'class'));

    const stack = [newFrame()];
    let quantifierCount = 0;
    let i = 0;
    const n = pattern.length;

    while (i < n) {
      const top = stack[stack.length - 1];
      const ch = pattern[i];

      if (ch === '\\') {
        if (i + 1 >= n) break;
        const nxt = pattern[i + 1];
        if ('123456789'.includes(nxt) || nxt === 'k') {
          return '暂不支持含反向引用的正则，避免指数级回溯';
        }
        let atom;
        let step = 2;
        if ('dDsSwW'.includes(nxt)) {
          atom = ['shorthand', nxt];
          recordBranchAtom(top, 'complex');
        } else if ('bBAZzG'.includes(nxt)) {
          atom = ['anchor', nxt];
          recordBranchAtom(top, 'complex');
        } else if (nxt === 'x' && i + 3 < n && /^[0-9a-fA-F]{2}$/.test(pattern.slice(i + 2, i + 4))) {
          const lit = String.fromCharCode(parseInt(pattern.slice(i + 2, i + 4), 16));
          atom = ['lit', lit];
          recordBranchAtom(top, 'literal', lit);
          step = 4;
        } else if ('nrtfv'.includes(nxt)) {
          const litMap = { n: '\n', r: '\r', t: '\t', f: '\f', v: '\v' };
          atom = ['lit', litMap[nxt]];
          recordBranchAtom(top, 'literal', litMap[nxt]);
        } else if ('pPc'.includes(nxt)) {
          atom = ['shorthand', nxt];
          recordBranchAtom(top, 'complex');
        } else {
          atom = ['lit', nxt];
          recordBranchAtom(top, 'literal', nxt);
        }
        top.lastAtom = atom;
        top.lastWasGroup = false;
        top.lastGroupHasVar = false;
        top.lastGroupBranches = null;
        top.lastQ = false;
        i += step;
        continue;
      }

      if (ch === '[') {
        let j = i + 1;
        if (j < n && pattern[j] === '^') j += 1;
        if (j < n && pattern[j] === ']') j += 1;
        while (j < n) {
          if (pattern[j] === '\\' && j + 1 < n) {
            j += 2;
            continue;
          }
          if (pattern[j] === ']') break;
          j += 1;
        }
        if (j >= n) return '字符类 [ 未闭合';
        const clsBody = pattern.slice(i, j + 1);
        recordBranchAtom(top, 'complex');
        top.lastAtom = ['class', clsBody];
        top.lastWasGroup = false;
        top.lastGroupHasVar = false;
        top.lastGroupBranches = null;
        top.lastQ = false;
        i = j + 1;
        continue;
      }

      if (ch === '(') {
        if (stack.length >= MAX_REGEX_GROUP_NESTING) {
          return `正则分组嵌套过深（最多 ${MAX_REGEX_GROUP_NESTING} 层）`;
        }
        recordBranchAtom(top, 'complex');
        stack.push(newFrame());
        if (i + 1 < n && pattern[i + 1] === '?') {
          const p4 = pattern.slice(i, i + 4);
          const p3 = pattern.slice(i, i + 3);
          if (p4 === '(?<=' || p4 === '(?<!') {
            return '暂不支持后行断言（lookbehind），线性时间正则引擎未开启此类语法';
          } else if (p3 === '(?:' || p3 === '(?=' || p3 === '(?!') {
            i += 3;
          } else if (p3 === '(?P' && pattern[i + 3] === '<') {
            const gt = pattern.indexOf('>', i + 4);
            i = gt !== -1 ? gt + 1 : i + 2;
          } else if (pattern[i + 2] === '<') {
            const gt = pattern.indexOf('>', i + 3);
            i = gt !== -1 ? gt + 1 : i + 2;
          } else {
            i += 2;
          }
        } else {
          i += 1;
        }
        continue;
      }

      if (ch === ')') {
        if (stack.length <= 1) return '存在未配对的右括号 )';
        const closed = stack.pop();
        finalizeBranch(closed);
        const parent = stack[stack.length - 1];
        if (
          parent.branchAtoms === 1 &&
          closed.branches.length === 1 &&
          closed.branches[0][0] === 'literal'
        ) {
          parent.curKind = closed.branches[0][0];
          parent.curChar = closed.branches[0][1];
        }
        if (closed.hasVarQ) parent.hasVarQ = true;
        parent.lastAtom = ['group', '()'];
        parent.lastWasGroup = true;
        parent.lastGroupHasVar = closed.hasVarQ;
        parent.lastGroupBranches = closed.branches;
        parent.lastQ = false;
        i += 1;
        continue;
      }

      if (ch === '|') {
        finalizeBranch(top);
        i += 1;
        continue;
      }

      const qInfo = parseRegexQuantifier(pattern, i);
      if (qInfo) {
        quantifierCount += 1;
        if (quantifierCount > MAX_REGEX_QUANTIFIER_REPEAT) {
          return `正则量词数量过多（不超过 ${MAX_REGEX_QUANTIFIER_REPEAT} 个）`;
        }
        if (qInfo.maxRep > MAX_REGEX_QUANTIFIER_REPEAT) {
          return `正则重复次数上限过大（单次不超过 ${MAX_REGEX_QUANTIFIER_REPEAT}）`;
        }
        if (top.lastQ) {
          return '暂不支持连续嵌套量词，避免正则回溯卡死';
        }
        if (!top.lastAtom) {
          return '量词缺少前置匹配项';
        }
        if (qInfo.minZero && top.branchAtoms === 1) {
          top.curKind = 'complex';
          top.curChar = '';
        }
        if (qInfo.isVar) top.hasVarQ = true;

        if (top.lastWasGroup) {
          if (top.lastGroupHasVar && qInfo.ge2) {
            return '暂不支持分组嵌套可变重复（如 (a+)+），避免指数级回溯';
          }
          const branches = top.lastGroupBranches || [];
          if (branches.length >= 2 && (qInfo.isVar || qInfo.ge10)) {
            const seen = new Set();
            for (const [bKind, bChar] of branches) {
              if (bKind !== 'literal' || !bChar || seen.has(bChar)) {
                return '暂不支持含可重叠分支重复的正则，避免回溯卡顿';
              }
              seen.add(bChar);
            }
          }
        }

        if (qInfo.unbounded) {
          const curAtom = top.lastAtom;
          if (
            isBroadAtom(curAtom) &&
            top.prevUnboundedAtom &&
            top.prevUnboundedAtom[0] === curAtom[0] &&
            top.prevUnboundedAtom[1] === curAtom[1]
          ) {
            return '暂不支持相邻同类通配无限重复（如 .*.*），避免回溯卡顿';
          }
          top.prevUnboundedAtom = curAtom;
        } else {
          top.prevUnboundedAtom = null;
        }

        top.lastQ = true;
        i = qInfo.end;
        continue;
      }

      let atom;
      if (ch === '.') {
        atom = ['dot', '.'];
        recordBranchAtom(top, 'complex');
      } else if (ch === '^' || ch === '$') {
        atom = ['anchor', ch];
        recordBranchAtom(top, 'complex');
      } else {
        atom = ['lit', ch];
        recordBranchAtom(top, 'literal', ch);
      }
      if (!top.lastQ) {
        top.prevUnboundedAtom = null;
      }
      top.lastAtom = atom;
      top.lastWasGroup = false;
      top.lastGroupHasVar = false;
      top.lastGroupBranches = null;
      top.lastQ = false;
      i += 1;
    }

    try {
      compilePikeRegex(raw);
    } catch (err) {
      return (err && err.message) ? err.message : '正则表达式语法无法在安全引擎中编译';
    }

    return null;
  }

  function RegexBudgetError(reason) {
    this.name = 'RegexBudgetError';
    this.reason = reason;
    this.message = reason;
  }

  function splitJsRegexFull(patternStr) {
    const raw = String(patternStr || '');
    if (raw.length >= 3 && raw[0] === '/') {
      const lastSlash = raw.lastIndexOf('/');
      if (lastSlash > 0) {
        const flagsRaw = raw.slice(lastSlash + 1);
        if (/^[a-zA-Z]*$/.test(flagsRaw)) {
          return { pattern: raw.slice(1, lastSlash), flagsRaw, isGlobal: flagsRaw.includes('g') };
        }
      }
    }
    return { pattern: raw, flagsRaw: 'g', isGlobal: true };
  }

  function isPikeWordChar(ch) {
    if (!ch) return false;
    const o = ch.codePointAt(0);
    return (o >= 48 && o <= 57) || (o >= 65 && o <= 90) || (o >= 97 && o <= 122) || o === 95;
  }

  function isPikeSpaceChar(ch) {
    return ch === ' ' || ch === '\t' || ch === '\n' || ch === '\r' || ch === '\f' || ch === '\v' ||
      ch === '\xa0' || ch === '\u3000' || ch === '\ufeff' || /\s/.test(ch);
  }

  function matchPikeShorthand(kind, ch) {
    if (!ch) return false;
    const o = ch.codePointAt(0);
    if (kind === 'd') return o >= 48 && o <= 57;
    if (kind === 'D') return !(o >= 48 && o <= 57);
    if (kind === 'w') return isPikeWordChar(ch);
    if (kind === 'W') return !isPikeWordChar(ch);
    if (kind === 's') return isPikeSpaceChar(ch);
    if (kind === 'S') return !isPikeSpaceChar(ch);
    return false;
  }

  function matchPikeCharClass(cls, ch, ignoreCase) {
    const cands = ignoreCase ? [ch, ch.toLowerCase(), ch.toUpperCase()] : [ch];
    let hit = false;
    for (const c of cands) {
      if (cls.singles.has(c)) {
        hit = true;
        break;
      }
      const o = c.codePointAt(0);
      for (let r = 0; r < cls.ranges.length; r += 1) {
        if (o >= cls.ranges[r][0] && o <= cls.ranges[r][1]) {
          hit = true;
          break;
        }
      }
      if (hit) break;
    }
    if (!hit && cls.shorthands.length) {
      for (let s = 0; s < cls.shorthands.length; s += 1) {
        if (matchPikeShorthand(cls.shorthands[s], ch)) {
          hit = true;
          break;
        }
      }
    }
    return cls.negated ? !hit : hit;
  }

  function astMaxSpan(node) {
    if (!node) return 0;
    if (node.type === 'empty' || node.type === 'anchor' || node.type === 'lookahead') return 0;
    if (node.type === 'lit' || node.type === 'dot' || node.type === 'class') return 1;
    if (node.type === 'group') return astMaxSpan(node.body);
    if (node.type === 'seq') {
      let total = 0;
      for (const item of node.items) {
        const sub = astMaxSpan(item);
        if (sub === null) return null;
        total += sub;
      }
      return total;
    }
    if (node.type === 'alt') {
      let best = 0;
      for (const branch of node.branches) {
        const sub = astMaxSpan(branch);
        if (sub === null) return null;
        if (sub > best) best = sub;
      }
      return best;
    }
    if (node.type === 'repeat') {
      if (node.maxRep === null) return null;
      const sub = astMaxSpan(node.body);
      if (sub === null) return null;
      return node.maxRep * sub;
    }
    return null;
  }

  function collectCaptureGroups(node, capOffset = 0) {
    const found = new Set();
    const walk = cur => {
      if (!cur) return;
      if (cur.type === 'group') {
        if (cur.capIdx !== null) found.add(cur.capIdx + capOffset);
        walk(cur.body);
      } else if (cur.type === 'seq') {
        for (const it of cur.items) walk(it);
      } else if (cur.type === 'alt') {
        for (const br of cur.branches) walk(br);
      } else if (cur.type === 'repeat') {
        walk(cur.body);
      } else if (cur.type === 'lookahead' && cur.positive && Array.isArray(cur.capIndices)) {
        for (const ci of cur.capIndices) found.add(ci);
      }
    };
    walk(node);
    return Array.from(found).sort((a, b) => a - b);
  }

  function anchorMatchesPike(kind, text, idx) {
    const n = text.length;
    if (kind === 'bos') return idx === 0;
    if (kind === 'eos') return idx === n;
    if (kind === 'bol_m') return idx === 0 || text[idx - 1] === '\n';
    if (kind === 'eol_m') return idx === n || text[idx] === '\n';
    const prevWord = idx > 0 && isPikeWordChar(text[idx - 1]);
    const curWord = idx < n && isPikeWordChar(text[idx]);
    const isBoundary = prevWord !== curWord;
    return kind === 'word_b' ? isBoundary : !isBoundary;
  }

  function compilePikeRegex(patternStr) {
    const raw = String(patternStr || '');
    if (!raw.trim() || raw.length > MAX_REGEX_PATTERN_CHARS) {
      throw new Error('正则表达式为空或过长');
    }
    const { pattern, flagsRaw, isGlobal } = splitJsRegexFull(raw);
    if (!pattern) throw new Error('正则表达式不能为空');
    const isUnicode = flagsRaw.includes('u');
    const lookaheadCounter = { count: 0 };

    const compileSub = (pat, lookaheadDepth) => {
      let pos = 0;
      let numGroups = 0;
      const n = pat.length;
      const hexRe = /^[0-9a-fA-F]+$/;

      const readLitUnit = () => {
        if (isUnicode) {
          const cp = pat.codePointAt(pos);
          const w = cp > 0xffff ? 2 : 1;
          const unit = pat.slice(pos, pos + w);
          pos += w;
          return unit;
        }
        return pat[pos++];
      };

      const decodeEscape = ch => {
        const map = { n: '\n', r: '\r', t: '\t', f: '\f', v: '\v', '0': '\0' };
        if (map[ch] !== undefined) return map[ch];
        if (ch === 'x' && pos + 2 <= n && hexRe.test(pat.slice(pos, pos + 2))) {
          const val = parseInt(pat.slice(pos, pos + 2), 16);
          pos += 2;
          return String.fromCharCode(val);
        }
        if (ch === 'u') {
          if (pos < n && pat[pos] === '{') {
            const end = pat.indexOf('}', pos + 1);
            if (end !== -1) {
              const hx = pat.slice(pos + 1, end);
              if (hx && hexRe.test(hx)) {
                const cp = parseInt(hx, 16);
                if (cp <= 0x10ffff) {
                  pos = end + 1;
                  return String.fromCodePoint(cp);
                }
              }
            }
          } else if (pos + 4 <= n && hexRe.test(pat.slice(pos, pos + 4))) {
            const val = parseInt(pat.slice(pos, pos + 4), 16);
            pos += 4;
            if (
              isUnicode &&
              val >= 0xd800 &&
              val <= 0xdbff &&
              pos + 6 <= n &&
              pat.slice(pos, pos + 2) === '\\u' &&
              hexRe.test(pat.slice(pos + 2, pos + 6))
            ) {
              const lo = parseInt(pat.slice(pos + 2, pos + 6), 16);
              if (lo >= 0xdc00 && lo <= 0xdfff) {
                pos += 6;
                return String.fromCodePoint(0x10000 + ((val - 0xd800) << 10) + (lo - 0xdc00));
              }
            }
            return String.fromCharCode(val);
          }
        }
        if (ch === 'p' || ch === 'P' || ch === 'c') {
          throw new Error(`线性时间正则引擎暂不支持 \\${ch} 转义`);
        }
        return ch;
      };

      const parseQuantifierAt = idx => {
        if (idx >= n) return null;
        const ch = pat[idx];
        let minRep = 0;
        let maxRep = null;
        let end = idx;
        if (ch === '*') {
          end = idx + 1;
          minRep = 0;
          maxRep = null;
        } else if (ch === '+') {
          end = idx + 1;
          minRep = 1;
          maxRep = null;
        } else if (ch === '?') {
          end = idx + 1;
          minRep = 0;
          maxRep = 1;
        } else if (ch === '{') {
          const m = pat.slice(idx).match(/^\{\s*(\d+)\s*(?:,\s*(\d*)\s*)?\}/);
          if (!m) return null;
          minRep = Number(m[1]);
          if (m[2] === undefined) maxRep = minRep;
          else if (m[2] === '') maxRep = null;
          else maxRep = Number(m[2]);
          end = idx + m[0].length;
          if (minRep > MAX_PIKE_QUANTIFIER_REPEAT || (maxRep !== null && maxRep > MAX_PIKE_QUANTIFIER_REPEAT)) {
            throw new Error(`正则重复次数上限过大（单次不超过 ${MAX_PIKE_QUANTIFIER_REPEAT}）`);
          }
          if (maxRep !== null && maxRep < minRep) {
            throw new Error('正则量词区间无效（上限小于下限）');
          }
        } else {
          return null;
        }
        let greedy = true;
        if (end < n && pat[end] === '?') {
          greedy = false;
          end += 1;
        }
        return { end, minRep, maxRep, greedy };
      };

      const parseClassItem = () => {
        if (pat[pos] === '\\') {
          pos += 1;
          if (pos >= n) throw new Error('字符类中的反斜杠转义未结束');
          const nxt = pat[pos++];
          if ('dDwWsS'.includes(nxt)) return { kind: 'shorthand', val: nxt };
          if (nxt === 'b') return { kind: 'lit', val: '\b' };
          return { kind: 'lit', val: decodeEscape(nxt) };
        }
        return { kind: 'lit', val: readLitUnit() };
      };

      const parseCharClass = () => {
        pos += 1;
        let negated = false;
        if (pos < n && pat[pos] === '^') {
          negated = true;
          pos += 1;
        }
        const singles = new Set();
        const ranges = [];
        const shorthands = [];
        let first = true;
        while (pos < n) {
          if (pat[pos] === ']' && !first) {
            pos += 1;
            return { type: 'class', negated, singles, ranges, shorthands };
          }
          first = false;
          const item = parseClassItem();
          if (item.kind === 'lit' && pos + 1 < n && pat[pos] === '-' && pat[pos + 1] !== ']') {
            pos += 1;
            const endItem = parseClassItem();
            if (endItem.kind !== 'lit') throw new Error('字符类范围端点不能为简写字符类');
            const lo = item.val.codePointAt(0);
            const hi = endItem.val.codePointAt(0);
            if (lo > hi) throw new Error('字符类范围起始码点大于结束码点');
            ranges.push([lo, hi]);
          } else if (item.kind === 'shorthand') {
            shorthands.push(item.val);
          } else {
            singles.add(item.val);
          }
        }
        throw new Error('字符类 [ 未闭合');
      };

      const parseGroup = () => {
        pos += 1;
        if (pos < n && pat[pos] === '?') {
          pos += 1;
          if (pat.slice(pos, pos + 2) === '<=' || pat.slice(pos, pos + 2) === '<!') {
            throw new Error('暂不支持后行断言（lookbehind），线性时间正则引擎未开启此类语法');
          }
          if (pat[pos] === ':') {
            pos += 1;
            const body = parseAlt();
            if (pat[pos] !== ')') throw new Error('分组括号 ( 未闭合');
            pos += 1;
            return { type: 'group', body, capIdx: null };
          }
          if (pat[pos] === '=' || pat[pos] === '!') {
            const positive = pat[pos] === '=';
            pos += 1;
            if (lookaheadDepth >= MAX_PIKE_LOOKAHEAD_DEPTH) {
              throw new Error(`前瞻断言嵌套过深（最多 ${MAX_PIKE_LOOKAHEAD_DEPTH} 层）`);
            }
            lookaheadCounter.count += 1;
            if (lookaheadCounter.count > MAX_PIKE_LOOKAHEAD_COUNT) {
              throw new Error(`前瞻断言数量过多（最多 ${MAX_PIKE_LOOKAHEAD_COUNT} 个）`);
            }
            const subStart = pos;
            const subRes = compileSubLookahead(pat.slice(subStart), lookaheadDepth + 1, numGroups);
            pos = subStart + subRes.consumed + 1;
            const capIndices = [];
            for (let g = 1; g <= subRes.numGroups; g += 1) capIndices.push(numGroups + g);
            numGroups += subRes.numGroups;
            return { type: 'lookahead', compiled: subRes.compiled, positive, capIndices };
          }
          if (pat.slice(pos, pos + 2) === 'P<' || pat[pos] === '<') {
            const startOff = pat.slice(pos, pos + 2) === 'P<' ? 2 : 1;
            const gt = pat.indexOf('>', pos + startOff);
            if (gt === -1) throw new Error('命名分组语法未闭合');
            pos = gt + 1;
            numGroups += 1;
            const capIdx = numGroups;
            const body = parseAlt();
            if (pat[pos] !== ')') throw new Error('分组括号 ( 未闭合');
            pos += 1;
            return { type: 'group', body, capIdx };
          }
          throw new Error('存在暂不支持的分组前缀 (?...)');
        }
        numGroups += 1;
        const capIdx = numGroups;
        const body = parseAlt();
        if (pat[pos] !== ')') throw new Error('分组括号 ( 未闭合');
        pos += 1;
        return { type: 'group', body, capIdx };
      };

      const parseAtom = () => {
        const ch = pat[pos];
        if (ch === '*' || ch === '+' || ch === '?') {
          throw new Error('量词缺少前置匹配项');
        }
        if (ch === '(') return parseGroup();
        if (ch === '[') return parseCharClass();
        if (ch === '\\') {
          pos += 1;
          if (pos >= n) throw new Error('正则表达式以孤立的反斜杠结尾');
          const nxt = pat[pos++];
          if ('123456789'.includes(nxt) || nxt === 'k') {
            throw new Error('暂不支持含反向引用的正则，避免指数级回溯');
          }
          if ('dDwWsS'.includes(nxt)) {
            return { type: 'class', negated: false, singles: new Set(), ranges: [], shorthands: [nxt] };
          }
          if (nxt === 'b') return { type: 'anchor', kind: 'word_b' };
          if (nxt === 'B') return { type: 'anchor', kind: 'non_word_b' };
          if (nxt === 'A') return { type: 'anchor', kind: 'bos' };
          if (nxt === 'Z' || nxt === 'z') return { type: 'anchor', kind: 'eos' };
          return { type: 'lit', ch: decodeEscape(nxt) };
        }
        if (ch === '.') {
          pos += 1;
          return { type: 'dot', dotall: flagsRaw.includes('s') };
        }
        if (ch === '^') {
          pos += 1;
          return { type: 'anchor', kind: flagsRaw.includes('m') ? 'bol_m' : 'bos' };
        }
        if (ch === '$') {
          pos += 1;
          return { type: 'anchor', kind: flagsRaw.includes('m') ? 'eol_m' : 'eos' };
        }
        return { type: 'lit', ch: readLitUnit() };
      };

      const parseSeq = () => {
        const items = [];
        while (pos < n) {
          const ch = pat[pos];
          if (ch === ')' || ch === '|') break;
          let atom = parseAtom();
          const q = parseQuantifierAt(pos);
          if (q) {
            if (atom.type === 'anchor') throw new Error('锚点后不支持附加量词');
            pos = q.end;
            if (parseQuantifierAt(pos)) throw new Error('暂不支持连续嵌套量词，避免正则回溯卡死');
            atom = { type: 'repeat', body: atom, minRep: q.minRep, maxRep: q.maxRep, greedy: q.greedy };
          }
          items.push(atom);
        }
        if (!items.length) return { type: 'empty' };
        return items.length === 1 ? items[0] : { type: 'seq', items };
      };

      const parseAlt = () => {
        const branches = [parseSeq()];
        while (pos < n && pat[pos] === '|') {
          pos += 1;
          branches.push(parseSeq());
        }
        return branches.length === 1 ? branches[0] : { type: 'alt', branches };
      };

      const astRoot = parseAlt();
      return { astRoot, numGroups, consumed: pos };
    };

    const buildProgram = (astRoot, numGroups, capOffset, totalCaps, maxSpan = null) => {
      const prog = [];
      const ignoreCase = flagsRaw.includes('i');
      let optGuardCount = 0;
      const emit = inst => {
        if (prog.length >= MAX_PIKE_INSTRUCTIONS) {
          throw new Error(`正则编译状态数过多（超过 ${MAX_PIKE_INSTRUCTIONS} 条指令）`);
        }
        prog.push(inst);
        return prog.length - 1;
      };
      const compileNode = node => {
        if (node.type === 'empty') return;
        if (node.type === 'lit') { emit({ op: 'char', ch: node.ch, ignoreCase }); return; }
        if (node.type === 'dot') { emit({ op: 'dot', dotall: node.dotall }); return; }
        if (node.type === 'class') { emit({ op: 'class', cls: node, ignoreCase }); return; }
        if (node.type === 'anchor') { emit({ op: 'anchor', kind: node.kind }); return; }
        if (node.type === 'lookahead') { emit({ op: 'lookahead', compiled: node.compiled, positive: node.positive }); return; }
        if (node.type === 'seq') { for (const it of node.items) compileNode(it); return; }
        if (node.type === 'group') {
          if (node.capIdx !== null) {
            const slotIdx = node.capIdx + capOffset;
            emit({ op: 'save', slot: slotIdx * 2 });
            compileNode(node.body);
            emit({ op: 'save', slot: slotIdx * 2 + 1 });
          } else {
            compileNode(node.body);
          }
          return;
        }
        if (node.type === 'alt') {
          const jmps = [];
          for (let bi = 0; bi < node.branches.length; bi += 1) {
            if (bi < node.branches.length - 1) {
              const sp = emit({ op: 'split', out1: -1, out2: -1 });
              prog[sp].out1 = prog.length;
              compileNode(node.branches[bi]);
              jmps.push(emit({ op: 'jmp', target: -1 }));
              prog[sp].out2 = prog.length;
            } else {
              compileNode(node.branches[bi]);
            }
          }
          const end = prog.length;
          for (const j of jmps) prog[j].target = end;
          return;
        }
        if (node.type === 'repeat') {
          const innerCaps = collectCaptureGroups(node.body, capOffset);
          const resetSlots = innerCaps.map(c => c * 2);
          for (let r = 0; r < node.minRep; r += 1) {
            if (r > 0 && resetSlots.length) emit({ op: 'reset_caps', slots: resetSlots });
            compileNode(node.body);
          }
          if (node.maxRep === null) {
            const sp = emit({ op: 'split', out1: -1, out2: -1 });
            const bStart = prog.length;
            if (resetSlots.length) emit({ op: 'reset_caps', slots: resetSlots });
            compileNode(node.body);
            emit({ op: 'jmp', target: sp });
            const after = prog.length;
            prog[sp].out1 = node.greedy ? bStart : after;
            prog[sp].out2 = node.greedy ? after : bStart;
          } else {
            const optCount = node.maxRep - node.minRep;
            for (let o = 0; o < optCount; o += 1) {
              const sp = emit({ op: 'split', out1: -1, out2: -1 });
              const bStart = prog.length;
              const guardSlot = optGuardCount;
              optGuardCount += 1;
              emit({ op: 'opt_start', slot: guardSlot });
              if (resetSlots.length) emit({ op: 'reset_caps', slots: resetSlots });
              compileNode(node.body);
              emit({ op: 'opt_end', slot: guardSlot });
              const after = prog.length;
              prog[sp].out1 = node.greedy ? bStart : after;
              prog[sp].out2 = node.greedy ? after : bStart;
            }
          }
        }
      };

      emit({ op: 'save', slot: 0 });
      compileNode(astRoot);
      emit({ op: 'save', slot: 1 });
      emit({ op: 'match' });

      const charMatchesInst = (inst, ch) => {
        if (inst.op === 'char') {
          if (inst.ignoreCase) return ch === inst.ch || ch.toLowerCase() === inst.ch.toLowerCase();
          return ch === inst.ch;
        }
        if (inst.op === 'dot') return inst.dotall ? true : (ch !== '\n' && ch !== '\r');
        if (inst.op === 'class') return matchPikeCharClass(inst.cls, ch, inst.ignoreCase);
        return false;
      };

      const addThread = (outList, startPc, startCaps, startMarks, text, idx, visited, gen, budget) => {
        const stack = [[startPc, startCaps, startMarks]];
        while (stack.length > 0) {
          const [pc, caps, marks] = stack.pop();
          if (visited[pc] === gen) continue;
          visited[pc] = gen;
          budget.tick();
          const inst = prog[pc];
          if (inst.op === 'jmp') {
            stack.push([inst.target, caps, marks]);
          } else if (inst.op === 'split') {
            stack.push([inst.out2, caps, marks]);
            stack.push([inst.out1, caps, marks]);
          } else if (inst.op === 'save') {
            const nextCaps = caps.slice();
            nextCaps[inst.slot] = idx;
            stack.push([pc + 1, nextCaps, marks]);
          } else if (inst.op === 'reset_caps') {
            const nextCaps = caps.slice();
            for (let si = 0; si < inst.slots.length; si += 1) {
              const slot = inst.slots[si];
              if (slot + 1 < nextCaps.length) {
                nextCaps[slot] = null;
                nextCaps[slot + 1] = null;
              }
            }
            stack.push([pc + 1, nextCaps, marks]);
          } else if (inst.op === 'opt_start') {
            const nextMarks = marks ? marks.slice() : new Array(optGuardCount).fill(null);
            nextMarks[inst.slot] = idx;
            stack.push([pc + 1, caps, nextMarks]);
          } else if (inst.op === 'opt_end') {
            if (marks && marks[inst.slot] === idx) continue;
            stack.push([pc + 1, caps, marks]);
          } else if (inst.op === 'anchor') {
            if (anchorMatchesPike(inst.kind, text, idx)) {
              stack.push([pc + 1, caps, marks]);
            }
          } else if (inst.op === 'lookahead') {
            const subCaps = inst.compiled.runAnchored(text, idx, budget);
            const matched = subCaps !== null;
            if (matched === inst.positive) {
              let nextCaps = caps;
              if (inst.positive && subCaps) {
                nextCaps = caps.slice();
                for (let gi = 2; gi < nextCaps.length; gi += 1) {
                  if (gi < subCaps.length && subCaps[gi] !== null) nextCaps[gi] = subCaps[gi];
                }
              }
              stack.push([pc + 1, nextCaps, marks]);
            }
          } else {
            outList.push([pc, caps, marks]);
          }
        }
      };

      const stepWidthAt = (text, idx, tn) => {
        if (idx >= tn || !isUnicode) return 1;
        return (text.codePointAt(idx) || 0) > 0xffff ? 2 : 1;
      };

      const runAnchored = (text, startPos, budget) => {
        const visited = new Array(prog.length).fill(-1);
        let gen = 1;
        let clist = [];
        const initCaps = new Array(totalCaps * 2).fill(null);
        const initMarks = optGuardCount > 0 ? new Array(optGuardCount).fill(null) : null;
        addThread(clist, 0, initCaps, initMarks, text, startPos, visited, gen, budget);
        let bestCaps = null;
        const tn = text.length;
        let idx = startPos;
        let cpSteps = 0;
        const cpLimit = maxSpan === null ? tn + 1 : maxSpan;
        while (idx <= tn && cpSteps <= cpLimit) {
          budget.checkClock();
          if (!clist.length) break;
          const canConsume = idx < tn && cpSteps < cpLimit;
          const w = canConsume ? stepWidthAt(text, idx, tn) : 1;
          const ch = canConsume ? text.slice(idx, idx + w) : '';
          const nextIdx = canConsume ? idx + w : tn + 1;
          gen += 1;
          const nlist = [];
          for (let ti = 0; ti < clist.length; ti += 1) {
            budget.tick();
            const [pc, caps, marks] = clist[ti];
            const inst = prog[pc];
            if (inst.op === 'match') {
              bestCaps = caps;
              break;
            }
            if (canConsume && charMatchesInst(inst, ch)) {
              addThread(nlist, pc + 1, caps, marks, text, nextIdx, visited, gen, budget);
            }
          }
          clist = nlist;
          if (!canConsume) break;
          idx = nextIdx;
          cpSteps += 1;
        }
        return bestCaps;
      };

      const toMatchArr = (text, caps) => {
        const arr = [caps[0] !== null && caps[1] !== null ? text.slice(caps[0], caps[1]) : ''];
        for (let g = 1; g <= numGroups; g += 1) {
          const s = caps[g * 2];
          const e = caps[g * 2 + 1];
          arr.push(s !== null && e !== null ? text.slice(s, e) : undefined);
        }
        arr.index = caps[0] ?? 0;
        arr.end = caps[1] ?? arr.index;
        arr.input = text;
        return arr;
      };

      const obj = {
        global: isGlobal,
        unicode: isUnicode,
        lastIndex: 0,
        runAnchored,
        runSearch(text, pos = 0, opts = {}) {
          const clockFn = typeof opts.clock === 'function' ? opts.clock : nowMs;
          const hasCustomClock = typeof opts.clock === 'function';
          const deadline = opts.deadline !== undefined ? opts.deadline : null;
          const maxSteps = opts.maxSteps !== undefined ? opts.maxSteps : MAX_REGEX_VM_STEPS;
          const budget = {
            steps: 0,
            checkClock() {
              if (deadline !== null && clockFn() > deadline) {
                throw new RegexBudgetError('单条正则执行超时，已自动跳过');
              }
            },
            tick() {
              this.steps += 1;
              if (maxSteps !== null && this.steps > maxSteps) {
                throw new RegexBudgetError(`正则匹配步数超过上限（${maxSteps} 步），已自动跳过`);
              }
              if (deadline !== null && (hasCustomClock || (this.steps & 15) === 0)) {
                if (clockFn() > deadline) {
                  throw new RegexBudgetError('单条正则执行超时，已自动跳过');
                }
              }
            },
          };

          const tn = text.length;
          const start = Math.max(0, Math.min(pos, tn));
          const visited = new Array(prog.length).fill(-1);
          const emptyCaps = new Array(totalCaps * 2).fill(null);
          const emptyMarks = optGuardCount > 0 ? new Array(optGuardCount).fill(null) : null;
          let gen = 0;
          let clist = [];
          let bestCaps = null;

          let idx = start;
          while (idx <= tn) {
            budget.checkClock();
            gen += 1;
            if (bestCaps === null) {
              addThread(clist, 0, emptyCaps, emptyMarks, text, idx, visited, gen, budget);
            }
            const stepW = idx < tn ? stepWidthAt(text, idx, tn) : 1;
            if (!clist.length) {
              if (bestCaps !== null || idx >= tn) break;
              idx += stepW;
              continue;
            }
            const ch = idx < tn ? text.slice(idx, idx + stepW) : '';
            const nextIdx = idx < tn ? idx + stepW : tn + 1;
            gen += 1;
            const nlist = [];
            for (let ti = 0; ti < clist.length; ti += 1) {
              budget.tick();
              const [pc, caps, marks] = clist[ti];
              const inst = prog[pc];
              if (inst.op === 'match') {
                bestCaps = caps;
                break;
              }
              if (idx < tn && charMatchesInst(inst, ch)) {
                addThread(nlist, pc + 1, caps, marks, text, nextIdx, visited, gen, budget);
              }
            }
            clist = nlist;
            if (idx >= tn) break;
            idx = nextIdx;
          }
          if (bestCaps === null) return { match: null, steps: budget.steps };
          return { match: toMatchArr(text, bestCaps), steps: budget.steps };
        },
        exec(text) {
          const sText = String(text ?? '');
          const s = isGlobal ? obj.lastIndex : 0;
          const { match } = obj.runSearch(sText, s);
          if (!match) {
            if (isGlobal) obj.lastIndex = 0;
            return null;
          }
          if (isGlobal) {
            if (match[0].length === 0) {
              const step = stepWidthAt(sText, match.index, sText.length);
              obj.lastIndex = match.index + step;
            } else {
              obj.lastIndex = match.end;
            }
          }
          return match;
        },
      };
      return obj;
    };

    function compileSubLookahead(subPat, lookaheadDepth, capOffset) {
      const parsed = compileSub(subPat, lookaheadDepth);
      if (parsed.consumed >= subPat.length || subPat[parsed.consumed] !== ')') {
        throw new Error('前瞻断言未闭合');
      }
      const maxSpan = astMaxSpan(parsed.astRoot);
      if (maxSpan === null) {
        throw new Error('前瞻断言内暂不支持无上限量词（* / + / {m,}），请使用确定有界长度以保证线性时间');
      }
      if (maxSpan > MAX_PIKE_LOOKAHEAD_SPAN) {
        throw new Error(`前瞻断言最大匹配长度超过上限（${MAX_PIKE_LOOKAHEAD_SPAN} 字符），请缩短前瞻范围`);
      }
      const totalCaps = capOffset + parsed.numGroups + 1;
      const compiled = buildProgram(parsed.astRoot, parsed.numGroups, capOffset, totalCaps, maxSpan);
      return { compiled, numGroups: parsed.numGroups, consumed: parsed.consumed, maxSpan };
    }

    const topParsed = compileSub(pattern, 0);
    if (topParsed.consumed < pattern.length) {
      const badCh = pattern[topParsed.consumed];
      if (badCh === ')') throw new Error('存在未配对的右括号 )');
      throw new Error(`无法解析正则字符：${badCh}`);
    }
    return buildProgram(topParsed.astRoot, topParsed.numGroups, 0, topParsed.numGroups + 1);
  }

  function compileRegex(patternStr) {
    const raw = String(patternStr || '');
    if (!raw || raw.length > MAX_REGEX_PATTERN_CHARS) return null;
    try {
      return compilePikeRegex(raw);
    } catch (_) {
      return null;
    }
  }

  function substituteJsReplacement(matchArr, template, trims, charName, userName) {
    let matched = matchArr[0] || '';
    for (const t of trims) matched = matched.split(t).join('');
    const fullStr = matchArr.input ?? '';
    const offset = matchArr.index ?? 0;
    const totalGroups = matchArr.length - 1;

    const trimmedGroup = idx => {
      let val = matchArr[idx];
      if (val === undefined || val === null) return '';
      for (const t of trims) val = val.split(t).join('');
      return val;
    };

    return template.replace(/\{\{\s*(char|user|match)\s*\}\}|\$\$|\$&|\$`|\$'|\$(\d{1,2})/gi, (tok, macro, digits) => {
      if (macro) {
        const key = macro.toLowerCase();
        if (key === 'char') return charName;
        if (key === 'user') return userName;
        return matched;
      }
      if (tok === '$$') return '$';
      if (tok === '$&') return matched;
      if (tok === '$`') return typeof fullStr === 'string' ? fullStr.slice(0, offset) : '';
      if (tok === "$'") return typeof fullStr === 'string' ? fullStr.slice(offset + (matchArr[0] || '').length) : '';
      if (digits.length === 2) {
        const n2 = Number(digits);
        if (n2 >= 1 && n2 <= totalGroups) return trimmedGroup(n2);
        const n1 = Number(digits[0]);
        if (n1 >= 1 && n1 <= totalGroups) return trimmedGroup(n1) + digits[1];
        return '$' + digits;
      }
      const n1 = Number(digits);
      if (n1 >= 1 && n1 <= totalGroups) return trimmedGroup(n1);
      return '$' + digits;
    });
  }

  function applyRegexRuleWithMeta(text, rule, names = {}, limits = {}) {
    const rawText = String(text ?? '');
    if (!rawText) {
      return { output: rawText, matched: false, skipped: false, reason: '', replacements: 0 };
    }
    if (rawText.length > MAX_REGEX_TEXT_CHARS) {
      return {
        output: rawText,
        matched: false,
        skipped: true,
        reason: `文本超过单条正则上限（${MAX_REGEX_TEXT_CHARS} 字），已跳过`,
        replacements: 0,
      };
    }
    const patternStr = String(rule?.find_regex || '');
    const unsafeReason = checkRegexSafety(patternStr);
    if (unsafeReason) {
      return { output: rawText, matched: false, skipped: true, reason: unsafeReason, replacements: 0 };
    }
    const re = compileRegex(patternStr);
    if (!re) {
      return { output: rawText, matched: false, skipped: false, reason: '', replacements: 0 };
    }
    const trims = Array.isArray(rule.trim_strings) ? rule.trim_strings.filter(Boolean) : [];
    const template = String(rule.replace_string || '');
    const charName = names.charName || '角色';
    const userName = names.userName || '你';
    const clockFn = typeof limits.nowMs === 'function' ? limits.nowMs : nowMs;
    const maxReplacements = Number.isFinite(limits.maxReplacements) ? limits.maxReplacements : MAX_REGEX_REPLACEMENTS_PER_RULE;
    const maxOutputChars = Number.isFinite(limits.maxOutputChars) ? limits.maxOutputChars : MAX_REGEX_OUTPUT_CHARS;
    const maxSteps = Number.isFinite(limits.maxSteps) ? limits.maxSteps : MAX_REGEX_VM_STEPS;
    const timeBudgetMs = Number.isFinite(limits.timeBudgetMs) ? limits.timeBudgetMs : MAX_REGEX_RULE_TIME_MS;
    const deadline = clockFn() + timeBudgetMs;

    let matchedAny = false;
    let replacements = 0;
    let stepsUsed = 0;
    let pos = 0;
    let outLen = 0;
    const outParts = [];

    const skip = reason => ({
      output: rawText,
      matched: matchedAny,
      skipped: true,
      reason,
      replacements,
    });

    try {
      const isGlobal = Boolean(re.global);
      const isUnicode = Boolean(re.unicode);
      while (pos <= rawText.length) {
        const remainingSteps = maxSteps === null ? null : Math.max(0, maxSteps - stepsUsed);
        const searchRes = re.runSearch(rawText, pos, {
          deadline,
          maxSteps: remainingSteps,
          clock: clockFn,
        });
        stepsUsed += searchRes.steps;
        const m = searchRes.match;
        if (!m) break;
        matchedAny = true;
        if (replacements >= maxReplacements) {
          return skip(`单条正则替换次数超过上限（${maxReplacements} 次），已自动跳过`);
        }
        if (m.index > pos) {
          const gap = rawText.slice(pos, m.index);
          outLen += gap.length;
          if (outLen > maxOutputChars) {
            return skip(`正则输出长度超过上限（${maxOutputChars} 字），已自动跳过`);
          }
          outParts.push(gap);
        }
        const rep = substituteJsReplacement(m, template, trims, charName, userName);
        outLen += rep.length;
        if (outLen > maxOutputChars) {
          return skip(`正则输出长度超过上限（${maxOutputChars} 字），已自动跳过`);
        }
        outParts.push(rep);
        replacements += 1;

        if (!isGlobal) {
          pos = m.index + m[0].length;
          break;
        }
        if (m[0].length === 0) {
          if (m.index >= rawText.length) {
            pos = m.index;
            break;
          }
          const step = isUnicode && (rawText.codePointAt(m.index) || 0) > 0xffff ? 2 : 1;
          const ch = rawText.slice(m.index, m.index + step);
          outLen += ch.length;
          if (outLen > maxOutputChars) {
            return skip(`正则输出长度超过上限（${maxOutputChars} 字），已自动跳过`);
          }
          outParts.push(ch);
          pos = m.index + step;
        } else {
          pos = m.index + m[0].length;
        }
      }
      const tail = rawText.slice(pos);
      if (tail) {
        outLen += tail.length;
        if (outLen > maxOutputChars) {
          return skip(`正则输出长度超过上限（${maxOutputChars} 字），已自动跳过`);
        }
        outParts.push(tail);
      }
      return {
        output: outParts.join(''),
        matched: matchedAny,
        skipped: false,
        reason: '',
        replacements,
      };
    } catch (err) {
      if (err && err.name === 'RegexBudgetError') {
        return skip(err.reason || '正则执行超出预算，已自动跳过');
      }
      return { output: rawText, matched: false, skipped: true, reason: '正则执行异常，已自动跳过', replacements };
    }
  }

  function applyRegexRule(text, rule, names = {}) {
    return applyRegexRuleWithMeta(text, rule, names).output;
  }

  function messageDepth(msg, explicitDepth) {
    if (Number.isInteger(explicitDepth)) return explicitDepth;
    const list = typeof currentMessages !== 'undefined' ? currentMessages : [];
    if (!msg || !list.length) return 0;
    const idx = list.findIndex(x => x === msg || (msg.id && x.id === msg.id));
    return idx >= 0 ? Math.max(0, list.length - 1 - idx) : 0;
  }

  function formatDisplay(text, msg, explicitDepth, rulesOverride) {
    let out = String(text ?? '');
    if (!out) return out;
    const rules = Array.isArray(rulesOverride) ? rulesOverride : state.regexRules;
    if (!rules.length) return out;
    const role = msg?.role || 'assistant';
    if (role !== 'user' && role !== 'assistant') return out;
    const place = role === 'user' ? 1 : 2;
    const depth = messageDepth(msg, explicitDepth);
    const activePid = resolvedPresetIdForCurrent();
    const personaName = (typeof personas !== 'undefined' && typeof currentPersonaId !== 'undefined')
      ? (personas.find(p => p.id === currentPersonaId)?.name || '角色')
      : '角色';
    const roundDeadline = nowMs() + MAX_REGEX_ROUND_TIME_MS;
    state.lastRegexSkipNotices = [];

    for (const rule of rules) {
      if (!rule || rule.disabled) continue;
      const isDisplay = Boolean(rule.markdown_only) || (!rule.markdown_only && !rule.prompt_only);
      if (!isDisplay) continue;
      if (rule.scope === 'preset' && rule.preset_id !== activePid) continue;
      const placement = Array.isArray(rule.placement) && rule.placement.length ? rule.placement : [2];
      if (!placement.includes(place)) continue;
      if (rule.min_depth != null && depth < rule.min_depth) continue;
      if (rule.max_depth != null && depth > rule.max_depth) continue;
      const remainingMs = roundDeadline - nowMs();
      if (remainingMs <= 0) {
        state.lastRegexSkipNotices.push({ id: rule.id || '', name: rule.name || '未命名正则', reason: '本轮展示正则总耗时达到上限，已跳过后续规则' });
        break;
      }
      const res = applyRegexRuleWithMeta(
        out,
        rule,
        { charName: personaName, userName: '你' },
        { timeBudgetMs: Math.min(MAX_REGEX_RULE_TIME_MS, remainingMs) },
      );
      if (res.skipped) {
        state.lastRegexSkipNotices.push({ id: rule.id || '', name: rule.name || '未命名正则', reason: res.reason });
      }
      out = res.output;
    }
    return out;
  }

  function refreshDialogueDisplay() {
    if (document.body?.classList?.contains('novel-mode')) return;
    if (typeof renderMessages === 'function' && typeof currentMessages !== 'undefined' && currentMessages.length) {
      renderMessages();
    }
  }

  /* ══════════════════════════════════════════════════
     数据加载
     ══════════════════════════════════════════════════ */
  async function loadAll() {
    const [pData, rData] = await Promise.all([
      req('/api/theater/presets'),
      req('/api/theater/regex-rules'),
    ]);
    state.presets = pData.presets || [];
    state.modelDefaults = pData.model_defaults || {};
    state.regexRules = rData.rules || [];
    return state;
  }

  async function selectPreset(id, force = false) {
    if (!force && !confirmDiscard()) { render(); return; }
    state.dirty = false;
    state.preview = null;
    if (!id) {
      state.current = null;
      state.inspection = null;
      render();
      return;
    }
    const data = await req(`/api/theater/presets/${encodeURIComponent(id)}`);
    state.current = data.preset;
    state.inspection = data.inspection;
    render();
    schedulePreview(true);
  }

  function schedulePreview(immediate = false) {
    clearTimeout(previewTimer);
    if (!state.current) return;
    const run = async () => {
      const seq = ++previewSeq;
      try {
        const res = await req('/api/theater/presets/preview', 'POST', {
          preset: state.current,
          persona_id: typeof currentPersonaId !== 'undefined' ? currentPersonaId : '',
          conv_id: typeof currentConvId !== 'undefined' ? (currentConvId || '') : '',
          sample_input: state.sampleInput,
        });
        if (seq !== previewSeq) return;
        state.preview = res;
        if (res.inspection) state.inspection = res.inspection;
        updatePreviewDom();
      } catch (_) {}
    };
    if (immediate) run();
    else previewTimer = setTimeout(run, 180);
  }

  /* ══════════════════════════════════════════════════
     弹窗 UI 渲染
     ══════════════════════════════════════════════════ */
  function dialog() {
    let d = document.getElementById('presetDialog');
    if (!d) {
      document.body.insertAdjacentHTML('beforeend', '<dialog class="studio-dialog preset-dialog" id="presetDialog" aria-labelledby="presetDialogTitle"></dialog>');
      d = document.getElementById('presetDialog');
      d.addEventListener('cancel', e => { if (!confirmDiscard()) e.preventDefault(); });
      d.addEventListener('input', onInput);
      d.addEventListener('change', onChange);
    }
    return d;
  }

  function confirmDiscard() {
    return !state.dirty || confirm('当前预设还有未保存的修改，放弃修改？');
  }

  function updateStatusLabel() {
    const el = document.getElementById('presetStatus');
    if (el) el.textContent = state.dirty ? '未保存修改' : '';
  }

  function updatePreviewDom() {
    const pv = state.preview;
    const statEl = document.getElementById('presetPreviewStats');
    const stBox = document.getElementById('presetPreviewStatic');
    const dyBox = document.getElementById('presetPreviewDynamic');
    const warnEl = document.getElementById('presetPreviewNotices');
    if (!pv || !stBox || !dyBox) return;
    if (statEl) {
      statEl.textContent = `约 ${pv.estimated_tokens || 0} tokens · 稳定 ${pv.static_chars || 0} 字 / 尾部 ${pv.dynamic_chars || 0} 字`;
    }
    stBox.textContent = pv.static_text || '（无稳定前段文本）';
    dyBox.textContent = pv.dynamic_text || '（无尾部动态文本）';
    if (warnEl) {
      const notes = [];
      if (pv.ejs_skipped?.length) notes.push(`已跳过 ${pv.ejs_skipped.length} 条含 EJS 脚本段`);
      if (pv.unknown_macros?.length) notes.push(`保留未识别宏：${pv.unknown_macros.slice(0, 5).join('、')}`);
      if (pv.limit_hit) notes.push('宏展开达到上限，已安全截断');
      warnEl.textContent = notes.join('；');
    }
  }

  function renderAuditBanner() {
    const ins = state.inspection;
    if (!ins || !state.current) return '';
    const w = ins.enabled_warnings || {};
    const pills = [];
    if (w.jailbreak) pills.push(`<span class="preset-badge warn">破甲 / CoT 外壳 ${w.jailbreak} 条</span>`);
    if (w.format_tags) pills.push(`<span class="preset-badge warn">强制格式标签 ${w.format_tags} 条</span>`);
    if (w.nsfw) pills.push(`<span class="preset-badge info">限制级描写 ${w.nsfw} 条</span>`);
    if (w.hijack_user) pills.push(`<span class="preset-badge info">含 AI 抢话规则 ${w.hijack_user} 条</span>`);
    if (w.ejs) pills.push(`<span class="preset-badge warn">含 EJS 脚本 ${w.ejs} 条（不执行）</span>`);
    if (w.role_assistant) pills.push(`<span class="preset-badge warn">助手预填开场 ${w.role_assistant} 条</span>`);
    if (!pills.length) pills.push('<span class="preset-badge info">已开启条目干净，无风险外壳</span>');

    return `<div class="preset-audit">
      <div class="preset-audit-head">
        <span>已开启 <strong>${ins.enabled_count}</strong> / ${ins.total_entries} 项（含正文 <strong>${ins.effective_count}</strong> 条）</span>
        <div class="preset-audit-actions">
          ${(w.jailbreak || w.format_tags || w.ejs || w.role_assistant) ? '<button type="button" class="studio-btn" data-act="mute-shells">一键关闭破甲与强制标签</button>' : ''}
          ${w.nsfw ? '<button type="button" class="studio-btn" data-act="mute-nsfw">一键关闭限制级条目</button>' : ''}
        </div>
      </div>
      <div class="preset-badges">${pills.join('')}</div>
    </div>`;
  }

  function filteredItems() {
    const items = state.inspection?.items || [];
    const q = state.search.trim().toLowerCase();
    return items.map((info, idx) => ({ info, raw: state.current.prompts[idx], idx }))
      .filter(({ info }) => {
        if (!info || info.is_marker) return false;
        if (state.filter === 'enabled' && !info.enabled) return false;
        if (state.filter !== 'enabled' && state.filter !== 'all' && info.category !== state.filter) return false;
        if (q && !info.name.toLowerCase().includes(q) && !info.preview.toLowerCase().includes(q)) return false;
        return true;
      });
  }

  function renderPresetTab() {
    const p = state.current;
    const conv = currentConv();
    const model = currentModel();
    const modelDefId = (model && state.modelDefaults[model]) || '';
    const modelDefName = state.presets.find(x => x.id === modelDefId)?.name || '未绑定';
    const options = state.presets.map(x =>
      `<option value="${esc(x.id)}" ${p && x.id === p.id ? 'selected' : ''}>${esc(x.name)}（${x.effective_count}/${x.entry_count} 条）</option>`
    ).join('');

    const convSelectOpts = [
      `<option value="" ${!conv?.preset_id ? 'selected' : ''}>跟随当前模型默认（${esc(modelDefName)}）</option>`,
      `<option value="__none__" ${conv?.preset_id === '__none__' ? 'selected' : ''}>本剧场不使用预设</option>`,
      ...state.presets.map(x => `<option value="${esc(x.id)}" ${conv?.preset_id === x.id ? 'selected' : ''}>固定使用：${esc(x.name)}</option>`),
    ].join('');

    const bindBar = `<div class="preset-bind-bar">
      <label>当前剧场${conv ? `「${esc(conv.title)}」` : ''}
        <select data-bind="conv" ${conv ? '' : 'disabled'}>${convSelectOpts}</select>
      </label>
      ${p ? `<label><input type="checkbox" data-bind="model-default" ${!model ? 'disabled' : ''} ${model && modelDefId === p.id ? 'checked' : ''}> 设为模型「${esc(model || '未选')}」默认预设</label>` : ''}
    </div>`;

    let body = '<p class="field-help">还没有文风预设。可以直接点击「导入 ST 预设」上传从网上下载的 SillyTavern `.json` 预设，或点「新建」。</p>';
    if (p) {
      const rows = filteredItems().map(({ info, raw, idx }) => {
        const flagBadges = (info.flags || []).map(f => `<span class="preset-badge ${esc(f.level)}">${esc(f.label)}</span>`).join('');
        return `<div class="preset-entry ${info.enabled ? '' : 'is-off'}" data-idx="${idx}">
          <div class="preset-entry-row">
            <input type="checkbox" data-entry-toggle="${idx}" ${info.enabled ? 'checked' : ''} aria-label="启用 ${esc(info.name)}">
            <div class="preset-entry-main">
              <div class="preset-entry-top">
                <span class="preset-entry-name">${esc(info.name)}</span>
                <span class="preset-badge cat">${esc(info.category_label)}</span>
                ${flagBadges}
                <span class="preset-entry-meta">${esc(info.role)} · ${info.chars} 字</span>
              </div>
              ${info.preview ? `<div class="preset-entry-preview">${esc(info.preview)}</div>` : ''}
              <details>
                <summary>查看 / 编辑正文</summary>
                <textarea data-entry-content="${idx}">${esc(raw?.content || '')}</textarea>
              </details>
            </div>
          </div>
        </div>`;
      }).join('') || '<p class="field-help">当前筛选条件下没有条目。</p>';

      const chips = CATEGORY_ORDER.map(([key, label]) =>
        `<button type="button" class="preset-chip ${state.filter === key ? 'active' : ''}" data-filter="${key}">${esc(label)}</button>`
      ).join('');

      body = `
        <div class="lore-grid">
          <label>预设名称<input data-preset="name" maxlength="120" value="${esc(p.name)}"></label>
          <label>备注说明<input data-preset="description" maxlength="2000" value="${esc(p.description || '')}"></label>
        </div>
        ${renderAuditBanner()}
        <div class="preset-filters">${chips}<input type="search" class="preset-search" id="presetSearch" placeholder="搜索条目名或内容…" value="${esc(state.search)}"></div>
        <div class="preset-split">
          <div class="preset-pane">
            <div class="preset-pane-title"><strong>中文体检清单（勾选要发给 AI 的条目）</strong><button type="button" class="studio-btn" data-act="add-prompt">＋ 加一条</button></div>
            ${rows}
          </div>
          <div class="preset-pane">
            <div class="preset-pane-title"><strong>最终发给 AI 的预览（宏已展开）</strong><span id="presetPreviewStats">计算中…</span></div>
            <div class="preset-preview-label"><span>稳定前缀（命中缓存）</span></div>
            <div class="preset-preview-box" id="presetPreviewStatic">${esc(state.preview?.static_text || '计算中…')}</div>
            <div class="preset-preview-label"><span>本轮动态尾部（贴近最新消息）</span></div>
            <div class="preset-preview-box" id="presetPreviewDynamic">${esc(state.preview?.dynamic_text || '')}</div>
            <div class="field-help" id="presetPreviewNotices"></div>
            <label>模拟用户最后一句（用于测试 {{lastMessage}}）<textarea class="preset-test-input" id="presetSampleInput" rows="2" placeholder="可选：输入一句话测试动态宏">${esc(state.sampleInput)}</textarea></label>
          </div>
        </div>`;
    }

    return `
      <div class="preset-toolbar">
        <select id="presetSelect" aria-label="选择文风预设" ${state.presets.length ? '' : 'disabled'}>${options}</select>
        <button type="button" class="studio-btn" data-act="new-preset">新建</button>
        <button type="button" class="studio-btn" data-act="import-preset">导入 ST 预设</button>
        <button type="button" class="studio-btn" data-act="export-preset" ${p ? '' : 'disabled'}>导出</button>
        <button type="button" class="studio-btn quiet" data-act="del-preset" ${p ? '' : 'disabled'}>删除</button>
        <input type="file" id="presetImportFile" accept=".json,application/json" hidden>
      </div>
      ${bindBar}
      ${body}`;
  }

  function ruleModeLabel(r) {
    if (r.markdown_only && !r.prompt_only) return '仅改显示（不改朗读/导出）';
    if (r.prompt_only && !r.markdown_only) return '仅改发给 AI 的上下文';
    return '显示 + 上下文同时清洗';
  }

  function renderRegexTab() {
    const rules = state.regexRules.filter(r => {
      if (state.regexFilter === 'global') return r.scope === 'global';
      if (state.regexFilter === 'preset') return state.current ? r.preset_id === state.current.id : r.scope === 'preset';
      return true;
    });

    const cards = rules.map(r => {
      const presetName = r.preset_id ? (state.presets.find(p => p.id === r.preset_id)?.name || '关联预设') : '';
      const scopeText = r.scope === 'preset' ? `跟随预设「${presetName}」` : '全局生效';
      const testOut = state.regexTestOut[r.id];
      return `<div class="regex-card" data-rule-id="${esc(r.id)}">
        <div class="regex-card-head">
          <input type="checkbox" data-rx-toggle="${esc(r.id)}" ${r.disabled ? '' : 'checked'} aria-label="启用 ${esc(r.name)}">
          <span class="regex-card-title">${esc(r.name)}</span>
          <span class="preset-badge info">${esc(ruleModeLabel(r))}</span>
          <span class="preset-badge cat">${esc(scopeText)}</span>
        </div>
        <details style="margin-top:6px;">
          <summary style="cursor:pointer;font-size:12px;color:var(--accent2);">编辑规则 / 试一试</summary>
          <div class="regex-grid">
            <label>名称<input data-rx="name" value="${esc(r.name)}"></label>
            <label>查找正则（如 /&lt;thinking&gt;[\\s\\S]*?&lt;\\/thinking&gt;/gi）<input data-rx="find_regex" value="${esc(r.find_regex)}"></label>
          </div>
          <label>替换为（支持 $1、$&、{{match}}，留空表示删除）<textarea data-rx="replace_string" rows="2">${esc(r.replace_string || '')}</textarea></label>
          <div class="regex-grid">
            <label>生效深度范围（空 = 不限，0 = 最新一条）<div style="display:flex;gap:6px;"><input type="number" data-rx="min_depth" placeholder="最小" value="${r.min_depth ?? ''}"><input type="number" data-rx="max_depth" placeholder="最大" value="${r.max_depth ?? ''}"></div></label>
            <label>作用域<select data-rx="scope">
              <option value="global" ${r.scope === 'global' ? 'selected' : ''}>全局（所有剧场）</option>
              ${state.current ? `<option value="preset" ${r.scope === 'preset' ? 'selected' : ''}>仅跟随当前预设「${esc(state.current.name)}」</option>` : ''}
            </select></label>
          </div>
          <div class="regex-checks">
            <label><input type="checkbox" data-rx-place="1" ${(r.placement || []).includes(1) ? 'checked' : ''}> 作用在用户消息</label>
            <label><input type="checkbox" data-rx-place="2" ${(r.placement || [2]).includes(2) ? 'checked' : ''}> 作用在 AI 回复</label>
            <label><input type="checkbox" data-rx="markdown_only" ${r.markdown_only ? 'checked' : ''}> 仅改显示（不改朗读/导出）</label>
            <label><input type="checkbox" data-rx="prompt_only" ${r.prompt_only ? 'checked' : ''}> 仅改发给 AI</label>
          </div>
          <div class="regex-card-actions">
            <button type="button" class="studio-btn quiet" data-rx-act="delete">删除</button>
            <button type="button" class="studio-btn primary" data-rx-act="save">保存规则</button>
          </div>
          <div class="regex-test-box">
            <textarea data-rx-test-in placeholder="输入测试文本点试一试…"></textarea>
            <button type="button" class="studio-btn" data-rx-act="test" style="margin-top:4px;">试一试</button>
            ${testOut !== undefined ? `<div class="regex-test-out">${esc(testOut)}</div>` : ''}
          </div>
        </details>
      </div>`;
    }).join('') || '<p class="field-help">还没有纯文本正则规则。可以新建，或导入 SillyTavern 正则 JSON（只保留纯文本清洗，自动过滤 HTML/JS 美化块）。</p>';

    return `
      <div class="preset-toolbar">
        <button type="button" class="studio-btn" data-act="new-regex">＋ 新建正则</button>
        <button type="button" class="studio-btn" data-act="import-regex">导入 ST 正则</button>
        <select id="regexScopeFilter" style="max-width:200px;">
          <option value="all" ${state.regexFilter === 'all' ? 'selected' : ''}>全部正则（${state.regexRules.length}）</option>
          <option value="global" ${state.regexFilter === 'global' ? 'selected' : ''}>仅全局</option>
          <option value="preset" ${state.regexFilter === 'preset' ? 'selected' : ''}>仅当前预设关联</option>
        </select>
        <input type="file" id="regexImportFile" accept=".json,application/json" hidden>
      </div>
      <p class="field-help">展示侧正则只改屏幕看到的内容；复制、TTS 语音合成和 Word/TXT 导出始终使用纯净原文。</p>
      <div class="regex-list">${cards}</div>`;
  }

  function render() {
    const d = dialog();
    const content = state.tab === 'preset' ? renderPresetTab() : renderRegexTab();
    d.innerHTML = `<form method="dialog" onsubmit="return false">
      <header>
        <h2 id="presetDialogTitle">预设与纯文本正则</h2>
        <button type="button" class="studio-btn quiet" data-act="close" aria-label="关闭">✕</button>
      </header>
      <div class="preset-tabs">
        <button type="button" class="preset-tab ${state.tab === 'preset' ? 'active' : ''}" data-tab="preset">文风预设</button>
        <button type="button" class="preset-tab ${state.tab === 'regex' ? 'active' : ''}" data-tab="regex">纯文本正则（${state.regexRules.length}）</button>
      </div>
      ${content}
      <footer>
        <span class="preset-status" id="presetStatus">${state.dirty ? '未保存修改' : ''}</span>
        <button type="button" class="studio-btn" data-act="close">关闭</button>
        ${state.tab === 'preset' ? `<button type="button" class="studio-btn primary" data-act="save-preset" ${state.current && !state.busy ? '' : 'disabled'}>保存预设</button>` : ''}
      </footer>
    </form>`;

    d.querySelectorAll('[data-act]').forEach(el => el.addEventListener('click', onAction));
    d.querySelectorAll('[data-tab]').forEach(el => el.addEventListener('click', () => {
      state.tab = el.dataset.tab;
      render();
      if (state.tab === 'preset' && state.current) schedulePreview(true);
    }));
    d.querySelectorAll('[data-filter]').forEach(el => el.addEventListener('click', () => {
      state.filter = el.dataset.filter;
      render();
      updatePreviewDom();
    }));
    d.querySelectorAll('[data-rx-act]').forEach(el => el.addEventListener('click', onRegexCardAction));
    d.querySelector('#presetSelect')?.addEventListener('change', e => { e.stopPropagation(); selectPreset(e.target.value); });
    d.querySelector('#presetImportFile')?.addEventListener('change', e => { e.stopPropagation(); importPresetFile(e.target); });
    d.querySelector('#regexImportFile')?.addEventListener('change', e => { e.stopPropagation(); importRegexFile(e.target); });
    d.querySelector('#regexScopeFilter')?.addEventListener('change', e => { state.regexFilter = e.target.value; render(); });
    if (state.tab === 'preset' && state.preview) updatePreviewDom();
  }

  /* ══════════════════════════════════════════════════
     事件处理
     ══════════════════════════════════════════════════ */
  function onInput(e) {
    const t = e.target;
    if (t.id === 'presetSearch') {
      state.search = t.value;
      const pos = t.selectionStart;
      render();
      const s = document.getElementById('presetSearch');
      if (s) { s.focus(); s.setSelectionRange(pos, pos); }
      return;
    }
    if (t.id === 'presetSampleInput') {
      state.sampleInput = t.value;
      schedulePreview();
      return;
    }
    if (state.current && t.dataset.preset) {
      state.current[t.dataset.preset] = t.value;
      state.dirty = true;
      updateStatusLabel();
      return;
    }
    if (state.current && t.dataset.entryContent !== undefined) {
      const idx = Number(t.dataset.entryContent);
      if (state.current.prompts[idx]) {
        state.current.prompts[idx].content = t.value;
        state.dirty = true;
        updateStatusLabel();
        schedulePreview();
      }
    }
  }

  async function onChange(e) {
    const t = e.target;
    if (t.dataset.bind === 'conv') {
      const conv = currentConv();
      if (!conv) return;
      const pid = t.value;
      try {
        await req(`/api/theater/conversations/${encodeURIComponent(conv.id)}`, 'PUT', { preset_id: pid });
        conv.preset_id = pid;
        refreshDialogueDisplay();
        toast(pid === '__none__' ? '已关闭本剧场预设' : (pid ? '已为本剧场选用该预设' : '已设为跟随模型默认'));
      } catch (err) {
        toast('设置失败：' + err.message);
        render();
      }
      return;
    }
    if (t.dataset.bind === 'model-default') {
      const model = currentModel();
      if (!model || !state.current) return;
      try {
        const res = await req('/api/theater/presets/model-default', 'PUT', {
          model,
          preset_id: t.checked ? state.current.id : '',
        });
        state.modelDefaults = res.model_defaults || {};
        refreshDialogueDisplay();
        toast(t.checked ? `已设为「${model}」默认预设` : `已取消「${model}」默认预设`);
      } catch (err) {
        t.checked = !t.checked;
        toast('绑定失败：' + err.message);
      }
      return;
    }
    if (state.current && t.dataset.entryToggle !== undefined) {
      const idx = Number(t.dataset.entryToggle);
      if (state.current.prompts[idx]) {
        state.current.prompts[idx].enabled = t.checked;
        state.dirty = true;
        updateStatusLabel();
        const row = t.closest('.preset-entry');
        if (row) row.classList.toggle('is-off', !t.checked);
        schedulePreview(true);
      }
      return;
    }
    if (t.dataset.rxToggle) {
      const rid = t.dataset.rxToggle;
      const rule = state.regexRules.find(x => x.id === rid);
      if (!rule) return;
      try {
        const saved = await req(`/api/theater/regex-rules/${encodeURIComponent(rid)}`, 'PUT', { disabled: !t.checked });
        Object.assign(rule, saved);
        refreshDialogueDisplay();
        toast(t.checked ? '已启用正则' : '已停用正则');
      } catch (err) {
        t.checked = !t.checked;
        toast('更新失败：' + err.message);
      }
    }
  }

  async function onAction(e) {
    const act = e.currentTarget.dataset.act;
    if (state.busy) return;
    try {
      if (act === 'close') {
        if (confirmDiscard()) { state.dirty = false; dialog().close(); }
      } else if (act === 'new-preset') {
        if (!confirmDiscard()) return;
        const name = prompt('新文风预设的名称', '我的文风预设');
        if (name === null) return;
        const res = await req('/api/theater/presets', 'POST', {
          name,
          prompts: [{ identifier: 'style_main', name: '文风要求', role: 'system', enabled: true, content: '' }],
        });
        await loadAll();
        state.current = res.preset;
        state.inspection = res.inspection;
        state.dirty = false;
        state.filter = 'all';
        render();
        schedulePreview(true);
      } else if (act === 'import-preset') {
        if (confirmDiscard()) dialog().querySelector('#presetImportFile')?.click();
      } else if (act === 'export-preset') {
        if (!state.current) return;
        if (state.dirty) { toast('先保存再导出'); return; }
        const a = document.createElement('a');
        a.href = `/api/theater/presets/${encodeURIComponent(state.current.id)}/export`;
        a.download = `${state.current.name || 'preset'}.json`;
        document.body.appendChild(a); a.click(); a.remove();
      } else if (act === 'del-preset') {
        if (!state.current) return;
        if (!confirm(`删除预设「${state.current.name}」？关联的预设级正则和模型默认绑定也会清理。`)) return;
        await req(`/api/theater/presets/${encodeURIComponent(state.current.id)}`, 'DELETE');
        await loadAll();
        state.dirty = false;
        await selectPreset(state.presets[0]?.id || '', true);
        refreshDialogueDisplay();
        toast('已删除预设');
      } else if (act === 'save-preset') {
        await savePreset();
      } else if (act === 'add-prompt') {
        if (!state.current) return;
        state.current.prompts.push({
          identifier: 'custom_' + Date.now(),
          name: '新文风规则',
          role: 'system',
          enabled: true,
          is_marker: false,
          content: '',
          injection_position: 0,
          injection_depth: 4,
          injection_order: 100,
        });
        state.dirty = true;
        state.filter = 'all';
        const res = await req('/api/theater/presets/preview', 'POST', { preset: state.current });
        state.preview = res;
        state.inspection = res.inspection;
        render();
      } else if (act === 'mute-shells' || act === 'mute-nsfw') {
        if (!state.current || !state.inspection) return;
        const targets = act === 'mute-shells' ? new Set(['jailbreak', 'format_tags', 'ejs', 'role_assistant']) : new Set(['nsfw']);
        let changed = 0;
        state.inspection.items.forEach((info, idx) => {
          if (info.enabled && (info.flags || []).some(f => targets.has(f.id))) {
            state.current.prompts[idx].enabled = false;
            changed++;
          }
        });
        if (changed) {
          state.dirty = true;
          const res = await req('/api/theater/presets/preview', 'POST', { preset: state.current });
          state.preview = res;
          state.inspection = res.inspection;
          render();
          toast(`已关闭 ${changed} 项（记得点「保存预设」）`);
        }
      } else if (act === 'new-regex') {
        const name = prompt('新正则名称', '隐藏思考标签');
        if (name === null) return;
        await req('/api/theater/regex-rules', 'POST', {
          name,
          find_regex: '/<thinking>[\\s\\S]*?<\\/thinking>/gi',
          replace_string: '',
          placement: [2],
          markdown_only: true,
          prompt_only: false,
          scope: 'global',
        });
        await loadAll();
        render();
        refreshDialogueDisplay();
        toast('已新建正则规则');
      } else if (act === 'import-regex') {
        dialog().querySelector('#regexImportFile')?.click();
      }
    } catch (err) {
      toast(err.message || '操作失败');
    }
  }

  async function onRegexCardAction(e) {
    const act = e.currentTarget.dataset.rxAct;
    const card = e.currentTarget.closest('.regex-card');
    const rid = card?.dataset.ruleId;
    if (!card || !rid) return;

    const getVal = sel => card.querySelector(sel)?.value ?? '';
    const getBool = sel => Boolean(card.querySelector(sel)?.checked);
    const placement = [];
    if (getBool('[data-rx-place="1"]')) placement.push(1);
    if (getBool('[data-rx-place="2"]')) placement.push(2);

    try {
      if (act === 'save') {
        const minD = getVal('[data-rx="min_depth"]');
        const maxD = getVal('[data-rx="max_depth"]');
        const scope = getVal('[data-rx="scope"]') || 'global';
        const payload = {
          name: getVal('[data-rx="name"]'),
          find_regex: getVal('[data-rx="find_regex"]'),
          replace_string: getVal('[data-rx="replace_string"]'),
          min_depth: minD === '' ? null : Number(minD),
          max_depth: maxD === '' ? null : Number(maxD),
          placement: placement.length ? placement : [2],
          markdown_only: getBool('[data-rx="markdown_only"]'),
          prompt_only: getBool('[data-rx="prompt_only"]'),
          scope,
          preset_id: scope === 'preset' ? (state.current?.id || '') : '',
        };
        const saved = await req(`/api/theater/regex-rules/${encodeURIComponent(rid)}`, 'PUT', payload);
        const idx = state.regexRules.findIndex(x => x.id === rid);
        if (idx >= 0) state.regexRules[idx] = saved;
        render();
        refreshDialogueDisplay();
        toast('正则已保存');
      } else if (act === 'delete') {
        if (!confirm('删除这条正则规则？')) return;
        await req(`/api/theater/regex-rules/${encodeURIComponent(rid)}`, 'DELETE');
        state.regexRules = state.regexRules.filter(x => x.id !== rid);
        render();
        refreshDialogueDisplay();
        toast('已删除');
      } else if (act === 'test') {
        const text = getVal('[data-rx-test-in]');
        const res = await req('/api/theater/regex-rules/test', 'POST', {
          find_regex: getVal('[data-rx="find_regex"]'),
          replace_string: getVal('[data-rx="replace_string"]'),
          markdown_only: getBool('[data-rx="markdown_only"]'),
          prompt_only: getBool('[data-rx="prompt_only"]'),
          text,
        });
        state.regexTestOut[rid] = res.skipped
          ? `已跳过：${res.error || '超出执行预算'}`
          : (res.error ? `错误：${res.error}` : (res.matched ? res.output : `（未命中）${res.output}`));
        const outEl = card.querySelector('.regex-test-out');
        if (outEl) outEl.textContent = state.regexTestOut[rid];
        else {
          card.querySelector('.regex-test-box')?.insertAdjacentHTML('beforeend', `<div class="regex-test-out">${esc(state.regexTestOut[rid])}</div>`);
        }
      }
    } catch (err) {
      toast(err.message || '操作失败');
    }
  }

  async function savePreset() {
    if (!state.current) return;
    state.busy = true;
    try {
      const saved = await req(`/api/theater/presets/${encodeURIComponent(state.current.id)}`, 'PUT', {
        name: state.current.name,
        description: state.current.description,
        prompts: state.current.prompts,
      });
      state.current = saved.preset;
      state.inspection = saved.inspection;
      state.dirty = false;
      await loadAll();
      render();
      schedulePreview(true);
      toast('预设已保存');
    } finally {
      state.busy = false;
    }
  }

  async function importPresetFile(input) {
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    const fd = new FormData();
    fd.append('file', file);
    state.busy = true;
    try {
      const res = await req('/api/theater/presets/import', 'POST', fd, true);
      await loadAll();
      state.busy = false;
      state.current = res.preset;
      state.inspection = res.inspection;
      state.dirty = false;
      state.tab = 'preset';
      state.filter = 'enabled';
      render();
      schedulePreview(true);
      showImportReport(res);
    } catch (err) {
      toast('导入失败：' + err.message);
    } finally {
      state.busy = false;
    }
  }

  async function importRegexFile(input) {
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    const fd = new FormData();
    fd.append('file', file);
    try {
      const res = await req('/api/theater/regex-rules/import', 'POST', fd, true);
      await loadAll();
      render();
      refreshDialogueDisplay();
      const droppedCount = (res.dropped || []).length;
      toast(`已导入 ${res.imported.length} 条纯文本正则` + (droppedCount ? `（跳过 ${droppedCount} 条 HTML/脚本规则）` : ''));
    } catch (err) {
      toast('导入失败：' + err.message);
    }
  }

  function showImportReport(data) {
    let d = document.getElementById('presetImportResult');
    if (!d) {
      document.body.insertAdjacentHTML('beforeend', '<dialog class="studio-dialog" id="presetImportResult"></dialog>');
      d = document.getElementById('presetImportResult');
    }
    const ins = data.inspection || {};
    const w = ins.enabled_warnings || {};
    const warnLines = [];
    if (w.jailbreak) warnLines.push(`破甲 / CoT 外壳：${w.jailbreak} 条`);
    if (w.format_tags) warnLines.push(`强制输出标签（如 <now_plot>/<draft>）：${w.format_tags} 条`);
    if (w.nsfw) warnLines.push(`限制级描写规则：${w.nsfw} 条`);
    if (w.hijack_user) warnLines.push(`AI 抢话规则：${w.hijack_user} 条`);
    if (w.ejs) warnLines.push(`含 EJS 脚本：${w.ejs} 条（运行时跳过）`);
    const listHtml = arr => arr?.length ? `<ul>${arr.map(x => `<li>${esc(x)}</li>`).join('')}</ul>` : '<p class="field-help">无</p>';

    d.innerHTML = `<form method="dialog"><header><h2>ST 预设已导入</h2><button class="studio-btn quiet" value="cancel" aria-label="关闭">✕</button></header>
      <p>已导入预设「<b>${esc(data.preset?.name || '')}</b>」：共 ${ins.total_entries || 0} 条，当前开启 ${ins.enabled_count || 0} 条（含有效正文 ${ins.effective_count || 0} 条）。</p>
      <p>提取了 <b>${(data.regex_rules || []).length}</b> 条纯文本清洗正则（默认挂载到该预设）。</p>
      <label>体检提醒（可在清单里一键关掉不想要的部分）</label>${listHtml(warnLines)}
      <label>已自动跳过（不执行脚本 / 美化卡片）</label>${listHtml(data.dropped || [])}
      ${(data.notes || []).length ? `<label>说明</label>${listHtml(data.notes)}` : ''}
      <footer><button class="studio-btn primary" value="ok">进入体检清单勾选</button></footer></form>`;
    d.showModal();
  }

  async function open(tab = 'preset') {
    try {
      state.tab = tab;
      await loadAll();
      const want = state.current?.id || resolvedPresetIdForCurrent() || state.presets[0]?.id || '';
      state.dirty = false;
      if (want && state.presets.some(p => p.id === want)) {
        const data = await req(`/api/theater/presets/${encodeURIComponent(want)}`);
        state.current = data.preset;
        state.inspection = data.inspection;
      } else {
        state.current = null;
        state.inspection = null;
      }
      render();
      document.getElementById('studioMenu')?.removeAttribute('open');
      if (!dialog().open) dialog().showModal();
      if (state.current && state.tab === 'preset') schedulePreview(true);
    } catch (err) {
      toast('打开预设管理失败：' + err.message);
    }
  }

  function mount() {
    const basics = document.querySelector('.studio-menu-basics');
    if (basics && !document.getElementById('presetMenuBtn')) {
      basics.insertAdjacentHTML('beforeend', '<button type="button" class="studio-btn" id="presetMenuBtn" title="导入 SillyTavern 文风预设与纯文本清洗正则">预设与正则</button>');
      document.getElementById('presetMenuBtn').addEventListener('click', () => open('preset'));
    }
    loadAll().then(() => {
      if (state.regexRules.some(r => !r.disabled && (r.markdown_only || (!r.markdown_only && !r.prompt_only)))) {
        refreshDialogueDisplay();
      }
    }).catch(() => {});
  }

  return {
    open,
    mount,
    formatDisplay,
    compileRegex,
    compilePikeRegex,
    checkRegexSafety,
    applyRegexRule,
    applyRegexRuleWithMeta,
    _esc: esc,
    _state: state,
  };
})();
TheaterPreset.mount();
