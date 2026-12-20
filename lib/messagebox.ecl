# ============================================================
# gui_demo.ecl —— GUI 弹窗标准库模块
# 依赖：user32.dll / comdlg32.dll / kernel32.dll (Windows)
# 零编译器改动：缓冲区用 VirtualAlloc 手搓，
# 结果用 lstrcpynW 返回值取回，filter 手工逐段写入缓冲区
# ============================================================

# ---------- user32：MessageBox ----------
dll_import "user32.dll":
    def MessageBoxW(int hwnd, str text, str caption, int flags) -> int
end

def alert(text, title="information"):
    MessageBoxW(0, text, title, 0\x40)          # MB_ICONINFORMATION
end

def warn(text, title="warning"):
    MessageBoxW(0, text, title, 0\x30)          # MB_ICONWARNING
end

def error(text, title="error"):
    MessageBoxW(0, text, title, 0\x10)          # MB_ICONERROR
end

def ask(text, title="ask"):
    return MessageBoxW(0, text, title, 0\x24)   # MB_ICONQUESTION | MB_YESNO
    # 返回：IDYES = 6，IDNO = 7
end

# ---------- kernel32：手搓缓冲区 ----------
dll_import "kernel32.dll":
    def VirtualAlloc(int addr, int size, i32 alloc_type, i32 protect) -> int
    def VirtualFree(int addr, int size, i32 free_type) -> i32
    def lstrcpyW(int dest, str src) -> none
    def lstrcpynW(int dest, int src, i32 n) -> str
end

const MEM_COMMIT_RESERVE <- 0\x3000    # MEM_COMMIT | MEM_RESERVE
const PAGE_READWRITE     <- 0\x04
const MEM_RELEASE        <- 0\x8000

# 分配一块清零的宽字符缓冲区（n 字符）
def _wbuf(n):
    addr <- VirtualAlloc(0, n * 2, MEM_COMMIT_RESERVE, PAGE_READWRITE)
    if addr == 0:
        error("Memory allocation failed")
        exit(1)
    end
    return addr
end

# 释放缓冲区（MEM_RELEASE 时 size 必须为 0）
def _wfree(addr):
    if addr != 0:
        VirtualFree(addr, 0, MEM_RELEASE)
    end
end

# 把 filter 写进缓冲区：segments 是 str list
# Win32 filter 格式：段1\0模式1\0段2\0模式2\0\0
# 每段连续写入，游标按 (len(段)+1) 个宽字符前进
def _write_filter(addr, segments):
    cursor <- addr
    for i in 0..len(segments):
        seg <- segments[i]
        lstrcpyW(cursor, seg)
        cursor <- cursor + (len(seg) + 1) * 2   # 内容 + NUL，宽字符 2 字节
    end
    # 末尾再补一个 NUL，形成 ...\0\0 的双 NUL 终止
    # lstrcpyW 每次已写一个 NUL，这里补第二个
    VirtualAlloc(cursor, 2, MEM_COMMIT_RESERVE, PAGE_READWRITE)
end

# 在宽字符缓冲区里写一个短的 NUL 结尾字符串（用于 lpstrDefExt 等）
def _wstr_in(addr, s):
    lstrcpyW(addr, s)
end

# ---------- comdlg32：文件对话框 ----------
# OPENFILENAMEW (x64, 152 字节)
# pad0/pad1/pad2 是 C 结构体的对齐空洞，显式声明补齐；
# nFileOffset + nFileExtension 两个 WORD 合成一个 i32 (nFileOffsetExt)。
struct OPENFILENAMEW:
    i32 lStructSize          # 固定 152
    i32 pad0                 # 对齐填充
    ptr  hwndOwner
    ptr  hInstance
    ptr  lpstrFilter         # 指向 filter 缓冲区地址
    ptr  lpstrCustomFilter
    i32  nMaxCustFilter
    i32  nFilterIndex        # 初始过滤器项（从 1 开始）
    ptr  lpstrFile           # 指向可写缓冲区
    i32  nMaxFile
    i32  pad1                # 对齐填充
    ptr  lpstrFileTitle
    i32  nMaxFileTitle
    i32  pad2                # 对齐填充
    ptr  lpstrInitialDir
    str  lpstrTitle          # str 参数：封送层自动转 UTF-16
    i32  Flags
    i32  nFileOffsetExt      # 两个 WORD 合成一个 i32，填 0
    ptr  lpstrDefExt
    int  lCustData
    ptr  lpfnHook
    ptr  lpTemplateName
    ptr  pvReserved
    i32  dwReserved
    i32  FlagsEx
