# ============================================================
# test12：负例 2 —— __asm__ 必须返回 str（无注解，走 A3 兜底）
# 本文件【故意编译失败】：asm.py 在编译期用解释器求值时发现返回值不是
# str，直接报错退出；所以下面的 check / finish 永远不会被执行。
# 期望：
#   python ecl.py compile test/test12.ecl --target asm   # 非 0 退出
#   编译错误: asm_bad2.__asm__ 必须返回 str（实际返回 int）
# test_all.py 会把它当「预期编译失败」用例检查报错信息。
# ============================================================
from unittest import check, finish

class asm_bad2:
    def __asm__():
        return 1
    end
end

@@asm_bad2("x")

check("never reaches here", false)
finish()
