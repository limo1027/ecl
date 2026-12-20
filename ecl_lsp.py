#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""ECL 语言服务器 (LSP over stdio, JSON-RPC) — 按 ECL 0.1.0 语法文档实现"""
import json
import re
import sys
# ============ 词典（依据语法文档）============
KEYWORD_DOC = {
    # 变量定义
    "<-":    "Assignment (ECL uses <- instead of =)",
    "<->":   "Swap two variables",
    "define": "Declare a variable only, assigned null. define const FALLTHROUGH enables match fallthrough.",
    "ref":   "Pass by reference, sharing the underlying memory. Can only bind variables.",
    "const": "Constant modifier; modifying throws ConstChangingError",
    "public": "Attribute/DLL export visibility",
    "private": "Attribute visibility",
    # 控制流
    "if":    "Conditional branch; requires a closing end.",
    "elif":  "Additional condition branch; belongs to the if block and opens no new block.",
    "else":  "else branch; belongs to the if/try block and opens no new block.",
    "while": "Loop; requires a closing end.",
    "for":   "Iteration loop: for i in Iterable / for i in 1..10 / for 10:; requires a closing end.",
    "in":    "Used by for iteration",
    "match": "Pattern matching; case branches do not fall through by default; requires a closing end.",
    "case":  "match branch; belongs to the match block and opens no new block. Supports literals/types/multiple values/_/guards.",
    "break": "Exit the innermost loop; inside match it exits the match.",
    "continue": "Advance to the next loop iteration (not available inside match).",
    "goto":  "Jump to a label; cannot cross functions.",
    "label": "Define a jump label.",
    "is": "Tests whether the left value has the type of the right value",
    "and": "Logical AND operation",
    "or": "Logical OR operation",
    "not": "Logical NOT operation",
    # 函数
    "def":   "Define a function. With ':' it is a function body (requires end); with '->' and no ':' it is a dll_import declaration; the single-line function f(x) -> int <- expr returns automatically.",
    "return": "Return. With no value or none it returns none; return null or unknown is an error.",
    "yield": "Suspends the generator and yields a value: a function body containing yield returns a generator when called and must be iterated with for/list().",
    "global": "Access a global variable: global.x",
    "last":  "Access an outer (closure) variable: last.x",
    "self":  "The current instance, implicitly available and not occupying a parameter slot.",
    # 类
    "class": "Define a class: class a(b, c): inherits from b and c; requires a closing end. self is implicit.",
    "using": "Member import: after using obj you can access obj's members directly; no end required and it lasts until the end of the current block.",
    # 异常
    "try":     "Exception handling block; requires a closing end (try/except/else/finally share one end).",
    "except":  "Catch an exception; a type may be specified: except ZeroDivisionError:; belongs to the try block.",
    "finally": "Always executes whether or not an exception occurs; belongs to the try block.",
    "as":      "Bind a name in with: with expr as name",
    "with":    "Context management; calls __enter__/__leave__; requires a closing end.",
    "raise":   "Raise an exception.",
    # 导入
    "import": "Import a module. Members are exposed in a flat moduleName_memberName form; no dot access.",
    "from":   "Import selected functions from a module: from math import square",
    "dll_import": 'Import a DLL: "user32.dll": inside the block, def declares a function signature (without a body); requires a closing end.',
    "@@":     "Execute another language: @@py_py(code) desugars to py_py().__exec__(code). The corresponding module must be imported first.",
    # 特殊值
    "none":    "Explicit null value; the only null value usable as a right-hand value or return value.",
    "None":    "Same as none",
    "null":    "Null pointer/uninitialized. Cannot be used as a right-hand value or return value.",
    "unknown": "The value obtained from an undefined variable, with a compile-time warning. Cannot be used as a right-hand value or return value.",
    "True":    "Boolean true.",
    "False":   "Boolean false.",
    "true":    "Boolean true.",
    "false":   "Boolean false.",
}
TYPES = {
    "int":    "Arbitrary-precision integer",
    "i64":    "64-bit integer (fixed width, wraps on overflow)",
    "i32":    "32-bit integer (for Win32 structs)",
    "float":  "64-bit double-precision float (default)",
    "double": "128-bit high-precision float",
    "bool":   "True/False",
    "list":   "Dynamic array; supports list[int] or list[5] int",
    "dict":   "Ordered hash dictionary",
    "tuple":  "Immutable sequence",
    "code":   "Code string, runnable with run()",
    "str":    "String of arbitrary length",
    "cstr":   "C-style string (char*, for dll_import)",
    "ptr":    "Raw pointer (void*, for dll_import)",
    "wstr":   "The type of the wide string literal w\"...\"",
    "buffer": "Raw byte buffer created by new_buffer(n); supports indexed reads and writes",
    "generator": "Generator instance: __iter__ returns itself, __next__ yields one value at a time, exhaustion raises StopIteration",
    "none":   "Explicit null value",
    "null":   "Null pointer (cannot be used as a right-hand value)",
    "unknown": "Undefined value (cannot be used as a right-hand value)",
    "any":    "Any type",
    "struct": "Struct (only for dll_import signatures)",
    "public": "Modifier: public",
    "private": "Modifier: private",
    "const":  "Modifier: constant",
}
BUILTIN_FUNCS = {
    "print": "print(*args) -> none — Print arguments separated by spaces, followed by a newline",
    "write": "write(*args) -> none — Print arguments without a newline",
    "input": 'input(str prompt = "") -> str — Read one line',
    "eprint": "eprint(*args) -> none — Output to stderr",
    "int":   "int(any) -> int — Convert to integer",
    "float": "float(any) -> float — Convert to a 64-bit float",
    "double": "double(any) -> double — Convert to a 128-bit float",
    "str":   "str(any) -> str — Convert to string",
    "bool":  "bool(any) -> bool — Convert to truth value",
    "bi":    "bi(any) -> bi — Convert to BigInt",
    "type":  'type(any) -> str — Return the type name',
    "code":  "code(str) -> code — Convert a string to a code object",
    "len":   "len(any) -> int — Length (str/list/dict/tuple)",
    "range": "range(int stop) / range(int start, int stop, int step = 1) -> list",
    "list":  "list(any) -> list",
    "tuple": "tuple(any) -> tuple",
    "dict":  "dict(any) -> dict",
    "slice": "slice(list, int start, int end) -> list",
    "abs":   "abs(number) -> same type",
    "max":   "max(*args) -> any",
    "min":   "min(*args) -> any",
    "sum":   "sum(list) -> int/float",
    "pow":   "pow(base, exp) -> any",
    "sqrt":  "sqrt(x) -> float/double",
    "floor": "floor(x) -> int",
    "ceil":  "ceil(x) -> int",
    "round": "round(x, int digits = 0) -> float/double",
    "random": "random() -> float / random(int n) -> int",
    "free":  "free(any) -> null — Recursively free the object graph and set it to null",
    "clone": "clone(any) -> any — Deep copy",
    "id":    "id(any) -> int — Object identity",
    "hash":  "hash(any) -> int — Hash value",
    "exit":  "exit(int code = 0) -> never — Exit the program",
    "new_buffer": "new_buffer(int n) -> buffer — Create a new n-byte buffer",
    "sizeof": "sizeof(any) -> int — Byte size of a buffer/struct",
    "str_from_ptr": "str_from_ptr(int addr, int len = -1) -> str — Build a str from raw bytes read at a raw address as UTF-8",
    "Exception": "Exception(str msg = \"\") — Base exception",
    "ValueError": "Value error exception",
    "TypeError": "Type error exception",
    "IndexError": "Index out of range exception",
    "KeyError": "Missing key exception",
    "ZeroDivisionError": "Division by zero exception",
    "RuntimeError": "Runtime exception",
    "NameError": "Undefined name exception",
    "AttributeError": "Missing attribute exception",
    "ConstChangingError": "Constant modification exception",
    "SyntaxError": "Syntax error exception",
    "DllNotFoundError": "DLL load failure exception",
    "OSError": "System/IO error exception",
    "StopIteration": "Iteration finished signal: for catches it to exit the loop",
}
COMPLETION_KEYWORDS = list(KEYWORD_DOC.keys())
COMPLETION_TYPES = list(TYPES.keys())
COMPLETION_BUILTINS = list(BUILTIN_FUNCS.keys())
# ============ 正则 ============
# 块开语句（需要 end）
RE_BLOCK_DEF = re.compile(r'^\s*def\b.*:\s*(#.*)?$')      # def f(...):
RE_BLOCK_IF = re.compile(r'^\s*if\b.*:\s*(#.*)?$')
RE_BLOCK_WHILE = re.compile(r'^\s*while\b.*:\s*(#.*)?$')
RE_BLOCK_FOR = re.compile(r'^\s*for\b.*:\s*(#.*)?$')
RE_BLOCK_TRY = re.compile(r'^\s*try\s*:\s*(#.*)?$')
RE_BLOCK_CLASS = re.compile(r'^\s*class\b.*:\s*(#.*)?$')
RE_BLOCK_STRUCT = re.compile(r'^\s*struct\b.*:\s*(#.*)?$')
RE_BLOCK_DLLIMPORT = re.compile(r'^\s*dll_import\b.*:\s*(#.*)?$')
RE_BLOCK_MATCH = re.compile(r'^\s*match\b.*:\s*(#.*)?$')
RE_BLOCK_WITH = re.compile(r'^\s*with\b.*:\s*(#.*)?$')
# 不占块
RE_ELIF = re.compile(r'^\s*elif\b.*:\s*(#.*)?$')
RE_ELSE = re.compile(r'^\s*else\s*:\s*(#.*)?$')
RE_EXCEPT = re.compile(r'^\s*except\b.*:\s*(#.*)?$')
RE_FINALLY = re.compile(r'^\s*finally\s*:\s*(#.*)?$')
RE_CASE = re.compile(r'^\s*case\b.*:\s*(#.*)?$')
RE_USING = re.compile(r'^\s*using\b')
RE_LABEL = re.compile(r'^\s*label\s+[A-Za-z_]\w*\s*$|^\s*[A-Za-z_]\w*\s*:\s*$')
RE_END = re.compile(r'^\s*end\b')
RE_DEF_ANY = re.compile(r'^\s*def\b')
RE_WHOLE = re.compile(r'([A-Za-z_]\w*)\s*\(')
RE_STRING = re.compile(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'|`[^`]*`')
RE_TRIPLE = re.compile(r'"""(?:[^"]|"(?!""))*"""', re.S)
BLOCK_OPENERS = [
    (RE_BLOCK_DLLIMPORT, "dll_import"),
    (RE_BLOCK_DEF,       "def"),
    (RE_BLOCK_CLASS,     "class"),
    (RE_BLOCK_STRUCT,    "struct"),
    (RE_BLOCK_MATCH,     "match"),
    (RE_BLOCK_TRY,       "try"),
    (RE_BLOCK_WITH,      "with"),
    (RE_BLOCK_FOR,       "for"),
    (RE_BLOCK_WHILE,     "while"),
    (RE_BLOCK_IF,        "if"),
]


