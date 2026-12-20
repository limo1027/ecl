# ============================================================
# test17：负例 —— 泛型函数不接受 any 类型的实参
#   python ecl.py compile test/test17.ecl     # 必须编译失败
# 期望报错：TypeError: 泛型函数 'max2' 不接受 any 类型，请使用具体的类型
# ============================================================
from unittest import check, finish

def takes_any(any v) -> any:
    return v
end

def T[int, float] max2(T a, T b) -> T:
    if a > b:
        return a
    end
    return b
end

print(max2(takes_any(1), 2))

check("never executed", false)
finish()
