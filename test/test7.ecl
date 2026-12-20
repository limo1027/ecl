# ============================================================
# test7：__exec__ + __asm__ 双模式类
#   python ecl.py run     test/test7.ecl     # 走 __exec__（解释执行）
#   python ecl.py compile test/test7.ecl -o test/test7.exe && test/test7.exe
#                                            # AOT 走 __asm__ 内联
# 验证：同一个 @@ 调用点，解释执行回退到 __exec__、AOT 走 __asm__，
#       两条路径互斥（只会走一条）。两种模式的输出完全相同。
# 期望：通过: 3 失败: 0
# ============================================================
from unittest import check, finish

class dual:
    def __exec__(str code) -> none:
        # 解释执行时走这里：返回 none
        return none
    end

    def __asm__() -> str:
        # AOT 编译期走这里：运行时直接 call，返回 int 42
        return "mov qword ptr [rcx], 0\n" +
               "mov qword ptr [rcx+8], 42\n" +
               "xor rax, rax"
    end
end

r <- @@dual("hello dual")
exec_ran <- (type(r) == "none")
asm_ran <- (type(r) == "int" and r == 42)
check("only one path runs (not both)", exec_ran != asm_ran)
check("return value comes from __exec__ none or __asm__ 42", exec_ran or asm_ran)

d <- dual()
check("dual-mode class can be instantiated normally", type(d) == "dual")

finish()
