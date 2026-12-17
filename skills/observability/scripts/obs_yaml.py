"""Leitor de YAML sem dependências externas, para os scripts da skill observability.

Usa PyYAML se estiver instalado. Caso contrário, usa um parser mínimo que cobre o subconjunto de YAML
usado pelos templates da skill: mapeamentos e listas em bloco, listas e mapas inline ([a, b], {a: b}),
strings com aspas simples/duplas, block scalars (| e >, com - ou +), comentários, números, booleanos e null.
Não cobre âncoras, aliases, tags nem chaves complexas — se precisar, instale PyYAML.
"""
from __future__ import annotations

import re
from typing import Any, List, Optional, Tuple

__all__ = ["load", "load_all", "YamlError"]


class YamlError(ValueError):
    pass


def load(text: str) -> Any:
    try:
        import yaml  # type: ignore
        return yaml.safe_load(text)
    except ImportError:
        return _MiniParser(text).parse()


def load_all(text: str) -> List[Any]:
    try:
        import yaml  # type: ignore
        return [d for d in yaml.safe_load_all(text) if d is not None]
    except ImportError:
        docs = re.split(r"^---[ \t]*$", text, flags=re.M)
        return [d for d in (_MiniParser(chunk).parse() for chunk in docs) if d is not None]


# --------------------------------------------------------------------------- parser mínimo

_INT = re.compile(r"^[-+]?(0|[1-9][0-9_]*)$")
_FLOAT = re.compile(r"^[-+]?([0-9][0-9_]*)?\.[0-9]+([eE][-+]?[0-9]+)?$|^[-+]?[0-9]+[eE][-+]?[0-9]+$")


def _strip_comment(line: str) -> str:
    """Remove comentário que começa com '#' fora de aspas (precedido de espaço ou no início)."""
    out = []
    quote: Optional[str] = None
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            out.append(ch)
            if ch == quote:
                if quote == "'" and i + 1 < len(line) and line[i + 1] == "'":
                    out.append("'")
                    i += 1
                elif quote == '"' and i > 0 and line[i - 1] == "\\":
                    pass
                else:
                    quote = None
        else:
            if ch in "'\"" and (i == 0 or line[i - 1] in " \t[{,:-"):
                quote = ch
                out.append(ch)
            elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
                break
            else:
                out.append(ch)
        i += 1
    return "".join(out).rstrip()


def _scalar(token: str) -> Any:
    t = token.strip()
    if t == "":
        return None
    if t[0] == '"' and t[-1] == '"' and len(t) >= 2:
        body = t[1:-1]
        return bytes(body, "utf-8").decode("unicode_escape") if "\\" in body else body
    if t[0] == "'" and t[-1] == "'" and len(t) >= 2:
        return t[1:-1].replace("''", "'")
    low = t.lower()
    if low in ("null", "~"):
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    if _INT.match(t):
        return int(t.replace("_", ""))
    if _FLOAT.match(t):
        return float(t.replace("_", ""))
    return t


def _split_flow(body: str) -> List[str]:
    """Divide o conteúdo de [..] ou {..} por vírgulas de nível superior."""
    parts, depth, quote, cur = [], 0, None, []
    i = 0
    while i < len(body):
        ch = body[i]
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
            cur.append(ch)
        elif ch in "[{":
            depth += 1
            cur.append(ch)
        elif ch in "]}":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts


def _split_key(text: str) -> Optional[Tuple[str, str]]:
    """Separa 'chave: valor' respeitando aspas. Retorna None se não for par chave/valor."""
    quote = None
    depth = 0
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in "'\"" and i == 0:
            quote = ch
            continue
        if ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == ":" and depth == 0 and (i + 1 == len(text) or text[i + 1] in " \t"):
            key = text[:i].strip()
            return (_scalar(key) if key[:1] in "'\"" else key), text[i + 1:].strip()
    return None


def _flow(token: str) -> Any:
    t = token.strip()
    if t.startswith("[") and t.endswith("]"):
        return [_flow(p) for p in _split_flow(t[1:-1])]
    if t.startswith("{") and t.endswith("}"):
        out = {}
        for p in _split_flow(t[1:-1]):
            kv = _split_key(p)
            if kv is None:
                raise YamlError(f"mapa inline inválido: {p!r}")
            out[kv[0]] = _flow(kv[1]) if kv[1] else None
        return out
    return _scalar(t)


