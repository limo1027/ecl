# ============================================================
# test16：泛型函数（编译期特化成普通函数）
#   python ecl.py run     test/test16.ecl
#   python ecl.py compile test/test16.ecl -o test/test16.exe && test/test16.exe
#
# 语法：def T[int, float] 名字(T a, T b) -> T:
#   - 第一个标识符是类型占位符 T，方括号里是 T 允许特化成的具体类型
#   - 调用时按实参类型自动生成 名字__int / 名字__float 等普通函数
# 覆盖：int/float 各自动生成、int+float 混用按 float、嵌套调用、递归、
#       泛型调泛型、局部 T 变量、默认参数、类/struct 白名单、返回非 T、
#       解释器与 AOT 结果一致。
# 期望：通过: 30 失败: 0
# ============================================================
from unittest import check, finish

# ---------- 1. 基本：T 按实参特化 ----------
def T[int, float] max2(T a, T b) -> T:
    if a > b:
        return a
    end
    return b
end

check("int specialization", max2(3, 7) == 7)
check("float specialization", max2(2.5, 1.5) == 2.5)
check("int+float specializes to float", max2(4, 2.5) == 4.0)
check("negative numbers", max2(-3, -7) == -3)
check("nested call", max2(max2(1, 9), 4) == 9)

# ---------- 2. 三个参数 + 局部 T 变量 ----------
def T[int, float] sum3(T a, T b, T c) -> T:
    T tmp <- a + b
    return tmp + c
end

check("three ints", sum3(1, 2, 3) == 6)
check("three floats", sum3(1.5, 2.5, 3.0) == 7.0)
check("local T variable is specialized too", sum3(1.5, 0.5, 1.0) == 3.0)

# ---------- 3. 泛型调泛型 ----------
def T[int, float] max3(T a, T b, T c) -> T:
    return max2(max2(a, b), c)
end

check("generic calls generic (int)", max3(3, 9, 5) == 9)
check("generic calls generic (float)", max3(3.5, 9.5, 5.5) == 9.5)

# ---------- 4. 递归（自己调自己，命中同一个特化） ----------
def T[int] fact(T n) -> T:
    if n <= 1:
        return 1
    end
    return n * fact(n - 1)
end

check("recursive int specialization", fact(5) == 120)
check("recursive 0! == 1", fact(0) == 1)

# ---------- 5. 默认参数（非 T 参数） ----------
def T[int, float] scale(T x, int k = 2) -> T:
    return x * k
end

check("default argument float", scale(1.5) == 3.0)
check("default argument int", scale(2) == 4)
check("explicit k", scale(2, 5) == 10)
check("float boundary factor", scale(0.5, 3) == 1.5)

# ---------- 6. 返回非 T ----------
def T[int, float] is_neg(T x) -> bool:
    return x < 0
end

check("returns bool (int)", is_neg(-1) == true)
check("returns bool (float)", is_neg(1.5) == false)

# ---------- 7. 类 / struct / str 白名单 ----------
class Pt:
    def __init__(x, y):
        self.x <- x
        self.y <- y
    end
end

def T[Pt, str] describe(T v) -> str:
    if v is Pt:
        return "point(" + str(v.x) + "," + str(v.y) + ")"
    end
    return "text:" + v
end

p <- Pt(3, 4)
check("whitelisted class", describe(p) == "point(3,4)")
check("whitelisted str", describe("hi") == "text:hi")

struct IV:
    i32 v
end

def T[IV, int] value_of(T x) -> int:
    if x is int:
        return x
    end
    return x.v
end

iv <- IV()
iv.v <- 42
check("whitelisted struct", value_of(iv) == 42)
check("whitelisted struct outside the branch", value_of(7) == 7)

# ---------- 8. 同一个 T 出现在多个参数上 ----------
def T[str] join2(T a, T b) -> T:
    return a + b
end

check("str specialization", join2("ab", "cd") == "abcd")

# ---------- 9. 特化结果可当普通函数值传递 ----------
def T[int, float] twice(T x) -> T:
    return x + x
end

apply_result <- twice(21)
check("specialized function can be called normally", apply_result == 42)
check("same specialization reused twice", twice(1) + twice(2) == 6)

# ---------- 10. 循环里反复调用 ----------
total <- 0
i <- 0
while i < 5:
    total <- total + max2(i, 2)
    i <- i + 1
end
check("generic called in a loop", total == 2 + 2 + 2 + 3 + 4)

# ---------- 11. 与普通函数共存 ----------
def plain(a) -> str:
    return "plain:" + str(a)
end

check("regular functions are unaffected", plain(9) == "plain:9")
check("different names do not interfere", max2(1, 2) == 2 and twice(3) == 6)

# ---------- 12. 函数体里用 T 做类型判断（is T 会被替换成具体类型） ----------
def T[int, float] kind(T x) -> str:
    if x is T:
        return "T=" + type(x)
    end
    return "?"
end

check("is T (int)", kind(1) == "T=int")
check("is T (float)", kind(2.5) == "T=float")

finish()
