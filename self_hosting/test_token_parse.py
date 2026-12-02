# test_token_parse.py —— ECL 移植版 token_parse 与 Python 版的逐 token 比对
#
# 做法：
#   1. 把 errors.ecl + token_parse.ecl + dump_tokens.ecl 拼接成一个编译单元
#      （移植阶段不使用 import，最终自举也是这样拼）
#   2. 用正式编译器 AOT 出 dump_tokens.exe
#   3. 对仓库里所有 .ecl 文件：两边各切一次词，逐 token 比较
#      （TYPE / value / line / col；数值按数值比较，避免 3.0 vs 3 的排版差异）
#   4. 再跑一组内联代码片段（插值、三引号、w"..."、代码字符串、进制数、
#      d 后缀、块注释、分号……）以及若干「应当报错」的片段
#
# 用法：python self-hosting/test_token_parse.py [--keep]

import decimal
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
WORK = HERE / "temp"
sys.path.insert(0, str(ROOT))

from token_parse import split_token as py_split_token   # noqa: E402
from errors import LexerError                            # noqa: E402

MODULES = ["errors.ecl", "token_parse.ecl", "dump_tokens.ecl"]

# 内联片段：覆盖词法细节
SNIPPETS = {
    "basic": "x <- 1 + 2\nprint(x)\n",
    "interp": 'a <- "hi ${x + 1} $name $$ tail"\n',
    "triple": 's <- """\nline1\nline2\n"""\n',
    "wstring": 'w <- w"abc"\n',
    "code_string": "code_src <- `a <- 1\nb <- 2`\n",
    "numbers": "a <- 0x1F\nb <- 0b1010\nc <- 0o17\nd <- 1_000_000\ne <- 3.5\nf <- 1e10\ng <- 1.5e-3\nh <- 2.5d\ni <- .5\n",
    "comments": "# line\n/// slash\n/* block\n   comment */\nx <- 1\n",
    "semicolons": "a <- 1; b <- 2;;c <- 3\n",
    "strings": r"""a <- "esc\n\t\r\\\"\'"
b <- 'single'
""",
    "operators": "a<->b\nc<-d\ne**=2\nf//=2\ng..=3\nh<<2\ni>>1\nj==k\nl!=m\nn<=o\np>=q\nr->s\n@t\n",
    "keywords": "def end if elif else for while continue break return class import from as try except finally raise global last using ref define with match case goto label public private const True False true false None null none unknown any in out struct dll_import and or not\n",
    "blank_lines": "\n\na <- 1\n\n\nb <- 2\n\n",
    "nested_interp": 'a <- "x ${ "in" + "${y}" } z"\n',
}

# 应当报错的片段（两边都要报，且消息一致）
ERROR_SNIPPETS = {
    "unterminated_string": 'a <- "abc\n',
    "unterminated_block_comment": "/* abc\n",
    "unterminated_code_string": "a <- `abc\n",
    "unterminated_triple": 'a <- """abc\n',
    "unknown_char": "a <- 1 ? 2\n",
    "unterminated_interp": 'a <- "${abc"\n',
}


def concat_sources():
    parts = []
    for name in MODULES:
        parts.append((HERE / name).read_text(encoding="utf-8"))
    return "\n\n".join(parts) + "\n"


def esc(text):
    out = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "|":
            out.append("\\|")
        else:
            out.append(ch)
    return "".join(out)


def dump_py(text):
    """Python 侧：产出与 dump_tokens.ecl 相同的文本行。"""
    out = []
    for t in py_split_token(text):
        if t.type == "INTERP_STRING":
            val = "|".join(f"{seg[0]}:{esc(seg[1])}" for seg in t.value)
        else:
            val = esc(str(t.value))
        out.append(f"{t.type}\t{val}\t{t.line}\t{t.col}")
    return out


def dump_ecl(exe, text):
    r = subprocess.run([str(exe)], input=text, capture_output=True,
                       text=True, encoding="utf-8")
    return r


def norm_line(line):
    parts = line.split("\t")
    if len(parts) != 4:
        return ("RAW", line)
    typ, val, ln, col = parts
    if typ == "INT":
        try:
            val = ("int", int(val))
        except ValueError:
            val = ("int?", val)
    elif typ == "FLOAT":
        try:
            val = ("float", float(val))
        except ValueError:
            val = ("float?", val)
    elif typ == "DOUBLE":
        try:
            val = ("double", decimal.Decimal(val))
        except (decimal.InvalidOperation, ValueError):
            val = ("double?", val)
    return (typ, val, int(ln), int(col))


def nul_only_diff(py_raw, ecl_raw):
    """AOT 的字符串是 NUL 结尾，字面量里的 \\0 转义无法保留。

    Python 侧值里含 '\\x00' 时，只比较 TYPE/行/列，值允许不同（已知限制）。
    """
    py = py_raw.split("\t")
    ecl = ecl_raw.split("\t")
    if len(py) != 4 or len(ecl) != 4:
        return False
    if "\x00" not in py[1]:
        return False
    return py[0] == ecl[0] and py[2] == ecl[2] and py[3] == ecl[3]