def strip_strings_and_comments(line):
    """去掉字符串字面量和注释，返回纯代码行（用于块分析）"""
    line = RE_TRIPLE.sub('""', line)
    line = RE_STRING.sub('""', line)
    line = re.sub(r'#.*$', '', line)
    line = re.sub(r'//.*$', '', line)
    return line.strip()
# ============ 分析 ============


def parse_defs(text):
    """收集函数定义: {名字: {line, col, detail, doc}}"""
    defs = {}
    lines = text.splitlines()
    for i, line in enumerate(lines):
        # 跳过字符串/注释行
        code = strip_strings_and_comments(line)
        m = re.match(
            r'^def\s+([A-Za-z_]\w*)\s*\(([^)]*)\)\s*(->\s*[\w\[\]\s,]+?)?\s*(<-.*|:)?\s*$', code)
        if m:
            name = m.group(1)
            params = ", ".join(p.strip()
                               for p in m.group(2).split(",") if p.strip())
            ret = m.group(3).strip() if m.group(3) else ""
            sig = f"def {name}({params})" + \
                (f" -> {ret[2:].strip()}" if ret else "")
            doc = []
            # 文档注释：往上看 ///
            j = i - 1
            while j >= 0 and lines[j].strip().startswith("///"):
                doc.insert(0, lines[j].strip()[3:].strip())
                j -= 1
            if doc:
                doc = "\n".join(doc)
            else:
                doc = "(Function defined in this file)"
            defs[name] = {"line": i, "col": line.index(name, line.index("def")),
                          "detail": sig, "doc": doc}
    return defs


