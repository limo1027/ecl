# ============================================================
# test8：类方法默认参数（解释器 与 AOT 必须一致）
#   python ecl.py run     test/test8.ecl
#   python ecl.py compile test/test8.ecl -o test/test8.exe && test/test8.exe
# 覆盖：__init__ 的 str/int/bool 默认参数、普通方法默认参数、
#       省略部分默认、__str__ 带默认参数。
# 期望：通过: 6 失败: 0
# ============================================================
from unittest import check, finish

class C:
    def __init__(str name, int n = 3, str tag = "x", bool flag = True) -> none:
        self.name <- name
        self.n <- n
        self.tag <- tag
        self.flag <- flag
    end

    def describe(str prefix = "[", int width = 2) -> str:
        return prefix + self.name + ":" + str(self.n) + ":" + str(width)
    end

    def __str__(str wrap = "*") -> str:
        return wrap + self.name + wrap
    end
end

c <- C("ecl")
check("__init__ 默认参数生效", c.n == 3 and c.tag == "x" and c.flag == True)
check("方法默认参数生效", c.describe() == "[ecl:3:2")
check("显式传参覆盖默认值", c.describe(">", 5) == ">ecl:3:5")
check("__str__ 的默认参数生效", str(c) == "*ecl*")

d <- C("two", 9)
check("只省略部分默认值", d.n == 9 and d.tag == "x" and d.flag == True)
check("部分默认时其它参数仍按位置绑定", d.describe("=") == "=two:9:2")

finish()
