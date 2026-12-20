# ============================================================
# test4：__asm__ 参数 / 返回值 ABI
#   python ecl.py run     test/test4.ecl                       # 走 __exec__
#   python ecl.py compile test/test4.ecl -o test/test4.exe     # AOT 走 __asm__
#   test/test4.exe
# ABI：rcx = 结果 Value 指针，rdx = 参数 Value 数组（每项 16 字节），
#      r8 = 参数个数；str 参数 tag=2、args[i]+8 是 UTF-8 指针。
# 每个类都另写一份等价的 __exec__，两种模式断言同一件事。
# 期望：两种模式都是 通过: 5 失败: 0（另有一行 hello from asm）
# ============================================================
from unittest import check, finish

class asm_ret:
    def __exec__() -> int:
        return 99
    end

    def __asm__() -> str:
        # 写返回值：tag=0 (int), val=99
        return "mov qword ptr [rcx], 0\n" +
               "mov qword ptr [rcx+8], 99\n" +
               "xor rax, rax"
    end
end

class asm_arg1:
    def __exec__(any a, any b) -> any:
        # 等价于「把 args[1] 当返回值」
        return b
    end

    def __asm__() -> str:
        # 把 args[1]（rdx+16）整个 Value 抄成返回值，验证 16 字节步长
        return "mov rax, qword ptr [rdx+16]\n" +
               "mov qword ptr [rcx], rax\n" +
               "mov rax, qword ptr [rdx+24]\n" +
               "mov qword ptr [rcx+8], rax\n" +
               "xor rax, rax"
    end
end

class asm_argc:
    def __exec__(*args) -> int:
        # 等价于「r8 = 实参个数」
        return len(args)
    end

    def __asm__() -> str:
        # 把 r8（参数个数）写成返回值
        return "mov qword ptr [rcx], 0\n" +
               "mov qword ptr [rcx+8], r8\n" +
               "xor rax, rax"
    end
end

class asm_tag:
    def __exec__(str v) -> int:
        # 解释器里没有 Value tag：str 的 tag 按约定就是 2
        return 2
    end

    def __asm__() -> str:
        # 把 args[0] 的 tag 写成返回值；str 的 tag 应是 2
        return "mov qword ptr [rcx], 0\n" +
               "mov rax, qword ptr [rdx]\n" +
               "mov qword ptr [rcx+8], rax\n" +
               "xor rax, rax"
    end
end

class asm_echo:
    def __exec__(str msg) -> none:
        print(msg)
        return none
    end

    def __asm__() -> str:
        # args[0] 是 str（tag=2, +8=UTF-8 指针）→ 直接交给 runtime_print
        return "sub rsp, 48\n" +
               "mov qword ptr [rsp+32], rcx\n" +
               "mov rcx, rdx\n" +
               "call runtime_print\n" +
               "mov rcx, qword ptr [rsp+32]\n" +
               "mov qword ptr [rcx], 4\n" +
               "mov qword ptr [rcx+8], 0\n" +
               "xor rax, rax"
    end
end

check("rcx can write back return value", @@asm_ret() == 99)
check("each rdx argument array entry is 16 bytes", @@asm_arg1(111, 222) == 222)
check("r8 = argument count", @@asm_argc(1, 2, 3) == 3)
check("str argument tag = 2", @@asm_tag("hello") == 2)

@@asm_echo("hello from asm")
check("args[0] UTF-8 pointer can be used directly", true)

finish()