def check_blocks(text):
    """块配对检查。块开: def/class/struct/dll_import/match/try/with/for/while/if
       不占块: elif/else/except/finally/case/using/label"""
    diags = []
    stack = []  # (类型, 行号, 起始列)
    for i, raw in enumerate(text.splitlines()):
        line = strip_strings_and_comments(raw)
        if not line:
            continue
        opened = None
        for regex, kind in BLOCK_OPENERS:
            m = regex.match(line)
            if m:
                opened = (kind, i, len(raw) - len(raw.lstrip()))
                break
        if opened:
            stack.append(opened)
            continue
        if (RE_ELIF.match(line) or RE_ELSE.match(line) or
            RE_EXCEPT.match(line) or RE_FINALLY.match(line) or
            RE_CASE.match(line) or RE_USING.match(line) or
                RE_LABEL.match(line)):
            continue
        if RE_END.match(line):
            if not stack:
                diags.append({
                    "range": _rng(i, raw.index("end"), i, raw.index("end") + 3),
                    "message": "Extra end (no matching block opener)",
                    "severity": 4,
                })
            else:
                stack.pop()
    for kind, line, col in stack:
        diags.append({
            "range": _rng(line, col, line, col + len(kind)),
            "message": f"'{kind}' block has no matching end",
            "severity": 1,
        })
    return diags


