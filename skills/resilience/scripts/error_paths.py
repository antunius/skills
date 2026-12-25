"""Where the error of a call goes, read from the text of one method (used by scan_risks.py and failure_points.py).

Every function receives a masked body (comments and strings blanked, same positions as the original) and the
position of a call in it. Heuristic, like the rest of the scan: confirm in the code.
"""
from __future__ import annotations

import re
from typing import Any, List, Optional, Sequence, Tuple

# The catch does something besides logging: rethrows, exits, compensates or records the state.
HANDLED_CATCH = re.compile(
    r"\bthrow\b|\breturn\b|\bcontinue\b|\.\s*save\w*\s*\(|\bset\w*(?:Status|Estado)\w*\s*\(|"
    r"pendent|pending|falh\w*\s*\(|fail\w*\s*\(|compensa|estorn|refund|outbox|reagend|retry", re.I)
# Inserting and ignoring the duplicate is the idempotency idiom, not a swallowed error.
DUPLICATE_CATCH = re.compile(r"DuplicateKey|DataIntegrityViolation|ConstraintViolation|OptimisticLock")
OTHER_CATCH = re.compile(r"\(\s*(?:final\s+)?(?:\w+\s*:\s*)?(?:InterruptedException|Json\w*Exception)\b")
LOG_CALL = re.compile(r"\b(?:log|logger|LOG|LOGGER)\s*\.\s*\w+\s*(?=\()")
ERROR_ANSWER = re.compile(r"internalServerError|badGateway|SERVICE_UNAVAILABLE|BAD_GATEWAY|GATEWAY_TIMEOUT|"
                          r"INTERNAL_SERVER_ERROR|status\s*\(\s*5\d\d|ProblemDetail|\b(?:Mono|Flux)\s*\.\s*error\s*\(")
BACKGROUND = re.compile(
    r"\b(?:runAsync|supplyAsync)\s*\(|\b\w*(?:[eE]xecutor\w*|[pP]ool|[sS]cheduler)\s*\.\s*(?:submit|execute|schedule)\s*\(|"
    r"\bnew\s+Thread\s*\(|\bThread\s*\.\s*(?:startVirtualThread|ofVirtual\s*\(\s*\)\s*\.\s*start)\s*\(")
AWAITED = re.compile(r"\.\s*(?:join|get|exceptionally|exceptionallyCompose|handle|whenComplete|await|orTimeout\w*)\s*\(")
FUTURE = re.compile(r"\b(?:Completable|Listenable|Scheduled)?Future\b|\bCompletionStage\b|\b(?:Mono|Flux|Uni|Multi|Deferred)\b")
RUNS_LAMBDA = re.compile(r"\b(?:forEach\w*|ifPresent\w*|runAsync|submit|execute|Thread)\s*\([^()]*$")


def match_brace(masked: str, open_idx: int, open_ch: str = "{", close_ch: str = "}") -> int:
    """Index of the closing character matching masked[open_idx] (or len-1 if it does not close)."""
    depth = 0
    for i in range(open_idx, len(masked)):
        ch = masked[i]
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
    return len(masked) - 1


def without_logs(text: str) -> str:
    """Drops log calls, fluent ones included: `log.error("will retry")` handles nothing."""
    out, pos = [], 0
    for m in LOG_CALL.finditer(text):
        if m.start() < pos:
            continue
        out.append(text[pos:m.start()])
        pos = match_brace(text, m.end(), "(", ")") + 1
        more = re.match(r"\s*\.\s*\w+\s*(?=\()", text[pos:])
        while more:
            pos = match_brace(text, pos + more.end(), "(", ")") + 1
            more = re.match(r"\s*\.\s*\w+\s*(?=\()", text[pos:])
    return "".join(out) + text[pos:]


def handling(text: str, methods: Sequence[Any] = ()) -> str:
    """What the error handling really does: no logs or comments, and helpers of the same class replaced by their bodies."""
    clean = lambda t: without_logs(re.sub(r"(?<!:)//[^\n]*|/\*.*?\*/", "", t, flags=re.S))  # noqa: E731
    text = clean(text)
    for helper in methods:
        call = re.compile(r"(?<![\w.])(?:this\s*\.\s*)?" + re.escape(helper.name) + r"\s*\(")
        if call.search(text):
            text = call.sub(" (", text) + " ; " + re.sub(r"\breturn\b", "", clean(helper.body))
    return text


