from unittest import check, finish
print("---- 边界回归：本轮修复点 ----")

# 1. 重载 + 默认参数 + *args 混合（对应 define 无条件发射的修复）
def pick():
    return 0
end
def pick(x):
    return x
end
def pick(x, y = 10):
    return x + y
end
def collect(*args):
    n <- 0
    for a in args:
        n <- n + a
    end
    return n
end
r1 <- pick()
r2 <- pick(5)
r3 <- pick(1, 2)
r5 <- collect(1, 2)
r6 <- collect(1, 2, 3, 4)
check("重载+默认值+varargs", r1 == 0 and r2 == 5 and r3 == 3 and r5 == 3 and r6 == 10)

# 2. with 返回资源被 body 修改（对应 store_share 的修复）
ledger <- []
class Ledger:
    def __enter__():
        ledger.clear()
        ledger.append("open")
        return ledger
    end
    def __leave__(etype, evalue):
        ledger.append("close")
        return False
    end
end
with Ledger() as lg:
    lg.append("tx1")
    lg.append("tx2")
end
check("with 资源引用绑定", (ledger == ["open", "tx1", "tx2", "close"]))

# 2b. with 异常路径：leave 拿到异常且 body 的修改留在资源上
ledger.clear()
caught <- False
unreachable <- False
try:
    with Ledger() as lg:
        lg.append("boom")
        raise ValueError("fail")
    end
except:
    caught <- True
else:
    unreachable <- True
end
check("with 异常路径", (caught = True and unreachable = False))

out_ <- 100
# 3. 闭包捕获（global_set 共享语义）
def make_counter():
    n <- 0
    def inc():
        last.n <- last.n + 1
        global.out_ <- 200
        return last.n
    end
    return inc
end
c1 <- make_counter()
c2 <- make_counter()
a <- c1()
a <- c1()
b <- c2()
check("global/last测试", a == 2 and b == 1 and out_ == 200)
check("range测试 [1/5]", range(1, 3, 2) == [1])     # [1]
check("range测试 [2/5]", range(5, 0, -1) == [5, 4, 3, 2, 1])    # [5, 4, 3, 2, 1]  ← 负 step
check("range测试 [3/5]", range(3) == [0, 1, 2])           # [0, 1, 2]
check("range测试 [4/5]", range(5, 1, -2) == [5, 3])    # [5, 3]
check("range测试 [5/5]", range(0) == [])           # []
finish()