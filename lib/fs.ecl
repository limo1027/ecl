# ============================================================
# lib/fs.ecl —— 纯 ECL 文件系统库（Windows / kernel32）
#
# 只依赖 Windows 自带的 kernel32.dll，不依赖自写辅助 DLL。
#
# 约定：
#   - 对外路径参数用 str（ECL 字符串 UTF-8）：
#     CreateFileW 等 W 版 API 声明成 wstr，运行时会自动 UTF-8 -> UTF-16
#   - 文件内容按 UTF-8 字节原样读写：
#     * 写入：&content 得到 str 的 UTF-8 字节地址，
#             lstrlenA(&content) 得到真实字节数后交给 WriteFile
#     * 读取：ReadFile 读进 buffer，再用 str_from_ptr(&data, size)
#             按 UTF-8 字节构造成 ECL str
#   - 使用完后自清理新申请的 buffer
#
# 可用接口（from fs import ...）：
#   read_text(path) -> str
#   write_text(path, content) -> bool
#   append_text(path, content) -> bool
#   exists(path) -> bool
#   is_dir(path) -> bool
#   file_size(path) -> int
#   list_dir(path) -> str        （返回以 "\n" 分隔的文件名/目录名）
#   delete_file(path) -> bool
#   rename_file(old_path, new_path) -> bool
#   create_dir(path) -> bool
#   delete_dir(path) -> bool
# ============================================================

dll_import "kernel32.dll":
    def CreateFileW(wstr path, i32 access, i32 share, ptr sa,
                    i32 disposition, i32 attrs, int template) -> int
    def ReadFile(int handle, ptr buffer, i32 to_read, ptr read_count,
                 ptr overlapped) -> i32
    def WriteFile(int handle, ptr buffer, i32 to_write, ptr written,
                  ptr overlapped) -> i32
    def SetFilePointer(int handle, i32 low, ptr high, i32 method) -> i32
    def GetFileSize(int handle, ptr high) -> i32
    def CloseHandle(int handle) -> i32
    def DeleteFileW(wstr path) -> i32
    def MoveFileW(wstr from_path, wstr to_path) -> i32
    def CreateDirectoryW(wstr path, ptr attrs) -> i32
    def RemoveDirectoryW(wstr path) -> i32
    def GetFileAttributesW(wstr path) -> i32
    def FindFirstFileW(wstr pattern, ptr find_data) -> int
    def FindNextFileW(int handle, ptr find_data) -> i32
    def FindClose(int handle) -> i32
    def lstrlenA(ptr s) -> i32
    def WideCharToMultiByte(i32 cp, i32 flags, ptr wsrc, i32 wlen,
                            ptr dst, i32 outlen, ptr defchar, ptr used) -> i32
end

const FS_GENERIC_READ <- 0\x80000000
const FS_GENERIC_WRITE <- 0\x40000000
const FS_FILE_SHARE_READ <- 0\x1
const FS_OPEN_EXISTING <- 3
const FS_CREATE_ALWAYS <- 2
const FS_OPEN_ALWAYS <- 4
const FS_FILE_ATTRIBUTE_NORMAL <- 0\x80
const FS_FILE_ATTRIBUTE_DIRECTORY <- 0\x10
const FS_INVALID_HANDLE_VALUE <- -1
const FS_INVALID_FILE_ATTRIBUTES <- -1
const FS_FILE_END <- 2
# WIN32_FIND_DATAW 里 cFileName 的字节偏移（DWORD attrs + 3 个 FILETIME + 2 个 DWORD）
const FS_FIND_DATA_NAME_OFFSET <- 44
const FS_CP_UTF8 <- 65001

# ---------------------------------------------------------------
# 读取整个文件（UTF-8 字节原样解码成 str）
# ---------------------------------------------------------------
def read_text(str path) -> str:
    handle <- CreateFileW(path, FS_GENERIC_READ, FS_FILE_SHARE_READ, 0,
                          FS_OPEN_EXISTING, FS_FILE_ATTRIBUTE_NORMAL, 0)
    if handle == FS_INVALID_HANDLE_VALUE:
        return ""
    end

    high <- new_buffer(8)
    size <- int(GetFileSize(handle, &high))
    free(high)
    if size <= 0:
        CloseHandle(handle)
        return ""
    end

    data <- new_buffer(size + 1)
    read_count <- new_buffer(8)
    ok <- ReadFile(handle, &data, size, &read_count, 0)
    CloseHandle(handle)
    free(read_count)
    if ok == 0:
        free(data)
        return ""
    end

    text <- str_from_ptr(&data, size)
    free(data)
    return text