class _MiniParser:
    def __init__(self, text: str):
        self.raw = text.splitlines()
        self.lines: List[Tuple[int, str, int]] = []  # (indent, content, raw_index)
        for idx, raw in enumerate(self.raw):
            if raw.strip().startswith("---") and raw.strip() == "---":
                continue
            content = _strip_comment(raw)
            if not content.strip():
                continue
            indent = len(content) - len(content.lstrip(" "))
            self.lines.append((indent, content.strip(), idx))

    def parse(self) -> Any:
        if not self.lines:
            return None
        value, i = self._block(0, self.lines[0][0])
        if i != len(self.lines):
            raise YamlError(f"conteúdo inesperado na linha {self.lines[i][2] + 1}: {self.lines[i][1]!r}")
        return value

    # -- blocos
    def _block(self, i: int, indent: int) -> Tuple[Any, int]:
        content = self.lines[i][1]
        if content == "-" or content.startswith("- "):
            return self._list(i, indent)
        return self._map(i, indent)

    def _list(self, i: int, indent: int) -> Tuple[list, int]:
        out = []
        while i < len(self.lines):
            ind, content, raw_idx = self.lines[i]
            if ind != indent or not (content == "-" or content.startswith("- ")):
                break
            rest = content[1:].strip()
            if rest == "":
                if i + 1 < len(self.lines) and self.lines[i + 1][0] > indent:
                    val, i = self._block(i + 1, self.lines[i + 1][0])
                else:
                    val, i = None, i + 1
                out.append(val)
                continue
            if rest[0] in "[{\"'" and _split_key(rest) is None:
                out.append(_flow(rest))
                i += 1
                continue
            if _split_key(rest) is not None:
                # item é um mapa que começa na mesma linha: reindenta virtualmente
                child_indent = indent + (len(content) - len(rest))
                self.lines[i] = (child_indent, rest, raw_idx)
                val, i = self._map(i, child_indent)
                out.append(val)
                continue
            out.append(_flow(rest))
            i += 1
        return out, i

    def _map(self, i: int, indent: int) -> Tuple[dict, int]:
        out: dict = {}
        while i < len(self.lines):
            ind, content, raw_idx = self.lines[i]
            if ind < indent:
                break
            if ind > indent:
                raise YamlError(f"indentação inesperada na linha {raw_idx + 1}: {content!r}")
            if content.startswith("- "):
                break
            kv = _split_key(content)
            if kv is None:
                raise YamlError(f"esperado 'chave: valor' na linha {raw_idx + 1}: {content!r}")
            key, rest = kv
            if rest == "":
                nxt = self.lines[i + 1] if i + 1 < len(self.lines) else None
                if nxt and nxt[0] > indent:
                    out[key], i = self._block(i + 1, nxt[0])
                elif nxt and nxt[0] == indent and (nxt[1] == "-" or nxt[1].startswith("- ")):
                    out[key], i = self._list(i + 1, indent)
                else:
                    out[key], i = None, i + 1
            elif re.match(r"^[|>][-+]?[0-9]?$", rest):
                out[key], i = self._block_scalar(i, indent, rest)
            else:
                out[key] = _flow(rest)
                i += 1
        return out, i

    def _block_scalar(self, i: int, indent: int, header: str) -> Tuple[str, int]:
        raw_start = self.lines[i][2] + 1
        # block scalars precisam das linhas cruas (comentários e linhas vazias fazem parte do texto)
        body: List[str] = []
        j = raw_start
        block_indent = None
        while j < len(self.raw):
            raw = self.raw[j]
            if raw.strip() == "":
                body.append("")
                j += 1
                continue
            ind = len(raw) - len(raw.lstrip(" "))
            if ind <= indent:
                break
            if block_indent is None:
                block_indent = ind
            body.append(raw[block_indent:] if ind >= block_indent else raw.lstrip(" "))
            j += 1
        while body and body[-1] == "":
            body.pop()
        if header.startswith(">"):
            text = " ".join(line.strip() for line in body if line.strip())
        else:
            text = "\n".join(body)
        if "-" not in header:
            text += "\n"
        # avança i até a primeira linha estruturada depois do bloco
        k = i + 1
        while k < len(self.lines) and self.lines[k][2] < j:
            k += 1
        return text, k
