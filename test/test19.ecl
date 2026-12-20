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
check("calling generator does not execute body", side == 0)
check("generator type is generator", type(g0) == "generator")
check("generator satisfies is generator", g0 is generator)

vals <- []
for x in g0:
    vals <- vals + [x]
end
check("for iterates generator", vals == [1, 2])
check("function body has run after iteration", side == 1)
check("list(gen()) works", list(gen0()) == [1, 2])
check("generator can only be iterated once", list(g0) == [])

# ---------- 2. 显式 __next__ 与耗尽 ----------
g1 <- gen0()
check("generator __next__ first value", g1.__next__() == 1)
check("generator __next__ second value", g1.__next__() == 2)
stopped <- false
try:
    g1.__next__()
except StopIteration:
    stopped <- true
end
check("exhausted generator raises StopIteration", stopped)

gpart <- gen0()
first <- gpart.__next__()
check("partial consumption then list", first == 1 and list(gpart) == [2])

# ---------- 3. yield 是表达式 / 无值 yield ----------
def echo():
    x <- yield 7
    yield x
end

check("yield expression value is none", list(echo()) == [7, none])

def empty_yield():
    yield
    yield
end

check("valueless yield produces none", list(empty_yield()) == [none, none])

# ---------- 4. while / 嵌套循环 / 嵌套生成器 ----------
def squares(n):
    int i <- 0
    while i < n:
        yield i * i
        i <- i + 1
    end
end

check("yield inside while loop", list(squares(4)) == [0, 1, 4, 9])

def outer():
    for v in squares(3):
        yield v + 1
    end
end

check("iterating another generator inside generator", list(outer()) == [1, 2, 5])

def add(base, items):
    for v in items:
        yield base + v
    end
end

check("generator with arguments", list(add(10, [1, 2, 3])) == [11, 12, 13])

# ---------- 5. return 结束生成器 ----------
def early():
    yield 1
    return
    yield 2
end

check("valueless return ends generator", list(early()) == [1])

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

check("class method generator", list(Seq().items()) == [0, 1, 2])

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

check("generator values inside try/finally", list(with_finally()) == ["a", "b"])
check("normal exhaustion runs finally", fin_count == 1)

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

check("custom iterator with list()", list(Countdown(3)) == [3, 2, 1])

cd_vals <- []
for c in Countdown(2):
    cd_vals <- cd_vals + [c]
end
check("custom iterator with for", cd_vals == [2, 1])

class Repeater:
    def __iter__() -> any:
        return Countdown(2)
    end
end

check("container __iter__ returns another iterator", list(Repeater()) == [2, 1])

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
check("for on object without __iter__ raises TypeError", no_iter_err)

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
check("exhausted list iterator raises StopIteration", lit_stop)

check("list() iterates list", list(lst) == [10, 20, 30])
check("list() iterates tuple", list((1, 2)) == [1, 2])
check("list() iterates str", list("abc") == ["a", "b", "c"])
check("list() iterates dict keys", list({"a": 1, "b": 2}) == ["a", "b"])

buf <- new_buffer(3)
buf[0] <- 65
buf[1] <- 66
buf[2] <- 67
check("list() iterates buffer", list(buf) == [65, 66, 67])
buf_vals <- []
for b in buf:
    buf_vals <- buf_vals + [b]
end
check("for iterates buffer", buf_vals == [65, 66, 67])

# ---------- 10. StopIteration 内建异常 ----------
stop_caught <- false
try:
    raise StopIteration
except StopIteration:
    stop_caught <- true
end
check("StopIteration can be caught by except", stop_caught)
check("StopIteration is a subclass of Exception", StopIteration is Exception)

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
check("continue/break inside for", kept == [0, 2, 3])

# ---------- 12. yield 在表达式中间 / 循环里 / 带参数 ----------
def expr_gen():
    x <- yield 1
    y <- (yield 2) == none
    yield x
    yield y
end

check("yield expression intermediate values persist across suspension", list(expr_gen()) == [1, 2, none, true])

def list_gen(items):
    for v in items:
        yield v * 2
    end
end

check("for-in loop inside generator", list(list_gen([1, 2, 3])) == [2, 4, 6])

def range_gen():
    for i in 1..=3:
        yield i * 10
    end
end

check("range loop inside generator", list(range_gen()) == [10, 20, 30])

def count_gen():
    int k <- 0
    for 3:
        yield k
        k <- k + 1
    end
end

check("count loop inside generator", list(count_gen()) == [0, 1, 2])

def default_gen(int a = 3):
    yield a
    yield a + 1
end

check("generator default arguments", list(default_gen()) == [3, 4] and
      list(default_gen(9)) == [9, 10])

def varargs_gen(*args):
    for a in args:
        yield a
    end
end

check("generator *args", list(varargs_gen(1, 2, 3)) == [1, 2, 3])

def kwargs_gen(**kw):
    yield kw.get("a", 0)
    yield kw.get("b", 0)
end

check("generator **kwargs", list(kwargs_gen(a=4, b=5)) == [4, 5])

def make_gen(int offset):
    def inner_gen():
        yield offset
        yield offset + 1
    end
    return inner_gen
end

make_f <- make_gen(10)
check("generator inside nested function (closure)", list(make_f()) == [10, 11])

class Acc:
    int n <- 0
    def gen():
        yield self.n
        self.n <- self.n + 1
        yield self.n
    end
end

acc <- Acc()
check("generator method reads/writes outer self", list(acc.gen()) == [0, 1] and acc.n == 1)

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

check("local variables persist across suspension in generator while/if",
      list(branch_gen(5)) == [0, -1, 2, -3, 6, 6])

finish()
