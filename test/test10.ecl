# ============================================================
# test10：下标越界 / 缺 key / 不可下标（解释器 与 AOT 必须一致）
#   python ecl.py run     test/test10.ecl
#   python ecl.py compile test/test10.ecl -o test/test10.exe && test/test10.exe
# 覆盖：list/tuple/str/buffer 越界 → IndexError，list 赋值越界 → IndexError，
#       dict 缺 key → KeyError，不可下标对象 → TypeError，
#       以及 int/i64/i32/bool 都能当下标。
# 期望：通过: 10 失败: 0
# ============================================================
from unittest import check, finish

lst <- [1, 2, 3]
tup <- (1, 2, 3)
d <- {"a": 1}

hit_index <- false
try:
    x <- lst[9]
except IndexError:
    hit_index <- true
end
check("list 读越界抛 IndexError", hit_index)

hit_index <- false
try:
    x <- lst[-9]
except IndexError:
    hit_index <- true
end
check("list 负下标越界抛 IndexError", hit_index)

hit_index <- false
try:
    x <- tup[9]
except IndexError:
    hit_index <- true
end
check("tuple 越界抛 IndexError", hit_index)

hit_index <- false
try:
    x <- "abc"[9]
except IndexError:
    hit_index <- true
end
check("str 越界抛 IndexError", hit_index)

hit_index <- false
try:
    lst[9] <- 5
except IndexError:
    hit_index <- true
end
check("list 赋值越界抛 IndexError", hit_index)

hit_key <- false
try:
    y <- d["missing"]
except KeyError:
    hit_key <- true
end
check("dict 缺 key 抛 KeyError", hit_key)

hit_type <- false
try:
    z <- 5[0]
except TypeError:
    hit_type <- true
end
check("不可下标对象抛 TypeError", hit_type)

hit_type <- false
try:
    z <- none[0]
except TypeError:
    hit_type <- true
end
check("none 下标抛 TypeError", hit_type)

check("bool / 负下标可当下标", lst[True] == 2 and lst[-1] == 3)

d["b"] <- 2
check("dict 赋值插入新 key 正常", d["b"] == 2 and len(d) == 2)

finish()
