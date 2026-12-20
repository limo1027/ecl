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
check("__init__ default arguments take effect", c.n == 3 and c.tag == "x" and c.flag == True)
check("method default arguments take effect", c.describe() == "[ecl:3:2")
check("explicit arguments override defaults", c.describe(">", 5) == ">ecl:3:5")
check("__str__ default arguments take effect", str(c) == "*ecl*")

d <- C("two", 9)
check("omitting only some defaults", d.n == 9 and d.tag == "x" and d.flag == True)
check("remaining arguments still bind by position with partial defaults", d.describe("=") == "=two:9:2")

finish()
