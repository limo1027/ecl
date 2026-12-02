# 关键字表：和 class_and_vars.KEYWORDS 一致（含大写 None）
from errors import EclException
KEYWORDS <- [
    "def", "end", "if", "elif", "else", "for", "while", "continue",
    "break", "return", "class", "import", "from", "as", "try", "except",
    "finally", "raise", "global", "last", "using", "ref", "define",
    "with", "match", "case", "goto", "label", "public", "private",
    "const", "True", "False", "true", "false", "None", "null", "none",
    "unknown", "is", "any", "in", "out", "struct", "dll_import",
    "and", "or", "not",
]

# 运算符表：顺序必须和 class_and_vars.OPERATORS 一致（最长优先）
OPERATORS <- [
    "**=", "//=", "..=", "+=", "-=", "*=", "/=", "%=", "<->",
    "**", "//", "..", "==", "!=", "<=", ">=", "->", "<-", "<<", ">>",
    "+", "-", "*", "/", "%", "=", "<", ">", "!", "|", "&", "^", "~",
    "(", ")", "[", "]", "{", "}", ".", ",", ":", ";", "@",
]

DIGITS <- "0123456789"
ID_START <- "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_"
ID_BODY <- "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_0123456789"

# ---------- 小工具 ----------

def str_has(str s, str ch) -> bool:
    i <- 0
    while i < len(s):
        if s[i] == ch:
            return true
        end
        i <- i + 1
    end
    return false
end

def list_has(list xs, str s) -> bool:
    i <- 0
    while i < len(xs):
        if xs[i] == s:
            return true
        end
        i <- i + 1
    end
    return false
end

def is_digit(str ch) -> bool:
    return str_has(DIGITS, ch)
end

def is_alpha(str ch) -> bool:
    return str_has(ID_START, ch)
end

def is_alnum(str ch) -> bool:
    return str_has(ID_BODY, ch)
end

def replace_all(str s, str old, str new) -> str:
    r <- ""
    i <- 0
    n <- len(s)
    m <- len(old)
    while i < n:
        if m > 0:
            if slice(s, i, i + m) == old:
                r <- r + new
                i <- i + m
            else:
                r <- r + s[i]
                i <- i + 1
            end
        else:
            r <- r + s[i]
            i <- i + 1
        end
    end
    return r
end

def strip_d_suffix(str s) -> str:
    n <- len(s)
    while n > 0:
        c <- s[n - 1]
        if c == "d" or c == "D":
            n <- n - 1
        else:
            break
        end
    end
    return slice(s, 0, n)
end

# ---------- Token ----------

class Token:
    def __init__(str type_, any value, int line, int col) -> none:
        self.type <- type_
        self.value <- value
        self.line <- line
        self.col <- col
    end

    def __str__() -> str:
        return self.type + "(" + str(self.value) + ")@" + str(self.line) + ":" + str(self.col)
    end
end

# ---------- 词法分析器 ----------

