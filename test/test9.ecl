# ============================================================
# test9：str / list 的底层语义（解释器 与 AOT 必须一致）
#   python ecl.py run     test/test9.ecl
#   python ecl.py compile test/test9.ecl -o test/test9.exe && test/test9.exe
# 覆盖：str 的 len / 下标 / 负下标 / 迭代 / list() / slice() / * 重复、
#       chr/ord（码点 <-> UTF-8）、以及 list * int
#       （str 一律按 UTF-8 码点，不是字节）。
# 期望：通过: 12 失败: 0
# ============================================================
from unittest import check, finish

s <- "中文ab"

check("len(str) counts code points", len(s) == 4)
check("indexing returns one code point", s[0] == "中" and s[1] == "文" and s[2] == "a" and s[3] == "b")
check("negative indices count from the end", s[-1] == "b" and s[-3] == "文")

chars <- []
for c in s:
    chars.append(c)
end
check("for iterates by code point", chars == ["中", "文", "a", "b"])
check("list(str) uses code points", list(s) == ["中", "文", "a", "b"])

check("str repetition", s * 2 == "中文ab中文ab")
check("list repetition", [1, 2, 3] * 2 == [1, 2, 3, 1, 2, 3])
check("repeating 0 times yields empty", len("[x]" * 0) == 0 and len([9] * 0) == 0)

check("slice(str) indexes code points and returns str",
      slice(s, 0, 2) == "中文" and slice(s, 1, 4) == "文ab" and
      slice(s, 2, 2) == "" and slice(s, 4, 99) == "" and
      slice(s, -2, 4) == "ab")

# chr / ord：码点 <-> UTF-8 字符串（bf_runner 用来自带输出字符）
check("chr/ord basics", chr(65) == "A" and ord("A") == 65)
check("chr/ord multibyte UTF-8", chr(0\x4E2D) == "中" and ord("中") == 0\x4E2D)
check("chr/ord round trip (including 4-byte)",
      ord(chr(0\x1F600)) == 0\x1F600 and len(chr(0\x1F600)) == 1)

finish()
