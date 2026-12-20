# ============================================================
# test13：默认参数（解释器 与 AOT 必须一致）
#   python ecl.py run     test/test13.ecl
#   python ecl.py compile test/test13.ecl -o test/test13.exe && test/test13.exe
# 覆盖：字面量默认值、大写 None 别名、非字面量表达式默认值（定义处求值一次）、
#       带类型注解的默认值、int 特化函数带默认值、类方法默认值。
# 期望：通过: 10 失败: 0
# ============================================================
from unittest import check, finish

g <- 10

def f1(a, b=None):
    return b
end

def f2(a, b=g + 1):
    return b
end

def f3(a, b=g * 2, c="x"):
    return str(b) + c
end

def f4(int a, int b = g + 5) -> int:
    return a + b
end

def f5(i64 a, i64 b = 7) -> i64:
    return a + b
end

class C:
    def __init__(name, tag=None, n=g + 2):
        self.name <- name
        self.tag <- tag
        self.n <- n
    end

    def show(prefix="<", extra=g):
        return prefix + self.name + ":" + str(self.n) + ":" + str(extra)
    end
end

check("literal default + uppercase None alias", f1(1) == none and f1(1, 2) == 2)
check("expression default", f2(1) == 11)
check("expression default can be explicitly overridden", f2(1, 99) == 99)
check("multiple defaults", f3(1) == "20x" and f3(1, 5) == "5x")
check("typed expression default", f4(1) == 16 and f4(1, 1) == 2)
check("int-specialized function keeps defaults", f5(1) == 8)

c <- C("ecl")
check("class method default (None)", c.tag == none and c.n == 12)
check("class method default (expression)", c.show() == "<ecl:12:10")
d <- C("two", "T", 5)
check("class method explicit arguments", d.show(">", 3) == ">two:5:3")

# 默认值在定义处求值一次：之后改全局不影响已定义的默认值
g <- 999
check("defaults are evaluated only once at definition", f2(1) == 11 and c.show() == "<ecl:12:10")

finish()