def check_unknown_returns(text):
    """return null / return unknown → Error"""
    diags = []
    for i, raw in enumerate(text.splitlines()):
        code = strip_strings_and_comments(raw)
        m = re.match(r'^return\s+(null|unknown)\s*$', code)
        if m:
            word = m.group(1)
            diags.append({
                "range": _rng(i, raw.index(word), i, raw.index(word) + len(word)),
                "message": f"return {word} is an error ({word} cannot be used as a return value)",
                "severity": 1,
            })
    return diags


def check_goto_label(text):
    """goto 引用了不存在的 label → Warning"""
    diags = []
    labels = set()
    lines = [strip_strings_and_comments(l) for l in text.splitlines()]
    for line in lines:
        m = re.match(r'^label\s+([A-Za-z_]\w*)', line)
        if m:
            labels.add(m.group(1))
        m2 = re.match(r'^([A-Za-z_]\w*)\s*:\s*$', line)
        if m2 and m2.group(1) not in ("def", "if", "else", "elif", "while",
                                      "try", "except", "finally", "for",
                                      "match", "case", "with", "class",
                                      "struct", "dll_import"):
            labels.add(m2.group(1))
    for i, line in enumerate(lines):
        m = re.match(r'^goto\s+([A-Za-z_]\w*)', line)
        if m and m.group(1) not in labels:
            diags.append({
                "range": _rng(i, 5, i, 5 + len(m.group(1))),
                "message": f"goto label '{m.group(1)}' does not exist",
                "severity": 2,
            })
    return diags


def _rng(sl, sc, el, ec):
    return {"start": {"line": sl, "character": sc},
            "end": {"line": el, "character": ec}}
# ============ JSON-RPC ============


def send(msg):
    data = json.dumps(msg).encode("utf-8")
    sys.stdout.buffer.write(
        f"Content-Length: {len(data)}\r\n\r\n".encode("ascii"))
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def recv():
    headers = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line or line in (b"\r\n", b"\n"):
            break
        k, _, v = line.decode("ascii").partition(":")
        headers[k.strip().lower()] = v.strip()
    length = int(headers.get("content-length", 0))
    return json.loads(sys.stdin.buffer.read(length).decode("utf-8"))


# ============ 主循环 ============
docs = {}
definitions = {}


def analyze(uri):
    text = docs.get(uri, "")
    definitions[uri] = parse_defs(text)
    diags = check_blocks(text)
    diags += check_unknown_returns(text)
    diags += check_goto_label(text)
    send({
        "jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
        "params": {"uri": uri, "diagnostics": diags},
    })


