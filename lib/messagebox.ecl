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
    MessageBoxW(0, text, title, 0x40)          # MB_ICONINFORMATION
end

def warn(text, title="warning"):
    MessageBoxW(0, text, title, 0x30)          # MB_ICONWARNING
end

def error(text, title="error"):
    MessageBoxW(0, text, title, 0x10)          # MB_ICONERROR
end

def ask(text, title="ask"):
    return MessageBoxW(0, text, title, 0x24)   # MB_ICONQUESTION | MB_YESNO
    # 返回：IDYES = 6，IDNO = 7
end

# ---------- kernel32：手搓缓冲区 ----------
dll_import "kernel32.dll":
    def VirtualAlloc(int addr, int size, i32 alloc_type, i32 protect) -> int
    def VirtualFree(int addr, int size, i32 free_type) -> i32
    def lstrcpyW(int dest, str src) -> none
    def lstrcpynW(int dest, int src, i32 n) -> str
end

const MEM_COMMIT_RESERVE <- 0x3000    # MEM_COMMIT | MEM_RESERVE
const PAGE_READWRITE     <- 0x04
const MEM_RELEASE        <- 0x8000

# 分配一块清零的宽字符缓冲区（n 字符）
def _wbuf(n):
    addr <- VirtualAlloc(0, n * 2, MEM_COMMIT_RESERVE, PAGE_READWRITE)
    if addr == 0:
        error("内存分配失败")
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
def _write_filter(addr, segments):
    for i in 0..len(segments):
        lstrcpyW(addr + i * 2 * 256, segments[i])
        # lstrcpyW 只写内容+NUL，段与段之间靠地址偏移天然分隔
    end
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
end

const OFN_FILEMUSTEXIST    <- 0x80000
const OFN_PATHMUSTEXIST    <- 0x800
const OFN_OVERWRITEPROMPT  <- 0x2
const OFN_HIDEREADONLY     <- 0x4
const OFN_ALLOWMULTISELECT <- 0x200

# 内部核心：分配缓冲区 -> 填 ofn -> 调 API -> 读回路径 -> 释放
# 返回路径 str，取消返回 none
def _dialog(title, flags, filter_segments, filter_index):
    wbuf <- _wbuf(1024)                    # lpstrFile：API 写入选中路径
    fbuf <- _wbuf(2048)                    # lpstrFilter：手工写入 filter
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
        "lpstrDefExt": 0,
        "lCustData": 0,
        "lpfnHook": 0,
        "lpTemplateName": 0,
        "pvReserved": 0,
        "dwReserved": 0,
        "FlagsEx": 0}
    _write_filter(fbuf, filter_segments)
    ret <- GetOpenFileNameW(ofn)
    result <- none
    if ret != 0:
        # lstrcpynW 返回 str：封送层把宽字符缓冲区转回 ECL str
        result <- lstrcpynW(_wbuf(1024), wbuf, 1024)
    end
    _wfree(wbuf)
    _wfree(fbuf)
    return result
end

# 打开文件对话框（默认过滤器：文本/所有文件）
def pick_file():
    return _dialog("选择文件",
                   OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST,
                   ["文本文件", "*.txt", "所有文件", "*.*"], 1)
end

# 打开文件对话框（自定义过滤器）
# filter 格式："图片|*.png;*.jpg|所有文件|*.*"
def pick_file_filter(filter, title):
    segments <- filter.split("|")
    return _dialog(title, OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST, segments, 1)
end

# 保存文件对话框
def save_file():
    return _dialog("保存文件",
                   OFN_OVERWRITEPROMPT | OFN_PATHMUSTEXIST,
                   ["文本文件", "*.txt", "所有文件", "*.*"], 1)
end
