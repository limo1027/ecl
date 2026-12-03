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
        if line:
            super().__init__(f"[行 {line}, 列 {col}] {exc_type}: {message}")
        else:
            super().__init__(f"{exc_type}: {message}")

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
            super().__init__(f"[行 {line}, 列 {col}] {message}")
        else:
            super().__init__(message)


class NotAllowError(Exception):
    pass


class ParseError(Exception):
    def __init__(self, message, line, col):
        self.message = message
        self.line = line
        self.col = col
        super().__init__(f"[行 {line}, 列 {col}] {message}")


class LexerError(Exception):
    def __init__(self, message, line, col):
        self.message = message
        self.line = line
        self.col = col
        super().__init__(f"[行 {line}, 列 {col}] {message}")


class ConstChangingError(EclException):
    pass


class ReturnSignal(Exception):
    def __init__(self, value):
        self.value = value
