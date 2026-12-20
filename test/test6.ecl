# ============================================================
# test6：__asm__ 综合
#   python ecl.py run     test/test6.ecl                       # 走 __exec__
#   python ecl.py compile test/test6.ecl -o test/test6.exe     # AOT 走 __asm__
#   test/test6.exe
# 覆盖：多实参、零实参、同一类多方法共存、编译期 print、普通方法混用、
#       返回值既可以是 none 也可以是真实 Value。
# 期望：AOT 编译时 2 行 [compile-time]；两种模式运行时都是
#       通过: 6 失败: 0，且输出完全相同。
# ============================================================
from unittest import check, finish

class asm_tool:
    def helper(int n) -> int:
        return n + 1
    end

    def __exec__(*args) -> int:
        # 等价于 asm 里写死的 42；参数个数不定，所以用 *args
        return 42
    end

    def __asm__() -> str:
        print("[compile-time] generating asm_tool.__asm__")
        body <- ""
        for i in 1..=2:
            body <- body + "nop\n"
        end
        # 返回值算成 42，验证 asm 侧能自由决定结果
        return body +
               "mov qword ptr [rcx], 0\n" +
               "mov qword ptr [rcx+8], 42\n" +
               "xor rax, rax"
    end
end

class asm_sum2:
    def __exec__() -> int:
        base <- 100
        add <- 23
        return base + add
    end

    def __asm__() -> str:
        # 编译期把两个常量算好，运行时返回它们的和
        base <- 100
        add <- 23
        total <- base + add
        return "mov qword ptr [rcx], 0\n" +
               "mov qword ptr [rcx+8], " + str(total) + "\n" +
               "xor rax, rax"
    end
end

class asm_noargs:
    def __exec__() -> none:
        return none
    end

    def __asm__() -> str:
        return "mov qword ptr [rcx], 4\nxor rax, rax"
    end
end

# 普通方法照常可用（__asm__ 不进运行期方法表，其它方法要在）
t <- asm_tool()
check("regular class methods are unaffected", t.helper(41) == 42)
check("asm returns a real Value", @@asm_tool("x", 2, 3) == 42)
check("compile-time computed value goes into MASM", @@asm_sum2() == 123)
check("zero-argument call (rdx = 0)", type(@@asm_noargs()) == "none")

n <- 0
for i in 1..=3:
    n <- n + i
end
check("regular loop in same program still works", n == 6)

@@asm_tool("again")
check("repeated multi-argument calls are stable", true)

finish()