def make_hover(name):
    if name in KEYWORD_DOC:
        return f"**{name}** — {KEYWORD_DOC[name]}"
    if name in TYPES:
        return f"**{name}** — Type: {TYPES[name]}"
    if name in BUILTIN_FUNCS:
        return f"```ecl\n{BUILTIN_FUNCS[name]}\n```"
    return None


def handle(msg):
    method = msg.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {
            "capabilities": {
                "textDocumentSync": 1,
                "hoverProvider": True,
                "completionProvider": {"triggerCharacters": ["(", "."]},
                "definitionProvider": True,
            },
            "serverInfo": {"name": "ecl-lsp", "version": "0.3.0"},
        }})
    elif method == "textDocument/didOpen":
        p = msg["params"]
        docs[p["textDocument"]["uri"]] = p["textDocument"]["text"]
        analyze(p["textDocument"]["uri"])
    elif method == "textDocument/didChange":
        p = msg["params"]
        docs[p["textDocument"]["uri"]] = p["contentChanges"][-1]["text"]
        analyze(p["textDocument"]["uri"])
    elif method == "textDocument/hover":
        p = msg["params"]
        uri = p["textDocument"]["uri"]
        word = word_at(docs.get(uri, ""),
                       p["position"]["line"], p["position"]["character"])
        if word:
            content = make_hover(word)
            if not content and word in definitions.get(uri, {}):
                d = definitions[uri][word]
                content = f"```ecl\n{d['detail']}\n```\n{d['doc']}"
            if content:
                send({"jsonrpc": "2.0", "id": msg["id"], "result": {
                    "contents": {"kind": "markdown", "value": content}}})
                return
        send({"jsonrpc": "2.0", "id": msg["id"], "result": None})
    elif method == "textDocument/completion":
        items = []
        for kw, doc in KEYWORD_DOC.items():
            if kw.startswith("<"):
                continue
            items.append({"label": kw, "kind": 14, "detail": doc})
        for t, desc in TYPES.items():
            items.append({"label": t, "kind": 7, "detail": f"Type: {desc}"})
        for f, doc in BUILTIN_FUNCS.items():
            sig = doc.split(" — ")[0]
            items.append(
                {"label": f, "kind": 3, "detail": sig, "documentation": doc})
        for uri, defs in definitions.items():
            for name, d in defs.items():
                items.append({"label": name, "kind": 3,
                              "detail": d["detail"], "documentation": d["doc"]})
        send({"jsonrpc": "2.0", "id": msg["id"], "result": items})
    elif method == "textDocument/definition":
        p = msg["params"]
        uri = p["textDocument"]["uri"]
        word = word_at(docs.get(uri, ""),
                       p["position"]["line"], p["position"]["character"])
        if word and word in definitions.get(uri, {}):
            d = definitions[uri][word]
            send({"jsonrpc": "2.0", "id": msg["id"], "result": {
                "uri": uri, "range": _rng(d["line"], d["col"],
                                          d["line"], d["col"] + len(word))}})
        else:
            send({"jsonrpc": "2.0", "id": msg["id"], "result": None})
    elif msg.get("id") is not None and "result" not in msg and "method" not in msg:
        send({"jsonrpc": "2.0", "id": msg["id"], "result": None})


def word_at(text, line, char):
    lines = text.splitlines()
    if line >= len(lines):
        return None
    s = lines[line]
    if char >= len(s):
        char = len(s) - 1
    if char < 0 or not (s[char].isalnum() or s[char] in "_@"):
        if char > 0 and (s[char - 1].isalnum() or s[char - 1] in "_@"):
            char -= 1
        else:
            return None
    start = end = char
    while start > 0 and (s[start - 1].isalnum() or s[start - 1] == "_"):
        start -= 1
    if s[start] == "@":
        start += 1
    while end < len(s) - 1 and (s[end + 1].isalnum() or s[end + 1] == "_"):
        end += 1
    return s[start:end + 1]


def main():
    while True:
        try:
            msg = recv()
        except Exception:
            break
        if msg.get("method") == "exit":
            break
        handle(msg)


if __name__ == "__main__":
    main()
