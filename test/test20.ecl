# ============================================================
# test20：函数装饰器（@something def func(): ... end）
#   python ecl.py run test/test20.ecl
#   python ecl.py compile test/test20.ecl -o test/temp/test20.exe && test/temp/test20.exe
#
# @something 脱糖为：
#   def func(): ... end
#   func <- something(func)
# 覆盖：
#   - 原样返回、包装器、替换函数、装饰器只在定义时执行一次
#   - 递归函数里的自调用经过装饰后的函数值
#   - 默认参数、生成器函数
#   - 前置函数调用被装饰函数、i64 函数也可被装饰
# ============================================================
from unittest import check, finish

def identity(fn):
    return fn
end

@identity
def add(a, b):
    return a + b
end

check("decorator can return the original function", add(2, 3) == 5)

# ---------- 包装器 + 调用计数 ----------
call_count <- 0

def trace(fn):
    def wrapper(*args):
        global.call_count <- global.call_count + 1
        return fn(*args)
    end
    return wrapper
end

@trace
def square(x) -> int:
    return x * x
end

check("decorator wrapper runs", square(4) == 16)
check("wrapper ran once", call_count == 1)

# ---------- 替换函数 ----------
def replace_with_constant(fn):
    def replacement():
        return 42
    end
    return replacement
end

@replace_with_constant
def replaced() -> int:
    return 1
end

check("name is rebound to the decorator result", replaced() == 42)

# ---------- 递归调用经过装饰器 ----------
hit_count <- 0

def count_calls(fn):
    def wrapper(*args):
        global.hit_count <- global.hit_count + 1
        return fn(*args)
    end
    return wrapper
end

@count_calls
def fib(n) -> int:
    if n < 2:
        return n
    end
    return fib(n - 1) + fib(n - 2)
end

check("recursive decorated function result", fib(5) == 5)
check("recursive calls go through the decorator", hit_count == 15)

# ---------- 默认参数 ----------
@identity
def greet(name, punct = "!"):
    return "hi " + name + punct
end

check("decorated function keeps default argument", greet("ecl") == "hi ecl!")
check("decorated function accepts explicit argument", greet("ecl", "?") == "hi ecl?")

# ---------- 装饰器在 def 时执行一次 ----------
deco_calls <- 0

def count_deco(fn):
    global.deco_calls <- global.deco_calls + 1
    return fn
end

@count_deco
def counted(x) -> int:
    return x
end

check("decorator runs when the function is defined", deco_calls == 1)
check("decorated function stays callable", counted(7) == 7 and deco_calls == 1)

# ---------- 生成器函数也可以被装饰 ----------
def passthrough(fn):
    def wrapper(*args):
        return fn(*args)
    end
    return wrapper
end

@passthrough
def gen3() -> generator:
    yield 1
    yield 2
    yield 3
end

check("decorated generator function", list(gen3()) == [1, 2, 3])

# ---------- 提前定义的函数调用后面声明的装饰函数 ----------
def add_two_after(fn):
    def wrapper(x) -> int:
        return fn(x) + 2
    end
    return wrapper
end

def call_later():
    return later(3)
end

@add_two_after
def later(x) -> int:
    return x * 2
end

check("forward call resolves to the decorated function", call_later() == 8)

# ---------- i64 函数也能被装饰（不能绕过装饰器走 int 特化） ----------
def double_after(fn):
    def wrapper(x) -> i64:
        return fn(x) + fn(x)
    end
    return wrapper
end

@double_after
def inc64(x) -> i64:
    return x + 1
end

check("decorated i64 function", inc64(3) == 8)

finish()
