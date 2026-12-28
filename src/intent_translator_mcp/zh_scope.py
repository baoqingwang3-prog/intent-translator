"""Offset-preserving lexical and scope views. No network, training or text cache.

The dictionary is the complete jieba 0.42.1 frequency/POS table (see the
adjacent license and scripts/build_zh_words.py). Only dictionary shards are
cached. A span in a control view always indexes the original Python string.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
from pathlib import Path
import re
from zipfile import ZipFile

_TOTAL = math.log(60101967)
_HAN = re.compile(r"[\u3400-\u9fff]+")
# Separate right-hand discourse moves, not coordinated objects of a shared verb.
_SWITCH = re.compile(r"但是|(?<!不)但(?!是|凡)|不过(?=要|请|可以|只|别)|而是|随后|然后|也(?=别|不要)")
_BOUND = re.compile(r"[，,；;。！？!?\r\n]")
# Productive preverbal particles can join a cue in the lexicon.
_PREFIX = re.compile(r"(?:现在|暂时|暂|先|再|千万|可|就|还是|请|也|都|你|您|我|咱们|真|一定|最好)+$")
_REMIND = re.compile(r"(?:不要|别)忘(?:记|了)?(?=.{1,})")
_CUES = re.compile(r"不得|不要|不许|禁止|不准|无需|别|不")
_MARK = "\ufffc"


@dataclass(frozen=True)
class Word:
    start: int
    end: int
    text: str
    tag: str


@lru_cache(maxsize=1)
def _archive():
    return ZipFile(Path(__file__).with_name("zh_words.zip"))


@lru_cache(maxsize=192)
def _bucket(key):
    data = {}
    archive = _archive()
    if str(key) in archive.NameToInfo:
        for row in archive.read(str(key)).decode("utf8").splitlines():
            word, count, pos = row.split()
            data[word] = math.log(int(count)) - _TOTAL, pos
    return data


def words(text: str, offset: int = 0):
    """Maximum log-likelihood lexical path, with single-codepoint OOV edges."""
    for block in _HAN.finditer(text):
        chars = block[0]
        n = len(chars)
        route = [(0.0, n, "")] * (n + 1)
        for i in range(n - 1, -1, -1):
            lex = _bucket(ord(chars[i]) % 1024)
            best = (route[i + 1][0] - _TOTAL, i + 1, "x")
            for end in range(i + 1, min(i + 16, n) + 1):
                entry = lex.get(chars[i:end])
                if entry:
                    best = max(best, (route[end][0] + entry[0], end, entry[1]))
            route[i] = best
        i = 0
        while i < n:
            _, end, pos = route[i]
            start = offset + block.start()
            yield Word(start + i, start + end, chars[i:end], pos)
            i = end


_ALTERNATIVE = re.compile(r"(?P<verb>[\u3400-\u9fff]{1,3})(?P<cue>不)(?P=verb)")


def inquiry(view):
    # A-not-A questions present alternatives. Do not issue either action.
    return any(m["verb"] in {"要", "能", "可", "该", "应该", "可以", "需", "需要", "能否"}
               or any(w.tag.startswith("v") and w.text == m["verb"] for w in words(m["verb"]))
               for m in _ALTERNATIVE.finditer(view))


def cue_view(surface: str) -> str:
    """Suppress only non-directive cue positions, never remove object bytes."""
    if not _FORCE.search(surface):
        return surface
    chars = list(surface)
    for m in _ALTERNATIVE.finditer(surface):
        if inquiry(m[0]):
            chars[m.start("cue")] = _MARK
    for block in _HAN.finditer(surface):
        if "别" not in block[0]:
            continue
        tokens = list(words(block[0], block.start()))
        for index, w in enumerate(tokens):
            for m in re.finditer("别", w.text):
                at = w.start + m.start()
                left = surface[w.start:at]
                if left and not _PREFIX.fullmatch(left):
                    chars[at] = _MARK
                elif (w.text == "别" and 2 <= index < len(tokens) - 1
                      and tokens[index - 2].tag == "p" and tokens[index - 2].text in {"按", "按照", "依", "依据"}
                      and len(tokens[index - 1].text) == 1 and tokens[index - 1].tag.startswith("n")
                      and tokens[index + 1].tag == "n"):
                    # Attribute nominalization inside a prepositional phrase.
                    chars[at] = _MARK
                elif (not left and w.text == "别" and at > block.start()
                      and surface[at-1:at+1] in _bucket(ord(surface[at-1]) % 1024)
                      and not _PREFIX.fullmatch(surface[at-1:at])):
                    # Competing left parse, e.g. a noun that can absorb the
                    # first half of a compound. Prefer a command before a verb.
                    # Bound lookahead even for adversarial, repeated cues.
                    following = next(words(surface[at+1:min(block.end(), at+17)]), None)
                    if following and (following.tag.startswith(("n", "r", "c", "p"))
                                      or following.text.startswith("是否")):
                        chars[at] = _MARK
                elif not left and len(w.text) > 1 and w.tag.startswith(("r", "m", "q", "n", "a")):
                    # Nominal/pronominal readings, e.g. another person or object.
                    # Do not suppress an adjacent action with a verbal reading.
                    rest = w.text[1:]
                    tag = _bucket(ord(rest[0]) % 1024).get(rest, (0, ""))[1]
                    if w.tag == "r" or (w.tag == "n" and not tag.startswith("v")) or (w.tag in ("n", "a") and tag.startswith(("q", "n", "m", "x")) and not tag.startswith("nr")):
                        chars[at] = _MARK
    for a, b, _ in operators(surface):
        chars[a:b] = _MARK * (b - a)
    # Re-evaluate grammatical force after lexical and scope masking.
    for head in forces("".join(chars)):
        if head.kind != "limit":
            chars[head.start:head.end] = _MARK * (head.end - head.start)
    for m in _REMIND.finditer(surface):
        chars[m.start()] = _MARK
    return "".join(chars)


def breaks(view: str):
    """Switches that actually terminate a negative scope. Keep conditional 但 clauses."""
    if not _CUES.search(view):
        return
    start = 0
    for m in re.finditer(_BOUND.pattern + "|" + _SWITCH.pattern, view):
        if _BOUND.fullmatch(m[0]):
            if (m[0] in "，," and _CUES.search(view, start, m.start())
                    and (re.match(r"\s*(?:但|只(?:要|需|做|改|删除|修改)|可以|允许|还要|同时要求)", view[m.end():])
                         or dependent(view[m.end():]) or _CUES.match(view, m.end()))):
                yield m.start(), m.end()
            start = m.end()
        elif _CUES.search(view, start, m.start()) and not view[start:m.start()].endswith("不"):
            yield m.start(), m.end()
            start = m.end()


def bounded(view: str) -> str:
    out = list(view)
    for start, end in breaks(view):
        out[start:end] = "；" * (end - start)
    return "".join(out)


def _parallel_moves(original: str, view: str):
    """Find contrasting VO,VO pairs without authorizing an isolated object.

    A repeated predicate with two distinct overt arguments can start a
    positive clause after a negative one. Nominal lists, clausal complements,
    questions and further modalities do not supply that evidence.
    """
    if not _CUES.search(view):
        return
    prev = None
    for part in _CLAUSE.finditer(view):
        left, prev = prev, part
        if left is None or view[left.end():part.start()] not in (",", "，"):
            continue
        cue = _FORCE.search(left[0])
        if not cue or dependent(left[0].strip()):
            continue
        begin = cue.end()
        while begin < len(left[0]) and left[0][begin].isspace():
            begin += 1
        v = next(words(left[0][begin:begin+16]), None)
        if not v or v.start or not v.tag.startswith("v"):
            continue
        head = re.match(r"\s*(?:只\s*)?" + re.escape(v.text), part[0])
        if not head or view[part.end():part.end()+1] in ("?", "？"):
            continue
        if not left[0].startswith(v.text, begin):
            continue
        a = original[left.start()+begin+len(v.text):left.end()].strip()
        b = original[part.start()+head.end():part.end()].strip()
        if not a or not b or a == b:
            continue
        tail = part[0][head.end():]
        if (_FORCE.search(tail) or any(w.tag.startswith(("v", "d", "u", "y", "c"))
                                      for w in words(tail))):
            continue
        yield left.end(), part.start()


def control_units(original: str, masked: str):
    start = 0
    view = cue_view(masked)
    # The first predicate can be affirmative before a later veto.
    vetoes = [(m.end(), m.end()) for m in re.finditer(
        r"(?:后|再|并且|并|同时)(?=(?:先)?(?:不要|不得|别|禁止))", view)]
    boundaries = set(breaks(view)) | set(vetoes) | set(_parallel_moves(original, view))
    # A complete guard + consequent can be followed by independent
    # negative predicates. Do not let a deferred action absorb them.
    # A bare guard ("如果失败，不发布") still governs its consequent.
    if dependent(view.lstrip()):
        first = _CLAUSE.search(view)
        if first and re.search(r"(?:后|才|再).+\S", first[0]):
            for a, b in bare_limits(view):
                if a <= first.end():
                    continue
                sep = a
                while sep and view[sep-1] in " \t":
                    sep -= 1
                if sep and view[sep-1] in ",，":
                    boundaries.add((sep-1, a))
    for i, j in sorted(boundaries):
        if i < start:
            continue
        if original[start:i].strip() and not _SWITCH.fullmatch(original[start:i].strip()):
            yield original[start:i].strip()
        start = j
    if original[start:].strip():
        yield original[start:].strip()


def bare_limits(view: str):
    """Only matrix bare 不 + predicate, never 不 in an embedded description."""
    if "不" not in view:
        return
    for part in re.finditer(r"[^，,；;。！？!?\n]+", view):
        s = part[0].strip()
        if not s.startswith("不") or len(s) < 2:
            continue
        tokens = list(words(s))
        if not tokens:
            continue
        # Select an imperative reading only with an overt action predicate.
        # A free-standing factual "not" has no imperative force by itself.
        glued = tokens[0].text == "不用" and len(s) > 2
        if not glued and tokens[0].text != "不":
            continue
        head = next((t for t in tokens[1:] if t.tag != "d"), None)
        if not glued and not (head and (head.tag.startswith("v") or
                              (len(tokens) > 2 and any(w.tag.startswith("v") for w in tokens[2:])))
                              and head.text not in
                              {"是", "要", "会", "知道", "确定", "存在", "需要"}):
            continue
        # Attributive clauses and open questions do not license a veto.
        if re.search(r"的(?:任务|科研|数据|文件|要求|问题)|(?:吗|么|呢)$", s):
            continue
        # Interrogative evidence and subjective reports are not commands.
        if not glued and any(t.tag == "r" and re.match(r"哪|何|怎么|为什么|什么|如何", t.text)
                             for t in tokens[1:]):
            continue
        if (not glued and head and head.tag == "v" and len(tokens) > 2
                and tokens[2].tag == "r" and tokens[2].text.startswith(("这", "那"))):
            # Descriptions with a deictic object have no inherent directive force.
            # Existing explicit prohibitions are handled by the action parser.
            continue
        start = part.start() + part[0].index(s)
        yield start, start + len(s)



def after_prerequisite(text):
    return bool(re.match(r"\s*[^，,；;。！？!?\n]{1,36}后(?:再|才)", text))


def dependent(text):
    return bool(re.match(r"\s*(?:若|如果|仅在|只有|除非|一旦)", text)) or after_prerequisite(text)


def same_restriction(left, right):
    """De-duplicate overlapping parse projections, not different object scopes."""
    if left.get("type") != "prohibited-action":
        return True
    a, b = left.get("text", "").strip(), right.get("text", "").strip()
    if not _HAN.search(a + b):
        return True
    return a in b or b in a


_QUOTES = {"“": "”", "‘": "’", "「": "」", "『": "』", "《": "》", "〈": "〉",
           "﹁": "﹂", "﹃": "﹄", "«": "»", '"': '"', "'": "'"}
_GRAVE = chr(96)


def quotation_ranges(text):
    """Only closed spans are data. A malformed opening must not eat a later veto.

    Balance paired punctuation independently of opaque Markdown and escaped
    strings. Keep completed children even if an outer quotation was not closed.
    """
    stack, ranges = [], []
    i = 0
    while i < len(text):
        mark = text[i]
        begin = i
        i += 1
        if mark == "\\" and i < len(text) and text[i] in ("'", '"', "\\", _GRAVE):
            i += 1
            continue
        if mark == _GRAVE:
            while i < len(text) and text[i] == _GRAVE:
                i += 1
            mark = text[begin:i]
        if stack and mark == stack[-1][0]:
            if mark == "'" and i < len(text) and text[i].isalnum():
                continue
            _, start = stack.pop()
            ranges.append((start, i))
        elif stack and stack[-1][0].startswith(_GRAVE):
            continue
        elif mark.startswith(_GRAVE):
            stack.append((mark, begin))
        elif mark in _QUOTES:
            if mark == "'" and begin and (text[begin - 1].isalnum() or text[begin - 1] == "_"):
                continue
            stack.append((_QUOTES[mark], begin))
    # Children overlap their parents. A coverage sweep avoids quadratic work.
    if ranges:
        changes = [0] * (len(text) + 1)
        for a, b in ranges:
            changes[a] += 1
            changes[b] -= 1
        depth = 0
        for j, delta in enumerate(changes):
            if not depth and delta:
                start = j
            depth += delta
            if not depth and delta:
                yield start, j


def mask_quotes(text):
    out = list(text)
    for start, end in quotation_ranges(text):
        out[start:end] = " " * (end - start)
    return "".join(out)


# Quantifier scope and modal negation are distinct from negating an action.
# In particular ¬ONLY(A) does not entail ¬A, nor grant permission to do A.
_OPERATOR = re.compile(r"(?P<necessity>不得不|不能不|不可不)|"
                       r"(?P<focus>(?:别|不要|不得|不能|不应)(?:只(?:是|有)?|光|仅(?:仅)?)(?!有的))|"
                       r"(?P<open_set>不(?:局限|限)(?:于|定于)?(?=\w|$))")


def operators(view):
    for match in _OPERATOR.finditer(view):
        yield match.start(), match.end(), match.lastgroup


def has_operator(view):
    return _OPERATOR.search(view) is not None


# Modal force is evaluated on the matrix clause, not the individual character.
# Distinguish questions about an event, completed events, embedded denials
# and negative permission. The original command is never reconstructed.
_CLAUSE = re.compile(r"[^，,。；;！？!?\r\n]+")
_FORCE = re.compile(r"严禁|禁止|不得|请勿|切勿|勿|不许|不准|不允许|不可以|不能|不要|别|不用|不进行|不")
_WH = re.compile(r"为什么|为何|怎样|如何|怎么|谁(?:说|让|要求)|"
                 r"(?:解释|说明|分析|调查|核查).*(?:原因|理由)")
_DENIAL = re.compile(r"(?:未曾|没有|并未|并非|从未|不是)(?:明确|表示|说过)?$")
_AUX = re.compile(r"(?:本|这)(?:一)?(?:轮|次|回|批)|(?:暂时|现在|先|暂|请|均|都|再|也)")
_PERMISSION = {"不得", "严禁", "切勿", "不允许", "不可以", "不能", "不用", "不进行"}


@dataclass(frozen=True)
class Force:
    start: int
    end: int
    scope_end: int
    kind: str


def forces(view):
    """Locate scoped modal heads. A negated permission isn't a positive grant."""
    for clause in _CLAUSE.finditer(view):
        s = clause[0]
        match = _FORCE.search(s)
        if not match:
            continue
        i, j = match.span()
        left, cue, right = s[:i], match[0], s[j:]
        if not right.strip():
            continue
        kind = None
        if ((cue in ("不", "不用", "不能") and left and _WH.search(s))
                or (cue in ("不", "不用", "不能") and s.rstrip().endswith(("吗", "么", "呢")))
                or (re.search(r"谁(?:说|让|要求)", left) and s.rstrip().endswith(("吗", "么", "呢")))):
            kind = "question"
        elif _DENIAL.search(left) and cue in ("禁止", "严禁", "不许", "不准", "不得"):
            kind = "reported"
        elif (cue == "不" and "了" in right and not right.endswith("了")
              and any(t.tag == "ul" for t in words(right))):
            kind = "aspect"
        elif cue in _PERMISSION:
            # For ability ("不能") and degree of necessity ("不用"), require
            # a permission frame or an explicit task/time operator. Standalone
            # bare forms remain subject to the syntactic tests in bare_limits.
            if cue == "不能":
                if re.search(r"未经|许可|授权|同意|确认|允许|之前|以前", left):
                    kind = "limit"
            elif cue == "不用":
                if left and _AUX.fullmatch(left.strip()) and not right.endswith(("吗", "么", "呢")):
                    kind = "limit"
            elif cue != "不得" or not right.startswith("不"):
                kind = "limit"
        if kind:
            yield Force(clause.start()+i, clause.start()+j, clause.end(), kind)


def noncommand(view):
    # A subordinate event is not asserted when its governing speech act
    # is denied. Keep the possible action visible, with no current effect.
    return bool(re.search(
        r"(?:没(?:有)?|从未|并未|不是)(?:说过?|要求|让|叫|请|同意|批准|授权)(?:你|您|要|过|去|可以|允许)*"
        r"|(?:不用|无需|不要|别)(?:再)?(?:担心|害怕|误以为|以为)", view)
        or any(h.kind != "limit" for h in forces(view)))