end

dll_import "comdlg32.dll":
    def GetOpenFileNameW(in OPENFILENAMEW ofn) -> i32
    def GetSaveFileNameW(in OPENFILENAMEW ofn) -> i32
end

const OFN_FILEMUSTEXIST    <- 0\x80000
const OFN_PATHMUSTEXIST    <- 0\x800
const OFN_OVERWRITEPROMPT  <- 0\x2
const OFN_HIDEREADONLY     <- 0\x4
const OFN_ALLOWMULTISELECT <- 0\x200

# 内部核心：分配缓冲区 -> 填 ofn -> 调 API -> 读回路径 -> 释放
# 返回路径 str，取消返回 none
# is_save = true 走 GetSaveFileNameW（另存为），false 走 GetOpenFileNameW（打开）
def _dialog(title, flags, filter_segments, filter_index, is_save):
    wbuf <- _wbuf(1024)                    # lpstrFile：API 写入选中路径
    fbuf <- _wbuf(2048)                    # lpstrFilter：手工写入 filter
    dbuf <- _wbuf(16)                      # lpstrDefExt：默认扩展名缓冲区
    _write_filter(fbuf, filter_segments)
    _wstr_in(dbuf, "txt")                  # 默认扩展名 txt（仅另存为时有意义）
    ofn <- {
        "lStructSize": 152,
        "pad0": 0,
        "hwndOwner": 0,
        "hInstance": 0,
        "lpstrFilter": fbuf,
        "lpstrCustomFilter": 0,
        "nMaxCustFilter": 0,
        "nFilterIndex": filter_index,
        "lpstrFile": wbuf,
        "nMaxFile": 1024,
        "pad1": 0,
        "lpstrFileTitle": 0,
        "nMaxFileTitle": 0,
        "pad2": 0,
        "lpstrInitialDir": 0,
        "lpstrTitle": title,
        "Flags": flags,
        "nFileOffsetExt": 0,
        "lpstrDefExt": dbuf,
        "lCustData": 0,
        "lpfnHook": 0,
        "lpTemplateName": 0,
        "pvReserved": 0,
        "dwReserved": 0,
        "FlagsEx": 0}
    ret <- none
    if is_save:
        ret <- GetSaveFileNameW(ofn)
    else:
        ret <- GetOpenFileNameW(ofn)
    end
    result <- none
    if ret != 0:
        # 直接把 wbuf（已由 API 写入 UTF-16 路径）读回为 str
        # 用 lstrcpynW 的返回值语义：dest 用新缓冲，src 传 wbuf 地址
        rbuf <- _wbuf(1024)
        result <- lstrcpynW(rbuf, wbuf, 1024)
        _wfree(rbuf)
    end
    _wfree(wbuf)
    _wfree(fbuf)
    _wfree(dbuf)
    return result
end

# 打开文件对话框（默认过滤器：文本/所有文件）
def pick_file():
    return _dialog("Select File",
                   OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST,
                   ["Text Files", "*.txt", "All Files", "*.*"], 1, false)
end

# 打开文件对话框（自定义过滤器）
# filter 格式："图片|*.png;*.jpg|所有文件|*.*"
def pick_file_filter(filter, title):
    segments <- filter.split("|")
    return _dialog(title, OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST, segments, 1, false)
end

# 另存为对话框
def save_file():
    return _dialog("Save File",
                   OFN_OVERWRITEPROMPT | OFN_PATHMUSTEXIST,
                   ["Text Files", "*.txt", "All Files", "*.*"], 1, true)
end

# 另存为对话框（自定义过滤器）
def save_file_filter(filter, title):
    segments <- filter.split("|")
    return _dialog(title, OFN_OVERWRITEPROMPT | OFN_PATHMUSTEXIST, segments, 1, true)
end