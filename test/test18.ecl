# ============================================================
# test18：负例 —— 实参类型不在泛型白名单里
#   python ecl.py compile test/test18.ecl     # 必须编译失败
# 期望报错：泛型函数 'max2' 不支持类型 'str'（T 允许: int, float）
# ============================================================
from unittest import check, finish

def T[int, float] max2(T a, T b) -> T:
    if a > b:
        return a
    end
    return b
end

print(max2("a", "b"))

check("never executed", false)
finish()
