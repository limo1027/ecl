# ============================================================
# test5：__asm__ 编译期求值
#   python ecl.py run     test/test5.ecl                       # 走 __exec__
#   python ecl.py compile test/test5.ecl -o test/test5.exe     # AOT 走 __asm__
#   test/test5.exe
# 验证：__asm__ 方法体由解释器在编译期跑一次，for 循环拼字符串可用，
#       副作用（print）在**编译时**输出（只在 AOT 编译时出现），
#       编译期算出的常量被写进 MASM。
# 期望：AOT 编译时打印 [compile-time] ...；两种模式运行时都是
#       通过: 3 失败: 0，且输出完全相同。
# ============================================================
from unittest import check, finish

class asm_loop:
    def __exec__(str code) -> none:
        # 解释执行时走这里；不打印，保证两种模式运行期输出一致
        return none
    end

    def __asm__() -> str:
        print("[compile-time] generating MASM for asm_loop")
        body <- ""
        for i in 1..=3:
            body <- body + "nop\n"
        end
        return body + "mov qword ptr [rcx], 4\nxor rax, rax"
    end
end

class asm_counter:
    def __exec__() -> int:
        # 和 __asm__ 里同样的编译期累加，只是发生在运行时
        total <- 0
        for i in 1..=5:
            total <- total + i
        end
        return total
    end

    def __asm__() -> str:
        # 编译期累加：把 1..5 的和（15）写进返回值
        total <- 0
        for i in 1..=5:
            total <- total + i
        end
        return "mov qword ptr [rcx], 0\n" +
               "mov qword ptr [rcx+8], " + str(total) + "\n" +
               "xor rax, rax"
    end
end

r <- @@asm_loop("ignored")
check("compile-time concatenated asm is callable", type(r) == "none")
check("compile-time computed value goes into MASM", @@asm_counter() == 15)

n <- 0
for i in 1..=3:
    n <- n + 1
end
check("runtime loops still work", n == 3)

finish()
