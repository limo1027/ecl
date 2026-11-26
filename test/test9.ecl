# ============================================================
# test9：str / list 的底层语义（解释器 与 AOT 必须一致）
#   python ecl.py run     test/test9.ecl
#   python ecl.py compile test/test9.ecl -o test/test9.exe && test/test9.exe
# 覆盖：str 的 len / 下标 / 负下标 / 迭代 / list() / slice() / * 重复，
#       以及 list * int（str 一律按 UTF-8 码点，不是字节）。
# 期望：通过: 9 失败: 0
# ============================================================
from unittest import check, finish

s <- "中文ab"

check("len(str) 按码点算", len(s) == 4)
check("下标按码点取单字符", s[0] == "中" and s[1] == "文" and s[2] == "a" and s[3] == "b")
check("负下标从末尾数", s[-1] == "b" and s[-3] == "文")

chars <- []
for c in s:
    chars.append(c)
end
check("for 迭代按码点", chars == ["中", "文", "a", "b"])
check("list(str) 按码点", list(s) == ["中", "文", "a", "b"])

check("str 重复", s * 2 == "中文ab中文ab")
check("list 重复", [1, 2, 3] * 2 == [1, 2, 3, 1, 2, 3])
check("重复 0 次得空", len("[x]" * 0) == 0 and len([9] * 0) == 0)

check("slice(str) 按码点且返回 str",
      slice(s, 0, 2) == "中文" and slice(s, 1, 4) == "文ab" and
      slice(s, 2, 2) == "" and slice(s, 4, 99) == "" and
      slice(s, -2, 4) == "ab")

finish()