class Lexer:
    def __init__(str code) -> none:
        # code 直接按下标访问：AOT 运行时给字符串缓存了「码点数/是否 ASCII」，
        # ASCII 源码下 s[i] 是 O(1)，不用先 list(code) 展开（那会给每字符分配字符串）
        self.code <- code
        self.n <- len(code)
        self.i <- 0
        self.line <- 1
        self.col <- 1
        self.tokens <- []
        # read_string 期间的临时状态
        self.segments <- []
        self.sbuf <- ""
        self.sbuf_has <- false
        self.seg_line <- 1
        self.seg_col <- 1
    end

    # ---- 位置相关 ----

    def at(int pos) -> str:
        if pos < 0:
            return ""
        end
        if pos >= self.n:
            return ""
        end
        return self.code[pos]
    end

    def current() -> str:
        return self.at(self.i)
    end

    def peek(int offset = 1) -> str:
        return self.at(self.i + offset)
    end

    def advance() -> none:
        self.i <- self.i + 1
        self.col <- self.col + 1
    end

    def advance_line() -> none:
        while self.i < self.n:
            if self.code[self.i] == "\n":
                break
            end
            self.i <- self.i + 1
            self.col <- self.col + 1
        end
        if self.i < self.n:
            self.i <- self.i + 1
        end
        self.line <- self.line + 1
        self.col <- 1
    end

    def add(str typ, any value, int line, int col) -> none:
        self.tokens.append(Token(typ, value, line, col))
    end

    def lex_error(str msg, int line, int col) -> none:
        raise EclException("LexerError", msg, none, line, col)
    end

    def matches_at(str op) -> bool:
        j <- 0
        m <- len(op)
        while j < m:
            if self.at(self.i + j) != op[j]:
                return false
            end
            j <- j + 1
        end
        return true
    end

    # ---- 转义 ----

    def escape_char(str esc) -> str:
        if esc == "n":
            return "\n"
        end
        if esc == "t":
            return "\t"
        end
        if esc == "r":
            return "\r"
        end
        if esc == "\\":
            return "\\"
        end
        if esc == "\"":
            return "\""
        end
        if esc == "'":
            return "'"
        end
        if esc == "0":
            return "\0"
        end
        return "\\" + esc
    end

    # ---- 字符串（支持插值）----

    def push_str(str s) -> none:
        # 注意：不能用 len(sbuf) > 0 判断「有没有内容」——
        # "\0" 这种转义在 AOT 里长度是 0，但 Python 版认为它是一个字符。
        self.sbuf <- self.sbuf + s
        self.sbuf_has <- true
    end

    def flush_str_seg() -> none:
        if self.sbuf_has:
            self.segments.append(["str", self.sbuf, self.seg_line, self.seg_col])
            self.sbuf <- ""
            self.sbuf_has <- false
            self.seg_line <- self.line
            self.seg_col <- self.col
        end
    end

    def read_string(str quote) -> list:
        sl <- self.line
        sc <- self.col
        self.advance()
        self.segments <- []
        self.sbuf <- ""
        self.sbuf_has <- false
        self.seg_line <- self.line
        self.seg_col <- self.col
        while self.i < self.n:
            ch <- self.current()
            if ch == "\\":
                self.advance()
                if self.i >= self.n:
                    self.lex_error("反斜杠后缺少转义字符", self.line, self.col)
                end
                self.push_str(self.escape_char(self.current()))
                self.advance()
            elif ch == "$":
                p <- self.peek()
                if p == "$":
                    self.push_str("$")
                    self.advance()
                    self.advance()
                elif is_alpha(p):
                    self.flush_str_seg()
                    self.advance()
                    nl <- self.line
                    nc <- self.col
                    name <- ""
                    while self.i < self.n:
                        if is_alnum(self.current()):
                            name <- name + self.current()
                            self.advance()
                        else:
                            break
                        end
                    end
                    self.segments.append(["var", name, nl, nc])
                    self.seg_line <- self.line
                    self.seg_col <- self.col
                elif p == "{":
                    self.flush_str_seg()
                    self.advance()
                    self.advance()
                    el <- self.line
                    ec <- self.col
                    depth <- 1
                    ebuf <- ""
                    while self.i < self.n:
                        if depth <= 0:
                            break
                        end
                        c <- self.current()
                        if c == "\\":
                            self.advance()
                            if self.i < self.n:
                                ebuf <- ebuf + self.escape_char(self.current())
                                self.advance()
                            end
                        elif c == "{":
                            depth <- depth + 1
                            ebuf <- ebuf + c
                            self.advance()
                        elif c == "}":
                            depth <- depth - 1
                            if depth > 0:
                                ebuf <- ebuf + c
                            end
                            self.advance()
                        elif c == "\n":
                            ebuf <- ebuf + "\n"
                            self.advance_line()
                        else:
                            ebuf <- ebuf + c
                            self.advance()
                        end
                    end
                    if depth != 0:
                        self.lex_error("$" + "{...} 未闭合", el, ec)
                    end
                    self.segments.append(["expr", ebuf, el, ec])
                else:
                    self.push_str("$")
                    self.advance()
                end
            elif ch == quote:
                self.advance()
                self.flush_str_seg()
                return [self.segments, sl, sc]
            elif ch == "\n":
                self.lex_error("字符串未闭合（遇到换行）", sl, sc)
            else:
                self.push_str(ch)
                self.advance()
            end
        end
        self.lex_error("字符串未闭合", sl, sc)
        return [[], sl, sc]
    end

    def read_code_string() -> list:
        sl <- self.line
        sc <- self.col
        self.advance()
        value <- ""
        while self.i < self.n:
            ch <- self.current()
            if ch == "`":
                self.advance()
                return [value, sl, sc]
            end
            if ch == "\n":
                value <- value + "\n"
                self.advance_line()
            else:
                value <- value + ch
                self.advance()
            end
        end
        self.lex_error("代码字符串未闭合", sl, sc)
        return ["", sl, sc]
    end

    # ---- 数字 ----

    def read_number() -> list:
        sl <- self.line
        sc <- self.col
        w <- ""
        is_float <- false
        is_double <- false
        exp_done <- false

        if self.current() == "0":
            p <- self.peek()
            base_ch <- ""
            if p == "b" or p == "B":
                base_ch <- "b"
            elif p == "o" or p == "O":
                base_ch <- "o"
            elif p == "x" or p == "X":
                base_ch <- "x"
            end
            if base_ch != "":
                valid <- "01_"
                if base_ch == "o":
                    valid <- "01234567_"
                end
                if base_ch == "x":
                    valid <- "0123456789abcdefABCDEF_"
                end
                w <- w + self.current()
                self.advance()
                w <- w + self.current()
                self.advance()
                while self.i < self.n:
                    if str_has(valid, self.current()):
                        w <- w + self.current()
                        self.advance()
                    else:
                        break
                    end
                end
                raw_base <- replace_all(w, "_", "")
                # ECL 的 int() 认 0b/0o/0x 前缀，整体解析即可
                return ["INT", int(raw_base), sl, sc]
            end
        end

        while self.i < self.n:
            ch <- self.current()
            if is_digit(ch):
                w <- w + ch
                self.advance()
            elif ch == "_":
                w <- w + ch
                self.advance()
            elif ch == ".":
                if is_float:
                    break
                end
                if not is_digit(self.peek()):
                    break
                end
                is_float <- true
                w <- w + ch
                self.advance()
            elif ch == "e" or ch == "E":
                if exp_done:
                    break
                end
                is_float <- true
                exp_done <- true
                w <- w + ch
                self.advance()
                sign <- self.current()
                if sign == "+" or sign == "-":
                    w <- w + sign
                    self.advance()
                end
            elif ch == "d" or ch == "D":
                if is_double:
                    break
                end
                is_double <- true
                w <- w + ch
                self.advance()
                break
            else:
                break
            end
        end

        raw <- replace_all(w, "_", "")
        if is_double:
            return ["DOUBLE", double(strip_d_suffix(raw)), sl, sc]
        end
        if is_float:
            return ["FLOAT", float(raw), sl, sc]
        end
        return ["INT", int(raw), sl, sc]
    end

    # ---- 标识符 ----

    def read_identifier() -> list:
        sl <- self.line
        sc <- self.col
        w <- ""
        while self.i < self.n:
            if is_alnum(self.current()):
                w <- w + self.current()
                self.advance()
            else:
                break
            end
        end
        if list_has(KEYWORDS, w):
            return ["KEYWORD", w, sl, sc]
        end
        return ["IDENTIFIER", w, sl, sc]
    end

    # ---- 注释 / 三引号 ----

    def skip_to_eol() -> none:
        while self.i < self.n:
            if self.current() == "\n":
                break
            end
            self.advance()
        end
    end

    def read_block_comment() -> none:
        sl <- self.line
        sc <- self.col
        self.advance()
        self.advance()
        closed <- false
        while self.i < self.n:
            if self.current() == "*":
                if self.peek() == "/":
                    self.advance()
                    self.advance()
                    closed <- true
                    break
                end
            end
            if self.current() == "\n":
                self.advance_line()
            else:
                self.advance()
            end
        end
        if not closed:
            self.lex_error("块注释未闭合", sl, sc)
        end
    end

    def read_triple_string() -> list:
        sl <- self.line
        sc <- self.col
        self.advance()
        self.advance()
        self.advance()
        buf <- ""
        closed <- false
        while self.i < self.n:
            if self.current() == "\"":
                if self.peek() == "\"":
                    if self.peek(2) == "\"":
                        self.advance()
                        self.advance()
                        self.advance()
                        closed <- true
                        break
                    end
                end
            end
            if self.current() == "\n":
                buf <- buf + "\n"
                self.advance_line()
            else:
                buf <- buf + self.current()
                self.advance()
            end
        end
        if not closed:
            self.lex_error("三引号字符串未闭合", sl, sc)
        end
        # 去掉首尾各一个换行
        if len(buf) > 0:
            if buf[0] == "\n":
                buf <- slice(buf, 1, len(buf))
            end
        end
        n2 <- len(buf)
        if n2 > 0:
            if buf[n2 - 1] == "\n":
                buf <- slice(buf, 0, n2 - 1)
            end
        end
        return [buf, sl, sc]
    end

    # ---- 分派 ----

    def scan_number() -> none:
        r <- self.read_number()
        self.add(r[0], r[1], r[2], r[3])
    end

    def scan_identifier() -> none:
        r <- self.read_identifier()
        self.add(r[0], r[1], r[2], r[3])
    end

    def scan_string(str quote) -> none:
        r <- self.read_string(quote)
        segs <- r[0]
        if len(segs) == 1:
            if segs[0][0] == "str":
                self.add("STRING", segs[0][1], r[1], r[2])
                return none
            end
        end
        self.add("INTERP_STRING", segs, r[1], r[2])
    end

    def scan_wstring() -> none:
        self.advance()
        r <- self.read_string("\"")
        segs <- r[0]
        txt <- ""
        i <- 0
        while i < len(segs):
            if segs[i][0] != "str":
                self.lex_error("w\"...\" 不支持插值", r[1], r[2])
            end
            txt <- txt + segs[i][1]
            i <- i + 1
        end
        self.add("WSTRING", txt, r[1], r[2])
    end

    def scan_symbol(str ch) -> none:
        k <- 0
        while k < len(OPERATORS):
            op <- OPERATORS[k]
            if self.matches_at(op):
                self.add("SYMBOL", op, self.line, self.col)
                j <- 0
                while j < len(op):
                    self.advance()
                    j <- j + 1
                end
                return none
            end
            k <- k + 1
        end
        self.lex_error("未知字符: '" + ch + "'", self.line, self.col)
    end

    def run() -> none:
        while self.i < self.n:
            ch <- self.current()
            if ch == " ":
                self.advance()
            elif ch == "\t":
                self.advance()
            elif ch == "\r":
                self.advance()
            elif ch == "\n":
                self.advance_line()
            elif ch == ";":
                self.add("SYMBOL", ";", self.line, self.col)
                self.advance()
            elif ch == "#":
                self.skip_to_eol()
            elif ch == "/":
                if self.peek() == "/" and self.peek(2) == "/":
                    self.skip_to_eol()
                elif self.peek() == "*":
                    self.read_block_comment()
                else:
                    self.scan_symbol(ch)
                end
            elif ch == "\"":
                if self.peek() == "\"" and self.peek(2) == "\"":
                    r <- self.read_triple_string()
                    self.add("STRING", r[0], r[1], r[2])
                else:
                    self.scan_string(ch)
                end
            elif ch == "'":
                self.scan_string(ch)
            elif is_digit(ch):
                self.scan_number()
            elif ch == ".":
                if is_digit(self.peek()):
                    self.scan_number()
                else:
                    self.scan_symbol(ch)
                end
            elif ch == "w":
                if self.peek() == "\"":
                    self.scan_wstring()
                else:
                    self.scan_identifier()
                end
            elif is_alpha(ch):
                self.scan_identifier()
            elif ch == "`":
                r <- self.read_code_string()
                self.add("CODE_STRING", r[0], r[1], r[2])
            else:
                self.scan_symbol(ch)
            end
        end
        self.add("EOF", "EOF", self.line, self.col)
    end
end

# ---------- 对外入口 ----------

def split_token(str code) -> list:
    lx <- Lexer(code)
    lx.run()
    return lx.tokens
end