def statement(body: str, pos: int) -> Tuple[int, int]:
    """(start, end) of the statement around `pos`, without leaving the block or the argument list it is in."""
    depth, start = 0, pos
    while start > 0:
        ch = body[start - 1]
        if ch in ")]}":
            if ch == "}" and depth == 0:
                break
            depth += 1
        elif ch in "([{":
            if depth == 0:
                break
            depth -= 1
        elif ch == ";" and depth == 0:
            break
        start -= 1
    depth, end = 0, pos
    while end < len(body):
        ch = body[end]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth < 0:
                break
        elif ch == ";" and depth == 0:
            break
        end += 1
    return start, end


def call_end(body: str, pos: int) -> int:
    """Index of the ')' that closes the call starting at `pos`."""
    paren = body.find("(", pos)
    return match_brace(body, paren, "(", ")") if paren >= 0 else len(body) - 1


def discarded(body: str, pos: int, kotlin: bool = False) -> bool:
    """Is the result of the call at `pos` thrown away (statement on its own, or a variable nobody reads)?"""
    end = call_end(body, pos)
    before = re.sub(r"\bthis\s*\.\s*$", "", body[:pos])
    after = body[end + 1:]
    assigned = re.search(r"[\w>\]]\s+(\w+)\s*(?::\s*[\w<>?]+\s*)?=\s*$", before)
    if assigned and re.match(r"\s*(?:;|\n|$)", after):
        return not re.search(r"\b" + re.escape(assigned.group(1)) + r"\b", after)
    if kotlin and re.search(r"(?:^|\n)[ \t]*$", before) and re.match(r"[ \t]*(?:\n|;)", after):
        return bool(after.strip())                           # the last expression may be the block's value
    head = before.rstrip()
    if head.endswith("->"):
        return bool(re.match(r"\s*\)", after)) and bool(RUNS_LAMBDA.search(re.sub(r"\(\s*[\w\s,]*\)\s*->$|\w+\s*->$", "", head)))
    alone = not head or head[-1] in ";{}" or bool(re.search(r"\belse$", head)) or \
        (head[-1] == ")" and bool(re.search(r"\b(?:if|for|while)\s*\($", head[:_open_paren(head) + 1])))
    return alone and bool(re.match(r"\s*;", after))


def _open_paren(text: str) -> int:
    """Index of the '(' that matches the ')' at the end of `text`."""
    depth = 0
    for i in range(len(text) - 1, -1, -1):
        depth += {")": 1, "(": -1}.get(text[i], 0)
        if depth == 0:
            return i
    return -1


def background_spans(body: str) -> List[Tuple[int, int]]:
    """Blocks that run in another thread and whose result nobody waits for."""
    out = []
    for m in BACKGROUND.finditer(body):
        end = match_brace(body, m.end() - 1, "(", ")")
        a, b = m.start(), end
        awaited = False
        while not awaited:                                   # allOf(runAsync(..)).join(): look at the outer calls too
            start, stop = statement(body, a)
            awaited = bool(AWAITED.search(body[b + 1:stop])) or bool(re.match(r"\s*return\b", body[start:a]))
            var = re.search(r"(\w+)\s*(?::\s*[\w<>?]+\s*)?=\s*(?:\w+\s*\.\s*)?$", body[start:a])
            if var and re.search(r"\b" + re.escape(var.group(1)) + r"\b", body[stop:]):
                awaited = True
            if awaited or start == 0 or body[start - 1] != "(":
                break
            a, b = start - 1, match_brace(body, start - 1, "(", ")")
        if not awaited:
            out.append((m.start(), end))
    return out