end

# ---------------------------------------------------------------
# 覆盖写入
# ---------------------------------------------------------------
def write_text(str path, str content) -> bool:
    handle <- CreateFileW(path, FS_GENERIC_WRITE, FS_FILE_SHARE_READ, 0,
                          FS_CREATE_ALWAYS, FS_FILE_ATTRIBUTE_NORMAL, 0)
    if handle == FS_INVALID_HANDLE_VALUE:
        return false
    end

    n <- int(lstrlenA(&content))
    if n <= 0:
        CloseHandle(handle)
        return true
    end

    written <- new_buffer(8)
    ok <- WriteFile(handle, &content, n, &written, 0)
    CloseHandle(handle)
    free(written)
    return ok != 0
end

# ---------------------------------------------------------------
# 追加写入（文件不存在时创建）
# ---------------------------------------------------------------
def append_text(str path, str content) -> bool:
    handle <- CreateFileW(path, FS_GENERIC_WRITE, FS_FILE_SHARE_READ, 0,
                          FS_OPEN_ALWAYS, FS_FILE_ATTRIBUTE_NORMAL, 0)
    if handle == FS_INVALID_HANDLE_VALUE:
        return false
    end

    SetFilePointer(handle, 0, 0, FS_FILE_END)

    n <- int(lstrlenA(&content))
    if n <= 0:
        CloseHandle(handle)
        return true
    end

    written <- new_buffer(8)
    ok <- WriteFile(handle, &content, n, &written, 0)
    CloseHandle(handle)
    free(written)
    return ok != 0
end

# ---------------------------------------------------------------
# 文件信息
# ---------------------------------------------------------------
def exists(str path) -> bool:
    return int(GetFileAttributesW(path)) != FS_INVALID_FILE_ATTRIBUTES
end

def is_dir(str path) -> bool:
    attrs <- int(GetFileAttributesW(path))
    if attrs == FS_INVALID_FILE_ATTRIBUTES:
        return false
    end
    return (attrs & FS_FILE_ATTRIBUTE_DIRECTORY) != 0
end

def file_size(str path) -> int:
    handle <- CreateFileW(path, FS_GENERIC_READ, FS_FILE_SHARE_READ, 0,
                          FS_OPEN_EXISTING, FS_FILE_ATTRIBUTE_NORMAL, 0)
    if handle == FS_INVALID_HANDLE_VALUE:
        return -1
    end

    high <- new_buffer(8)
    size <- int(GetFileSize(handle, &high))
    CloseHandle(handle)
    free(high)
    return size
end

# ---------------------------------------------------------------
# 删除 / 重命名 / 目录
# ---------------------------------------------------------------
def delete_file(str path) -> bool:
    return int(DeleteFileW(path)) != 0
end

def rename_file(str old_path, str new_path) -> bool:
    return int(MoveFileW(old_path, new_path)) != 0
end

def create_dir(str path) -> bool:
    return int(CreateDirectoryW(path, 0)) != 0
end

def delete_dir(str path) -> bool:
    return int(RemoveDirectoryW(path)) != 0
end

# ---------------------------------------------------------------
# 列出目录（跳过 . 和 ..），返回以 "\n" 分隔的名字串
# ---------------------------------------------------------------
def list_dir(str path) -> str:
    pattern <- path
    n <- len(pattern)
    if n > 0 and pattern[n - 1] != "\\":
        if pattern[n - 1] != "/":
            pattern <- pattern + "\\"
        end
    end
    pattern <- pattern + "*"

    find_data <- new_buffer(1024)
    handle <- FindFirstFileW(pattern, &find_data)
    if handle == FS_INVALID_HANDLE_VALUE:
        free(find_data)
        return ""
    end

    result <- ""
    while true:
        name_ptr <- &find_data + FS_FIND_DATA_NAME_OFFSET
        conv <- new_buffer(1024)
        nbytes <- int(WideCharToMultiByte(FS_CP_UTF8, 0, name_ptr, -1,
                                          &conv, 1024, 0, 0))
        name <- ""
        if nbytes > 0:
            # nbytes 包含结尾 NUL，构造 str 时去掉
            name <- str_from_ptr(&conv, nbytes - 1)
        end
        free(conv)

        if len(name) > 0 and name != "." and name != "..":
            if len(result) > 0:
                result <- result + "\n"
            end
            result <- result + name
        end

        if FindNextFileW(handle, &find_data) == 0:
            break
        end
    end

    FindClose(handle)
    free(find_data)
    return result
end
