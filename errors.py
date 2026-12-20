class EclException(Exception):
    def __init__(self, exc_type, message, cause=None, line=0, col=0,
                 value=None, cls=None):
        self.exc_type = exc_type
        self.message = message
        self.cause = cause
        self.line = line
        self.col = col
        # 自定义异常类：value 是 raise 的那个实例，cls 是它的类（用于 except 匹配）
        self.value = value
        self.cls = cls
        super().__init__(str(self))

    def __str__(self):
        # ECL 里 str(e) 只要「类型: 消息」（和 AOT 的 str(异常) 一致），
        # 行列号只在程序崩溃时的报错行里出现，见 format_with_pos()。
        return f"{self.exc_type}: {self.message}"

    def format_with_pos(self):
        """程序崩溃时的输出：带上运行时错误的行列号。"""
        if self.line:
            return (f"[Line {self.line}, Col {self.col}] "
                    f"{self.exc_type}: {self.message}")
        return str(self)

    def set_position(self, line, col):
        """运行时错误补上行列号（VM 执行到哪条语句就报哪里的位置）。"""
        if self.line or not line:
            return
        self.line = line
        self.col = col

    @property
    def binding(self):
        """`except X as e` 绑定的值：自定义异常实例优先，否则异常对象本身。"""
        return self.value if self.value is not None else self


class CheckError(Exception):
    def __init__(self, message, line=0, col=0):
        self.message = message
        self.line = line
        self.col = col
        if line:
            super().__init__(f"[Line {line}, Col {col}] {message}")
        else:
            super().__init__(message)


class NotAllowError(Exception):
    pass


class ParseError(Exception):
    def __init__(self, message, line, col):
        self.message = message
        self.line = line
        self.col = col
        super().__init__(f"[Line {line}, Col {col}] {message}")


class LexerError(Exception):
    def __init__(self, message, line, col):
        self.message = message
        self.line = line
        self.col = col
        super().__init__(f"[Line {line}, Col {col}] {message}")


class ConstChangingError(EclException):
    pass


class ReturnSignal(Exception):
    def __init__(self, value):
        self.value = value


class YieldSignal(Exception):
    """生成器 yield 挂起信号：VM 停在 yield 指令后，恢复时从下一条继续。"""
    def __init__(self, value):
        self.value = value
