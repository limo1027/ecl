# ============================================================
# test11：负例 1 —— __asm__ 必须返回 str（带 -> str 注解）
# 本文件【故意编译失败】：检查器读完 __asm__ 的 return 就报错退出，
# 这正是本测试要断言的行为，所以下面的 check / finish 永远不会被执行。
# 期望：
#   python ecl.py compile test/test11.ecl --target asm   # 非 0 退出
#   静态检查错误: [行 N, 列 N] 返回值类型错误: 期望 str，但得到 int
# test_all.py 会把它当「预期编译失败」用例检查报错信息。
# ============================================================
from unittest import check, finish

class asm_bad:
    def __asm__() -> str:
        return 1
    end
end

@@asm_bad("x")

check("never reaches here", false)
finish()
