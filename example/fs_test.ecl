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

check("write_text writes", write_text(FILE_A, TEXT))
check("exists sees the file", exists(FILE_A))
check("is_dir returns false for regular file", not is_dir(FILE_A))
check("read_text reads back UTF-8 text", read_text(FILE_A) == TEXT)
check("file_size counts UTF-8 bytes", file_size(FILE_A) == 19)

check("append_text appends", append_text(FILE_A, "tail"))
check("content after append", read_text(FILE_A) == TEXT + "tail")
check("file size after append", file_size(FILE_A) == 23)

# ---------- 2. 重命名 / 目录 ----------
check("rename_file renames", rename_file(FILE_A, FILE_B))
check("old file does not exist", not exists(FILE_A))
check("new file exists", exists(FILE_B))

check("create_dir creates directory", create_dir(WORK_DIR))
check("is_dir recognizes directory", is_dir(WORK_DIR))
check("write file inside directory", write_text(WORK_DIR + "\\inner.txt", "abc"))
check("list_dir lists directory contents", list_dir(WORK_DIR) == "inner.txt")
check("delete_file deletes file in directory", delete_file(WORK_DIR + "\\inner.txt"))
check("delete_dir deletes empty directory", delete_dir(WORK_DIR))
check("directory has been deleted", not exists(WORK_DIR))

# ---------- 3. &str 取字节地址 + str_from_ptr 构造 str ----------
ADDR <- &TEXT
check("&str yields non-null address", ADDR != 0)
check("str_from_ptr round-trips by NUL", str_from_ptr(ADDR) == TEXT)
check("str_from_ptr with explicit byte length", str_from_ptr(ADDR, 5) == "Hello")

BUF <- new_buffer(8)
BUF[0] <- 65
BUF[1] <- 66
BUF[2] <- 67
BUF[3] <- 0
check("str_from_ptr constructs from buffer address", str_from_ptr(&BUF) == "ABC")
check("str_from_ptr from buffer with explicit length", str_from_ptr(&BUF, 2) == "AB")
check("str_from_ptr reads 0 bytes", str_from_ptr(&BUF, 0) == "")
free(BUF)

# ---------- 清理 ----------
check("clean up test file", delete_file(FILE_B))
finish()