def compare(name, py_lines, ecl_lines, failures, known):
    if len(py_lines) != len(ecl_lines):
        failures.append(f"{name}: token 数量不同 py={len(py_lines)} ecl={len(ecl_lines)}")
        n = min(len(py_lines), len(ecl_lines))
        for i in range(n):
            if norm_line(py_lines[i]) != norm_line(ecl_lines[i]):
                failures.append(f"    #{i}: py={py_lines[i]!r}")
                failures.append(f"    #{i}: ecl={ecl_lines[i]!r}")
                return
        for i in range(n, len(py_lines)):
            failures.append(f"    py[+{i - n}]: {py_lines[i]!r}")
        for i in range(n, len(ecl_lines)):
            failures.append(f"    ecl[+{i - n}]: {ecl_lines[i]!r}")
        return
    for i, (a, b) in enumerate(zip(py_lines, ecl_lines)):
        na, nb = norm_line(a), norm_line(b)
        if na != nb:
            if nul_only_diff(a, b):
                known.append(f"{name}#{i}")
                continue
            failures.append(f"{name}: 第 {i} 个 token 不同")
            failures.append(f"    py : {na}")
            failures.append(f"    ecl: {nb}")
            return


def collect_repo_files():
    files = []
    for p in sorted(ROOT.rglob("*.ecl")):
        rel = p.relative_to(ROOT).as_posix()
        if rel.startswith("dist/") or rel.startswith("test/temp/"):
            continue
        files.append(p)
    return files


def build(tmpdir):
    src = tmpdir / "selfhosting_lexer.ecl"
    src.write_text(concat_sources(), encoding="utf-8", newline="\n")
    exe = tmpdir / "dump_tokens.exe"
    r = subprocess.run(
        [sys.executable, str(ROOT / "ecl.py"), "compile", str(src),
         "--no-cache", "--remove-output", "--output", str(exe)],
        capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT))
    if r.returncode != 0:
        print(r.stdout)
        print(r.stderr)
        sys.exit("拼接后的 self-hosting 代码编译失败")
    return exe


def main():
    keep = "--keep" in sys.argv
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True, exist_ok=True)
    print(f"[build] 拼接 {len(MODULES)} 个模块并 AOT 编译 -> {WORK}")
    exe = build(WORK)
    failures = []
    known = []
    checked = 0

    # ---- 仓库里的 .ecl 文件 ----
    for path in collect_repo_files():
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        if not text.endswith("\n"):
            text += "\n"
        rel = path.relative_to(ROOT).as_posix()
        py_lines = dump_py(text)
        r = dump_ecl(exe, text)
        if r.returncode != 0:
            failures.append(f"{rel}: ECL 侧退出码 {r.returncode}: {(r.stderr or r.stdout)[:200]}")
            continue
        ecl_lines = [ln for ln in r.stdout.split("\n") if ln != ""]
        compare(rel, py_lines, ecl_lines, failures, known)
        checked += 1

    # ---- 内联片段 ----
    for name, text in SNIPPETS.items():
        py_lines = dump_py(text)
        r = dump_ecl(exe, text)
        if r.returncode != 0:
            failures.append(f"snippet:{name}: ECL 侧退出码 {r.returncode}: {(r.stderr or r.stdout)[:200]}")
            continue
        ecl_lines = [ln for ln in r.stdout.split("\n") if ln != ""]
        compare(f"snippet:{name}", py_lines, ecl_lines, failures, known)
        checked += 1

    # ---- 报错片段 ----
    for name, text in ERROR_SNIPPETS.items():
        msg = None
        try:
            py_split_token(text)
        except LexerError as e:
            msg = e.message
        if msg is None:
            failures.append(f"error:{name}: Python 侧居然没报错")
            continue
        r = dump_ecl(exe, text)
        out = (r.stdout or "") + (r.stderr or "")
        if r.returncode == 0:
            failures.append(f"error:{name}: ECL 侧居然没报错")
        elif msg not in out:
            failures.append(f"error:{name}: 报错信息不含 {msg!r}，实际: {out.strip()[:200]}")
        else:
            checked += 1

    print(f"[done] 比较了 {checked} 组输入")
    if known:
        print(f"       另有 {len(known)} 处 \\0 值差异（AOT 字符串是 NUL 结尾，"
              f"无法保存字面量里的 \\0，只比对类型/位置）")
    if failures:
        print()
        for f in failures[:40]:
            print("FAIL", f)
        print(f"\n{len(failures)} 处不一致")
        sys.exit(1)
    print("token_parse.ecl 与 token_parse.py 一致（"
          f"{checked} 组输入，{len(known)} 处 \\0 已知差异）")

    if not keep:
        shutil.rmtree(WORK, ignore_errors=True)


if __name__ == "__main__":
    main()
