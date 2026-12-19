# ============================================================
# test20：生成器（yield）+ 迭代协议（__iter__/__next__）+ StopIteration
#   python ecl.py run test/test20.ecl
#   python ecl.py compile test/test20.ecl -o test/temp/test20.exe && test/temp/test20.exe
#
# 生成器由编译器降级成「内部类 + __state 字段 + __next__ 状态分支」，
# 解释器和 AOT 走同一份下降低级后的 IR，输出必须逐字节一致。
# 覆盖：
#   - 含 yield 的函数调用返回 generator，不执行函数体
#   - for / list() 迭代生成器；生成器只迭代一次，耗尽抛 StopIteration
#   - yield 是表达式（值为 none）；yield 无值产出 none
#   - return 无值结束生成器；try/finally 正常耗尽时执行 finally
#   - 自定义类实现 __iter__ / __next__；缺少 __iter__ 抛 TypeError
#   - 内建 list/dict/tuple/str/buffer 的迭代协议
# ============================================================
from unittest import check, finish

# ---------- 1. 调用返回生成器，不执行函数体 ----------
side <- 0

def gen0() -> generator:
    global.side <- 1
    yield 1
    yield 2
end

g0 <- gen0()
check("调用生成器不执行函数体", side == 0)
check("生成器类型是 generator", type(g0) == "generator")
check("生成器满足 is generator", g0 is generator)

vals <- []
for x in g0:
    vals <- vals + [x]
end
check("for 迭代生成器", vals == [1, 2])
check("迭代后函数体已执行", side == 1)
check("list(gen()) 可用", list(gen0()) == [1, 2])
check("生成器只能迭代一次", list(g0) == [])

# ---------- 2. 显式 __next__ 与耗尽 ----------
g1 <- gen0()
check("生成器 __next__ 第一个值", g1.__next__() == 1)
check("生成器 __next__ 第二个值", g1.__next__() == 2)
stopped <- false
try:
    g1.__next__()
except StopIteration:
    stopped <- true
end
check("生成器耗尽抛 StopIteration", stopped)

gpart <- gen0()
first <- gpart.__next__()
check("部分消费后再 list", first == 1 and list(gpart) == [2])

# ---------- 3. yield 是表达式 / 无值 yield ----------
def echo():
    x <- yield 7
    yield x
end

check("yield 表达式的值是 none", list(echo()) == [7, none])

def empty_yield():
    yield
    yield
end

check("yield 无值产出 none", list(empty_yield()) == [none, none])

# ---------- 4. while / 嵌套循环 / 嵌套生成器 ----------
def squares(n):
    int i <- 0
    while i < n:
        yield i * i
        i <- i + 1
    end
end

check("while 循环里的 yield", list(squares(4)) == [0, 1, 4, 9])

def outer():
    for v in squares(3):
        yield v + 1
    end
end

check("生成器里迭代另一个生成器", list(outer()) == [1, 2, 5])

def add(base, items):
    for v in items:
        yield base + v
    end
end

check("带参数的生成器", list(add(10, [1, 2, 3])) == [11, 12, 13])

# ---------- 5. return 结束生成器 ----------
def early():
    yield 1
    return
    yield 2
end

check("生成器里的 return 无值结束", list(early()) == [1])

# ---------- 6. 类方法生成器 ----------
class Seq:
    int n <- 3

    def items():
        int i <- 0
        while i < self.n:
            yield i
            i <- i + 1
        end
    end
end

check("类方法生成器", list(Seq().items()) == [0, 1, 2])

# ---------- 7. try/finally：正常耗尽时 finally 执行 ----------
fin_count <- 0

def with_finally():
    try:
        yield "a"
        yield "b"
    finally:
        global.fin_count <- fin_count + 1
    end
end

check("try/finally 里的生成器值", list(with_finally()) == ["a", "b"])
check("生成器正常耗尽执行 finally", fin_count == 1)

# ---------- 8. 自定义迭代协议 ----------
class Countdown:
    int cur <- 0

    def __init__(int start):
        self.cur <- start
    end

    def __iter__() -> any:
        return self
    end

    def __next__() -> any:
        if self.cur <= 0:
            raise StopIteration
        end
        int v <- self.cur
        self.cur <- self.cur - 1
        return v
    end
end

check("自定义迭代器 list()", list(Countdown(3)) == [3, 2, 1])

cd_vals <- []
for c in Countdown(2):
    cd_vals <- cd_vals + [c]