def reactive_end(body: str, original: str, pos: int, methods: Sequence[Any] = ()) -> Optional[str]:
    """'swallowed' or 'background' when the reactive/fluent chain of the call hides its own error."""
    _, stop = statement(body, pos)
    chain = body[pos:stop]
    for m in re.finditer(r"\.\s*(onErrorResume|onErrorReturn|onErrorComplete|onErrorContinue|onStatus)\s*\(", chain):
        close = match_brace(chain, m.end() - 1, "(", ")")
        args = handling(original[pos + m.end():pos + close], methods)
        if m.group(1) == "onStatus":
            if re.search(r"->\s*\{\s*\}\s*$", args):
                return "swallowed"
        elif not (HANDLED_CATCH.search(args) or ERROR_ANSWER.search(args)):
            return "swallowed"
    done = re.search(r"\.\s*(?:whenComplete|exceptionally|addCallback)\w*\s*\(", chain)
    if done:
        close = match_brace(chain, done.end() - 1, "(", ")")
        args = re.sub(r"\breturn\b", "", handling(original[pos + done.end():pos + close], methods))
        if not HANDLED_CATCH.search(args) and not re.search(r"\.\s*(?:join|get)\s*\(", chain[close:]):
            return "background"
        return "recorded"
    sub = re.search(r"\.\s*subscribe\s*\(", chain)
    if sub:
        args = chain[sub.end():match_brace(chain, sub.end() - 1, "(", ")")]
        depth, commas = 0, 0
        for ch in args:
            depth += {"(": 1, "{": 1, ")": -1, "}": -1}.get(ch, 0)
            commas += ch == "," and depth == 0
        if not commas:
            return "background"
    return None


def catch_spans(meth: Any, methods: Sequence[Any] = ()) -> List[Tuple[int, int, str, int, int]]:
    """(try start, try end, verdict, catch start, catch end) of each try that catches something.

    Verdicts, from worst to best: swallowed, default (returns false/null/empty), recorded, rethrown.
    """
    out, body = [], meth.masked_body
    rank = ("swallowed", "default", "recorded", "rethrown")
    for m in re.finditer(r"\btry\b[^{]*\{", body):
        end = match_brace(body, m.end() - 1)
        pos, verdicts, first = end + 1, [], end + 1
        while True:
            c = re.match(r"\s*catch\s*(\([^)]*\))\s*\{", body[pos:])
            if not c:
                break
            cend = match_brace(body, pos + c.end() - 1)
            if not DUPLICATE_CATCH.search(c.group(1)) and not OTHER_CATCH.search(c.group(1)):
                verdicts.append(_catch_verdict(handling(meth.body[pos + c.end():cend], methods)))
            pos = cend + 1
        if verdicts:
            out.append((m.end(), end, min(verdicts, key=rank.index), first, pos))
    for m in re.finditer(r"\brunCatching\s*\{", body):
        end = match_brace(body, m.end() - 1)
        _, stop = statement(body, m.start())
        if not re.search(r"getOrThrow|getOrElse|throw|onFailure|fold", body[end:stop]):
            out.append((m.end(), end, "swallowed", end, end))
    return out


def _catch_verdict(text: str) -> str:
    if re.search(r"\bthrow\b", text) or ERROR_ANSWER.search(text):
        return "rethrown"
    if HANDLED_CATCH.search(re.sub(r"\b(?:return|continue)\b", "", text)):
        return "recorded"
    if re.search(r"\breturn\s+[^;\s]|(?:^|[;{}]|\n)\s*[\w.]+\s*=[^=]", text):
        return "default"
    return "swallowed"                                       # includes `return;` and `continue`: nobody is told


def local_end(meth: Any, pos: int, methods: Sequence[Any] = ()) -> Optional[str]:
    """Where the error of the call at `pos` stops inside this method, or None if it leaves the method."""
    body = meth.masked_body
    hidden = reactive_end(body, meth.body, pos, methods)
    if hidden:
        return hidden
    spans = [(a, b, "background") for a, b in background_spans(body)] + [(a, b, v) for a, b, v, _, _ in catch_spans(meth, methods)]
    for _, _, verdict in sorted((s for s in spans if s[0] <= pos <= s[1]), key=lambda s: s[1] - s[0]):
        if verdict != "rethrown":
            return verdict
    return None


def is_async(src: Any, meth: Any) -> bool:
    """Does the method run detached from its caller, with nobody to receive the error?"""
    if re.search(r"@ApplicationModuleListener\b", meth.header):       # Spring Modulith keeps the event until it completes
        return False
    if re.search(r"@TransactionalEventListener\b", meth.header) and "BEFORE_COMMIT" not in meth.header:
        return True                                          # runs after the commit: Spring only logs the error
    by_class = re.search(r"@Async\b(?:\s*\([^)]*\))?(?=[^;{}]*\bclass\b)", src.masked)
    if not (re.search(r"@Async\b", meth.header) or by_class):
        return False
    return not FUTURE.search(meth.header[:meth.header.rfind(meth.name)])
