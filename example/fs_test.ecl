# ============================================================
# example/fs_test.ecl —— lib/fs.ecl 与 str 地址/字节构造功能测试
#
# 运行（在仓库根目录）：
#   python ecl.py run example/fs_test.ecl
#   python ecl.py compile example/fs_test.ecl --remove-output -o test/temp/fs_test.exe
#   test/temp/fs_test.exe
#
# 测试文件/目录创建在当前工作目录，结束后自行清理。
# ============================================================
from unittest import check, finish
from fs import read_text, write_text, append_text, exists, is_dir
from fs import file_size, list_dir, delete_file, rename_file
from fs import create_dir, delete_dir

FILE_A <- "fs_example_a.txt"
FILE_B <- "fs_example_b.txt"
WORK_DIR <- "fs_example_dir"

# 清理上次可能残留的测试产物
delete_file(FILE_A)
delete_file(FILE_B)
delete_file(WORK_DIR + "\\inner.txt")
delete_dir(WORK_DIR)

# ---------- 1. 文本读写（UTF-8 字节） ----------
TEXT <- "Hello, ECL! 你好\n"

check("write_text 写入", write_text(FILE_A, TEXT))
check("exists 文件存在", exists(FILE_A))
check("is_dir 普通文件返回 false", not is_dir(FILE_A))
check("read_text 读回 UTF-8 文本", read_text(FILE_A) == TEXT)
check("file_size 按 UTF-8 字节计数", file_size(FILE_A) == 19)

check("append_text 追加", append_text(FILE_A, "tail"))
check("追加后的内容", read_text(FILE_A) == TEXT + "tail")
check("追加后的文件大小", file_size(FILE_A) == 23)

# ---------- 2. 重命名 / 目录 ----------
check("rename_file 重命名", rename_file(FILE_A, FILE_B))
check("旧文件不存在", not exists(FILE_A))
check("新文件存在", exists(FILE_B))

check("create_dir 创建目录", create_dir(WORK_DIR))
check("is_dir 识别目录", is_dir(WORK_DIR))
check("目录内写入文件", write_text(WORK_DIR + "\\inner.txt", "abc"))
check("list_dir 列出目录内容", list_dir(WORK_DIR) == "inner.txt")
check("delete_file 删除目录内文件", delete_file(WORK_DIR + "\\inner.txt"))
check("delete_dir 删除空目录", delete_dir(WORK_DIR))
check("目录已删除", not exists(WORK_DIR))

# ---------- 3. &str 取字节地址 + str_from_ptr 构造 str ----------
ADDR <- &TEXT
check("&str 得到非空地址", ADDR != 0)
check("str_from_ptr 按 NUL 往返", str_from_ptr(ADDR) == TEXT)
check("str_from_ptr 指定字节长度", str_from_ptr(ADDR, 5) == "Hello")

BUF <- new_buffer(8)
BUF[0] <- 65
BUF[1] <- 66
BUF[2] <- 67
BUF[3] <- 0
check("str_from_ptr 从 buffer 地址构造", str_from_ptr(&BUF) == "ABC")
check("str_from_ptr 从 buffer 指定长度", str_from_ptr(&BUF, 2) == "AB")
check("str_from_ptr 读取 0 字节", str_from_ptr(&BUF, 0) == "")
free(BUF)

# ---------- 清理 ----------
check("清理测试文件", delete_file(FILE_B))
finish()
