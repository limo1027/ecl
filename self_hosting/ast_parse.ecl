from token_parse import split_token
from errors import EclException, ParseError
from dataclass import dataclass
class Parser:
    def __init__(tokens):
        self.tokens <- tokens
        self.pos <- 0
        self.n <- len(tokens)
        self._prev_line <- 0
    end

    def current():
        return self.tokesn[self.pos] if self.pos < self.n else none
    end

    def peek(offset=1):
        idx <- self.pos + offset
        return self.tokens[idx] if id < self.n else none
    end

    def advance():
        tok <- self.current()
        self.pos <- self.pos + 1
        if tok is not none:
            self._prev_line <- tok.line
        end
        return tok
    end

    def _same_line():
        tok <- self.current()
        return tok is not none and tok.line == self._prev_line
    end

    def error(msg, tok=none):
        if tok is none:
            tok <- self.current()
        end
        if tok is not none:
            raise ParseError(msg, tok.line, tok.col)
        end
        _last <- self.tokens[-1] if self.tokens else none
        if _last:
            raise ParseError(msg, _last.line, _last.col)
        end
        raise ParseError(msg, 0, 0)
    end

    def expect(type_, value=none):
        tok <- self.current()
        if not tok or tok.type != type_ or (value is not none and tok.value != value):
            expected <- "'$value'" if value is not none else "类型 $type_"
            actual <- "'${tok.value}'" if tok else "文件末尾"
            self.error("期望 $expected, 但得到 $actual", tok)
        end
        return self.advance()
    end

    def _match(type_, value=none):
        tok <- self.current()
        return bool(tok and tok.type == type_ and (value is none or tok.value == value))
    end

    def match_value(value):
        tok <- self.current()
        return bool(tok and tok.value == value)
    end

    def parse():
        stmts <- []
        while not self._match('EOF'):
            # 跳过开头的分号
            while self._match('SYMBOL', ';'):
                self.advance()
            end

            if self._match('EOF'):
                break
            end

            /* 顶层多余的 end: 直接报语法错误(using 不需要 end),
               否则 parse_statement() 返回 none 但是位置不前进, 会死循环. */
            if self._match('KEYWORD', 'end'):
                self.error("多余的 'end' ", self.current())
            end

            before <- self.pos
            stmt <- self.parse_statement()
            if self.pos == before:
                self.error("无法继续解析", self.current())
            elif stmt is not none:
                stmts.append(stmt)
            end
            
            # 跳过语句后的分号(一个或多个)
            while self._match('SYMBOL', ';'):
                self.advance()
            end
        end
        return Program(stmts)
    end
end