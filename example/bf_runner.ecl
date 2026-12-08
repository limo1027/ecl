# ============================================================
# lib/bf.ecl —— Brainfuck 解释器模块
# ============================================================
class bf_core:
    def __init__(str source, str input_data = "") -> none:
        self.source <- source
        self.input <- input_data
        self.input_pos <- 0
        self.tape <- [0] * 30000
        self.ptr <- 0
        self.jumps <- self.build_jumps()
    end

    def build_jumps() -> list:
        jumps <- [0] * len(self.source)
        stack <- []
        for i in 0..len(self.source):
            c <- self.source[i]
            if c == "[":
                stack.append(i)
            elif c == "]":
                if len(stack) == 0:
                    raise ValueError("unmatched ']' at " + str(i))
                end
                j <- stack.pop()
                jumps[i] <- j
                jumps[j] <- i
            end
        end
        if len(stack) != 0:
            raise ValueError("unmatched '[' at " + str(stack[len(stack)-1]))
        end
        return jumps
    end

    def read_char() -> int:
        if self.input_pos >= len(self.input):
            return 0
        end
        c <- self.input[self.input_pos]
        self.input_pos <- self.input_pos + 1
        return c
    end

    def run() -> none:
        ip <- 0
        src <- self.source
        n <- len(src)
        while ip < n:
            c <- src[ip]
            if c == ">":
                self.ptr <- self.ptr + 1
            elif c == "<":
                self.ptr <- self.ptr - 1
            elif c == "+":
                self.tape[self.ptr] <- (self.tape[self.ptr] + 1) % 256
            elif c == "-":
                self.tape[self.ptr] <- (self.tape[self.ptr] + 255) % 256
            elif c == ".":
                write(chr(self.tape[self.ptr]))        # ← 不用 chr，直接输出 int
            elif c == ",":
                self.tape[self.ptr] <- self.read_char()
            elif c == "[":
                if self.tape[self.ptr] == 0:
                    ip <- self.jumps[ip]
                end
            elif c == "]":
                if self.tape[self.ptr] != 0:
                    ip <- self.jumps[ip]
                end
            end
            ip <- ip + 1
        end
    end
end

# @@ 语法要求的目标类：扁平名 bf_bf，实现 __exec__
class bf:
    def __exec__(str code) -> none:
        b <- bf_core(code)
        b.run()
        return none            # ← 新契约：直接运行，返回 none
    end
end

# Hello World 的 "." 现在会输出一串 int（ASCII 码），不输出字符串
# 简单验证：+++[.] → 输出 3
@@bf("+++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++.-----------------------------------------.+++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++.------------------.++++++++++++++++++++++++.-----------------------------------------------------------------------------------------.+++++++.+++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++.---.+++++++..+++.-------------------------------------------------------------------------------.+++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++.--------.+++.------.--------.-------------------------------------------------------------------.++++++.")