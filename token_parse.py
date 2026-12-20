from decimal import Decimal, InvalidOperation
import sys
from class_and_vars import KEYWORDS, OPERATORS
from errors import LexerError


class Token:
    __slots__ = ('type', 'value', 'line', 'col')

    def __init__(self, type_, value, line, col):
        self.type = type_
        self.value = value
        self.line = line
        self.col = col

    def __repr__(self):
        return f"Token({self.type}, {self.value!r}, {self.line}, {self.col})"


def split_token(code):
    """将源码切分为 Token 列表"""
    tokens = []
    i = 0
    n = len(code)
    line = 1
    col = 1

    def current():
        return code[i] if i < n else ''

    def peek(offset=1):
        pos = i + offset
        return code[pos] if pos < n else ''

    def advance():
        nonlocal i, col
        i += 1
        col += 1

    def advance_line():
        nonlocal i, col, line
        while i < n and code[i] != '\n':
            i += 1
            col += 1
        if i < n:
            i += 1
        line += 1
        col = 1

    def read_string(quote):
        start_line, start_col = line, col
        advance()
        segments = []          # [(kind, content, line, col), ...]
        buf = []
        seg_line, seg_col = line, col

        def flush_buf():
            nonlocal buf, seg_line, seg_col
            if buf:
                segments.append(('str', ''.join(buf), seg_line, seg_col))
                buf = []
                seg_line, seg_col = line, col

        while i < n:
            ch = current()

            # 反斜杠转义（保留原有：\n \t \r \\ \" \' \0）
            if ch == '\\':
                advance()
                if i >= n:
                    raise LexerError("Missing escape character after backslash", line, col)
                esc = current()
                mapping = {'n': '\n', 't': '\t', 'r': '\r', '\\': '\\',
                           '"': '"', "'": "'", '0': '\0'}
                buf.append(mapping.get(esc, '\\' + esc))
                advance()

            # $$ 转义，输出字面 $
            elif ch == '$' and peek() == '$':
                buf.append('$')
                advance()   # 跳过第一个 $
                advance()   # 跳过第二个 $

            # $name 变量插值
            elif ch == '$' and (peek().isalpha() or peek() == '_'):
                flush_buf()
                advance()   # 跳过 $
                name_start = i
                name_line, name_col = line, col
                while i < n and (current().isalnum() or current() == '_'):
                    advance()
                segments.append(
                    ('var', code[name_start:i], name_line, name_col))
                seg_line, seg_col = line, col

            # ${expr} 表达式插值
            elif ch == '$' and peek() == '{':
                flush_buf()
                advance()
                advance()
                expr_line, expr_col = line, col
                depth = 1
                expr_buf = []
                while i < n and depth > 0:
                    c = current()
                    if c == '\\':
                        advance()
                        if i < n:
                            esc = current()
                            mapping = {'n': '\n', 't': '\t', 'r': '\r',
                                       '\\': '\\', '"': '"', "'": "'", '0': '\0'}
                            expr_buf.append(mapping.get(esc, '\\' + esc))
                            advance()
                    elif c == '{':
                        depth += 1
                        expr_buf.append(c)
                        advance()
                    elif c == '}':
                        depth -= 1
                        if depth > 0:
                            expr_buf.append(c)
                        advance()
                    elif c == '\n':
                        expr_buf.append('\n')
                        advance_line()
                    else:
                        expr_buf.append(c)
                        advance()
                if depth != 0:
                    raise LexerError("Unclosed ${...}", expr_line, expr_col)
                segments.append(
                    ('expr', ''.join(expr_buf), expr_line, expr_col))

            elif ch == quote:
                advance()
                flush_buf()
                return segments, start_line, start_col

            elif ch == '\n':
                raise LexerError("Unterminated string literal (newline encountered)", start_line, start_col)

            else:
                buf.append(ch)
                advance()

        raise LexerError("Unterminated string literal", start_line, start_col)

    def read_code_string():
        start_line, start_col = line, col
        advance()  # 跳过 `
        value = []
        while i < n:
            ch = current()
            if ch == '`':
                advance()
                return ''.join(value), start_line, start_col
            if ch == '\n':
                value.append('\n')
                advance_line()
            else:
                value.append(ch)
                advance()
        raise LexerError("Unterminated code string", start_line, start_col)

    def read_number():
        start_i = i
        start_line, start_col = line, col
        is_float = False
        is_double = False
        exp_done = False

        # 前缀标记: 0\x / 0\b / 0\o
        if current() == '0' and peek() == '\\':
            marker = peek(2)
            if marker in ('x', 'X', 'b', 'B', 'o', 'O'):
                base_ch = marker.lower()
                advance()   # 跳过 '0'
                advance()   # 跳过 '\'
                advance()   # 跳过 x/b/o
                valid = {'b': '01_', 'o': '01234567_',
                         'x': '0123456789abcdefABCDEF_'}[base_ch]
                digit_start = i
                while i < n and current() in valid:
                    advance()
                if i == digit_start:
                    raise LexerError(f"Missing digits after 0\\{marker}",
                                     start_line, start_col)
                raw = code[digit_start:i].replace('_', '')
                base = {'b': 2, 'o': 8, 'x': 16}[base_ch]
                try:
                    return ('INT', int(raw, base), start_line, start_col)
                except ValueError:
                    raise LexerError(f"Invalid number: 0\\{marker}{raw}",
                                     start_line, start_col)
            else:
                raise LexerError(f"Unknown number prefix: \\{marker}",
                                 start_line, start_col)

        # 旧写法 0xFF / 0b101 / 0o111 废弃
        if current() == '0' and peek() in ('x', 'X', 'b', 'B', 'o', 'O'):
            raise LexerError(
                f"Legacy base notation '0{peek()}' is deprecated, use 0\\{peek().lower()}... instead",
                start_line, start_col)

        while i < n:
            ch = current()
            if ch.isdigit() or ch == '_':
                advance()
            elif ch == '.' and not is_float and peek().isdigit():
                is_float = True
                advance()
            # 科学计数法: \e
            elif ch == '\\' and peek() in ('e', 'E') and not exp_done:
                is_float = True
                exp_done = True
                advance()   # 跳过 '\'
                advance()   # 跳过 'e'
                if current() in '+-':
                    advance()
                if not current().isdigit():
                    raise LexerError("Missing exponent after scientific notation \\e",
                                     start_line, start_col)
            # double 精度: \d
            elif ch == '\\' and peek() in ('d', 'D') and not is_double:
                is_double = True
                advance()   # 跳过 '\'
                advance()   # 跳过 'd'
                break
            else:
                break

        raw = code[start_i:i].replace('_', '')

        try:
            if is_double:
                text = raw.rstrip('\\dD')
                return ('DOUBLE', Decimal(text), start_line, start_col)
            elif is_float:
                text = raw.replace('\\e', 'e').replace('\\E', 'E')
                return ('FLOAT', float(text), start_line, start_col)
            else:
                stripped = raw.lstrip('0')
                if (raw.startswith("0") and len(raw) > 1
                        and stripped != "" and raw[1].isdigit()):
                    print(f"WARN: [Line {start_line}, Col {start_col}] {raw} starts with 0 and "
                          f"will be parsed as decimal. For octal, write 0\\o{stripped}",
                          file=sys.stderr)
                return ('INT', int(raw), start_line, start_col)
        except (ValueError, InvalidOperation):
            raise LexerError(f"Invalid number: {raw}", start_line, start_col)

    def read_identifier():
        start_i = i
        start_line, start_col = line, col
        while i < n and (current().isalnum() or current() == '_'):
            advance()
        value = code[start_i:i]
        if value in KEYWORDS:
            return ('KEYWORD', value, start_line, start_col)
        return ('IDENTIFIER', value, start_line, start_col)

    while i < n:
        ch = current()

        if ch in ' \t\r':
            advance()
            continue
        if ch == '\n':
            advance_line()
            continue

        if ch == ";":
            # 分号：末尾忽略，中间当作换行；多个分号按一个计算
            tokens.append(Token('SYMBOL', ";", line, col))
            advance()
            continue
        # 注释
        if ch == '#':
            while i < n and current() != '\n':
                advance()
            continue
        if ch == '/' and peek() == '/' and peek(2) == '/':
            while i < n and current() != '\n':
                advance()
            continue
        if ch == '/' and peek() == '*':
            start_line, start_col = line, col
            advance()
            advance()
            closed = False
            while i < n:
                if current() == '*' and peek() == '/':
                    advance()
                    advance()
                    closed = True
                    break
                if current() == '\n':
                    advance_line()
                else:
                    advance()
            if not closed:
                raise LexerError("Unterminated block comment", start_line, start_col)
            continue

        # 三引号字符串 """..."""
        if ch == '"' and code[i:i + 3] == '"""':
            sl, sc = line, col
            advance()
            advance()
            advance()
            buf = []
            closed = False
            while i < n:
                if code[i:i + 3] == '"""':
                    advance()
                    advance()
                    advance()
                    closed = True
                    break
                if current() == '\n':
                    buf.append('\n')
                    advance_line()
                else:
                    buf.append(current())
                    advance()
            if not closed:
                raise LexerError("Unterminated triple-quoted string", sl, sc)
            text = ''.join(buf)
            if text.startswith('\n'):
                text = text[1:]
            if text.endswith('\n'):
                text = text[:-1]
            tokens.append(Token('STRING', text, sl, sc))
            continue

        if ch in '"\'"':
            segments, sl, sc = read_string(ch)
            if len(segments) == 1 and segments[0][0] == 'str':
                tokens.append(Token('STRING', segments[0][1], sl, sc))
            else:
                tokens.append(Token('INTERP_STRING', segments, sl, sc))
            continue

        if ch.isdigit() or (ch == '.' and peek().isdigit()):
            typ, value, sl, sc = read_number()
            tokens.append(Token(typ, value, sl, sc))

            # 隐式乘法: 数字字面量后紧跟标识符（且不是 \ 标记）
            # 2x -> 2 * x；2e10 -> 2 * e10；2x2 -> 2 * x2
            if i < n and (current().isalpha() or current() == '_'):
                tokens.append(Token('SYMBOL', '*', line, col))
            continue

        # 宽字符串 w"..."
        if ch == 'w' and peek() == '"':
            advance()
            segments, sl, sc = read_string('"')
            if all(seg[0] == 'str' for seg in segments):
                tokens.append(Token('WSTRING',
                                    ''.join(seg[1] for seg in segments),
                                    sl, sc))
            else:
                raise LexerError("Interpolation is not supported in w\"...\"", sl, sc)
            continue

        if ch.isalpha() or ch == '_':
            typ, value, sl, sc = read_identifier()
            tokens.append(Token(typ, value, sl, sc))
            continue

        if ch == '`':
            value, sl, sc = read_code_string()
            tokens.append(Token('CODE_STRING', value, sl, sc))
            continue
        matched = False
        for op in OPERATORS:
            if code[i:i + len(op)] == op:
                tokens.append(Token('SYMBOL', op, line, col))
                for _ in range(len(op)):
                    advance()
                matched = True
                break
        if matched:
            continue

        raise LexerError(f"Unknown character: {ch!r}", line, col)

    tokens.append(Token('EOF', 'EOF', line, col))
    return tokens
