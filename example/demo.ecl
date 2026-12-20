# ============================================================
# ECL 0.2.3 综合演示
# 覆盖：三态空值、控制流、函数重载、类/魔术方法、异常、
#       match-case、with、解包、@@ 外部语言路由
# ============================================================

# ---------- 1. 变量与三态空值 ----------
int x <- 9
double d <- 3.14159d          # 128 位高精度
const MAX <- 999

define any maybe
print("maybe initial value:", maybe)   # 输出 unknown（未定义变量）

print("undefined:", undefined)
a <- 7
b <- 3
a <-> b                        # 交换后 a=3, b=7
print("After swap:", a, b)

# ---------- 2. 函数与重载 ----------
def area(int r) -> float:
    return 3.14159 * r * r
end

def area(int w, int h) -> int:
    return w * h
end

print("Circle area:", area(5))      # 走第一个重载
print("Rectangle area:", area(3, 4)) # 走第二个重载

# 单行函数 + 默认参数（定义处求值一次）
g <- 10
f(x, int base = g + 1) -> int <- x + base
g <- 99                        # 不影响 f 的默认值
print("f(5):", f(5))           # 5 + 11 = 16

# ---------- 3. 类与魔术方法 ----------
class Point:
    def __init__(int x, int y) -> none:
        self.x <- x
        self.y <- y
    end

    def __str__() -> str:
        return "(${self.x}, ${self.y})"
    end

    def __add__(other) -> Point:
        return Point(self.x + other.x, self.y + other.y)
    end

    def __eq__(other) -> bool:
        return self.x == other.x and self.y == other.y
    end
end

p1 <- Point(1, 2)
p2 <- Point(3, 4)
p3 <- p1 + p2
print("p1 + p2 =", p3)         # (4, 6)
print("p1 == p2 ?", p1 == p2)  # False

# ---------- 4. 异常处理 + 自定义异常 ----------
class MyErr(Exception):
    def __init__(kind, message):
        self.kind <- kind
        self.message <- message
    end
    def __str__() -> str:
        return self.kind + ": " + self.message
    end
end

try:
    int z <- 10 / 0
except ZeroDivisionError:
    print("Caught division by zero")
else:
    print("No error")
finally:
    print("finally always runs")
end

try:
    raise MyErr("TypeError", "boom")
except MyErr as e:
    print("Custom exception:", e.kind, str(e))
end

# ---------- 5. match-case + 类型模式 + 守卫 ----------
def describe(any v) -> str:
    match v:
        case int if v > 0:
            return "positive integer"
        case int:
            return "non-positive integer"
        case str:
            return "string"
        case _:
            return "other"
    end
end

print(describe(42), describe(-1), describe("hi"), describe(none))

# ---------- 6. with 上下文管理 ----------
class File:
    def __init__(str path):
        self.path <- path
    end
    def __enter__() -> File:
        print("Opening file:", self.path)
        return self
    end
    def __leave__(any exc_type, any exc_value) -> bool:
        print("Closing file:", self.path)
        return false               # 不吞异常
    end
    def read() -> str:
        return "File contents..."
    end
end

with File("a.txt") as fh:
    print(fh.read())
end

# ---------- 7. 解包 ----------
first, *rest <- [1, 2, 3, 4]
print("first =", first, "rest =", rest)

merged <- [0, *rest, 5]
print("merged =", merged)

# ---------- 8. @@ 外部语言路由（假设已 import py） ----------
# import py
# code <- """
# def add(a, b):
#     return a + b
# """
# @@py_py(code)                # 脱糖为 py_py().__exec__(code)

# ---------- 9. 循环 + 跳转 ----------
total <- 0
for i in 1..=10:
    if i % 2 == 0:
        continue
    end
    if i > 7:
        break
    end
    total <- total + i
end
print("Odd number sum (1,3,5,7):", total)   # 1+3+5+7 = 16

# ---------- 10. 类型判断 is ----------
print("42 is int:", 42 is int)
print("'hi' is str:", "hi" is str)
print("42 is str:", 42 is str)
print(0.1d+0.2d==0.3d)
print(i64(10**64))