# ============================================================
# test15：`is` / `is not` —— isinstance 语义的类型判断
#   python ecl.py run     test/test15.ecl
#   python ecl.py compile test/test15.ecl -o test/test15.exe && test/test15.exe
# 覆盖：内置类型名（int / str / float / double / bool / none / null /
#       list / dict / tuple）、`is not`、ECL 类继承链、内建异常实例
#       （ValueError(...) is Exception）、“普通类实例 is Exception 必须为
#       false”（is 没有 except 的免费通道）、struct 类型名、循环条件。
# 期望：通过: 50 失败: 0
# ============================================================
from unittest import check, finish

def get_none():
    return none
end

# ---------- 1. 内置类型 ----------
check("int is int", 42 is int)
check("int 不是 str", not (42 is str))
check("str is str", "abc" is str)
check("float is float", 1.5 is float)
check("float is not int", 1.5 is not int)
check("bool is bool", true is bool)
check("none is none", none is none)
nv <- get_none()
check("运行时值为 none 也能判断", nv is none)
check("null is null", null is null)
check("null 不是 none", not (null is none))
check("list is list", [1, 2] is list)
check("list 不是 dict", [1, 2] is not dict)
check("dict is dict", {"a": 1} is dict)
check("tuple is tuple", (1, 2) is tuple)
check("tuple 不是 list", (1, 2) is not list)
check("is any 恒真", 42 is any and "x" is any and none is any)

# ---------- 2. 变量与表达式 ----------
num <- 7
text <- "hi"
check("变量 is int", num is int)
check("变量 is not str", num is not str)
check("变量 is str", text is str)
arr <- [1, 2, 3]
check("[] 结果 is list", arr is list)
check("算术结果仍是 int", (num + 1) is int)
check("字符串拼接结果 is str", (text + "!") is str)

# ---------- 3. ECL 类继承链（isinstance 语义） ----------
class Animal:
    def __init__(name):
        self.name <- name
    end

    def speak() -> str:
        return "..."
    end
end

class Dog(Animal):
    def speak() -> str:
        return "woof"
    end
end

class Cat(Animal):
    def speak() -> str:
        return "meow"
    end
end

class Robot:
    def __init__(name):
        self.name <- name
    end
end

d <- Dog("a")
c <- Cat("b")
r <- Robot("c")

check("子类实例 is 自己", d is Dog)
check("子类实例 is 基类", d is Animal)
check("另一个子类 is 基类", c is Animal)
check("兄弟类之间不匹配", d is not Cat)
check("无关类不匹配", d is not Robot)
check("无关类实例 is 自己", r is Robot)
check("无关类实例 is not Animal", r is not Animal)

# is 没有 except 的“Exception 匹配一切”免费通道
check("普通类实例 is not Exception", r is not Exception)
check("普通类实例 is not ValueError", r is not ValueError)

def describe(x) -> str:
    if x is int:
        return "int"
    end
    if x is str:
        return "str"
    end
    if x is none:
        return "none"
    end
    if x is Animal:
        return "animal"
    end
    return "other"
end

# ---------- 4. 异常类链 ----------
class MyErr(Exception):
    def __init__(msg):
        self.message <- msg
    end
end

class MyErr2(MyErr):
    def __init(msg):
        self.message <- msg
    end
end

class MyIOErr(ValueError):
    def __init(path):
        self.path <- path
    end
end

e1 <- MyErr("x")
e2 <- MyErr2("x")
e3 <- MyIOErr("/tmp/x")
e4 <- ValueError("plain")

check("自定义异常实例 is 自己", e1 is MyErr)
check("自定义异常子类实例 is 基类", e2 is MyErr)
check("自定义异常子类实例 is 自己", e2 is MyErr2)
check("内建异常基类名也参与 is", e3 is ValueError)
check("自定义异常 is Exception", e1 is Exception)
check("内建异常实例 is 自己", e4 is ValueError)
check("内建异常实例 is Exception", e4 is Exception)
check("内建异常实例 is not TypeError", e4 is not TypeError)

caught_is_myerr <- false
try:
    raise MyErr2("boom")
except MyErr as e:
    caught_is_myerr <- (e is MyErr) and (e is MyErr2) and (e is Exception)
end
check("except as e 的实例 is 类链", caught_is_myerr)

# ---------- 5. 综合：按类型分派 ----------
check("describe(1) == int", describe(1) == "int")
check("describe(\"s\") == str", describe("s") == "str")
check("describe(none) == none", describe(none) == "none")
check("describe(Dog) == animal", describe(d) == "animal")
check("describe(Robot) == other", describe(r) == "other")

# ---------- 6. struct / 循环 / type() 一致性 ----------
struct POINT:
    i32 x
    i32 y
end

struct PAIR:
    i32 a
    i32 b
end

pt <- POINT()
pt.x <- 1
pt.y <- 2
check("struct 实例 is 自己的类型名", pt is POINT)
check("struct 实例 is not 别的 struct", pt is not PAIR)
check("struct 实例 is not int", pt is not int)

vals <- [1, 2, 3]
i <- 0
total <- 0
while i < len(vals):
    if vals[i] is int:
        total <- total + vals[i]
    end
    i <- i + 1
end
check("循环条件里用 is 累加", total == 6 and (vals is list))

check("is 与 type() 一致", (42 is int) == (type(42) == "int") and ("a" is int) == (type("a") == "int"))

finish()
