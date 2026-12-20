# ============================================================
# test14：自定义异常类型（解释器 与 AOT 必须一致）
#   python ecl.py run     test/test14.ecl
#   python ecl.py compile test/test14.ecl -o test/test14.exe && test/test14.exe
# 覆盖：class MyErr(Exception) + raise 实例、except 按类名捕获、
#       except 基类（ECL 基类 + 内建异常基类名）、except Exception 兜底、
#       except X as e 拿到真实例（字段 + __str__）、重抛、finally、
#       以及内建异常仍然照旧。
# 期望：通过: 16 失败: 0
# ============================================================
from unittest import check, finish

class MyErr(Exception):
    def __init__(kind, message):
        self.kind <- kind
        self.message <- message
    end

    def __str__() -> str:
        return self.kind + ": " + self.message
    end
end

class MyErr2(MyErr):
    def __init__(message):
        self.kind <- "MyErr2"
        self.message <- message
    end
end

class MyIOErr(ValueError):
    def __init__(path):
        self.path <- path
    end

    def __str__() -> str:
        return "io: " + self.path
    end
end

# 1) 按类名捕获
hit <- false
try:
    raise MyErr("TypeError", "boom")
except MyErr:
    hit <- true
end
check("raise custom instance + except class name", hit)

# 2) except X as e 拿到真实例
kind <- ""
msg <- ""
text <- ""
try:
    raise MyErr("ValueError", "bad value")
except MyErr as e:
    kind <- e.kind
    msg <- e.message
    text <- str(e)
end
check("except as e gets fields", kind == "ValueError" and msg == "bad value")
check("except as e uses class __str__", text == "ValueError: bad value")

# 3) ECL 基类链匹配
hit <- false
try:
    raise MyErr2("nested")
except MyErr:
    hit <- true
end
check("subclass exception caught by base except", hit)

hit <- false
text <- ""
try:
    raise MyErr2("nested2")
except MyErr2 as e:
    hit <- true
    text <- str(e)
end
check("subclass exception caught by itself", hit and text == "MyErr2: nested2")

# 4) 内建异常基类名匹配（class MyIOErr(ValueError)）
hit <- false
path <- ""
try:
    raise MyIOErr("/tmp/x")
except ValueError as e:
    hit <- true
    path <- e.path
end
check("builtin exception base name also matches", hit and path == "/tmp/x")

# 5) except Exception 兜底
hit <- false
try:
    raise MyErr("X", "y")
except Exception:
    hit <- true
end
check("except Exception catches custom exception", hit)

# 6) 顺序：先匹配具体类型
which <- ""
try:
    raise MyErr("X", "y")
except ValueError:
    which <- "value"
except MyErr:
    which <- "myerr"
except Exception:
    which <- "exception"
end
check("except matches the specific class in order", which == "myerr")

# 7) 重抛（handler 里再 raise 别的类型）
which <- ""
try:
    try:
        raise MyErr("X", "inner")
    except MyErr:
        raise ValueError("converted")
    end
except ValueError as e:
    which <- e.exc_type + ":" + e.message
end
check("rethrow a new exception in handler", which == "ValueError:converted")

# 8) finally 仍然执行
fin <- false
try:
    raise MyErr("X", "z")
except MyErr:
    fin <- true
finally:
    fin <- fin and true
end
check("try/except/finally all run", fin)

# 9) 内建异常照旧
caught <- false
info <- ""
try:
    raise ValueError("plain")
except ValueError as e:
    caught <- true
    info <- str(e)
end
check("builtin exception is still catchable", caught)
check("builtin exception str includes type prefix", info == "ValueError: plain")

# 10) 未匹配的异常继续向外抛（自定义 → 外层按基类接住）
which <- ""
try:
    try:
        raise MyIOErr("f")
    except KeyError:
        which <- "inner"
    end
except MyIOErr:
    which <- "outer"
end
check("unmatched exception propagates outward", which == "outer")


class MyBad(Exception):
    def __init__(code=0):
        self.code <- code
    end
end

hit <- false
code_ <- 0
try:
    raise MyBad(42)
except MyBad as e:
    hit <- true
    code_ <- e.code
end
check("default arguments + custom exception", hit and code_ == 42)

# 无参构造的异常类也能 raise
hit <- false
try:
    raise MyBad()
except MyBad as e:
    hit <- e.code == 0
end
check("raise instance constructed with no arguments", hit)


class MyMsgErr(Exception):
    def __init__(msg):
        Exception.__init__(msg)
    end
end

hit <- false
text <- ""
try:
    raise MyMsgErr("plain text")
except MyMsgErr as e:
    hit <- true
    text <- str(e)
end
check("base __init__ (used by str when no __str__)", hit and text == "plain text")

finish()
