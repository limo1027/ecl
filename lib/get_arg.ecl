# std/get_arg.ecl —— 命令行参数（纯 ECL，无辅助 API）
dll_import "kernel32.dll":
    def GetCommandLineA() -> cstr
end

def get_args() -> list:
    cmd <- str(GetCommandLineA())
    result <- []
    cur <- ""
    in_quote <- false
    had_quote <- false               # 这个 token 出现过引号
    for ch in cmd:
        if ch == "\"":
            in_quote <- not in_quote
            had_quote <- true        # 开/关引号都算
        elif ch == " " and not in_quote:
            if len(cur) > 0 or had_quote:
                result.append(cur)   # 有引号才保留空串
            end
            cur <- ""
            had_quote <- false
        else:
            cur <- cur + ch
        end
    end
    if len(cur) > 0 or had_quote:    # 行尾兜底同样处理
        result.append(cur)
    end
    return result
end



def get_real_args() -> list:
    cmd <- str(GetCommandLineA())
    return cmd
end
