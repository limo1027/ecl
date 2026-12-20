# ============================================================
# test3：__asm__ 最小 ABI
#   python ecl.py run     test/test3.ecl                       # 走 __exec__
#   python ecl.py compile test/test3.ecl -o test/test3.exe     # AOT 走 __asm__
#   test/test3.exe
# 验证：@@ 路由到 func_<类名>__asm__、rcx 结果指针可写、返回值是 none。
# 期望：两种模式都是 通过: 3 失败: 0，且输出完全相同。
# ============================================================
from unittest import check, finish

class asm_none:
    def __exec__(str code) -> none:
        # 解释执行时走这里：语义等价（直接返回 none）
        return none
    end

    def __asm__() -> str:
        # 唯一要求：把结果 Value 写成 none（tag=4, val=0）
        return "mov qword ptr [rcx], 4\nxor rax, rax"
    end
end

r1 <- @@asm_none("anything")
check("__asm__ can be called via @@ (no crash, normal exit)", true)
check("asm-written return value is none", type(r1) == "none")

r2 <- @@asm_none("another")
check("same class can be called repeatedly", type(r2) == "none")

finish()
