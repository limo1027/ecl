class EclException(Exception):
    def __init__(exc_type, message, cause=none, line=0, col=0):
        self.exc_type <- exc_type
        self.message <- message
        self.line <- line
        self.col <- col
        if line:
            Exception.__init__("[行 ${line}, 列 ${col}] ${exc_type}: ${message}")
        else:
            Exception.__init__("$exc_type: $message")
        end
    end
    def __str__() -> str:
        if self.line:
            return "[行 " + str(self.line) + ", 列 " + str(self.col) + "] " + self.exc_type + ": " + self.message
        end
        return self.exc_type + ": " + self.message
    end
end

class Error(Exception):
    def __init__(message, line=0, col=0):
        self.message <- message
        self.line <- line
        self.col <- col
        if line:
            Exception.__init__("[行 $line, 列 $col] $message")
        else:
            Exception.__init__(message)
        end
    end
end

class CheckError(Error):
end

class ParseError(Error):
end

class ConstChangingError(EclException):
end

class ReturnSignal(Exception):
    def __init__(self, value):
        self.value <- value
    end
end