end
check("自定义迭代器 for", cd_vals == [2, 1])

class Repeater:
    def __iter__() -> any:
        return Countdown(2)
    end
end

check("容器的 __iter__ 返回另一个迭代器", list(Repeater()) == [2, 1])

class NoIter:
end

no_iter_err <- false
try:
    for z in NoIter():
        print(z)
    end
except TypeError:
    no_iter_err <- true
end
check("没有 __iter__ 的对象 for 抛 TypeError", no_iter_err)

# ---------- 9. 内建容器的迭代协议 ----------
lst <- [10, 20, 30]
lit <- lst.__iter__()
check("list.__iter__/__next__",
      lit.__next__() == 10 and lit.__next__() == 20 and lit.__next__() == 30)
lit_stop <- false
try:
    lit.__next__()
except StopIteration:
    lit_stop <- true
end
check("list 迭代器耗尽抛 StopIteration", lit_stop)

check("list() 迭代 list", list(lst) == [10, 20, 30])
check("list() 迭代 tuple", list((1, 2)) == [1, 2])
check("list() 迭代 str", list("abc") == ["a", "b", "c"])
check("list() 迭代 dict 得到键", list({"a": 1, "b": 2}) == ["a", "b"])

buf <- new_buffer(3)
buf[0] <- 65
buf[1] <- 66
buf[2] <- 67
check("list() 迭代 buffer", list(buf) == [65, 66, 67])
buf_vals <- []
for b in buf:
    buf_vals <- buf_vals + [b]
end
check("for 迭代 buffer", buf_vals == [65, 66, 67])

# ---------- 10. StopIteration 内建异常 ----------
stop_caught <- false
try:
    raise StopIteration
except StopIteration:
    stop_caught <- true
end
check("StopIteration 可被 except 捕获", stop_caught)
check("StopIteration 是 Exception 的子类", StopIteration is Exception)

# ---------- 11. for 里的 continue / break ----------
def nums():
    int i <- 0
    while i < 6:
        yield i
        i <- i + 1
    end
end

kept <- []
for n in nums():
    if n == 1:
        continue
    end
    if n == 4:
        break
    end
    kept <- kept + [n]
end
check("for 里的 continue/break", kept == [0, 2, 3])

# ---------- 12. yield 在表达式中间 / 循环里 / 带参数 ----------
def expr_gen():
    x <- yield 1
    y <- (yield 2) == none
    yield x
    yield y
end

check("yield 表达式中间值跨挂起保存", list(expr_gen()) == [1, 2, none, true])

def list_gen(items):
    for v in items:
        yield v * 2
    end
end

check("生成器里的 for-in 循环", list(list_gen([1, 2, 3])) == [2, 4, 6])

def range_gen():
    for i in 1..=3:
        yield i * 10
    end
end

check("生成器里的 range 循环", list(range_gen()) == [10, 20, 30])

def count_gen():
    int k <- 0
    for 3:
        yield k
        k <- k + 1
    end
end

check("生成器里的计数循环", list(count_gen()) == [0, 1, 2])

def default_gen(int a = 3):
    yield a
    yield a + 1
end

check("生成器默认参数", list(default_gen()) == [3, 4] and
      list(default_gen(9)) == [9, 10])

def varargs_gen(*args):
    for a in args:
        yield a
    end
end

check("生成器 *args", list(varargs_gen(1, 2, 3)) == [1, 2, 3])

def kwargs_gen(**kw):
    yield kw.get("a", 0)
    yield kw.get("b", 0)
end

check("生成器 **kwargs", list(kwargs_gen(a=4, b=5)) == [4, 5])

def make_gen(int offset):
    def inner_gen():
        yield offset
        yield offset + 1
    end
    return inner_gen
end

make_f <- make_gen(10)
check("嵌套函数里的生成器（闭包）", list(make_f()) == [10, 11])

class Acc:
    int n <- 0
    def gen():
        yield self.n
        self.n <- self.n + 1
        yield self.n
    end
end

acc <- Acc()
check("生成器方法读写外层 self", list(acc.gen()) == [0, 1] and acc.n == 1)

def branch_gen(int n):
    int total <- 0
    int i <- 0
    while i < n:
        if i % 2 == 0:
            total <- total + i
            yield total
        else:
            yield -i
        end
        i <- i + 1
    end
    yield total
end

check("生成器里 while/if 局部变量跨挂起",
      list(branch_gen(5)) == [0, -1, 2, -3, 6, 6])

finish()
