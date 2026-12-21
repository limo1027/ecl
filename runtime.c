// runtime.c — ECL 运行时库（无 CRT，支持 BigInt）
// 值语义：a <- b 深拷贝（每个变量独占一份数据）；无 CoW / 无引用计数 / 无 GC。
// 生命周期由程序员显式 free 或进程退出回收。
// 编译: clang-cl /c /Od /GS- /Gy /nologo /Zl /utf-8 -fno-builtin runtime.c

#include "ecl_stdint.h"

// ============================================================
// Windows API
// ============================================================
typedef void* HANDLE;
typedef unsigned long DWORD;
typedef int BOOL;
typedef uint16_t wchar_t;

#define STD_OUTPUT_HANDLE ((DWORD)-11)
#define STD_INPUT_HANDLE  ((DWORD)-10)
#define CP_UTF8  65001

__declspec(dllimport) HANDLE __stdcall GetStdHandle(DWORD nStdHandle);
__declspec(dllimport) BOOL __stdcall ReadFile(HANDLE hFile, void* lpBuffer, DWORD nNumberOfBytesToRead, DWORD* lpNumberOfBytesRead, void* lpOverlapped);
__declspec(dllimport) BOOL __stdcall WriteFile(HANDLE hFile, const void* lpBuffer, DWORD nNumberOfBytesToWrite, DWORD* lpNumberOfBytesWritten, void* lpOverlapped);
__declspec(dllimport) BOOL __stdcall WriteConsoleW(HANDLE hConsoleOutput, const wchar_t* lpBuffer, DWORD nNumberOfCharsToWrite, DWORD* lpNumberOfCharsWritten, void* lpReserved);
__declspec(dllimport) __declspec(noreturn) void __stdcall ExitProcess(DWORD uExitCode);
__declspec(dllimport) void* __stdcall VirtualAlloc(void* lpAddress, uint64_t dwSize, DWORD flAllocationType, DWORD flProtect);
__declspec(dllimport) BOOL __stdcall VirtualFree(void* lpAddress, uint64_t dwSize, DWORD dwFreeType);
__declspec(dllimport) int __stdcall MultiByteToWideChar(unsigned int CodePage, DWORD dwFlags, const char* lpMultiByteStr, int cbMultiByte, wchar_t* lpWideCharStr, int cchWideChar);__declspec(dllimport) int __stdcall WideCharToMultiByte(unsigned int CodePage, DWORD dwFlags, const wchar_t* lpWideCharStr, int cchWideChar, char* lpMultiByteStr, int cbMultiByte, const char* lpDefaultChar, BOOL* lpUsedDefaultChar);
__declspec(dllimport) BOOL __stdcall GetConsoleMode(HANDLE hConsoleHandle, DWORD* lpMode);
__declspec(dllimport) HANDLE __stdcall LoadLibraryA(const char* lpLibFileName);
__declspec(dllimport) HANDLE __stdcall LoadLibraryW(const wchar_t* lpLibFileName);
__declspec(dllimport) void* __stdcall GetProcAddress(HANDLE hModule, const char* lpProcName);

#define MEM_COMMIT 0x1000
#define MEM_RESERVE 0x2000
#define MEM_RELEASE 0x8000
#define PAGE_READWRITE 0x04

int _fltused = 0;

// ============================================================
// 手写 CRT 基础函数
// ============================================================
void* memcpy(void* dst, const void* src, uint64_t n) {
    unsigned char* d = (unsigned char*)dst;
    const unsigned char* s = (const unsigned char*)src;
    while (n--) *d++ = *s++;
    return dst;
}
void* memset(void* dst, int c, uint64_t n) {
    unsigned char* d = (unsigned char*)dst;
    while (n--) *d++ = (unsigned char)c;
    return dst;
}

#define MAX_TRACKED_ALLOCS 65536
static void* g_allocs[MAX_TRACKED_ALLOCS];
static int g_alloc_count = 0;

static void* no_crt_alloc(size_t size) {
    void* p = VirtualAlloc(0, size, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (p && g_alloc_count < MAX_TRACKED_ALLOCS) {
        g_allocs[g_alloc_count++] = p;
    }
    return p;
}
static void no_crt_free(void* p) {
    if (!p) return;
    // 追踪表只是优化：记录命中就移除；未追踪的指针也照样 VirtualFree。
    // VirtualFree 对非法/已释放地址返回 FALSE，不崩溃。
    for (int i = 0; i < g_alloc_count; i++) {
        if (g_allocs[i] == p) {
            g_allocs[i] = g_allocs[--g_alloc_count];
            break;
        }
    }
    VirtualFree(p, 0, MEM_RELEASE);
}
static void* no_crt_realloc(void* ptr, size_t old_size, size_t new_size) {
    void* new_ptr = no_crt_alloc(new_size);
    if (ptr && old_size > 0) {
        memcpy(new_ptr, ptr, old_size < new_size ? old_size : new_size);
    }
    if (ptr) no_crt_free(ptr);
    return new_ptr;
}

static int my_strcmp(const char* a, const char* b) {
    while (*a && *a == *b) { a++; b++; }
    return (unsigned char)*a - (unsigned char)*b;
}
static char* my_strcpy(char* dst, const char* src) {
    char* d = dst;
    while ((*d++ = *src++)) {}
    return dst;
}
static int64_t my_strlen(const char* s) {
    int64_t n = 0;
    while (*s++) n++;
    return n;
}
// UTF-8 一个码点占用的字节数（按首字节判断，非法字节按 1 处理）
static int utf8_seq_len(const char* s) {
    unsigned char c = (unsigned char)*s;
    if (c < 0x80) return 1;
    if ((c & 0xE0) == 0xC0) return 2;
    if ((c & 0xF0) == 0xE0) return 3;
    if ((c & 0xF8) == 0xF0) return 4;
    return 1;
}
// 码点个数（len(str) / 下标 / 迭代都用它，和解释器的 str 语义一致）
static int64_t utf8_len(const char* s) {
    int64_t n = 0;
    for (const char* p = s; *p; p += utf8_seq_len(p)) n++;
    return n;
}
// 第 index 个码点的起始指针；index == 码点个数时返回结尾的 '\0'，越界返回 0
static const char* utf8_at(const char* s, int64_t index) {
    const char* p = s;
    for (int64_t i = 0; i <= index; i++) {
        if (i == index) return p;
        if (!*p) return 0;
        p += utf8_seq_len(p);
    }
    return 0;
}
static char* utf8_substr(const char* s, int len) {
    char* p = (char*)no_crt_alloc(len + 1);
    if (!p) return 0;
    for (int i = 0; i < len; i++) p[i] = s[i];
    p[len] = 0;
    return p;
}
static char* my_strdup(const char* s) {
    int64_t len = my_strlen(s);
    char* p = (char*)no_crt_alloc(len + 1);
    if (!p) return 0;
    my_strcpy(p, s);
    return p;
}

// ------------------------------------------------------------
// 字符串元信息缓存（码点个数 / 是否 ASCII）
//
// AOT 里 len(str)、s[i] 都按码点算，而 str 是 NUL 结尾的 char*：
// 每次都从头扫一遍会让「逐字符扫描」（词法分析器这种）退化成 O(n^2)。
// 这里按指针缓存一次扫描结果，命中后 s[i] / len(s) 都是 O(1)。
// 字符串在本运行时里不会被原地修改；指针被复用时用 s->bytes 处的
// NUL 做一次廉价校验来降低串味风险。
// ------------------------------------------------------------
typedef struct StrInfo {
    const char* p;
    int64_t bytes;
    int64_t chars;
    int ascii;
} StrInfo;

#define STRINFO_SLOTS 512
static StrInfo g_strinfo[STRINFO_SLOTS];
static char g_ascii_char[256][2];
static int g_ascii_ready = 0;

static void ensure_ascii_table(void) {
    if (g_ascii_ready) return;
    for (int i = 0; i < 256; i++) {
        g_ascii_char[i][0] = (char)i;
        g_ascii_char[i][1] = 0;
    }
    g_ascii_ready = 1;
}

static StrInfo* str_info(const char* s) {
    unsigned h = (unsigned)(((uintptr_t)s >> 4) & (STRINFO_SLOTS - 1));
    StrInfo* e = &g_strinfo[h];
    if (e->p == s && s && s[e->bytes] == 0) return e;
    int64_t bytes = 0, chars = 0;
    int ascii = 1;
    const char* q = s;
    while (*q) {
        unsigned char c = (unsigned char)*q;
        if (c < 0x80) {
            q += 1;
            bytes += 1;
        } else {
            int len = utf8_seq_len(q);
            ascii = 0;
            q += len;
            bytes += len;
        }
        chars++;
    }
    e->p = s;
    e->bytes = bytes;
    e->chars = chars;
    e->ascii = ascii;
    return e;
}

static int itoa10(int64_t v, char* buf) {
    char tmp[32]; int n = 0, neg = 0;
    uint64_t mag;
    if (v < 0) { neg = 1; mag = (uint64_t)(-(v + 1)) + 1; }
    else mag = (uint64_t)v;
    if (mag == 0) tmp[n++] = '0';
    while (mag > 0) { tmp[n++] = '0' + (int)(mag % 10); mag /= 10; }
    int k = 0; if (neg) buf[k++] = '-';
    for (int i = n - 1; i >= 0; i--) buf[k++] = tmp[i];
    buf[k] = '\0';
    return k;
}
static char* my_itoa(int64_t v) {
    char buf[32]; int n = itoa10(v, buf); buf[n] = 0;
    return my_strdup(buf);
}

static int dtoa_fallback(double f, char* buf) {
    int n = 0, neg = 0;
    if (f < 0) { neg = 1; f = -f; }
    int64_t ip = (int64_t)f; double fp = f - (double)ip;
    if (neg) buf[n++] = '-';
    n += itoa10(ip, buf + n);
    if (fp > 1e-12) {
        buf[n++] = '.'; int digits = 15;
        for (int i = 0; i < digits; i++) {
            fp *= 10.0; int d = (int)fp; if (d > 9) d = 9;
            buf[n++] = '0' + d; fp -= d; if (fp < 1e-12) break;
        }
        while (n > 0 && buf[n - 1] == '0') n--;
        if (n > 0 && buf[n - 1] == '.') n++;
    } else { buf[n++] = '.'; buf[n++] = '0'; }
    buf[n] = '\0';
    return n;
}

// ---------- 最短 round-trip 浮点转字符串 ----------
static void write_str(const char* s, int64_t len);
static int64_t my_strlen(const char* s);
typedef char* (*gcvt_fn)(double, int, char*);
typedef double (*strtod_fn)(const char*, char**);
typedef double (*sqrt_fn_t)(double);
static gcvt_fn g_gcvt = 0;
static strtod_fn g_strtod = 0;
static sqrt_fn_t g_sqrt_fn = 0;
static int g_crt_state = 0;

static int load_ucrt(void) {
    if (g_crt_state != 0) return g_crt_state > 0;
    g_crt_state = -1;
    HANDLE h = LoadLibraryA("ucrtbase.dll");
    if (h) {
        g_gcvt = (gcvt_fn)GetProcAddress(h, "_gcvt");
        g_strtod = (strtod_fn)GetProcAddress(h, "strtod");
        g_sqrt_fn = (sqrt_fn_t)GetProcAddress(h, "sqrt");
        if (g_gcvt && g_strtod) g_crt_state = 1;
    }
    return g_crt_state > 0;
}

static uint64_t double_bits(double d) {
    union { double d; uint64_t u; } v;
    v.d = d;
    return v.u;
}

static int build_decimal(char* out, const int* digits, int n, int exp10,
                         int neg) {
    int k = 0;
    if (neg) out[k++] = '-';
    int pos = n + exp10;   // 小数点位置
    if (pos <= 0) {
        out[k++] = '0';
        out[k++] = '.';
        for (int i = 0; i < -pos; i++) out[k++] = '0';
        for (int i = 0; i < n; i++) out[k++] = (char)('0' + digits[i]);
    } else if (pos >= n) {
        for (int i = 0; i < n; i++) out[k++] = (char)('0' + digits[i]);
        for (int i = 0; i < pos - n; i++) out[k++] = '0';
        out[k++] = '.';
        out[k++] = '0';
    } else {
        for (int i = 0; i < pos; i++) out[k++] = (char)('0' + digits[i]);
        out[k++] = '.';
        for (int i = pos; i < n; i++) out[k++] = (char)('0' + digits[i]);
    }
    out[k] = 0;
    return k;
}

static int dtoa(double f, char* buf) {
    if (!load_ucrt()) return dtoa_fallback(f, buf);

    // ---- 非有限值：inf / nan ----
    uint64_t bits = double_bits(f);
    if ((bits >> 52) == 0x7FF) {
        int n = 0;
        if (bits == 0xFFF0000000000000ULL) buf[n++] = '-';
        if (bits != 0x7FF0000000000000ULL && bits != 0xFFF0000000000000ULL) {
            buf[n++]='n'; buf[n++]='a'; buf[n++]='n';
        } else {
            buf[n++]='i'; buf[n++]='n'; buf[n++]='f';
        }
        buf[n] = 0;
        return n;
    }

    // ---- 零 ----
    if (f == 0.0) {
        int n = 0;
        if (bits != 0) buf[n++] = '-';   // -0.0
        buf[n++]='0'; buf[n++]='.'; buf[n++]='0';
        buf[n] = 0;
        return n;
    }

    char s17[64];
    s17[0] = 0;
    g_gcvt(f, 17, s17);
    if (!s17[0]) return dtoa_fallback(f, buf);

    // ---- 解析 gcvt 输出 ----
    int neg = 0, nd = 0, decpos = -1, eexp = 0, has_exp = 0;
    int digs[36];
    const char* p = s17;
    if (*p == '-') { neg = 1; p++; }
    for (; *p; p++) {
        if (*p == '.') { decpos = nd; continue; }
        if (*p >= '0' && *p <= '9') {
            if (nd < 34) digs[nd++] = *p - '0';
        }
        else if (*p == 'e' || *p == 'E') {
            has_exp = 1;
            p++;
            int esign = 1;
            if (*p == '+') p++;
            else if (*p == '-') { esign = -1; p++; }
            int ev = 0;
            while (*p >= '0' && *p <= '9') { ev = ev * 10 + (*p - '0'); p++; }
            eexp = esign * ev;
            break;
        }
    }
    if (nd == 0) return dtoa_fallback(f, buf);
    if (decpos < 0) decpos = nd;

    // ---- 去前导 0，修正指数 ----
    int zeros = 0;
    while (zeros < nd && digs[zeros] == 0) zeros++;
    if (zeros > 0) {
        for (int i = 0; i < nd - zeros; i++) digs[i] = digs[i + zeros];
        nd -= zeros;
    }
    if (nd == 0) return dtoa_fallback(f, buf);

    int e10 = decpos - zeros - nd + eexp;   // eexp 并入统一指数

    // ---- 最短 round-trip 搜索：小数和科学计数法共用 ----
    for (int k = 1; k <= 17 && k <= nd; k++) {
        int rd[34];
        for (int i = 0; i < k; i++) rd[i] = digs[i];
        int carry = (k < nd && digs[k] >= 5);
        for (int i = k - 1; i >= 0 && carry; i--) {
            if (rd[i] == 9) rd[i] = 0;
            else { rd[i]++; carry = 0; }
        }
        int expk = e10 + nd - k + (carry ? 1 : 0);
        if (carry) {
            rd[0] = 1;
            for (int i = 1; i < k; i++) rd[i] = 0;
        }

        // 渲染候选字符串：has_exp 用科学计数法，否则用普通小数
        char cand[64];
        int c = 0;
        if (has_exp) {
            // d.ddd e exp 形式，如 1e+30、1.5e+20
            if (neg) cand[c++] = '-';
            cand[c++] = (char)('0' + rd[0]);
            if (k > 1) {
                cand[c++] = '.';
                for (int i = 1; i < k; i++) cand[c++] = (char)('0' + rd[i]);
            }
            cand[c++] = 'e';
            int e = expk;
            if (e < 0) { cand[c++] = '-'; e = -e; }
            else cand[c++] = '+';
            char tmp[4]; int tn = 0;
            if (e == 0) tmp[tn++] = '0';
            while (e > 0) { tmp[tn++] = (char)('0' + e % 10); e /= 10; }
            while (tn > 0) cand[c++] = tmp[--tn];
            cand[c] = 0;
        } else {
            // 复用原来的 build_decimal 逻辑（内联）
            if (neg) cand[c++] = '-';
            int pos = k + expk;   // 小数点位置
            if (pos <= 0) {
                cand[c++] = '0';
                cand[c++] = '.';
                for (int i = 0; i < -pos; i++) cand[c++] = '0';
                for (int i = 0; i < k; i++) cand[c++] = (char)('0' + rd[i]);
            } else if (pos >= k) {
                for (int i = 0; i < k; i++) cand[c++] = (char)('0' + rd[i]);
                for (int i = 0; i < pos - k; i++) cand[c++] = '0';
                cand[c++] = '.';
                cand[c++] = '0';
            } else {
                for (int i = 0; i < pos; i++) cand[c++] = (char)('0' + rd[i]);
                cand[c++] = '.';
                for (int i = pos; i < k; i++) cand[c++] = (char)('0' + rd[i]);
            }
            cand[c] = 0;
        }

        if (double_bits(g_strtod(cand, 0)) == double_bits(f)) {
            for (int i = 0; i <= c; i++) buf[i] = cand[i];
            return c;
        }
    }

    // 兜底：17 位全量（带指数时用科学计数法，一定能 round-trip）
    {
        char cand[64];
        int c = 0;
        if (has_exp) {
            if (neg) cand[c++] = '-';
            cand[c++] = (char)('0' + digs[0]);
            if (nd > 1) {
                cand[c++] = '.';
                for (int i = 1; i < nd; i++) cand[c++] = (char)('0' + digs[i]);
            }
            cand[c++] = 'e';
            int e = e10 + nd - 1;
            if (e < 0) { cand[c++] = '-'; e = -e; }
            else cand[c++] = '+';
            char tmp[4]; int tn = 0;
            while (e > 0) { tmp[tn++] = (char)('0' + e % 10); e /= 10; }
            while (tn > 0) cand[c++] = tmp[--tn];
        } else {
            int pos = nd + e10;
            if (neg) cand[c++] = '-';
            if (pos <= 0) {
                cand[c++]='0'; cand[c++]='.';
                for (int i = 0; i < -pos; i++) cand[c++] = '0';
            }
            for (int i = 0; i < nd; i++) cand[c++] = (char)('0' + digs[i]);
            if (pos > 0 && pos < nd) {
                // 把小数点插回 pos 处
                for (int i = c - 1; i >= (neg ? 1 : 0) + pos; i--) cand[i + 1] = cand[i];
                cand[(neg ? 1 : 0) + pos] = '.';
                c++;
            } else {
                cand[c++]='.'; cand[c++]='0';
            }
        }
        cand[c] = 0;
        for (int i = 0; i <= c; i++) buf[i] = cand[i];
        return c;
    }
}

static char* my_dtoa(double f) {
    char buf[64]; int n = dtoa(f, buf); buf[n] = 0;
    return my_strdup(buf);
}

// ============================================================
// BigInt（值语义，无共享计数）
// ============================================================
#define LIMB_BITS 32
#define LIMB_MASK 0xFFFFFFFFu

typedef struct {
    int sign;
    uint32_t *limbs;
    size_t len;
    size_t cap;
} EclBigInt;

static void bi_init(EclBigInt *a) {
    a->sign = 0; a->limbs = NULL; a->len = 0; a->cap = 0;
}
static void bi_reserve(EclBigInt *a, size_t need) {
    if (a->cap >= need) return;
    size_t new_cap = a->cap ? a->cap : 4;
    while (new_cap < need) new_cap *= 2;
    a->limbs = (uint32_t*)no_crt_realloc(a->limbs, a->cap * sizeof(uint32_t), new_cap * sizeof(uint32_t));
    a->cap = new_cap;
}
static void bi_normalize(EclBigInt *a) {
    while (a->len > 0 && a->limbs[a->len - 1] == 0) a->len--;
    if (a->len == 0) a->sign = 0;
}
static void bi_set_u64(EclBigInt *a, uint64_t v) {
    if (v == 0) { a->len = 0; a->sign = 0; return; }
    a->len = 0;
    while (v) {
        bi_reserve(a, a->len + 1);
        a->limbs[a->len++] = (uint32_t)(v & LIMB_MASK);
        v >>= LIMB_BITS;
    }
    a->sign = 1;
}
static void bi_set_i64(EclBigInt *a, int64_t v) {
    if (v == 0) { bi_set_u64(a, 0); return; }
    if (v > 0) bi_set_u64(a, (uint64_t)v);
    else {
        bi_set_u64(a, (uint64_t)(-(v + 1)) + 1);
        a->sign = -1;
    }
}
static int cmp_mag(const uint32_t *a, size_t an, const uint32_t *b, size_t bn) {
    if (an != bn) return an < bn ? -1 : 1;
    for (size_t i = an; i-- > 0; ) {
        if (a[i] != b[i]) return a[i] < b[i] ? -1 : 1;
    }
    return 0;
}
static void add_mag(const uint32_t *a, size_t an, const uint32_t *b, size_t bn, EclBigInt *out) {
    const uint32_t *lo = an >= bn ? a : b;
    const uint32_t *sh = an >= bn ? b : a;
    size_t ln = an >= bn ? an : bn;
    size_t sn = an >= bn ? bn : an;
    bi_reserve(out, ln + 1);
    uint64_t carry = 0;
    for (size_t i = 0; i < ln; i++) {
        uint64_t x = lo[i];
        uint64_t y = i < sn ? sh[i] : 0;
        uint64_t s = x + y + carry;
        out->limbs[i] = (uint32_t)(s & LIMB_MASK);
        carry = s >> LIMB_BITS;
    }
    out->len = ln;
    if (carry) out->limbs[out->len++] = (uint32_t)carry;
    out->sign = 1;
}
static void sub_mag(const uint32_t *a, size_t an, const uint32_t *b, size_t bn, EclBigInt *out) {
    bi_reserve(out, an);
    uint64_t borrow = 0;
    for (size_t i = 0; i < an; i++) {
        uint64_t x = a[i];
        uint64_t y = i < bn ? b[i] : 0;
        uint64_t d = x - y - borrow;
        out->limbs[i] = (uint32_t)(d & LIMB_MASK);
        borrow = (d >> 63) & 1;
    }
    out->len = an;
    out->sign = 1;
}
static void bi_add(EclBigInt *out, const EclBigInt *a, const EclBigInt *b) {
    if (a->sign == 0) { *out = *b; return; }
    if (b->sign == 0) { *out = *a; return; }
    if (a->sign == b->sign) {
        add_mag(a->limbs, a->len, b->limbs, b->len, out);
        out->sign = a->sign;
    } else {
        int c = cmp_mag(a->limbs, a->len, b->limbs, b->len);
        if (c == 0) { out->len = 0; out->sign = 0; }
        else if (c > 0) { sub_mag(a->limbs, a->len, b->limbs, b->len, out); out->sign = a->sign; }
        else { sub_mag(b->limbs, b->len, a->limbs, a->len, out); out->sign = b->sign; }
    }
    bi_normalize(out);
}
static void bi_mul(EclBigInt *out, const EclBigInt *a, const EclBigInt *b) {
    if (a->sign == 0 || b->sign == 0) { out->len = 0; out->sign = 0; return; }
    size_t rn = a->len + b->len;
    bi_reserve(out, rn + 2);
    memset(out->limbs, 0, (rn + 2) * sizeof(uint32_t));
    for (size_t i = 0; i < a->len; i++) {
        uint64_t carry = 0;
        for (size_t j = 0; j < b->len; j++) {
            uint64_t cur = (uint64_t)a->limbs[i] * b->limbs[j] + out->limbs[i + j] + carry;
            out->limbs[i + j] = (uint32_t)(cur & LIMB_MASK);
            carry = cur >> LIMB_BITS;
        }
        size_t k = i + b->len;
        while (carry) {
            uint64_t s = (uint64_t)out->limbs[k] + carry;
            out->limbs[k] = (uint32_t)(s & LIMB_MASK);
            carry = s >> LIMB_BITS;
            k++;
        }
    }
    out->len = rn + 1;
    out->sign = a->sign * b->sign;
    bi_normalize(out);
}

static char* bi_to_dec(const EclBigInt *a) {
    if (a->sign == 0) return my_strdup("0");
    EclBigInt tmp;
    bi_init(&tmp);
    bi_reserve(&tmp, a->len);
    for (size_t i = 0; i < a->len; i++) {
        tmp.limbs[i] = a->limbs[i];
    }
    tmp.len = a->len;
    tmp.sign = 1;

    size_t cap = 8, n = 0;
    uint32_t* chunks = (uint32_t*)no_crt_alloc(cap * sizeof(uint32_t));
    while (tmp.len > 0) {
        uint64_t rem = 0;
        for (size_t i = tmp.len; i-- > 0; ) {
            uint64_t cur = (rem << LIMB_BITS) | tmp.limbs[i];
            tmp.limbs[i] = (uint32_t)(cur / 1000000000ULL);
            rem = cur % 1000000000ULL;
        }
        bi_normalize(&tmp);
        if (n == cap) {
            cap *= 2;
            uint32_t* new_chunks = (uint32_t*)no_crt_alloc(cap * sizeof(uint32_t));
            memcpy(new_chunks, chunks, n * sizeof(uint32_t));
            chunks = new_chunks;
        }
        chunks[n++] = (uint32_t)rem;
    }

    char buf[32];
    int hi_len = itoa10(chunks[n - 1], buf);
    buf[hi_len] = '\0';
    size_t total = (a->sign < 0 ? 1 : 0) + (size_t)hi_len + (n - 1) * 9;
    char* out = (char*)no_crt_alloc(total + 1);
    size_t pos = 0;
    if (a->sign < 0) out[pos++] = '-';
    pos += (size_t)itoa10(chunks[n - 1], out + pos);
    for (size_t i = n - 1; i-- > 0; ) {
        int wlen = itoa10(chunks[i], buf);
        buf[wlen] = '\0';
        for (int j = 0; j < 9 - wlen; j++) out[pos++] = '0';
        my_strcpy(out + pos, buf);
        pos += (size_t)wlen;
    }
    out[pos] = '\0';
    return out;
}

// ============================================================
// Value 类型
// ============================================================
typedef enum {
    VAL_INT      = 0,
    VAL_FLOAT    = 1,
    VAL_STR      = 2,
    VAL_NULL     = 3,
    VAL_NONE     = 4,
    VAL_LIST     = 5,
    VAL_DICT     = 6,
    VAL_RANGE    = 7,
    VAL_CODE     = 8,
    VAL_FUNCTION = 9,
    VAL_CLASS    = 10,
    VAL_INSTANCE = 11,
    VAL_BOUND    = 12,
    VAL_BIGINT   = 13,
    VAL_TUPLE    = 14,
    VAL_UNKNOWN  = 15,
    VAL_EXC      = 16,
    VAL_BASEPROXY = 17,
    VAL_EXCLASS  = 18,
    VAL_BOOL     = 19,
    VAL_I64      = 20,
    VAL_DOUBLE   = 21,
    VAL_I32      = 22,
    VAL_BUFFER   = 24,
    VAL_STRUCT   = 25,
    VAL_WSTR     = 26,
    VAL_ITER     = 27,
} ValTag;

#define NORMALIZE_VALUE(v) do { \
    if ((v)->tag == VAL_BOOL || (v)->tag == VAL_I64 || (v)->tag == VAL_I32) (v)->tag = VAL_INT; \
    else if ((v)->tag == VAL_DOUBLE) (v)->tag = VAL_FLOAT; \
} while (0)

typedef struct {
    int64_t tag;
    union {
        int64_t i;
        double  f;
        char*   s;
        void*   ptr;
    };
} Value;

typedef struct EclBuffer { unsigned char* data; int64_t size; } EclBuffer;

typedef struct EclStruct {
    char* type_name;
    unsigned char* data;
    int64_t size;
    int owned;
} EclStruct;

static void print_value_inner(Value* v, int quote_str);
static void write_str(const char* s, int64_t len);
static void builtin_list_pop(Value* result, Value** args, int argc);
static void builtin_list_clear(Value* result, Value** args, int argc);
void runtime_raise_error(const char* msg);
void runtime_convert(Value* out, Value* v, const char* type);
void runtime_list_pop(Value* result, Value* list_val);
void runtime_len(Value* result, Value* v);
void runtime_new_buffer(Value* result, Value* size);
void runtime_buffer_address(Value* result, Value* buf);
void runtime_struct_new(Value* result, const char* name);
void runtime_struct_get_field(Value* out, Value* st, const char* name);
void runtime_struct_set_field(Value* st, const char* name, Value* v);
void runtime_struct_address(Value* result, Value* st);
void runtime_call(Value* result, Value* f, Value** args, int argc);
void runtime_call_kw(Value* result, Value* f, Value** args, int64_t* pair);
void runtime_get_attr(Value* out, Value* obj, const char* name);
void runtime_set_attr(Value* obj, const char* name, Value* v);
void runtime_str(Value* result, Value* v);
void runtime_int(Value* result, Value* v);
void runtime_to_i64(Value* result, Value* v);
void runtime_to_i32(Value* result, Value* v);
void runtime_float(Value* result, Value* v);
void runtime_lt(Value* result, Value* a, Value* b);
void runtime_add(Value* result, Value* a, Value* b);
void runtime_pow(Value* result, Value* a, Value* b);
void runtime_to_tuple(Value* out, Value* src);
static double my_sqrt(double x);

// 迭代协议（迭代器实现见文件后部异常区之后）
void runtime_get_iter(Value* out, Value* obj);
int64_t runtime_iter_next(Value* out, Value* it);
static void iter_method_iter(Value* result, Value** args, int argc);
static void iter_method_next(Value* result, Value** args, int argc);
static void collect_iterable(Value* result, Value* v);
void runtime_type(Value* result, Value* v);

// ============================================================
// 变量表
// ============================================================
#define HASH_SIZE 256
#define VALUE_POOL_SIZE 1048576
struct VarEntry { char* name; Value* val; struct VarEntry* next; };
static struct VarEntry* hash_table[HASH_SIZE];
static Value value_pool[VALUE_POOL_SIZE];
static int value_pool_count = 0;

static Value* alloc_value(void) {
    if (value_pool_count >= VALUE_POOL_SIZE) ExitProcess(1);
    return &value_pool[value_pool_count++];
}
static unsigned int hash_str(const char* s) {
    unsigned int h = 5381; while (*s) h = ((h << 5) + h) + (unsigned char)*s++;
    return h % HASH_SIZE;
}
Value* get_var_slot(const char* name) {
    unsigned int h = hash_str(name);
    struct VarEntry* e = hash_table[h];
    while (e) {
        if (my_strcmp(e->name, name) == 0) return e->val;
        e = e->next;
    }
    // 内置异常类型
    {
        static const char* exc_names[] = {
            "Exception", "ValueError", "TypeError", "IndexError",
            "KeyError", "ZeroDivisionError", "RuntimeError", "NameError",
            "AttributeError", "ConstChangingError", "SyntaxError",
            "DllNotFoundError", "OSError", "StopIteration", 0
        };
        for (int i = 0; exc_names[i]; i++) {
            if (my_strcmp(name, exc_names[i]) == 0) {
                Value* v = alloc_value();
                v->tag = VAL_EXCLASS;
                v->s = my_strdup(name);
                return v;
            }
        }
    }
    // 内建类型对象：ECL 程序把 str/int/... 当值传（如 dataclass 工厂），
    // 解释器里它们是预置类型；这里按同样语义特批，避免落进
    // VAL_UNKNOWN 兜底槽导致 type() 渲染成 unknown。
    {
        static const char* type_names[] = {
            "str", "int", "float", "double", "bool", "i64", "i32",
            "bi", "list", "tuple", "dict", "buffer", "wstr", "code",
            "function", "generator", 0
        };
        for (int i = 0; type_names[i]; i++) {
            if (my_strcmp(name, type_names[i]) == 0) {
                Value* v = alloc_value();
                // 用 VAL_EXCLASS（只带名字，渲染/比较/is 全按名字走），
                // 不用 VAL_CLASS（要求完整 EclClass 方法表，造假会崩）
                v->tag = VAL_EXCLASS;
                v->s = my_strdup(type_names[i]);
                return v;
            }
        }
    }
    struct VarEntry* ne = (struct VarEntry*)no_crt_alloc(sizeof(struct VarEntry));
    ne->name = my_strdup(name);
    ne->val = alloc_value();
    ne->val->tag = VAL_UNKNOWN;
    ne->val->i = 0;
    ne->next = hash_table[h];
    hash_table[h] = ne;
    return ne->val;
}



// ref 已移除：值语义下没有别名槽，deref 退化为恒等。
static Value* deref_ptr(Value* p) {
    return p;
}

Value* get_var(const char* name) {
    return deref_ptr(get_var_slot(name));
}

Value* runtime_deref(Value* slot) {
    return deref_ptr(slot);
}

// ============================================================
// 类 / 容器
// ============================================================


// ★ 前置声明：EclMethod.captures 和 EclFunction.captures 用到 EclDict*，
//   而 EclDict 定义在后面。指针只需名字，不需完整定义。
typedef struct EclDict EclDict;

typedef struct EclSig {
    int64_t count;
    const char** names;
    const char** types;
    int64_t varargs_index;
    int64_t kwargs_index;
} EclSig;

typedef struct EclMethod {
    char* name;
    void* code;
    int nparams;
    EclSig* sig;
    Value* defaults;
    struct EclMethod* next;
    EclDict* captures;   // ★ 现在合法了
} EclMethod;


typedef struct EclClass { char* name; EclMethod* methods; struct EclClass** bases; int base_count; char* exc_bases[8]; int exc_base_count; } EclClass;
typedef struct EclAttr { char* name; Value value; struct EclAttr* next; } EclAttr;
typedef struct EclInstance { EclClass* cls; EclAttr* attrs; } EclInstance;
typedef struct EclBoundMethod { EclInstance* self; EclMethod* m; void* builtin; Value self_val; } EclBoundMethod;
typedef struct EclExc { char* type; char* msg; } EclExc;
typedef struct EclBaseProxy { EclInstance* inst; EclClass* base; } EclBaseProxy;
typedef struct EclCode { void* code; } EclCode;
typedef void (*EclFuncPtr)(Value* result, Value** args, int argc);

typedef struct EclList { int64_t len, cap; Value* items; } EclList;
typedef struct EclDictEntry { Value key; Value val; struct EclDictEntry* next; struct EclDictEntry* order_next; } EclDictEntry;
typedef struct EclDict { int64_t size; int64_t bucket_count; EclDictEntry** buckets; EclDictEntry* head; EclDictEntry* tail; } EclDict;

// 内建容器迭代器：kind 0=list/tuple，1=str，2=dict(键)，3=buffer
typedef struct EclIter { int64_t kind; Value source; int64_t index; } EclIter;

// ============================================================
// 前置声明
// ============================================================
static Value value_clone(Value* src);
static void value_destroy(Value* v);
static int64_t dll_to_int(Value* v);
static double dll_to_double(Value* v);
static char* dll_utf16_to_utf8(const wchar_t* w);
static wchar_t* dll_utf8_to_utf16(const char* s);
static void invoke_method(Value* out, EclMethod* m, EclInstance* self,
                          Value** args, int argc, Value* kwd);

void runtime_shutdown(void);

// ============================================================
// 哈希表
// ============================================================
#define DICT_INIT_BUCKETS 8

static unsigned int value_hash(Value v) {
    if (v.tag == VAL_BOOL || v.tag == VAL_I64 || v.tag == VAL_I32) v.tag = VAL_INT;
    if (v.tag == VAL_DOUBLE) v.tag = VAL_FLOAT;
    switch (v.tag) {
        case VAL_INT: return (unsigned int)(v.i ^ (v.i >> 32));
        case VAL_FLOAT: {
            uint64_t bits; memcpy(&bits, &v.f, 8);
            return (unsigned int)(bits ^ (bits >> 32));
        }
        case VAL_STR: return hash_str(v.s);
        case VAL_NULL: case VAL_NONE: case VAL_UNKNOWN: return 0;        case VAL_TUPLE: {
            EclList* l = (EclList*)v.ptr;
            unsigned int h = 2166136261u;
            for (int64_t i = 0; i < l->len; i++) {
                h = (h ^ value_hash(l->items[i])) * 16777619u;
            }
            return h;
        }
        default: return (unsigned int)(((uintptr_t)v.ptr) >> 3);
    }
}
static int value_eq_raw(Value a, Value b) {
    if (a.tag == VAL_BOOL || a.tag == VAL_I64 || a.tag == VAL_I32) a.tag = VAL_INT;
    if (b.tag == VAL_BOOL || b.tag == VAL_I64 || b.tag == VAL_I32) b.tag = VAL_INT;
    if (a.tag == VAL_DOUBLE) a.tag = VAL_FLOAT;
    if (b.tag == VAL_DOUBLE) b.tag = VAL_FLOAT;
    if (a.tag != b.tag) return 0;
    switch (a.tag) {
        case VAL_INT: return a.i == b.i;
        case VAL_FLOAT: return a.f == b.f;
        case VAL_STR: return my_strcmp(a.s, b.s) == 0;
        case VAL_NULL: case VAL_NONE: case VAL_UNKNOWN: return 1;
        case VAL_LIST:
        case VAL_TUPLE: {
            EclList* x = (EclList*)a.ptr;
            EclList* y = (EclList*)b.ptr;
            if (x->len != y->len) return 0;
            for (int64_t i = 0; i < x->len; i++) {
                if (!value_eq_raw(x->items[i], y->items[i])) return 0;
            }
            return 1;
        }
        default: return a.ptr == b.ptr;
    }
}

static EclDict* dict_new() {
    EclDict* d = (EclDict*)no_crt_alloc(sizeof(EclDict));
    d->size = 0;
    d->bucket_count = DICT_INIT_BUCKETS;
    d->buckets = (EclDictEntry**)no_crt_alloc(DICT_INIT_BUCKETS * sizeof(EclDictEntry*));
    memset(d->buckets, 0, DICT_INIT_BUCKETS * sizeof(EclDictEntry*));
    d->head = 0;
    d->tail = 0;
    return d;
}
static EclDictEntry* dict_find(EclDict* d, Value key) {
    unsigned int h = value_hash(key) % (unsigned int)d->bucket_count;
    EclDictEntry* e = d->buckets[h];
    while (e) {
        if (value_eq_raw(e->key, key)) return e;
        e = e->next;
    }
    return 0;
}
static void dict_rehash(EclDict* d, int64_t new_count) {
    EclDictEntry** new_buckets = (EclDictEntry**)no_crt_alloc(new_count * sizeof(EclDictEntry*));
    memset(new_buckets, 0, new_count * sizeof(EclDictEntry*));
    for (int64_t i = 0; i < d->bucket_count; i++) {
        EclDictEntry* e = d->buckets[i];
        while (e) {
            EclDictEntry* next = e->next;
            unsigned int h = value_hash(e->key) % (unsigned int)new_count;
            e->next = new_buckets[h];
            new_buckets[h] = e;
            e = next;
        }
    }
    d->buckets = new_buckets;
    d->bucket_count = new_count;
}
static void dict_put_raw(EclDict* d, Value key, Value val) {
    if (d->size * 4 > d->bucket_count * 3) {
        dict_rehash(d, d->bucket_count * 2);
    }
    unsigned int h = value_hash(key) % (unsigned int)d->bucket_count;
    for (EclDictEntry* e = d->buckets[h]; e; e = e->next) {
        if (value_eq_raw(e->key, key)) {
            // 元素由容器独占（调用方已克隆/移交），直接覆盖旧值。
            e->val = val;
            return;
        }
    }
    EclDictEntry* e = (EclDictEntry*)no_crt_alloc(sizeof(EclDictEntry));
    e->key = key; e->val = val;
    e->next = d->buckets[h];
    d->buckets[h] = e;
    e->order_next = 0;
    if (d->tail) d->tail->order_next = e; else d->head = e;
    d->tail = e;
    d->size++;
}

static EclList* list_new() {
    EclList* l = (EclList*)no_crt_alloc(sizeof(EclList));
    l->len = 0; l->cap = 0; l->items = 0;
    return l;
}
static void list_reserve(EclList* l, int64_t need) {
    if (need <= l->cap) return;
    int64_t nc = l->cap ? l->cap * 2 : 8;
    while (nc < need) nc *= 2;
    Value* ni = (Value*)no_crt_alloc(nc * sizeof(Value));
    for (int64_t i = 0; i < l->len; i++) ni[i] = l->items[i];
    no_crt_free(l->items);
    l->items = ni; l->cap = nc;
}
static void list_push_raw(EclList* l, Value v) {
    list_reserve(l, l->len + 1);
    l->items[l->len++] = v;
}
// 把 str 按 UTF-8 码点拆成单字符 str 追加到 list（len/下标/迭代一致）
static void push_str_chars(EclList* l, const char* s) {
    const char* p = s;
    while (*p) {
        int len = utf8_seq_len(p);
        Value item; item.tag = VAL_STR;
        item.s = utf8_substr(p, len);
        list_push_raw(l, item);
        p += len;
    }
}

// ============================================================
// 深拷贝：a <- b 语义（每个变量独占一份数据）
// ============================================================
static Value value_clone(Value* src) {
    Value v = *src;
    if (v.tag == VAL_LIST || v.tag == VAL_TUPLE) {
        EclList* old = (EclList*)v.ptr;
        EclList* out = list_new();
        for (int64_t i = 0; i < old->len; i++) {
            Value item = value_clone(&old->items[i]);
            list_push_raw(out, item);
        }
        v.ptr = out;
    } else if (v.tag == VAL_DICT) {
        EclDict* old = (EclDict*)v.ptr;
        EclDict* out = dict_new();
        for (EclDictEntry* e = old->head; e; e = e->order_next) {
            Value key = value_clone(&e->key);
            Value val = value_clone(&e->val);
            dict_put_raw(out, key, val);
        }
        v.ptr = out;
    } else if (v.tag == VAL_INSTANCE) {
        EclInstance* old = (EclInstance*)v.ptr;
        EclInstance* out = (EclInstance*)no_crt_alloc(sizeof(EclInstance));
        out->cls = old->cls;
        out->attrs = 0;
        for (EclAttr* a = old->attrs; a; a = a->next) {
            EclAttr* na = (EclAttr*)no_crt_alloc(sizeof(EclAttr));
            na->name = a->name;
            na->value = value_clone(&a->value);
            na->next = out->attrs;
            out->attrs = na;
        }
        v.ptr = out;
    } else if (v.tag == VAL_BIGINT) {
        EclBigInt* old = (EclBigInt*)v.ptr;
        EclBigInt* out = (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
        bi_init(out);
        out->sign = old->sign;
        out->len = old->len;
        bi_reserve(out, old->len);
        for (size_t i = 0; i < old->len; i++) out->limbs[i] = old->limbs[i];
        out->cap = old->len;
        v.ptr = out;
    } else if (v.tag == VAL_STR) {
        v.s = my_strdup(v.s);
    } else if (v.tag == VAL_BUFFER) {
        EclBuffer* old = (EclBuffer*)v.ptr;
        EclBuffer* out = (EclBuffer*)no_crt_alloc(sizeof(EclBuffer));
        out->size = old->size;
        out->data = (unsigned char*)no_crt_alloc((size_t)old->size);
        memcpy(out->data, old->data, (uint64_t)old->size);
        v.ptr = out;
    } else if (v.tag == VAL_STRUCT) {
        EclStruct* old = (EclStruct*)v.ptr;
        EclStruct* out = (EclStruct*)no_crt_alloc(sizeof(EclStruct));
        out->type_name = my_strdup(old->type_name);
        out->size = old->size;
        out->data = (unsigned char*)no_crt_alloc((size_t)old->size);
        memcpy(out->data, old->data, (uint64_t)old->size);
        out->owned = 1;
        v.ptr = out;
    } else if (v.tag == VAL_WSTR) {
        wchar_t* old = (wchar_t*)v.ptr;
        int64_t n = 0;
        while (old && old[n]) n++;
        wchar_t* out = (wchar_t*)no_crt_alloc((size_t)(n + 1) * 2);
        for (int64_t i = 0; i <= n; i++) out[i] = old[i];
        v.ptr = out;
    }
    return v;
}

// free(): 物理释放整个对象图（无 GC / 无引用计数，生命周期由程序员管理）
static void value_destroy(Value* v) {
    if (!v) return;
    if (v->tag == VAL_LIST || v->tag == VAL_TUPLE) {
        EclList* l = (EclList*)v->ptr;
        if (!l) return;
        for (int64_t i = 0; i < l->len; i++) value_destroy(&l->items[i]);
        no_crt_free(l->items);
        no_crt_free(l);
    } else if (v->tag == VAL_DICT) {
        EclDict* d = (EclDict*)v->ptr;
        if (!d) return;
        for (int64_t b = 0; b < d->bucket_count; b++) {
            EclDictEntry* e = d->buckets[b];
            while (e) {
                EclDictEntry* next = e->next;
                value_destroy(&e->key);
                value_destroy(&e->val);
                no_crt_free(e);
                e = next;
            }
        }
        no_crt_free(d->buckets);
        no_crt_free(d);
    } else if (v->tag == VAL_INSTANCE) {
        EclInstance* inst = (EclInstance*)v->ptr;
        if (!inst) return;
        EclAttr* a = inst->attrs;
        while (a) {
            EclAttr* next = a->next;
            value_destroy(&a->value);
            no_crt_free(a);
            a = next;
        }
        no_crt_free(inst);
    } else if (v->tag == VAL_BIGINT) {
        EclBigInt* bi = (EclBigInt*)v->ptr;
        if (!bi) return;
        no_crt_free(bi->limbs);
        no_crt_free(bi);
    } else if (v->tag == VAL_STR) {
        no_crt_free(v->s);
    } else if (v->tag == VAL_BUFFER) {
        EclBuffer* b = (EclBuffer*)v->ptr;
        if (b) {
            no_crt_free(b->data);
            no_crt_free(b);
        }
    } else if (v->tag == VAL_STRUCT) {
        EclStruct* s = (EclStruct*)v->ptr;
        if (s) {
            if (s->owned) no_crt_free(s->data);
            no_crt_free(s->type_name);
            no_crt_free(s);
        }
    } else if (v->tag == VAL_WSTR) {
        no_crt_free(v->ptr);
    }
}

// ============================================================
// 输出
// ============================================================
static void write_handle(HANDLE h, const char* s, int64_t len) {
    if (len <= 0) return;
    DWORD written = 0;
    DWORD mode = 0;
    // 控制台走 WriteConsoleW，避免依赖控制台代码页（解决中文乱码）；
    // 重定向到文件/管道时保持 UTF-8 字节输出，和解释器逐字节一致。
    if (GetConsoleMode(h, &mode)) {
        int wlen = MultiByteToWideChar(CP_UTF8, 0, s, (int)len, 0, 0);
        if (wlen > 0) {
            wchar_t* w = (wchar_t*)no_crt_alloc((size_t)wlen * 2);
            if (w) {
                MultiByteToWideChar(CP_UTF8, 0, s, (int)len, w, wlen);
                WriteConsoleW(h, w, (DWORD)wlen, &written, 0);
                return;
            }
        }
    }
    WriteFile(h, s, (DWORD)len, &written, 0);
}
static void write_str(const char* s, int64_t len) {
    write_handle(GetStdHandle(STD_OUTPUT_HANDLE), s, len);
}
static void write_utf8_as_gbk(const char* s, int64_t len) {
    write_str(s, len);
}

static int is_dunder(const char* s) {
    int64_t n = my_strlen(s);
    return n >= 4 && s[0] == '_' && s[1] == '_' && s[n-1] == '_' && s[n-2] == '_';
}
static EclMethod* find_method(EclClass* cls, const char* name) {
    if (!cls) return 0;
    for (EclMethod* m = cls->methods; m; m = m->next)
        if (my_strcmp(m->name, name) == 0) return m;
    for (int i = 0; i < cls->base_count; i++) {
        EclMethod* found = find_method(cls->bases[i], name);
        if (found) return found;
    }
    return 0;
}
static EclAttr* find_attr(EclInstance* inst, const char* name) {
    for (EclAttr* a = inst->attrs; a; a = a->next) if (my_strcmp(a->name, name) == 0) return a;
    return 0;
}
static EclBoundMethod* make_bound(EclInstance* self, EclMethod* m) {
    EclBoundMethod* bm = (EclBoundMethod*)no_crt_alloc(sizeof(EclBoundMethod));
    bm->self = self; bm->m = m; bm->builtin = 0;
    return bm;
}

static void print_value_inner(Value* v, int quote_str) {
    char buf[64];
    int n = 0;
    switch (v->tag) {
    case VAL_INT:
        n = itoa10(v->i, buf);
        write_str(buf, n);
        break;
    case VAL_I64:
    case VAL_I32:
        n = itoa10(v->i, buf);
        write_str(buf, n);
        break;
    case VAL_BOOL:
        if (v->i) write_str("True", 4);
        else write_str("False", 5);
        break;
    case VAL_FLOAT:
        n = dtoa(v->f, buf);
        write_str(buf, n);
        break;
    case VAL_DOUBLE:
        if (v->f == (double)(int64_t)v->f) {
            n = itoa10((int64_t)v->f, buf);
        } else {
            n = dtoa(v->f, buf);
        }
        write_str(buf, n);
        break;
    case VAL_STR:
        if (quote_str) {
            write_str("'", 1);
            {
                const char* s = v->s;
                const char* run = s; /* 当前未转义段的起点 */
                while (*s) {
                    if (*s == '\\' || *s == '\'' || *s == '\"' ||
                        *s == '\n' || *s == '\t') {
                        if (s > run) write_str(run, (int64_t)(s - run));
                        /* 普通字符整块写，UTF-8 序列完整 */
                        switch (*s) {
                        case '\\': write_str("\\\\", 2); break;
                        case '\'': write_str("\\'", 2); break;
                        case '\"': write_str("\\\"", 2); break;
                        case '\n': write_str("\\n", 2); break;
                        case '\t': write_str("\\t", 2); break;
                        }
                        s++;
                        run = s;
                    } else {
                        s++;
                        /* 多字节 UTF-8 的后续字节 0x80+ 永远落进这里，随整块输出 */
                    }
                }
                if (s > run) write_str(run, (int64_t)(s - run));
            }
            write_str("'", 1);
        } else {
            write_str(v->s, my_strlen(v->s));
        }
        break;
    case VAL_BUFFER: {
        char b[40];
        int k = itoa10(((EclBuffer*)v->ptr)->size, b);
        write_str("<buffer ", 8);
        write_str(b, k);
        write_str(">", 1);
        break;
    }
    case VAL_ITER:
        write_str("<iterator>", 10);
        break;
    case VAL_STRUCT: {
        const char* n = ((EclStruct*)v->ptr)->type_name;
        write_str("<", 1);
        write_str(n, my_strlen(n));
        write_str(">", 1);
        break;
    }
    case VAL_WSTR: {
        char* s = dll_utf16_to_utf8((wchar_t*)v->ptr);
        write_utf8_as_gbk(s, my_strlen(s));
        no_crt_free(s);
        break;
    }
    case VAL_NULL:
        write_str("null", 4);
        break;
    case VAL_NONE:
        write_str("none", 4);
        break;
    case VAL_UNKNOWN:
        write_str("unknown", 7);
        break;
    case VAL_CODE:
        write_str("<code>", 6);
        break;
    case VAL_EXC: {
        // 和解释器一致：异常对象 str() 得到 "类型: 消息"
        EclExc* e = (EclExc*)v->ptr;
        if (e->type && e->type[0]) {
            write_str(e->type, my_strlen(e->type));
            if (e->msg && e->msg[0]) {
                write_str(": ", 2);
                write_str(e->msg, my_strlen(e->msg));
            }
        } else if (e->msg) {
            write_str(e->msg, my_strlen(e->msg));
        }
        break;
    }
    case VAL_BASEPROXY: {
        EclBaseProxy* p = (EclBaseProxy*)v->ptr;
        write_str("<base ", 6);
        write_str(p->base->name, my_strlen(p->base->name));
        write_str(">", 1);
        break;
    }
    case VAL_EXCLASS: {
        write_str("<class ", 7);
        write_str(v->s, my_strlen(v->s));
        write_str(">", 1);
        break;
    }
    case VAL_FUNCTION:
        write_str("<function>", 10);
        break;
    case VAL_BIGINT: {
        char* s = bi_to_dec((EclBigInt*)v->ptr);
        write_str(s, my_strlen(s));
        break;
    }
    case VAL_CLASS: {
        EclClass* c = (EclClass*)v->ptr;
        write_str("<class ", 7);
        write_str(c->name, my_strlen(c->name));
        write_str(">", 1);
        break;
    }
    case VAL_INSTANCE: {
        EclInstance* inst = (EclInstance*)v->ptr;
        EclMethod* m = find_method(inst->cls, "__str__");
        if (m) {
            Value r;
            // 走 invoke_method：__str__ 可能有闭包捕获（如 dataclass），
            // 裸调函数指针会绕过捕获栈，方法内读到 unknown
            invoke_method(&r, m, inst, 0, 0, 0);
            print_value_inner(&r, quote_str);
            return;
        }
        {
            // 没定义 __str__：如果调过基类异常的 __init__，用它记下的文本
            EclAttr* txt = find_attr(inst, "__exc_text__");
            if (txt && txt->value.tag == VAL_STR && txt->value.s) {
                write_str(txt->value.s, my_strlen(txt->value.s));
                break;
            }
        }
        write_str("<", 1);
        write_str(inst->cls->name, my_strlen(inst->cls->name));
        write_str(" object>", 8);
        break;
    }
    case VAL_BOUND:
        write_str("<bound method>", 14);
        break;
    case VAL_LIST: {
        EclList* l = (EclList*)v->ptr;
        write_str("[", 1);
        for (int64_t i = 0; i < l->len; i++) {
            if (i) write_str(", ", 2);
            print_value_inner(&l->items[i], 1);
        }
        write_str("]", 1);
        break;
    }
    case VAL_TUPLE: {
        EclList* l = (EclList*)v->ptr;
        write_str("(", 1);
        for (int64_t i = 0; i < l->len; i++) {
            if (i) write_str(", ", 2);
            print_value_inner(&l->items[i], 1);
        }
        if (l->len == 1) write_str(",", 1);
        write_str(")", 1);
        break;
    }
    case VAL_DICT: {
        EclDict* d = (EclDict*)v->ptr;
        write_str("{", 1);
        int first = 1;
        for (EclDictEntry* e = d->head; e; e = e->order_next) {
            if (!first) write_str(", ", 2);
            first = 0;
            print_value_inner(&e->key, 1);
            write_str(": ", 2);
            print_value_inner(&e->val, 1);
        }
        write_str("}", 1);
        break;
    }
    default:
        write_str("<value>", 7);
        break;
    }
}

void runtime_print(Value* v) { print_value_inner(v, 0); write_str("\n", 1); }
void runtime_write(Value* v) { print_value_inner(v, 0); }
void runtime_write_space(void) { write_str(" ", 1); }

int64_t runtime_truthy(Value* v) {
    v = deref_ptr(v);
    switch (v->tag) {
        case VAL_INT:
            return v->i != 0;
        case VAL_I64:
        case VAL_I32:
            return v->i != 0;
        case VAL_BOOL:
            return v->i != 0;
        case VAL_FLOAT:
            return v->f != 0.0;
        case VAL_DOUBLE:
            return v->f != 0.0;
        case VAL_STR:
            return v->s && v->s[0] != '\0';
        case VAL_BUFFER:
            return ((EclBuffer*)v->ptr)->size != 0;
        case VAL_STRUCT:
            return 1;
        case VAL_WSTR:
            return v->ptr && ((wchar_t*)v->ptr)[0] != 0;
        case VAL_NULL:
            return 0;
        case VAL_NONE:
            return 0;
        case VAL_UNKNOWN:
            return 0;
        case VAL_LIST:
            return ((EclList*)v->ptr)->len != 0;
        case VAL_TUPLE:
            return ((EclList*)v->ptr)->len != 0;
        case VAL_DICT:
            return ((EclDict*)v->ptr)->size != 0;
        case VAL_BIGINT:
            return ((EclBigInt*)v->ptr)->len != 0;
        default:
            return 1;
    }
}


// ============================================================
// BigInt 工具
// ============================================================
static EclBigInt* make_big_i64(int64_t v) {
    EclBigInt* b = (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
    bi_init(b); bi_set_i64(b, v);
    return b;
}

void runtime_bigint_from_dec(Value* out, const char* digits) {
    int neg = 0;
    if (*digits == '-') { neg = 1; digits++; }
    EclBigInt* acc = make_big_i64(0);
    EclBigInt* ten = make_big_i64(10);
    while (*digits) {
        int d = *digits - '0';
        if (d < 0 || d > 9) { digits++; continue; }
        EclBigInt* t1 = (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
        bi_init(t1);
        bi_mul(t1, acc, ten);
        EclBigInt* dv = make_big_i64(d);
        EclBigInt* t2 = (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
        bi_init(t2);
        bi_add(t2, t1, dv);
        acc = t2;
        digits++;
    }
    if (neg && acc->len > 0) acc->sign = -1;
    out->tag = VAL_BIGINT;
    out->ptr = acc;
}
static EclBigInt* make_big_from_val(Value* v) {
    EclBigInt* b = (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
    bi_init(b);
    if (v->tag == VAL_BIGINT) {
        EclBigInt* src = (EclBigInt*)v->ptr;
        bi_reserve(b, src->len);
        for (size_t i = 0; i < src->len; i++) b->limbs[i] = src->limbs[i];
        b->len = src->len;
        b->sign = src->sign;
    } else if (v->tag == VAL_INT) {
        bi_set_i64(b, v->i);
    } else {
        bi_set_i64(b, 0);
    }
    return b;
}

void runtime_to_bi(Value* result, Value* v) {
    v = deref_ptr(v);
    if (v->tag == VAL_BIGINT) {
        *result = value_clone(v);
        return;
    }
    // bi(any) 与 int(any) 使用同一套转换规则（含 str 解析、float 截断）
    Value tmp;
    runtime_int(&tmp, v);
    if (tmp.tag == VAL_BIGINT) {
        *result = tmp;
        return;
    }
    EclBigInt* b = (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
    bi_init(b); bi_set_i64(b, tmp.i);
    result->tag = VAL_BIGINT; result->ptr = b;
}

// ============================================================
// 算术运算
// ============================================================
static double val_double(Value* v) {
    if (v->tag == VAL_FLOAT || v->tag == VAL_DOUBLE) return v->f;
    if (v->tag == VAL_INT || v->tag == VAL_I64 || v->tag == VAL_I32 || v->tag == VAL_BOOL)
        return (double)v->i;
    if (v->tag == VAL_BIGINT) {
        EclBigInt* b = (EclBigInt*)v->ptr;
        double r = 0.0;
        for (size_t i = b->len; i-- > 0;)
            r = r * 4294967296.0 + b->limbs[i];
        return b->sign < 0 ? -r : r;
    }
    return 0.0;
}

static void reject_unknown(Value* a, Value* b) {
    if (a->tag == VAL_UNKNOWN || b->tag == VAL_UNKNOWN) {
        runtime_raise_error("TypeError: unknown cannot be used in an operation");
    }
}

static void i32_finish(Value* result, int is32) {
    if (is32 && result->tag == VAL_INT) {
        result->tag = VAL_I32;
        result->i = (int32_t)result->i;
    }
}

void runtime_i32_pair(Value* result, Value* a, Value* b) {
    if (result->tag == VAL_INT &&
        (a->tag == VAL_I32 || b->tag == VAL_I32)) {
        result->tag = VAL_I32;
        result->i = (int32_t)result->i;
    }
}

void runtime_i32_unary(Value* result, Value* a) {
    if (result->tag == VAL_INT && a->tag == VAL_I32) {
        result->tag = VAL_I32;
        result->i = (int32_t)result->i;
    }
}



void runtime_neg(Value* result, Value* a) {
    a = deref_ptr(a);
    if (a->tag == VAL_UNKNOWN) {
        runtime_raise_error("TypeError: unknown cannot be used in an operation");
    }
    switch (a->tag) {
        case VAL_INT:
        case VAL_I64:
        case VAL_I32:
        case VAL_BOOL:
            result->tag = VAL_INT;
            result->i = -a->i;
            return;
        case VAL_FLOAT:
            result->tag = VAL_FLOAT;
            result->f = -a->f;
            return;
        case VAL_DOUBLE:
            result->tag = VAL_DOUBLE;
            result->f = -a->f;
            return;
        case VAL_BIGINT: {
            EclBigInt* src = (EclBigInt*)a->ptr;
            EclBigInt* b = (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
            bi_init(b);
            bi_reserve(b, src->len);
            for (size_t i = 0; i < src->len; i++) b->limbs[i] = src->limbs[i];
            b->len = src->len;
            b->sign = -src->sign;
            result->tag = VAL_BIGINT;
            result->ptr = b;
            return;
        }
        default:
            result->tag = VAL_NONE;
            result->i = 0;
    }
}

void runtime_invert(Value* result, Value* a) {
    a = deref_ptr(a);
    if (a->tag == VAL_UNKNOWN) {
        runtime_raise_error("TypeError: unknown cannot be used in an operation");
    }
    if (a->tag == VAL_INT || a->tag == VAL_I64 || a->tag == VAL_I32 || a->tag == VAL_BOOL) {
        result->tag = VAL_INT;
        result->i = ~a->i;
    } else {
        result->tag = VAL_NONE;
        result->i = 0;
    }
}

void runtime_add(Value* result, Value* a, Value* b) {
    a = deref_ptr(a);
    b = deref_ptr(b);
    reject_unknown(a, b);
    int dbl = (a->tag == VAL_DOUBLE || b->tag == VAL_DOUBLE);
    int is32 = (a->tag == VAL_I32 || b->tag == VAL_I32);
    Value av = *a, bv = *b;
    NORMALIZE_VALUE(&av);
    NORMALIZE_VALUE(&bv);
    a = &av;
    b = &bv;
    if (a->tag == VAL_FLOAT || b->tag == VAL_FLOAT) {
        result->tag = dbl ? VAL_DOUBLE : VAL_FLOAT;
        result->f = val_double(a) + val_double(b);
        return;
    }
    if (a->tag == VAL_INT && b->tag == VAL_INT) {
        result->tag = VAL_INT;
        result->i = a->i + b->i;
        i32_finish(result, is32);
        return;
    }
    if (a->tag == VAL_STR && b->tag == VAL_STR) {
        int64_t la = my_strlen(a->s), lb = my_strlen(b->s);
        char* s = (char*)no_crt_alloc(la + lb + 1);
        if (!s) {
            result->tag = VAL_NONE;
            result->i = 0;
            return;
        }
        memcpy(s, a->s, (uint64_t)la);
        memcpy(s + la, b->s, (uint64_t)lb);
        s[la + lb] = '\0';
        result->tag = VAL_STR;
        result->s = s;
        return;
    }
    if ((a->tag == VAL_LIST && b->tag == VAL_LIST) ||
        (a->tag == VAL_TUPLE && b->tag == VAL_TUPLE)) {
        EclList* la = (EclList*)a->ptr;
        EclList* lb = (EclList*)b->ptr;
        EclList* out = list_new();
        for (int64_t i = 0; i < la->len; i++)
            list_push_raw(out, value_clone(&la->items[i]));
        for (int64_t i = 0; i < lb->len; i++)
            list_push_raw(out, value_clone(&lb->items[i]));
        result->tag = a->tag;
        result->ptr = out;
        return;
    }
    if (a->tag == VAL_BIGINT || b->tag == VAL_BIGINT) {
        EclBigInt* bx = make_big_from_val(a);
        EclBigInt* by = make_big_from_val(b);
        EclBigInt* br = (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
        bi_init(br);
        bi_add(br, bx, by);
        result->tag = VAL_BIGINT;
        result->ptr = br;
        return;
    }
    result->tag = VAL_NONE;
    result->i = 0;
}

void runtime_sub(Value* result, Value* a, Value* b) {
    a = deref_ptr(a);
    b = deref_ptr(b);
    reject_unknown(a, b);
    int dbl = (a->tag == VAL_DOUBLE || b->tag == VAL_DOUBLE);
    int is32 = (a->tag == VAL_I32 || b->tag == VAL_I32);
    Value av = *a, bv = *b;
    NORMALIZE_VALUE(&av);
    NORMALIZE_VALUE(&bv);
    a = &av;
    b = &bv;
    if (a->tag == VAL_FLOAT || b->tag == VAL_FLOAT) {
        result->tag = dbl ? VAL_DOUBLE : VAL_FLOAT;
        result->f = val_double(a) - val_double(b);
        return;
    }
    if (a->tag == VAL_INT && b->tag == VAL_INT) {
        result->tag = VAL_INT;
        result->i = a->i - b->i;
        i32_finish(result, is32);
        return;
    }
    if (a->tag == VAL_BIGINT || b->tag == VAL_BIGINT) {
        EclBigInt* bx = make_big_from_val(a);
        EclBigInt* by = make_big_from_val(b);
        EclBigInt* br = (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
        bi_init(br);
        by->sign = -by->sign;
        bi_add(br, bx, by);
        result->tag = VAL_BIGINT;
        result->ptr = br;
        return;
    }
    result->tag = VAL_NONE;
    result->i = 0;
}

// list/str 的重复（[0] * n、s * n），与解释器的 Python 语义一致
#define MAX_REPEAT_BYTES ((int64_t)1 << 30)   // 1 GiB 硬上限，避免溢出/失控分配
static void mul_repeat_list(Value* result, EclList* src, int64_t times) {
    EclList* l = list_new();
    if (times > 0 && src->len > 0) {
        if (times > MAX_REPEAT_BYTES / (src->len * (int64_t)sizeof(Value))) {
            runtime_raise_error("RuntimeError: list repetition too large");
            result->tag = VAL_LIST;
            result->ptr = l;
            return;
        }
        list_reserve(l, src->len * times);
        for (int64_t t = 0; t < times; t++)
            for (int64_t i = 0; i < src->len; i++)
                list_push_raw(l, value_clone(&src->items[i]));
    }
    result->tag = VAL_LIST;
    result->ptr = l;
}
static void mul_repeat_str(Value* result, const char* s, int64_t times) {
    int64_t n = my_strlen(s);
    if (times < 0) times = 0;
    if (n > 0 && times > MAX_REPEAT_BYTES / n) {
        runtime_raise_error("RuntimeError: str repetition too large");
        result->tag = VAL_STR;
        result->s = my_strdup("");
        return;
    }
    char* p = (char*)no_crt_alloc(n * times + 1);
    int64_t k = 0;
    for (int64_t t = 0; p && t < times; t++)
        for (int64_t i = 0; i < n; i++) p[k++] = s[i];
    if (p) p[k] = 0; else p = my_strdup("");
    result->tag = VAL_STR;
    result->s = p;
}

void runtime_mul(Value* result, Value* a, Value* b) {
    a = deref_ptr(a);
    b = deref_ptr(b);
    reject_unknown(a, b);
    int dbl = (a->tag == VAL_DOUBLE || b->tag == VAL_DOUBLE);
    int is32 = (a->tag == VAL_I32 || b->tag == VAL_I32);
    Value av = *a, bv = *b;
    NORMALIZE_VALUE(&av);
    NORMALIZE_VALUE(&bv);
    a = &av;
    b = &bv;
    // list * int / str * int（两侧都允许），和解释器一致
    if (a->tag == VAL_LIST && b->tag == VAL_INT) {
        mul_repeat_list(result, (EclList*)a->ptr, b->i);
        return;
    }
    if (b->tag == VAL_LIST && a->tag == VAL_INT) {
        mul_repeat_list(result, (EclList*)b->ptr, a->i);
        return;
    }
    if (a->tag == VAL_STR && b->tag == VAL_INT) {
        mul_repeat_str(result, a->s, b->i);
        return;
    }
    if (b->tag == VAL_STR && a->tag == VAL_INT) {
        mul_repeat_str(result, b->s, a->i);
        return;
    }
    if (a->tag == VAL_FLOAT || b->tag == VAL_FLOAT) {
        result->tag = dbl ? VAL_DOUBLE : VAL_FLOAT;
        result->f = val_double(a) * val_double(b);
        return;
    }
    if (a->tag == VAL_INT && b->tag == VAL_INT) {
        result->tag = VAL_INT;
        result->i = a->i * b->i;
        i32_finish(result, is32);
        return;
    }
    if (a->tag == VAL_BIGINT || b->tag == VAL_BIGINT) {
        EclBigInt* bx = make_big_from_val(a);
        EclBigInt* by = make_big_from_val(b);
        EclBigInt* br = (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
        bi_init(br);
        bi_mul(br, bx, by);
        result->tag = VAL_BIGINT;
        result->ptr = br;
        return;
    }
    result->tag = VAL_NONE;
    result->i = 0;
}

void runtime_div(Value* result, Value* a, Value* b) {
    a = deref_ptr(a);
    b = deref_ptr(b);
    reject_unknown(a, b);
    int dbl = (a->tag == VAL_DOUBLE || b->tag == VAL_DOUBLE);
    Value av = *a, bv = *b;
    NORMALIZE_VALUE(&av);
    NORMALIZE_VALUE(&bv);
    a = &av;
    b = &bv;
    if (b->tag == VAL_INT && b->i == 0) {
        runtime_raise_error("ZeroDivisionError: division by zero");
    }
    if (a->tag == VAL_FLOAT || b->tag == VAL_FLOAT) {
        double bf = val_double(b);
        if (bf == 0.0) {
            runtime_raise_error("ZeroDivisionError: division by zero");
        }
        result->tag = dbl ? VAL_DOUBLE : VAL_FLOAT;
        result->f = val_double(a) / bf;
        return;
    }
    if (a->tag == VAL_INT && b->tag == VAL_INT) {
        result->tag = VAL_FLOAT;
        result->f = (double)a->i / (double)b->i;
        return;
    }
    if (a->tag == VAL_BIGINT || b->tag == VAL_BIGINT) {
        double bf = val_double(b);
        if (bf == 0.0) {
            runtime_raise_error("ZeroDivisionError: division by zero");
        }
        result->tag = VAL_FLOAT;
        result->f = val_double(a) / bf;
        return;
    }
    result->tag = VAL_NONE;
    result->i = 0;
}

void runtime_floordiv(Value* result, Value* a, Value* b) {
    a = deref_ptr(a);
    b = deref_ptr(b);
    reject_unknown(a, b);
    int dbl = (a->tag == VAL_DOUBLE || b->tag == VAL_DOUBLE);
    int is32 = (a->tag == VAL_I32 || b->tag == VAL_I32);
    Value av = *a, bv = *b;
    NORMALIZE_VALUE(&av);
    NORMALIZE_VALUE(&bv);
    a = &av;
    b = &bv;
    if (b->tag == VAL_INT && b->i == 0) {
        runtime_raise_error("ZeroDivisionError: division by zero");
    }
    if (a->tag == VAL_INT && b->tag == VAL_INT) {
        result->tag = VAL_INT;
        result->i = a->i / b->i;
        i32_finish(result, is32);
        return;
    }
    if (a->tag == VAL_FLOAT || b->tag == VAL_FLOAT) {
        double af = val_double(a);
        double bf = val_double(b);
        if (bf == 0.0) {
            runtime_raise_error("ZeroDivisionError: division by zero");
        }
        double q = af / bf;
        int64_t iq = (int64_t)q;
        if ((double)iq > q) iq--;
        result->tag = dbl ? VAL_DOUBLE : VAL_FLOAT;
        result->f = (double)iq;
        return;
    }
    if (a->tag == VAL_BIGINT || b->tag == VAL_BIGINT) {
        runtime_raise_error("NotImplementedError");
        return;
    }
    result->tag = VAL_NONE;
    result->i = 0;
}

void runtime_mod(Value* result, Value* a, Value* b) {
    a = deref_ptr(a);
    b = deref_ptr(b);
    reject_unknown(a, b);
    int dbl = (a->tag == VAL_DOUBLE || b->tag == VAL_DOUBLE);
    int is32 = (a->tag == VAL_I32 || b->tag == VAL_I32);
    Value av = *a, bv = *b;
    NORMALIZE_VALUE(&av);
    NORMALIZE_VALUE(&bv);
    a = &av;
    b = &bv;
    if (b->tag == VAL_INT && b->i == 0) {
        runtime_raise_error("ZeroDivisionError: division by zero");
    }
    if (a->tag == VAL_INT && b->tag == VAL_INT) {
        result->tag = VAL_INT;
        result->i = a->i % b->i;
        i32_finish(result, is32);
        return;
    }
    if (a->tag == VAL_FLOAT || b->tag == VAL_FLOAT) {
        double af = val_double(a);
        double bf = val_double(b);
        if (bf == 0.0) {
            runtime_raise_error("ZeroDivisionError: division by zero");
        }
        double q = af / bf;
        int64_t iq = (int64_t)q;
        if ((double)iq > q) iq--;
        result->tag = dbl ? VAL_DOUBLE : VAL_FLOAT;
        result->f = af - (double)iq * bf;
        return;
    }
    if (a->tag == VAL_BIGINT || b->tag == VAL_BIGINT) {
        runtime_raise_error("NotImplementedError");
        return;
    }
    result->tag = VAL_NONE;
    result->i = 0;
}

static int bigint_fits_i64(const EclBigInt* b);
static int64_t bigint_low_i64(const EclBigInt* b);

void runtime_pow(Value* result, Value* a, Value* b) {
    a = deref_ptr(a);
    b = deref_ptr(b);
    reject_unknown(a, b);
    int dbl = (a->tag == VAL_DOUBLE || b->tag == VAL_DOUBLE);
    int is32 = (a->tag == VAL_I32 || b->tag == VAL_I32);
    int is64 = (a->tag == VAL_I64 || b->tag == VAL_I64);
    Value av = *a, bv = *b;
    NORMALIZE_VALUE(&av);
    NORMALIZE_VALUE(&bv);
    a = &av;
    b = &bv;
    if (a->tag == VAL_FLOAT || b->tag == VAL_FLOAT) {
        double base = val_double(a);
        double exp = val_double(b);
        if (exp == 0.5) {
            result->tag = dbl ? VAL_DOUBLE : VAL_FLOAT;
            result->f = my_sqrt(base);
            return;
        }
        int64_t iexp = (int64_t)exp;
        double r = 1.0;
        int neg = iexp < 0;
        if (neg) iexp = -iexp;
        while (iexp > 0) {
            if (iexp & 1) r *= base;
            base *= base;
            iexp >>= 1;
        }
        result->tag = dbl ? VAL_DOUBLE : VAL_FLOAT;
        result->f = neg ? 1.0 / r : r;
        return;
    }
    if (a->tag == VAL_INT && b->tag == VAL_INT) {
        int64_t base = a->i, exp = b->i;
        if (exp < 0) {
            result->tag = VAL_FLOAT;
            result->f = 1.0;
            return;
        }
        if (!is32 && !is64) {
            // 普通 int 是任意精度：用 BigInt 计算，溢出 int64 时保留为 BigInt。
            // i64/i32 仍走固定位宽回绕路径（见下面）。
            EclBigInt* bi_base = make_big_i64(base);
            EclBigInt* bi_res = make_big_i64(1);
            while (exp > 0) {
                if (exp & 1) {
                    EclBigInt* new_res =
                        (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
                    bi_init(new_res);
                    bi_mul(new_res, bi_res, bi_base);
                    no_crt_free(bi_res->limbs);
                    no_crt_free(bi_res);
                    bi_res = new_res;
                }
                exp >>= 1;
                if (exp > 0) {
                    EclBigInt* new_base =
                        (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
                    bi_init(new_base);
                    bi_mul(new_base, bi_base, bi_base);
                    no_crt_free(bi_base->limbs);
                    no_crt_free(bi_base);
                    bi_base = new_base;
                }
            }
            no_crt_free(bi_base->limbs);
            no_crt_free(bi_base);
            if (bigint_fits_i64(bi_res)) {
                result->tag = VAL_INT;
                result->i = bigint_low_i64(bi_res);
                no_crt_free(bi_res->limbs);
                no_crt_free(bi_res);
            } else {
                result->tag = VAL_BIGINT;
                result->ptr = bi_res;
            }
            return;
        }
        int64_t r = 1;
        while (exp > 0) {
            if (exp & 1) r *= base;
            base *= base;
            exp >>= 1;
        }
        result->tag = VAL_INT;
        result->i = r;
        i32_finish(result, is32);
        return;
    }
    if (a->tag == VAL_BIGINT || b->tag == VAL_BIGINT) {
        EclBigInt* bi_base = make_big_from_val(a);
        EclBigInt* bi_exp = make_big_from_val(b);
        if (bi_exp->sign <= 0) {
            result->tag = VAL_FLOAT;
            result->f = 1.0;
            return;
        }
        if (bi_exp->len > 2) {
            runtime_raise_error("OverflowError");
        }
        int64_t exp = bi_exp->limbs[0];
        if (bi_exp->len >= 2) exp |= ((int64_t)bi_exp->limbs[1] << LIMB_BITS);
        EclBigInt* bi_res = make_big_i64(1);
        while (exp > 0) {
            if (exp & 1) {
                EclBigInt* new_res = (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
                bi_init(new_res);
                bi_mul(new_res, bi_res, bi_base);
                bi_res = new_res;
            }
            exp >>= 1;
            if (exp > 0) {
                EclBigInt* new_base = (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
                bi_init(new_base);
                bi_mul(new_base, bi_base, bi_base);
                bi_base = new_base;
            }
        }
        result->tag = VAL_BIGINT;
        result->ptr = bi_res;
        return;
    }
    result->tag = VAL_NONE;
    result->i = 0;
}


// ============================================================
// 比较运算
// ============================================================
void runtime_eq(Value* result, Value* a, Value* b) {
    a = deref_ptr(a);
    b = deref_ptr(b);
    if (a->tag == VAL_UNKNOWN || b->tag == VAL_UNKNOWN) {
        result->tag = VAL_BOOL;
        result->i = (a->tag == VAL_UNKNOWN && b->tag == VAL_UNKNOWN);
        return;
    }
    Value av = *a, bv = *b;
    NORMALIZE_VALUE(&av);
    NORMALIZE_VALUE(&bv);
    a = &av;
    b = &bv;
    int eq = 0;
    if (a->tag == VAL_BIGINT || b->tag == VAL_BIGINT) {
        EclBigInt* x = make_big_from_val(a);
        EclBigInt* y = make_big_from_val(b);
        eq = (x->sign == y->sign) && cmp_mag(x->limbs, x->len, y->limbs, y->len) == 0;
        result->tag = VAL_BOOL;
        result->i = eq;
        return;
    }
    if (a->tag == VAL_INT && b->tag == VAL_INT) {
        eq = a->i == b->i;
    }
    else if (a->tag == VAL_FLOAT || b->tag == VAL_FLOAT) {
        double af = (a->tag == VAL_FLOAT) ? a->f : (double)a->i;
        double bf = (b->tag == VAL_FLOAT) ? b->f : (double)b->i;
        eq = af == bf;
    }
    /* list/tuple/dict 内容比较（与解释器 Python == 语义一致） */
    else if ((a->tag == VAL_LIST || a->tag == VAL_TUPLE) && a->tag == b->tag) {
        result->tag = VAL_BOOL;
        result->i = value_eq_raw(av, bv);
        return;
    }

    else if (a->tag == b->tag) {
        switch (a->tag) {
            case VAL_STR:
                eq = my_strcmp(a->s, b->s) == 0;
                break;
            case VAL_NULL:
                eq = 1;
                break;
            case VAL_NONE:
                eq = 1;
                break;
            case VAL_INSTANCE:
                eq = a->ptr == b->ptr;
                break;

            default:
                eq = 0;
        }
    }
    result->tag = VAL_BOOL;
    result->i = eq;
}

void runtime_ne(Value* result, Value* a, Value* b) {
    a = deref_ptr(a);
    b = deref_ptr(b);
    runtime_eq(result, a, b);
    result->i = !result->i;
}

void runtime_lt(Value* result, Value* a, Value* b) {
    a = deref_ptr(a);
    b = deref_ptr(b);
    reject_unknown(a, b);
    Value av = *a, bv = *b;
    NORMALIZE_VALUE(&av);
    NORMALIZE_VALUE(&bv);
    a = &av;
    b = &bv;
    result->tag = VAL_BOOL;
    if (a->tag == VAL_STR && b->tag == VAL_STR) {
        result->i = my_strcmp(a->s, b->s) < 0;
        return;
    }
    if (a->tag == VAL_FLOAT || b->tag == VAL_FLOAT) {
        double af = (a->tag == VAL_FLOAT) ? a->f : (double)a->i;
        double bf = (b->tag == VAL_FLOAT) ? b->f : (double)b->i;
        result->i = af < bf;
        return;
    }
    if (a->tag == VAL_BIGINT || b->tag == VAL_BIGINT) {
        EclBigInt* x = make_big_from_val(a);
        EclBigInt* y = make_big_from_val(b);
        if (x->sign != y->sign) result->i = x->sign < y->sign;
        else if (x->sign == 0) result->i = 0;
        else result->i = cmp_mag(x->limbs, x->len, y->limbs, y->len) < 0;
        return;
    }
    result->i = a->i < b->i;
}

void runtime_gt(Value* result, Value* a, Value* b) {
    a = deref_ptr(a);
    b = deref_ptr(b);
    reject_unknown(a, b);
    Value av = *a, bv = *b;
    NORMALIZE_VALUE(&av);
    NORMALIZE_VALUE(&bv);
    a = &av;
    b = &bv;
    result->tag = VAL_BOOL;
    if (a->tag == VAL_STR && b->tag == VAL_STR) {
        result->i = my_strcmp(a->s, b->s) > 0;
        return;
    }
    if (a->tag == VAL_FLOAT || b->tag == VAL_FLOAT) {
        double af = (a->tag == VAL_FLOAT) ? a->f : (double)a->i;
        double bf = (b->tag == VAL_FLOAT) ? b->f : (double)b->i;
        result->i = af > bf;
        return;
    }
    if (a->tag == VAL_BIGINT || b->tag == VAL_BIGINT) {
        EclBigInt* x = make_big_from_val(a);
        EclBigInt* y = make_big_from_val(b);
        if (x->sign != y->sign) result->i = x->sign > y->sign;
        else if (x->sign == 0) result->i = 0;
        else result->i = cmp_mag(x->limbs, x->len, y->limbs, y->len) > 0;
        return;
    }
    result->i = a->i > b->i;
}

void runtime_le(Value* result, Value* a, Value* b) {
    a = deref_ptr(a);
    b = deref_ptr(b);
    reject_unknown(a, b);
    Value av = *a, bv = *b;
    NORMALIZE_VALUE(&av);
    NORMALIZE_VALUE(&bv);
    a = &av;
    b = &bv;
    result->tag = VAL_BOOL;
    if (a->tag == VAL_STR && b->tag == VAL_STR) {
        result->i = my_strcmp(a->s, b->s) <= 0;
        return;
    }
    if (a->tag == VAL_FLOAT || b->tag == VAL_FLOAT) {
        double af = (a->tag == VAL_FLOAT) ? a->f : (double)a->i;
        double bf = (b->tag == VAL_FLOAT) ? b->f : (double)b->i;
        result->i = af <= bf;
        return;
    }
    if (a->tag == VAL_BIGINT || b->tag == VAL_BIGINT) {
        EclBigInt* x = make_big_from_val(a);
        EclBigInt* y = make_big_from_val(b);
        if (x->sign != y->sign) result->i = x->sign < y->sign;
        else if (x->sign == 0) result->i = 1;
        else result->i = cmp_mag(x->limbs, x->len, y->limbs, y->len) <= 0;
        return;
    }
    result->i = a->i <= b->i;
}

void runtime_ge(Value* result, Value* a, Value* b) {
    a = deref_ptr(a);
    b = deref_ptr(b);
    reject_unknown(a, b);
    Value av = *a, bv = *b;
    NORMALIZE_VALUE(&av);
    NORMALIZE_VALUE(&bv);
    a = &av;
    b = &bv;
    result->tag = VAL_BOOL;
    if (a->tag == VAL_STR && b->tag == VAL_STR) {
        result->i = my_strcmp(a->s, b->s) >= 0;
        return;
    }
    if (a->tag == VAL_FLOAT || b->tag == VAL_FLOAT) {
        double af = (a->tag == VAL_FLOAT) ? a->f : (double)a->i;
        double bf = (b->tag == VAL_FLOAT) ? b->f : (double)b->i;
        result->i = af >= bf;
        return;
    }
    if (a->tag == VAL_BIGINT || b->tag == VAL_BIGINT) {
        EclBigInt* x = make_big_from_val(a);
        EclBigInt* y = make_big_from_val(b);
        if (x->sign != y->sign) result->i = x->sign > y->sign;
        else if (x->sign == 0) result->i = 1;
        else result->i = cmp_mag(x->limbs, x->len, y->limbs, y->len) >= 0;
        return;
    }
    result->i = a->i >= b->i;
}


// ============================================================
// 内置函数（VM 风格 builtin_call）
// ============================================================
static void write_str_err(const char* s, int64_t len) {
    write_handle(GetStdHandle((DWORD)-12), s, len);
}

static char* value_to_cstr(Value* v) {
    Value s;
    runtime_str(&s, v);
    return s.s;
}

static double my_sqrt(double x) {
    if (load_ucrt() && g_sqrt_fn) return g_sqrt_fn(x);
    if (x < 0) return 0.0;
    if (x == 0) return 0.0;
    double g = x > 1.0 ? x : 1.0;
    for (int i = 0; i < 80; i++) g = 0.5 * (g + x / g);
    return g;
}

static Value copy_value(Value v) {
    Value tmp = v;
    return value_clone(&tmp);
}

static void builtin_write(Value* result, Value** args, int argc, int err) {
    for (int i = 0; i < argc; i++) {
        Value s; runtime_str(&s, args[i]);
        if (i) { if (err) write_str_err(" ", 1); else write_str(" ", 1); }
        if (err) write_str_err(s.s, my_strlen(s.s));
        else write_str(s.s, my_strlen(s.s));
    }
    result->tag = VAL_NONE; result->i = 0;
}

static void collect_iterable(Value* result, Value* v) {
    EclList* l = list_new();
    if (v->tag == VAL_LIST || v->tag == VAL_TUPLE) {
        EclList* src = (EclList*)v->ptr;
        for (int64_t i = 0; i < src->len; i++)
            list_push_raw(l, value_clone(&src->items[i]));
    } else if (v->tag == VAL_STR) {
        push_str_chars(l, v->s);
    } else if (v->tag == VAL_DICT) {
        EclDict* d = (EclDict*)v->ptr;
        for (EclDictEntry* e = d->head; e; e = e->order_next)
            list_push_raw(l, value_clone(&e->key));
    } else if (v->tag == VAL_BUFFER) {
        EclBuffer* b = (EclBuffer*)v->ptr;
        for (int64_t i = 0; i < b->size; i++) {
            Value item; item.tag = VAL_INT; item.i = b->data[i];
            list_push_raw(l, item);
        }
    } else if (v->tag == VAL_ITER || v->tag == VAL_INSTANCE) {
        Value it;
        runtime_get_iter(&it, v);
        for (;;) {
            Value item;
            if (!runtime_iter_next(&item, &it)) break;
            list_push_raw(l, value_clone(&item));
        }
    }
    result->tag = VAL_LIST; result->ptr = l;
}

static void builtin_list(Value* result, Value* v) {
    collect_iterable(result, v);
}

// round(int, -digits)：按 Python 语义四舍六入五成双，并支持溢出到 BigInt。
static void round_int_negative(Value* result, int64_t n, int64_t digits) {
    const int64_t I64_MAX = (int64_t)0x7FFFFFFFFFFFFFFFULL;
    const int64_t I64_MIN = -I64_MAX - 1;
    if (digits >= 0) {
        result->tag = VAL_INT;
        result->i = n;
        return;
    }
    if (digits == I64_MIN) {
        result->tag = VAL_INT;
        result->i = 0;
        return;
    }
    int64_t d = -digits;
    if (d >= 20) {
        // 最大 int64 不足 5 * 10^19，舍入结果必为 0
        result->tag = VAL_INT;
        result->i = 0;
        return;
    }
    if (d == 19) {
        const int64_t half = 5000000000000000000LL;
        if (n > half || n < -half) {
            runtime_bigint_from_dec(
                result, n < 0 ? "-10000000000000000000"
                              : "10000000000000000000");
        } else {
            result->tag = VAL_INT;
            result->i = 0;
        }
        return;
    }

    int64_t factor = 1;
    for (int64_t i = 0; i < d; i++) factor *= 10;
    // 用 floor 商和 [0, factor) 余数做最近偶数舍入
    int64_t q = n / factor;
    int64_t r = n % factor;
    if (r < 0) {
        q -= 1;
        r += factor;
    }
    int64_t half = factor / 2;
    int64_t rounded;
    if (r > half) {
        rounded = q + 1;
    } else if (r < half) {
        rounded = q;
    } else {
        rounded = (q % 2 == 0) ? q : q + 1;
    }

    int overflow = 0;
    int64_t res = 0;
    if (rounded > 0 && rounded > I64_MAX / factor) {
        overflow = 1;
    } else if (rounded < 0 && rounded < I64_MIN / factor) {
        overflow = 1;
    } else {
        res = rounded * factor;
    }
    if (!overflow) {
        result->tag = VAL_INT;
        result->i = res;
        return;
    }

    EclBigInt* a = make_big_i64(rounded);
    EclBigInt* b = make_big_i64(factor);
    EclBigInt* out = (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
    bi_init(out);
    bi_mul(out, a, b);
    no_crt_free(a->limbs);
    no_crt_free(a);
    no_crt_free(b->limbs);
    no_crt_free(b);
    result->tag = VAL_BIGINT;
    result->ptr = out;
}

// round(BigInt, -digits)：按十进制数字串做最近偶数舍入。
static void round_bigint_negative(Value* result, Value* src, int64_t digits) {
    if (digits >= 0) {
        *result = *src;
        return;
    }
    const int64_t I64_MIN = -((int64_t)0x7FFFFFFFFFFFFFFFULL) - 1;
    if (digits == I64_MIN) {
        result->tag = VAL_INT;
        result->i = 0;
        return;
    }
    int64_t d = -digits;
    char* s = bi_to_dec((EclBigInt*)src->ptr);
    int neg = (s[0] == '-');
    const char* p = s + (neg ? 1 : 0);
    int64_t len = (int64_t)my_strlen(p);
    if (len == 1 && p[0] == '0') {
        result->tag = VAL_INT;
        result->i = 0;
        return;
    }
    if (d > len) {
        result->tag = VAL_INT;
        result->i = 0;
        return;
    }
    int64_t prefix_len = len - d;
    int round_up = 0;
    char first = p[prefix_len];
    if (first > '5') {
        round_up = 1;
    } else if (first == '5') {
        int rest_nonzero = 0;
        for (int64_t i = 1; i < d; i++) {
            if (p[prefix_len + i] != '0') {
                rest_nonzero = 1;
                break;
            }
        }
        if (rest_nonzero) {
            round_up = 1;
        } else if (prefix_len > 0) {
            char last = p[prefix_len - 1];
            if (((last - '0') & 1) != 0) round_up = 1;
        }
    }

    if (prefix_len == 0) {
        if (!round_up) {
            result->tag = VAL_INT;
            result->i = 0;
            return;
        }
        int64_t out_len = (neg ? 1 : 0) + 1 + d;
        char* buf = (char*)no_crt_alloc((size_t)out_len + 1);
        size_t pos = 0;
        if (neg) buf[pos++] = '-';
        buf[pos++] = '1';
        for (int64_t i = 0; i < d; i++) buf[pos++] = '0';
        buf[pos] = '\0';
        runtime_bigint_from_dec(result, buf);
        no_crt_free(buf);
        return;
    }

    char* pref = (char*)no_crt_alloc((size_t)prefix_len + 2);
    memcpy(pref, p, (size_t)prefix_len);
    pref[prefix_len] = '\0';
    int64_t plen = prefix_len;
    if (round_up) {
        int64_t i = plen - 1;
        while (i >= 0 && pref[i] == '9') {
            pref[i] = '0';
            i--;
        }
        if (i >= 0) {
            pref[i] = (char)(pref[i] + 1);
        } else {
            for (int64_t j = plen; j >= 0; j--) pref[j + 1] = pref[j];
            pref[0] = '1';
            plen += 1;
        }
    }
    int64_t out_len = (neg ? 1 : 0) + plen + d;
    char* buf = (char*)no_crt_alloc((size_t)out_len + 1);
    size_t pos = 0;
    if (neg) buf[pos++] = '-';
    memcpy(buf + pos, pref, (size_t)plen);
    pos += (size_t)plen;
    for (int64_t i = 0; i < d; i++) buf[pos++] = '0';
    buf[pos] = '\0';
    runtime_bigint_from_dec(result, buf);
    no_crt_free(pref);
    no_crt_free(buf);
}

void runtime_builtin_call(Value* result, const char* name, Value** args,
                          int64_t argc) {
    result->tag = VAL_NONE; result->i = 0;
    if (my_strcmp(name, "input") == 0) {
        if (argc >= 1 && args[0]->tag == VAL_STR) {
            write_str(args[0]->s, my_strlen(args[0]->s));
        }
        char* buf = (char*)no_crt_alloc(4096);
        int n = 0;
        int eof = 0;
        HANDLE h = GetStdHandle(STD_INPUT_HANDLE);
        while (n < 4095) {
            char ch = 0; DWORD got = 0;
            if (!ReadFile(h, &ch, 1, &got, 0) || got == 0) { eof = 1; break; }
            if (ch == '\n') break;
            if (ch == '\r') continue;
            buf[n++] = ch;
        }
        if (eof && n == 0) {
            // 输入结束：返回 none（空行仍然是空字符串 ""），方便判断 EOF
            result->tag = VAL_NONE;
            result->i = 0;
            return;
        }
        buf[n] = 0;
        result->tag = VAL_STR;
        result->s = my_strdup(buf);
        return;
    }
    if (my_strcmp(name, "write") == 0) { builtin_write(result, args, (int)argc, 0); return; }
    if (my_strcmp(name, "eprint") == 0) {
        // 和解释器的 eprint 一致：写完补一个换行（write 才是不换行的）
        builtin_write(result, args, (int)argc, 1);
        write_str_err("\n", 1);
        return;
    }
    if (my_strcmp(name, "double") == 0) {
        if (argc) {
            runtime_float(result, args[0]);
            result->tag = VAL_DOUBLE;
        }
        return;
    }
    if (my_strcmp(name, "i64") == 0) {
        if (argc) runtime_to_i64(result, args[0]);
        return;
    }
    if (my_strcmp(name, "i32") == 0) {
        if (argc) runtime_to_i32(result, args[0]);
        return;
    }
    if (my_strcmp(name, "bi") == 0) {
        if (argc) runtime_to_bi(result, args[0]);
        return;
    }
    if (my_strcmp(name, "list") == 0) {
        if (argc) builtin_list(result, args[0]); else { result->tag = VAL_LIST; result->ptr = list_new(); }
        return;
    }
    if (my_strcmp(name, "tuple") == 0) {
        if (argc) {
            Value l; builtin_list(&l, args[0]);
            runtime_to_tuple(result, &l);
            
        } else {
            result->tag = VAL_TUPLE; result->ptr = list_new();
        }
        return;
    }
    if (my_strcmp(name, "dict") == 0) {
        if (!argc) { result->tag = VAL_DICT; result->ptr = dict_new(); return; }
        Value* v = args[0];
        if (v->tag == VAL_DICT) {
            EclDict* d = dict_new();
            EclDict* src = (EclDict*)v->ptr;
            for (EclDictEntry* e = src->head; e; e = e->order_next)
                dict_put_raw(d, e->key, e->val);
            result->tag = VAL_DICT; result->ptr = d; return;
        }
        if (v->tag == VAL_LIST || v->tag == VAL_TUPLE) {
            EclDict* d = dict_new();
            EclList* l = (EclList*)v->ptr;
            for (int64_t i = 0; i < l->len; i++) {
                Value pair = l->items[i];
                if (pair.tag != VAL_LIST && pair.tag != VAL_TUPLE) continue;
                EclList* pl = (EclList*)pair.ptr;
                if (pl->len >= 2) dict_put_raw(d, pl->items[0], pl->items[1]);
            }
            result->tag = VAL_DICT; result->ptr = d; return;
        }
        runtime_raise_error("TypeError: cannot convert to dict"); return;
    }
    if (my_strcmp(name, "slice") == 0 && argc >= 3) {
        // str 切片按 UTF-8 码点，返回 str（与解释器一致）
        if (args[0]->tag == VAL_STR) {
            int64_t n = utf8_len(args[0]->s);
            int64_t start = args[1]->tag == VAL_INT ? args[1]->i : 0;
            int64_t end = args[2]->tag == VAL_INT ? args[2]->i : n;
            if (start < 0) start += n;
            if (end < 0) end += n;
            if (start < 0) start = 0;
            if (end > n) end = n;
            if (end < start) end = start;
            const char* p0 = utf8_at(args[0]->s, start);
            const char* p1 = utf8_at(args[0]->s, end);
            int64_t bytes = (p0 && p1) ? (int64_t)(p1 - p0) : 0;
            result->tag = VAL_STR;
            result->s = utf8_substr(p0 ? p0 : "", (int)bytes);
            return;
        }
        builtin_list(result, args[0]);
        EclList* l = (EclList*)result->ptr;
        int64_t start = args[1]->tag == VAL_INT ? args[1]->i : 0;
        int64_t end = args[2]->tag == VAL_INT ? args[2]->i : l->len;
        if (start < 0) start += l->len;
        if (end < 0) end += l->len;
        if (start < 0) start = 0;
        if (end > l->len) end = l->len;
        EclList* out = list_new();
        for (int64_t i = start; i < end; i++)
            list_push_raw(out, value_clone(&l->items[i]));
        result->tag = VAL_LIST; result->ptr = out;
        return;
    }
    if (my_strcmp(name, "abs") == 0 && argc >= 1) {
        if (args[0]->tag == VAL_INT) { result->tag = VAL_INT; result->i = args[0]->i < 0 ? -args[0]->i : args[0]->i; }
        else if (args[0]->tag == VAL_FLOAT) { result->tag = VAL_FLOAT; result->f = args[0]->f < 0 ? -args[0]->f : args[0]->f; }
        return;
    }
    if (my_strcmp(name, "max") == 0 || my_strcmp(name, "min") == 0) {
        int want_max = my_strcmp(name, "max") == 0;
        Value** list = args; int64_t n = argc;
        EclList* l = 0;
        Value collected;
        if (argc == 1 && (args[0]->tag == VAL_LIST || args[0]->tag == VAL_TUPLE)) {
            l = (EclList*)args[0]->ptr; n = l->len;
        } else if (argc == 1 && (args[0]->tag == VAL_ITER ||
                                 args[0]->tag == VAL_INSTANCE ||
                                 args[0]->tag == VAL_BUFFER)) {
            collect_iterable(&collected, args[0]);
            l = (EclList*)collected.ptr; n = l->len;
        }
        if (n <= 0) return;
        Value best = l ? l->items[0] : *args[0];
        for (int64_t i = 1; i < n; i++) {
            Value cur = l ? l->items[i] : *args[i];
            Value cmp; runtime_lt(&cmp, &cur, &best);
            int take = want_max ? (cmp.i == 0) : (cmp.i != 0);
            if (take) best = cur;
        }
        *result = best; 
        return;
    }
    if (my_strcmp(name, "sum") == 0 && argc >= 1) {
        Value total; total.tag = VAL_INT; total.i = 0;
        if (args[0]->tag == VAL_LIST || args[0]->tag == VAL_TUPLE) {
            EclList* l = (EclList*)args[0]->ptr;
            for (int64_t i = 0; i < l->len; i++) runtime_add(&total, &total, &l->items[i]);
        } else if (args[0]->tag == VAL_INSTANCE || args[0]->tag == VAL_ITER ||
                   args[0]->tag == VAL_BUFFER) {
            Value collected;
            collect_iterable(&collected, args[0]);
            EclList* l = (EclList*)collected.ptr;
            for (int64_t i = 0; i < l->len; i++) runtime_add(&total, &total, &l->items[i]);
        }
        *result = total; 
        return;
    }
    if (my_strcmp(name, "pow") == 0 && argc >= 2) { runtime_pow(result, args[0], args[1]); return; }
    if (my_strcmp(name, "sqrt") == 0 && argc >= 1) {
        if (args[0]->tag == VAL_INT || args[0]->tag == VAL_FLOAT) {
            double x = args[0]->tag == VAL_INT ? (double)args[0]->i : args[0]->f;
            result->tag = VAL_FLOAT; result->f = my_sqrt(x);
        }
        return;
    }
    if (my_strcmp(name, "floor") == 0 && argc >= 1) {
        if (args[0]->tag == VAL_FLOAT) { result->tag = VAL_INT; result->i = (int64_t)args[0]->f; }
        else if (args[0]->tag == VAL_INT) { *result = *args[0];  }
        return;
    }
    if (my_strcmp(name, "ceil") == 0 && argc >= 1) {
        if (args[0]->tag == VAL_FLOAT) {
            double f = args[0]->f;
            int64_t i = (int64_t)f;
            if ((double)i < f) i++;
            result->tag = VAL_INT; result->i = i;
        } else if (args[0]->tag == VAL_INT) { *result = *args[0];  }
        return;
    }
    if (my_strcmp(name, "round") == 0 && argc >= 1) {
        if (args[0]->tag == VAL_FLOAT || args[0]->tag == VAL_DOUBLE) {
            double f = args[0]->f;
            int has_digits = 0;
            int64_t digits = 0;
            if (argc >= 2 && (args[1]->tag == VAL_INT ||
                              args[1]->tag == VAL_I64 ||
                              args[1]->tag == VAL_I32 ||
                              args[1]->tag == VAL_BOOL)) {
                has_digits = 1;
                digits = args[1]->i;
            }

            if (digits <= 0) {
                /* 对整数部分做四舍六入五成双（digits=0 或负数） */
                double x = f;
                for (int64_t i = 0; i < -digits; i++) x /= 10.0;

                /* floor（无 CRT，复用 floordiv 的写法） */
                int64_t fl = (int64_t)x;
                if ((double)fl > x) fl--;

                double diff = x - (double)fl;
                int64_t r;
                if (diff > 0.5) {
                    r = fl + 1;
                } else if (diff < 0.5) {
                    r = fl;
                } else {
                    /* 恰好 .5：取偶数 */
                    r = (fl % 2 == 0) ? fl : fl + 1;
                }
                /* 补回被 10^-digits 放缩的部分 */
                for (int64_t i = 0; i < -digits; i++) r *= 10;

                if (has_digits) {
                    result->tag = VAL_FLOAT;
                    result->f = (double)r;
                } else {
                    result->tag = VAL_INT;
                    result->i = r;
                }
            } else {
                /* 正位数：先放大，舍入，再缩回 */
                double scale = 1.0;
                for (int64_t i = 0; i < digits; i++) scale *= 10.0;
                double x = f * scale;

                int64_t fl = (int64_t)x;
                if ((double)fl > x) fl--;

                double diff = x - (double)fl;
                int64_t r;
                if (diff > 0.5) {
                    r = fl + 1;
                } else if (diff < 0.5) {
                    r = fl;
                } else {
                    r = (fl % 2 == 0) ? fl : fl + 1;
                }

                result->tag = VAL_FLOAT;
                result->f = (double)r / scale;
            }
        } else if (args[0]->tag == VAL_INT ||
                   args[0]->tag == VAL_I64 ||
                   args[0]->tag == VAL_I32 ||
                   args[0]->tag == VAL_BOOL) {
            int64_t digits = 0;
            int has_digits = 0;
            if (argc >= 2 && (args[1]->tag == VAL_INT ||
                              args[1]->tag == VAL_I64 ||
                              args[1]->tag == VAL_I32 ||
                              args[1]->tag == VAL_BOOL)) {
                has_digits = 1;
                digits = args[1]->i;
            }
            if (has_digits && digits < 0) {
                round_int_negative(result, args[0]->i, digits);
            } else {
                /* 整数且无位数或 digits >= 0：原样返回（Python round(int)） */
                *result = *args[0];
            }
        } else if (args[0]->tag == VAL_BIGINT) {
            if (argc >= 2 && (args[1]->tag == VAL_INT ||
                              args[1]->tag == VAL_I64 ||
                              args[1]->tag == VAL_I32 ||
                              args[1]->tag == VAL_BOOL)) {
                round_bigint_negative(result, args[0], args[1]->i);
            } else {
                *result = *args[0];
            }
        }
        return;
    }
    if (my_strcmp(name, "random") == 0) {
        static uint64_t seed = 88172645463325252ull;
        seed ^= seed << 13; seed ^= seed >> 7; seed ^= seed << 17;
        if (argc >= 1 && args[0]->tag == VAL_INT && args[0]->i > 0) {
            result->tag = VAL_INT; result->i = (int64_t)(seed % (uint64_t)args[0]->i);
        } else {
            result->tag = VAL_FLOAT;
            result->f = (double)(seed >> 11) / 9007199254740992.0;
        }
        return;
    }
    if (my_strcmp(name, "new_buffer") == 0 && argc >= 1) {
        runtime_new_buffer(result, args[0]);
        return;
    }
    if (my_strcmp(name, "str_from_ptr") == 0) {
        if (argc < 1) {
            result->tag = VAL_STR;
            result->s = my_strdup("");
            return;
        }
        Value* pv = deref_ptr(args[0]);
        if (pv->tag != VAL_INT && pv->tag != VAL_I64 &&
            pv->tag != VAL_I32 && pv->tag != VAL_BOOL) {
            runtime_raise_error("TypeError: str_from_ptr address must be an integer");
            return;
        }
        int64_t addr = pv->i;
        int64_t len = -1;
        if (argc >= 2) {
            Value* lv = deref_ptr(args[1]);
            if (lv->tag != VAL_INT && lv->tag != VAL_I64 &&
                lv->tag != VAL_I32 && lv->tag != VAL_BOOL) {
                runtime_raise_error("TypeError: str_from_ptr length must be an integer");
                return;
            }
            len = lv->i;
            if (len < 0) len = -1;
        }
        if (addr == 0) {
            if (len == 0) {
                result->tag = VAL_STR;
                result->s = my_strdup("");
                return;
            }
            runtime_raise_error("ValueError: str_from_ptr address is null");
            return;
        }
        const char* p = (const char*)(uintptr_t)addr;
        if (len == 0) {
            result->tag = VAL_STR;
            result->s = my_strdup("");
            return;
        }
        if (len < 0) {
            result->tag = VAL_STR;
            result->s = my_strdup(p ? p : "");
            return;
        }
        char* buf = (char*)no_crt_alloc((size_t)len + 1);
        if (!buf) {
            runtime_raise_error("RuntimeError: memory allocation failed");
            return;
        }
        memcpy(buf, p, (size_t)len);
        buf[len] = 0;
        result->tag = VAL_STR;
        result->s = buf;
        return;
    }
    if (my_strcmp(name, "sizeof") == 0 && argc >= 1) {
        result->tag = VAL_INT;
        if (args[0]->tag == VAL_BUFFER)
            result->i = ((EclBuffer*)args[0]->ptr)->size;
        else
            runtime_len(result, args[0]);
        return;
    }
    if (my_strcmp(name, "clone") == 0 && argc >= 1) {
        *result = copy_value(*args[0]);
        return;
    }
    if (my_strcmp(name, "id") == 0 && argc >= 1) {
        result->tag = VAL_INT;
        if (args[0]->tag == VAL_INT) result->i = args[0]->i;
        else result->i = (int64_t)(uintptr_t)args[0]->ptr;
        return;
    }
    if (my_strcmp(name, "hash") == 0 && argc >= 1) {
        result->tag = VAL_INT; result->i = (int64_t)value_hash(*args[0]);
        return;
    }
    if (my_strcmp(name, "exit") == 0) {
        int64_t code = (argc >= 1 && args[0]->tag == VAL_INT) ? args[0]->i : 0;
        runtime_shutdown();
        ExitProcess((DWORD)code);
    }
    if (my_strcmp(name, "code") == 0) {
        runtime_raise_error("NotImplementedError: dynamic code() is not supported in AOT mode");
        return;
    }
    runtime_raise_error("RuntimeError: unknown builtin function");
}

// ============================================================
// 函数 / 类
// ============================================================
typedef struct EclFunction {
    char* name;
    void* code;
    int param_count;
    Value* defaults;
    EclSig* sig;
    struct EclFunction* next;
    EclDict* captures;    // ★ 闭包捕获快照（NULL = 无捕获）
} EclFunction;

void runtime_new_function(Value* result, const char* name, void* code, EclSig* sig) {
    EclFunction* fn = (EclFunction*)no_crt_alloc(sizeof(EclFunction));
    fn->name = my_strdup(name);
    fn->code = code;
    fn->param_count = sig ? (int)sig->count : 0;
    fn->defaults = 0;
    fn->sig = sig;
    fn->next = 0;
    fn->captures = 0;    // ★
    result->tag = VAL_FUNCTION;
    result->ptr = fn;
}

// ============================================================
// 闭包捕获（快照式）
//
// 语义：执行 func 定义指令时（gen_cap_dict），把该函数体内引用的
// __cap_ 全局槽的当前值打包进一个 dict，绑到函数对象上。
// 每次调用该函数实例时压入捕获栈，函数体内的 __cap_ 读写沿栈查找，
// 找不到回退普通全局槽（保持无捕获时的行为不变）。
// ============================================================

// 绑定捕获字典到函数对象（asm: runtime_new_function 之后调用）
void runtime_func_captures(Value* fnval, Value* dict) {
    if (!fnval || fnval->tag != VAL_FUNCTION || !dict) return;
    if (dict->tag != VAL_DICT) return;
    EclFunction* fn = (EclFunction*)fnval->ptr;
    fn->captures = (EclDict*)dict->ptr;
}

#define CAP_STACK_MAX 256
static EclDict* g_cap_stack[CAP_STACK_MAX];
static int g_cap_top = 0;

void runtime_cap_push(Value* dict) {
    if (dict && dict->tag == VAL_DICT && g_cap_top < CAP_STACK_MAX) {
        g_cap_stack[g_cap_top++] = (EclDict*)dict->ptr;
        return;
    }
    // 压入 NULL 占位，保证 push/pop 严格配对
    if (g_cap_top < CAP_STACK_MAX) g_cap_stack[g_cap_top++] = 0;
}

void runtime_cap_push_value(EclDict* d) {
    if (g_cap_top < CAP_STACK_MAX) g_cap_stack[g_cap_top++] = d;
}


void runtime_cap_pop(void) {
    if (g_cap_top > 0) g_cap_top--;
}

// 构造查找用的字符串 key（复用全局槽名字符串，生命周期覆盖整个程序）
static Value cap_key(const char* name) {
    Value key;
    key.tag = VAL_STR;
    key.i = 0;
    key.s = (char*)name;
    return key;
}

// 读捕获变量：沿捕获栈从顶向下找第一个含该名字的 dict；
// 没找到回退普通全局槽。out = 槽指针（调用方直接读 *out 两个 qword）
Value* runtime_cap_get(const char* name) {
    Value key = cap_key(name);
    for (int i = g_cap_top - 1; i >= 0; i--) {
        if (!g_cap_stack[i]) continue;
        EclDictEntry* e = dict_find(g_cap_stack[i], key);
        if (e) return &e->val;
    }
    return get_var(name);
}

// 写捕获变量：沿捕获栈从顶向下找第一个【已含该名字】的 dict，原地覆盖；
// 栈上没有任何 dict 含该名字 → 写普通全局槽
void runtime_cap_set(const char* name, Value* v) {
    Value key = cap_key(name);
    for (int i = g_cap_top - 1; i >= 0; i--) {
        if (!g_cap_stack[i]) continue;
        if (dict_find(g_cap_stack[i], key)) {
            dict_put_raw(g_cap_stack[i], key, *v);
            return;
        }
    }
    Value* slot = get_var_slot(name);
    *slot = *v;
}


void runtime_define_function(Value* fn, const char* name) {
    Value* slot = get_var(name);
    if (slot->tag == VAL_FUNCTION) {
        EclFunction* nf = (EclFunction*)fn->ptr;
        nf->next = (EclFunction*)slot->ptr;
    }
    *slot = *fn;
    
}

void runtime_func_set_defaults(Value* fn_val, Value* defaults) {
    if (fn_val->tag != VAL_FUNCTION) return;
    EclFunction* fn = (EclFunction*)fn_val->ptr;
    if (fn->param_count <= 0) return;
    fn->defaults = (Value*)no_crt_alloc(fn->param_count * sizeof(Value));
    for (int i = 0; i < fn->param_count; i++) {
        fn->defaults[i] = defaults[i];
        
    }
}

static int kw_lookup(Value* kwd, const char* name, Value* out) {
    if (!kwd || kwd->tag != VAL_DICT) return 0;
    Value key; key.tag = VAL_STR; key.s = (char*)name;
    EclDictEntry* e = dict_find((EclDict*)kwd->ptr, key);
    if (!e) return 0;
    *out = e->val;
    return 1;
}

static int value_is_type(Value* v, const char* t) {
    if (!t || !t[0] || my_strcmp(t, "any") == 0) return 1;
    if (my_strcmp(t, "int") == 0) return v->tag == VAL_INT;
    if (my_strcmp(t, "i64") == 0) return v->tag == VAL_I64 || v->tag == VAL_INT;
    if (my_strcmp(t, "i32") == 0) return v->tag == VAL_I32;
    if (my_strcmp(t, "bi") == 0) return v->tag == VAL_BIGINT;
    if (my_strcmp(t, "bool") == 0) return v->tag == VAL_BOOL;
    if (my_strcmp(t, "float") == 0) return v->tag == VAL_FLOAT || v->tag == VAL_INT;
    if (my_strcmp(t, "double") == 0) return v->tag == VAL_DOUBLE || v->tag == VAL_INT;
    if (my_strcmp(t, "str") == 0 || my_strcmp(t, "cstr") == 0)
        return v->tag == VAL_STR;
    if (my_strcmp(t, "list") == 0) return v->tag == VAL_LIST;
    if (my_strcmp(t, "tuple") == 0) return v->tag == VAL_TUPLE;
    if (my_strcmp(t, "dict") == 0) return v->tag == VAL_DICT;
    if (my_strcmp(t, "function") == 0)
        return v->tag == VAL_FUNCTION || v->tag == VAL_BOUND;
    if (my_strcmp(t, "none") == 0) return v->tag == VAL_NONE;
    if (my_strcmp(t, "null") == 0) return v->tag == VAL_NULL;
    if (my_strcmp(t, "unknown") == 0) return v->tag == VAL_UNKNOWN;
    if (my_strcmp(t, "ptr") == 0) return v->tag == VAL_INT;
    if (my_strcmp(t, "code") == 0) return v->tag == VAL_CODE;
    if (my_strcmp(t, "buffer") == 0) return v->tag == VAL_BUFFER;
    if (my_strcmp(t, "wstr") == 0) return v->tag == VAL_WSTR;
    if (my_strcmp(t, "iterator") == 0) return v->tag == VAL_ITER;
    if (my_strcmp(t, "generator") == 0) {
        if (v->tag == VAL_INSTANCE)
            return find_method(((EclInstance*)v->ptr)->cls,
                               "__generator__") != 0;
        return 0;
    }
    if (v->tag == VAL_INSTANCE)
        return my_strcmp(((EclInstance*)v->ptr)->cls->name, t) == 0;
    if (v->tag == VAL_STRUCT)
        return my_strcmp(((EclStruct*)v->ptr)->type_name, t) == 0;
    return 0;
}

// 用于重载选择：区分「类型精确匹配」与「数值隐式转换」。
static int value_is_exact_type(Value* v, const char* t) {
    if (!t || !t[0] || my_strcmp(t, "any") == 0) return 1;
    if (my_strcmp(t, "int") == 0) return v->tag == VAL_INT;
    if (my_strcmp(t, "i64") == 0) return v->tag == VAL_I64;
    if (my_strcmp(t, "i32") == 0) return v->tag == VAL_I32;
    if (my_strcmp(t, "bi") == 0) return v->tag == VAL_BIGINT;
    if (my_strcmp(t, "bool") == 0) return v->tag == VAL_BOOL;
    if (my_strcmp(t, "float") == 0) return v->tag == VAL_FLOAT;
    if (my_strcmp(t, "double") == 0) return v->tag == VAL_DOUBLE;
    if (my_strcmp(t, "str") == 0 || my_strcmp(t, "cstr") == 0)
        return v->tag == VAL_STR;
    if (my_strcmp(t, "list") == 0) return v->tag == VAL_LIST;
    if (my_strcmp(t, "tuple") == 0) return v->tag == VAL_TUPLE;
    if (my_strcmp(t, "dict") == 0) return v->tag == VAL_DICT;
    if (my_strcmp(t, "function") == 0)
        return v->tag == VAL_FUNCTION || v->tag == VAL_BOUND;
    if (v->tag == VAL_INSTANCE)
        return my_strcmp(((EclInstance*)v->ptr)->cls->name, t) == 0;
    if (v->tag == VAL_STRUCT)
        return my_strcmp(((EclStruct*)v->ptr)->type_name, t) == 0;
    return value_is_type(v, t);
}

static void call_bound(Value* out, void* code, EclSig* sig, Value* defaults,
                       EclInstance* self, Value** args, int argc, Value* kwd) {
    if (!sig) {
        Value self_val; self_val.tag = VAL_INSTANCE; self_val.ptr = self;
        Value* a[34];
        int n = 0;
        if (self) a[n++] = &self_val;
        for (int i = 0; i < argc && n < 34; i++) a[n++] = args[i];
        
        ((EclFuncPtr)code)(out, a, n);
        return;
    }
    int64_t count = sig->count;
    if (count > 32) count = 32;
    Value* vals[32];
    Value owned[64];
    int owned_n = 0;
    int pos = 0;
    int varidx = (int)sig->varargs_index;
    int kwidx = (int)sig->kwargs_index;
    Value self_val; self_val.tag = VAL_INSTANCE; self_val.ptr = self;

    for (int i = 0; i < count; i++) {
        const char* name = sig->names[i];
        if (i == varidx) {
            EclList* l = list_new();
            for (; pos < argc; pos++) list_push_raw(l, *args[pos]);
            Value* sv = &owned[owned_n++];
            sv->tag = VAL_LIST; sv->ptr = l;
            vals[i] = sv;
            continue;
        }
        if (i == kwidx) {
            EclDict* d = dict_new();
            if (kwd && kwd->tag == VAL_DICT) {
                EclDict* src = (EclDict*)kwd->ptr;
                for (EclDictEntry* e = src->head; e; e = e->order_next) {
                    int is_param = 0;
                    for (int j = 0; j < count; j++) {
                        if (e->key.tag == VAL_STR && sig->names[j] &&
                            my_strcmp(e->key.s, sig->names[j]) == 0) {
                            is_param = 1; break;
                        }
                    }
                    if (!is_param) dict_put_raw(d, e->key, e->val);
                }
            }
            Value* sv = &owned[owned_n++];
            sv->tag = VAL_DICT; sv->ptr = d;
            vals[i] = sv;
            continue;
        }
        if (i == 0 && self) {
            vals[i] = &self_val;
            continue;
        }
        Value* chosen = 0;
        int takes_positional = (varidx < 0) || (i < varidx);
        if (takes_positional && pos < argc) {
            chosen = args[pos++];
        } else {
            Value tmp;
            if (kw_lookup(kwd, name, &tmp)) chosen = &tmp;
            else if (defaults && defaults[i].tag != -1) chosen = &defaults[i];
        }
        if (!chosen) {
            runtime_raise_error("TypeError: missing argument in function call");
            vals[i] = &owned[owned_n++];
            vals[i]->tag = VAL_NONE;
            continue;
        }
        Value* conv = &owned[owned_n++];
        const char* t = sig->types ? sig->types[i] : 0;
        if (t && t[0] && my_strcmp(t, "any") != 0) {
            runtime_convert(conv, chosen, t);
        } else {
            *conv = *chosen;
            
        }
        vals[i] = conv;
    }
    if (pos < argc && varidx < 0) {
        runtime_raise_error("TypeError: too many arguments in function call");
    }
    
    ((EclFuncPtr)code)(out, vals, (int)count);
}

static int sig_min_args(EclSig* sig, Value* defaults) {
    if (!sig) return 0;
    int varidx = (int)sig->varargs_index;
    int kwidx = (int)sig->kwargs_index;
    int required = 0;
    for (int i = 0; i < sig->count; i++) {
        if (i == varidx || i == kwidx) continue;
        if (varidx >= 0 && i > varidx) continue;
        if (!(defaults && defaults[i].tag != -1)) required++;
    }
    return required;
}

static int sig_max_args(EclSig* sig) {
    if (!sig) return 32;
    if (sig->varargs_index >= 0) return 32;
    int maxargs = 0;
    for (int i = 0; i < sig->count; i++) {
        if (i == sig->kwargs_index || i == sig->varargs_index) continue;
        maxargs++;
    }
    return maxargs;
}


static EclFunction* choose_overload(EclFunction* fn, Value** args, int argc) {
    EclFunction* best = 0;
    int best_score = 0x7fffffff;
    for (EclFunction* p = fn; p; p = p->next) {
        if (!p->sig) { if (!best) best = p; continue; }
        int minargs = sig_min_args(p->sig, p->defaults);
        int maxargs = sig_max_args(p->sig);
        if (argc < minargs || argc > maxargs) continue;
        int score = 0, used_defaults = 0, ok = 1;
        for (int i = 0; i < p->sig->count; i++) {
            if (i == p->sig->varargs_index || i == p->sig->kwargs_index) continue;
            // 这个参数是否由实参提供
            int provided;
            if (p->sig->varargs_index >= 0 && i > p->sig->varargs_index) provided = 1;
            else provided = (i < argc);
            if (!provided) used_defaults++;
            const char* t = p->sig->types ? p->sig->types[i] : 0;
            if (t && t[0] && provided && i < argc) {
                int expect_numeric =
                    my_strcmp(t, "int") == 0 || my_strcmp(t, "i64") == 0 ||
                    my_strcmp(t, "i32") == 0 || my_strcmp(t, "float") == 0 ||
                    my_strcmp(t, "double") == 0;
                int actual_numeric =
                    args[i]->tag == VAL_INT || args[i]->tag == VAL_I64 ||
                    args[i]->tag == VAL_I32 || args[i]->tag == VAL_FLOAT ||
                    args[i]->tag == VAL_DOUBLE || args[i]->tag == VAL_BOOL;
                if (value_is_exact_type(args[i], t)) {
                    // 精确匹配：不罚分（score 越低越优先）
                } else if (expect_numeric && actual_numeric) {
                    // 数值隐式转换（如 int -> float）罚 1 分
                    score += 1;
                } else if (value_is_type(args[i], t)) {
                    // 其它兼容匹配
                } else {
                    ok = 0;
                }
            }
        }
        if (!ok) continue;
        score += used_defaults * 10;   // 用默认值重罚，精确匹配优先
        if (score < best_score) { best = p; best_score = score; }
    }
    return best ? best : fn;
}

static void invoke_method(Value* out, EclMethod* m, EclInstance* self,
                          Value** args, int argc, Value* kwd) {
    int pushed = 0;
    if (m->captures) { runtime_cap_push_value(m->captures); pushed = 1; }
    call_bound(out, m->code, m->sig, m->defaults, self, args, argc, kwd);
    if (pushed) runtime_cap_pop();
}

static void builtin_list_append(Value* result, Value** args, int argc) {
    if (argc >= 2 && args[0]->tag == VAL_LIST) {
        list_push_raw((EclList*)args[0]->ptr, value_clone(args[1]));
    }
    result->tag = VAL_NONE; result->i = 0;
}

static void run_class_bodies(EclClass* cls, EclInstance* inst, int depth) {
    if (!cls || depth > 16) return;
    for (int i = 0; i < cls->base_count; i++)
        run_class_bodies(cls->bases[i], inst, depth + 1);
    for (EclMethod* m = cls->methods; m; m = m->next) {
        if (my_strcmp(m->name, "__class_body__") == 0) {
            Value r;
            invoke_method(&r, m, inst, 0, 0, 0);
            
        }
    }
}

static void dispatch_call(Value* result, Value* f, Value** args, int argc,
                          Value* kwd) {
    if (f->tag == VAL_EXCLASS) {
        EclExc* e = (EclExc*)no_crt_alloc(sizeof(EclExc));
        e->type = f->s;
        if (argc >= 1 && args[0]->tag == VAL_STR) e->msg = args[0]->s;
        else e->msg = my_strdup("");
        result->tag = VAL_EXC;
        result->ptr = e;
        return;
    }
    if (f->tag == VAL_CLASS) {
        EclClass* cls = (EclClass*)f->ptr;
        EclInstance* inst = (EclInstance*)no_crt_alloc(sizeof(EclInstance));
        inst->cls = cls; inst->attrs = 0;
        result->tag = VAL_INSTANCE; result->ptr = inst;
        run_class_bodies(cls, inst, 0);
        EclMethod* init = find_method(cls, "__init__");
        if (init) {
            Value init_result;
            invoke_method(&init_result, init, inst, args, argc, kwd);
            
        }
        return;
    }
    if (f->tag == VAL_BOUND) {
        EclBoundMethod* bm = (EclBoundMethod*)f->ptr;
        if (bm->builtin) {
            Value* all_args[33]; all_args[0] = &bm->self_val;
            for (int i = 0; i < argc && i < 32; i++) all_args[i + 1] = args[i];
            int n = argc + 1; if (n > 33) n = 33;
            ((EclFuncPtr)bm->builtin)(result, all_args, n);
            return;
        }
        invoke_method(result, bm->m, bm->self, args, argc, kwd);
        return;
    }
    if (f->tag == VAL_FUNCTION) {
        EclFunction* fn = choose_overload((EclFunction*)f->ptr, args, argc);
        int pushed = 0;
        if (fn->captures) {
            runtime_cap_push_value(fn->captures);   // 见下方说明
            pushed = 1;
        }
        call_bound(result, fn->code, fn->sig, fn->defaults, 0, args, argc, kwd);
        if (pushed) runtime_cap_pop();
        return;
    }

    // 和解释器一致：调用非可调用对象是 TypeError，不再静默返回 none
    runtime_raise_error("TypeError: object is not callable");
    result->tag = VAL_NONE; result->i = 0;
}

void runtime_call(Value* result, Value* f, Value** args, int argc) {
    dispatch_call(result, f, args, argc, 0);
}

void runtime_call_kw(Value* result, Value* f, Value** args, int64_t* pair) {
    // pair[0] = argc, pair[1] = KeyWord dict Value*
    dispatch_call(result, f, args, (int)pair[0], (Value*)pair[1]);
}

void runtime_call_spread(Value* result, Value* f, Value* pos, Value* kwd) {
    Value* args[64];
    int argc = 0;
    if (pos->tag == VAL_LIST || pos->tag == VAL_TUPLE) {
        EclList* l = (EclList*)pos->ptr;
        argc = (int)(l->len > 64 ? 64 : l->len);
        for (int i = 0; i < argc; i++) args[i] = &l->items[i];
    } else {
        runtime_raise_error("TypeError: * unpacking requires a list or tuple");
    }
    dispatch_call(result, f, args, argc, kwd);
}

void runtime_new_class(EclClass** out, const char* name) {
    EclClass* c = (EclClass*)no_crt_alloc(sizeof(EclClass));
    c->name = my_strdup(name); c->methods = 0;
    c->bases = (EclClass**)no_crt_alloc(sizeof(EclClass*) * 64);
    c->base_count = 0;
    *out = c;
}
void runtime_class_add_method(EclClass* cls, const char* name, void* code, int64_t nparams) {
    EclMethod* m = (EclMethod*)no_crt_alloc(sizeof(EclMethod));
    m->name = my_strdup(name); m->code = code; m->nparams = (int)nparams;
    m->sig = 0; m->defaults = 0; m->next = cls->methods; cls->methods = m;
}
// defaults: 与 sig->count 等长的 Value 数组（tag == -1 表示该位置没有默认值），
// NULL 表示该方法没有默认参数。类方法注册后栈帧就失效了，所以按值拷贝一份。
// 用独立的入口（而不是加第 5 个参数）是为了不改变既有 4 参数调用约定。
void runtime_method_captures(EclClass* cls, const char* name, Value* dict) {
    if (!cls || !name || !dict || dict->tag != VAL_DICT) return;
    for (EclMethod* p = cls->methods; p; p = p->next) {
        if (my_strcmp(p->name, name) == 0) {
            p->captures = (EclDict*)dict->ptr;
            return;
        }
    }
}

void runtime_class_method_defaults(EclClass* cls, const char* name,
                                   Value* defaults) {
    if (!cls || !name || !defaults) return;
    EclMethod* m = 0;
    for (EclMethod* p = cls->methods; p; p = p->next) {
        if (my_strcmp(p->name, name) == 0) { m = p; break; }   // 最新注册的优先
    }
    if (!m || !m->sig || m->sig->count <= 0) return;
    int n = (int)m->sig->count;
    m->defaults = (Value*)no_crt_alloc(n * sizeof(Value));
    for (int i = 0; i < n; i++) {
        m->defaults[i] = defaults[i];
        
    }
}
void runtime_class_add_method_ex(EclClass* cls, const char* name, void* code, EclSig* sig) {
    EclMethod* m = (EclMethod*)no_crt_alloc(sizeof(EclMethod));
    m->name = my_strdup(name); m->code = code;
    m->nparams = sig ? (int)sig->count : 0;
    m->sig = sig; m->defaults = 0; m->next = cls->methods; cls->methods = m;
}

// ============================================================
// 属性 / 容器
// ============================================================
static Value make_str_value(const char* s) {
    Value v; v.tag = VAL_STR; v.s = my_strdup(s); return v;
}

static void str_method_upper(Value* result, Value** args, int argc) {
    if (args[0]->tag != VAL_STR) { result->tag = VAL_NONE; return; }
    int64_t n = my_strlen(args[0]->s);
    char* out = (char*)no_crt_alloc(n + 1);
    for (int64_t i = 0; i < n; i++) {
        char c = args[0]->s[i];
        out[i] = (c >= 'a' && c <= 'z') ? c - 32 : c;
    }
    out[n] = 0;
    result->tag = VAL_STR; result->s = out;
}

static void str_method_lower(Value* result, Value** args, int argc) {
    if (args[0]->tag != VAL_STR) { result->tag = VAL_NONE; return; }
    int64_t n = my_strlen(args[0]->s);
    char* out = (char*)no_crt_alloc(n + 1);
    for (int64_t i = 0; i < n; i++) {
        char c = args[0]->s[i];
        out[i] = (c >= 'A' && c <= 'Z') ? c + 32 : c;
    }
    out[n] = 0;
    result->tag = VAL_STR; result->s = out;
}

static int is_space_char(char c) {
    return c == ' ' || c == '\t' || c == '\n' || c == '\r';
}

static void str_method_strip(Value* result, Value** args, int argc) {
    if (args[0]->tag != VAL_STR) { result->tag = VAL_NONE; return; }
    const char* s = args[0]->s;
    int64_t n = my_strlen(s), a = 0, b = n;
    while (a < b && is_space_char(s[a])) a++;
    while (b > a && is_space_char(s[b - 1])) b--;
    char* out = (char*)no_crt_alloc(b - a + 1);
    for (int64_t i = a; i < b; i++) out[i - a] = s[i];
    out[b - a] = 0;
    result->tag = VAL_STR; result->s = out;
}

static void str_method_split(Value* result, Value** args, int argc) {
    if (args[0]->tag != VAL_STR) { result->tag = VAL_NONE; return; }
    const char* s = args[0]->s;
    const char* sep = " ";
    if (argc >= 2 && args[1]->tag == VAL_STR) sep = args[1]->s;
    int64_t seplen = my_strlen(sep);
    EclList* l = list_new();
    if (seplen == 0) {
        int64_t n = my_strlen(s);
        for (int64_t i = 0; i < n; i++) {
            char* part = (char*)no_crt_alloc(2);
            part[0] = s[i]; part[1] = 0;
            Value item = make_str_value(part);
            list_push_raw(l, item);
            
        }
    } else {
        int64_t start = 0, n = my_strlen(s);
        int64_t i = 0;
        while (i <= n) {
            int match = (i + seplen <= n);
            if (match) {
                for (int64_t j = 0; j < seplen; j++)
                    if (s[i + j] != sep[j]) { match = 0; break; }
            }
            if (match || i == n) {
                int64_t len = i - start;
                char* part = (char*)no_crt_alloc(len + 1);
                for (int64_t k = 0; k < len; k++) part[k] = s[start + k];
                part[len] = 0;
                Value item = make_str_value(part);
                list_push_raw(l, item);
                
                if (i == n) break;
                i += seplen;
                start = i;
            } else {
                i++;
            }
        }
    }
    result->tag = VAL_LIST; result->ptr = l;
}

static void str_method_join(Value* result, Value** args, int argc) {
    if (args[0]->tag != VAL_STR) { result->tag = VAL_NONE; return; }
    const char* sep = args[0]->s;
    if (argc < 2) { result->tag = VAL_STR; result->s = my_strdup(""); return; }
    Value* seq = args[1];
    int64_t total = 0, count = 0;
    EclList* l = (seq->tag == VAL_LIST || seq->tag == VAL_TUPLE)
                     ? (EclList*)seq->ptr : 0;
    if (!l) { result->tag = VAL_STR; result->s = my_strdup(""); return; }
    for (int64_t i = 0; i < l->len; i++) {
        total += my_strlen(value_to_cstr(&l->items[i]));
        count++;
    }
    total += (count > 0 ? count - 1 : 0) * my_strlen(sep);
    char* out = (char*)no_crt_alloc(total + 1);
    int64_t pos = 0;
    for (int64_t i = 0; i < l->len; i++) {
        if (i) {
            int64_t sl = my_strlen(sep);
            for (int64_t j = 0; j < sl; j++) out[pos++] = sep[j];
        }
        char* item = value_to_cstr(&l->items[i]);
        int64_t il = my_strlen(item);
        for (int64_t j = 0; j < il; j++) out[pos++] = item[j];
    }
    out[pos] = 0;
    result->tag = VAL_STR; result->s = out;
}

static void str_method_find(Value* result, Value** args, int argc) {
    result->tag = VAL_INT; result->i = -1;
    if (args[0]->tag != VAL_STR || argc < 2 || args[1]->tag != VAL_STR) return;
    const char* s = args[0]->s;
    const char* sub = args[1]->s;
    int64_t n = my_strlen(s), m = my_strlen(sub);
    for (int64_t i = 0; i + m <= n; i++) {
        int ok = 1;
        for (int64_t j = 0; j < m; j++)
            if (s[i + j] != sub[j]) { ok = 0; break; }
        if (ok) { result->i = i; return; }
    }
}

static void str_method_replace(Value* result, Value** args, int argc) {
    if (args[0]->tag != VAL_STR || argc < 3 ||
        args[1]->tag != VAL_STR || args[2]->tag != VAL_STR) {
        result->tag = VAL_NONE; return;
    }
    const char* s = args[0]->s;
    const char* old = args[1]->s;
    const char* rep = args[2]->s;
    int64_t n = my_strlen(s), m = my_strlen(old), r = my_strlen(rep);
    int64_t count = 0;
    if (m > 0) {
        for (int64_t i = 0; i + m <= n; ) {
            int ok = 1;
            for (int64_t j = 0; j < m; j++)
                if (s[i + j] != old[j]) { ok = 0; break; }
            if (ok) { count++; i += m; } else i++;
        }
    }
    int64_t outlen = n + count * (r - m);
    if (outlen < 0) outlen = 0;
    char* out = (char*)no_crt_alloc(outlen + 1);
    int64_t pos = 0, i = 0;
    while (i < n) {
        int ok = (m > 0 && i + m <= n);
        if (ok) for (int64_t j = 0; j < m; j++)
            if (s[i + j] != old[j]) { ok = 0; break; }
        if (ok) {
            for (int64_t j = 0; j < r; j++) out[pos++] = rep[j];
            i += m;
        } else {
            out[pos++] = s[i++];
        }
    }
    out[pos] = 0;
    result->tag = VAL_STR; result->s = out;
}

static void str_method_format(Value* result, Value** args, int argc) {
    if (args[0]->tag != VAL_STR) { result->tag = VAL_NONE; return; }
    const char* fmt = args[0]->s;
    int64_t n = my_strlen(fmt), total = 0, placeholders = 0;
    for (int64_t i = 0; i + 1 < n; i++) {
        if (fmt[i] == '{' && fmt[i + 1] == '}') { placeholders++; i++; }
    }
    total = n - placeholders * 2;
    for (int64_t i = 0; i < placeholders && i + 1 < argc; i++)
        total += my_strlen(value_to_cstr(args[i + 1]));
    char* out = (char*)no_crt_alloc(total + 1);
    int64_t pos = 0, argi = 1;
    for (int64_t i = 0; i < n; ) {
        if (i + 1 < n && fmt[i] == '{' && fmt[i + 1] == '}') {
            if (argi < argc) {
                char* a = value_to_cstr(args[argi++]);
                int64_t al = my_strlen(a);
                for (int64_t j = 0; j < al; j++) out[pos++] = a[j];
            }
            i += 2;
        } else {
            out[pos++] = fmt[i++];
        }
    }
    out[pos] = 0;
    result->tag = VAL_STR; result->s = out;
}

static void dict_method_get(Value* result, Value** args, int argc) {
    if (args[0]->tag != VAL_DICT) { result->tag = VAL_NONE; return; }
    EclDict* d = (EclDict*)args[0]->ptr;
    EclDictEntry* e = (argc >= 2) ? dict_find(d, *args[1]) : 0;
    if (e) { *result = e->val;  return; }
    if (argc >= 3) { *result = *args[2];  return; }
    result->tag = VAL_NONE;
}

static void dict_method_has(Value* result, Value** args, int argc) {
    result->tag = VAL_BOOL; result->i = 0;
    if (args[0]->tag != VAL_DICT || argc < 2) return;
    result->i = dict_find((EclDict*)args[0]->ptr, *args[1]) != 0;
}

static void dict_method_keys(Value* result, Value** args, int argc) {
    result->tag = VAL_LIST; result->ptr = list_new();
    if (args[0]->tag != VAL_DICT) return;
    EclDict* d = (EclDict*)args[0]->ptr;
    EclList* l = (EclList*)result->ptr;
    for (EclDictEntry* e = d->head; e; e = e->order_next)
        list_push_raw(l, value_clone(&e->key));
}

static void dict_method_values(Value* result, Value** args, int argc) {
    result->tag = VAL_LIST; result->ptr = list_new();
    if (args[0]->tag != VAL_DICT) return;
    EclDict* d = (EclDict*)args[0]->ptr;
    EclList* l = (EclList*)result->ptr;
    for (EclDictEntry* e = d->head; e; e = e->order_next)
        list_push_raw(l, value_clone(&e->val));
}

static Value make_bound_builtin(Value* self, void* fn) {
    EclBoundMethod* bm = (EclBoundMethod*)no_crt_alloc(sizeof(EclBoundMethod));
    bm->self = 0; bm->m = 0; bm->builtin = fn;
    bm->self_val = *self;
    
    Value out; out.tag = VAL_BOUND; out.ptr = bm;
    return out;
}

void runtime_new_code(Value* out, void* code) {
    EclCode* c = (EclCode*)no_crt_alloc(sizeof(EclCode));
    c->code = code;
    out->tag = VAL_CODE;
    out->ptr = c;
}

static void runtime_code_run(Value* result, Value** args, int argc) {
    result->tag = VAL_NONE; result->i = 0;
    if (argc < 1 || args[0]->tag != VAL_CODE) return;
    EclCode* c = (EclCode*)args[0]->ptr;
    ((EclFuncPtr)c->code)(result, 0, 0);
}

void runtime_get_attr(Value* out, Value* obj, const char* name) {
    if (obj->tag == VAL_ITER) {
        if (my_strcmp(name, "__iter__") == 0) {
            *out = make_bound_builtin(obj, (void*)iter_method_iter);
            return;
        }
        if (my_strcmp(name, "__next__") == 0) {
            *out = make_bound_builtin(obj, (void*)iter_method_next);
            return;
        }
        out->tag = is_dunder(name) ? VAL_NULL : VAL_NONE;
        out->i = 0;
        return;
    }
    if ((obj->tag == VAL_LIST || obj->tag == VAL_TUPLE ||
         obj->tag == VAL_STR || obj->tag == VAL_DICT ||
         obj->tag == VAL_BUFFER) && my_strcmp(name, "__iter__") == 0) {
        *out = make_bound_builtin(obj, (void*)iter_method_iter);
        return;
    }
    if (obj->tag == VAL_STRUCT) {
        runtime_struct_get_field(out, obj, name);
        return;
    }

    if (obj->tag == VAL_CODE) {
        if (my_strcmp(name, "run") == 0) {
            *out = make_bound_builtin(obj, (void*)runtime_code_run);
            return;
        }
        out->tag = VAL_NONE;
        out->i = 0;
        return;
    }

    if (obj->tag == VAL_EXCLASS) {
        out->tag = VAL_STR;
        out->s = (my_strcmp(name, "exc_type") == 0) ? obj->s : my_strdup("");
        return;
    }

    if (obj->tag == VAL_EXC) {
        EclExc* e = (EclExc*)obj->ptr;
        out->tag = VAL_STR;
        if (my_strcmp(name, "message") == 0) {
            out->s = e->msg;
        }
        else if (my_strcmp(name, "exc_type") == 0) {
            out->s = e->type;
        }
        else {
            out->s = my_strdup("");
        }
        return;
    }

    if (obj->tag == VAL_BASEPROXY) {
        EclBaseProxy* p = (EclBaseProxy*)obj->ptr;
        EclAttr* a = find_attr(p->inst, name);
        if (a) {
            *out = a->value;
            
            return;
        }
        EclMethod* m = find_method(p->base, name);
        if (m) {
            out->tag = VAL_BOUND;
            out->ptr = make_bound(p->inst, m);
            return;
        }
        out->tag = VAL_NONE;
        out->i = 0;
        return;
    }

    if (obj->tag == VAL_STR) {
        if (my_strcmp(name, "upper") == 0) {
            *out = make_bound_builtin(obj, (void*)str_method_upper);
            return;
        }
        if (my_strcmp(name, "lower") == 0) {
            *out = make_bound_builtin(obj, (void*)str_method_lower);
            return;
        }
        if (my_strcmp(name, "strip") == 0) {
            *out = make_bound_builtin(obj, (void*)str_method_strip);
            return;
        }
        if (my_strcmp(name, "split") == 0) {
            *out = make_bound_builtin(obj, (void*)str_method_split);
            return;
        }
        if (my_strcmp(name, "join") == 0) {
            *out = make_bound_builtin(obj, (void*)str_method_join);
            return;
        }
        if (my_strcmp(name, "find") == 0) {
            *out = make_bound_builtin(obj, (void*)str_method_find);
            return;
        }
        if (my_strcmp(name, "replace") == 0) {
            *out = make_bound_builtin(obj, (void*)str_method_replace);
            return;
        }
        if (my_strcmp(name, "format") == 0) {
            *out = make_bound_builtin(obj, (void*)str_method_format);
            return;
        }
        out->tag = VAL_NONE;
        out->i = 0;
        return;
    }

    if (obj->tag == VAL_DICT) {
        if (my_strcmp(name, "get") == 0) {
            *out = make_bound_builtin(obj, (void*)dict_method_get);
            return;
        }
        if (my_strcmp(name, "has") == 0) {
            *out = make_bound_builtin(obj, (void*)dict_method_has);
            return;
        }
        if (my_strcmp(name, "keys") == 0) {
            *out = make_bound_builtin(obj, (void*)dict_method_keys);
            return;
        }
        if (my_strcmp(name, "values") == 0) {
            *out = make_bound_builtin(obj, (void*)dict_method_values);
            return;
        }
        // dict 允许用属性语法访问键（仅当不是方法名时）
        {
            Value key;
            key.tag = VAL_STR;
            key.s = (char*)name;
            EclDictEntry* e = dict_find((EclDict*)obj->ptr, key);
            if (e) {
                *out = e->val;
                
                return;
            }
        }
        out->tag = VAL_NONE;
        out->i = 0;
        return;
    }

    if (obj->tag == VAL_LIST) {
        obj = deref_ptr(obj);
        if (my_strcmp(name, "append") == 0) {
            *out = make_bound_builtin(obj, (void*)builtin_list_append);
            return;
        }
        if (my_strcmp(name, "pop") == 0) {
            *out = make_bound_builtin(obj, (void*)builtin_list_pop);
            return;
        }
        if (my_strcmp(name, "clear") == 0) {
            *out = make_bound_builtin(obj, (void*)builtin_list_clear);
            return;
        }
        out->tag = VAL_NONE;
        out->i = 0;
        return;
    }

    if (obj->tag == VAL_INSTANCE) {
        EclInstance* inst = (EclInstance*)obj->ptr;
        EclAttr* a = find_attr(inst, name);
        if (a) {
            *out = a->value;
            
            return;
        }
        EclMethod* m = find_method(inst->cls, name);
        if (m) {
            out->tag = VAL_BOUND;
            out->ptr = make_bound(inst, m);
            
            return;
        }
        if (is_dunder(name)) {
            out->tag = VAL_NULL;
            out->i = 0;
            return;
        }
        out->tag = VAL_NONE;
        out->i = 0;
        return;
    }

    if (obj->tag == VAL_CLASS) {
        EclClass* cls = (EclClass*)obj->ptr;
        EclMethod* m = find_method(cls, name);
        if (m) {
            out->tag = VAL_FUNCTION;
            out->ptr = m->code;
            return;
        }
        if (is_dunder(name)) {
            out->tag = VAL_NULL;
            out->i = 0;
            return;
        }
        out->tag = VAL_NONE;
        out->i = 0;
        return;
    }

    out->tag = VAL_NONE;
    out->i = 0;
}

void runtime_set_attr(Value* obj, const char* name, Value* v) {
    // 值语义：属性赋值深拷贝（每个属性独占一份数据）。
    if (obj->tag == VAL_STRUCT) {
        runtime_struct_set_field(obj, name, v);
        return;
    }
    if (obj->tag == VAL_BASEPROXY) {
        obj->tag = VAL_INSTANCE;
        obj->ptr = ((EclBaseProxy*)obj->ptr)->inst;
    }
    if (obj->tag == VAL_INSTANCE) {
        EclInstance* inst = (EclInstance*)obj->ptr;
        EclAttr* a = find_attr(inst, name);
        if (a) {
            a->value = value_clone(v);
            return;
        }
        a = (EclAttr*)no_crt_alloc(sizeof(EclAttr));
        a->name = my_strdup(name);
        a->value = value_clone(v);
        a->next = inst->attrs;
        inst->attrs = a;
    }
}
// 编译器对新鲜临时值发出的移动版本（临时值无其他引用，直接移交所有权）。
void runtime_set_attr_move(Value* obj, const char* name, Value* v) {
    if (obj->tag == VAL_STRUCT) {
        runtime_struct_set_field(obj, name, v);
        return;
    }
    if (obj->tag == VAL_BASEPROXY) {
        obj->tag = VAL_INSTANCE;
        obj->ptr = ((EclBaseProxy*)obj->ptr)->inst;
    }
    if (obj->tag == VAL_INSTANCE) {
        EclInstance* inst = (EclInstance*)obj->ptr;
        EclAttr* a = find_attr(inst, name);
        if (a) { a->value = *v; return; }
        a = (EclAttr*)no_crt_alloc(sizeof(EclAttr));
        a->name = my_strdup(name);
        a->value = *v;
        a->next = inst->attrs;
        inst->attrs = a;
    }
}
// 内部用：绑定引用（生成器状态保存/恢复），不深拷贝、不改变对象身份。
void runtime_set_attr_share(Value* obj, const char* name, Value* v) {
    if (obj->tag == VAL_STRUCT) {
        runtime_struct_set_field(obj, name, v);
        return;
    }
    if (obj->tag == VAL_BASEPROXY) {
        obj->tag = VAL_INSTANCE;
        obj->ptr = ((EclBaseProxy*)obj->ptr)->inst;
    }
    if (obj->tag == VAL_INSTANCE) {
        EclInstance* inst = (EclInstance*)obj->ptr;
        EclAttr* a = find_attr(inst, name);
        if (a) { a->value = *v; return; }
        a = (EclAttr*)no_crt_alloc(sizeof(EclAttr));
        a->name = my_strdup(name);
        a->value = *v;
        a->next = inst->attrs;
        inst->attrs = a;
    }
}
void runtime_new_list(Value* out) { out->tag = VAL_LIST; out->ptr = list_new(); }
void runtime_list_append(Value* list_val, Value* item) {
    if (list_val->tag != VAL_LIST) return;
    list_push_raw((EclList*)list_val->ptr, value_clone(item));
}
// 编译器对新鲜临时值（构造器/字面量）发出的移动版本：移交所有权，不再深拷贝。
void runtime_list_append_move(Value* list_val, Value* item) {
    if (list_val->tag != VAL_LIST) return;
    list_push_raw((EclList*)list_val->ptr, *item);
}
// ============================================================
// runtime_list_pop —— 调试版本
// list.pop() 的运行时实现，带详细诊断输出：
//   [pop-debug] tag=<n>  (收到的参数类型)
//   [pop-debug] bound 解包: self_val tag=<n>
//   [pop-debug] list len=<n>
//   [pop-debug] 弹出元素 tag=<n>
// 调试通过后可删掉所有 [pop-debug] 输出。
// ============================================================
// ============================================================
// 内部实现：list_val 已经确定是真正的 list Value
// ============================================================
// ============================================================
// 内部实现：list_val 已经确定是真正的 list Value
// ============================================================
static void list_pop_impl(Value* result, Value* list_val) {
    result->tag = VAL_NONE;
    result->i = 0;

    list_val = deref_ptr(list_val);

    if (list_val->tag != VAL_LIST) {
        runtime_raise_error("TypeError: pop is only supported on lists");
        return;
    }

    EclList* l = (EclList*)list_val->ptr;
    if (!l) {
        runtime_raise_error("TypeError: list pointer for pop is null");
        return;
    }
    if (l->len <= 0) {
        runtime_raise_error("IndexError: pop from empty list");
        return;
    }

    // 弹出尾元素（Value 直接移交给结果；list 不再持有该槽）
    Value item = l->items[l->len - 1];
    l->len--;   // 槽位留在原地，下次 append 直接覆盖

    *result = item;
}

// ============================================================
// bound 方法入口（EclFuncPtr 约定）：args[0] = self（list 本身）
// ============================================================
static void builtin_list_pop(Value* result, Value** args, int argc) {
    if (argc < 1) {
        runtime_raise_error("TypeError: pop is missing its argument");
        return;
    }
    list_pop_impl(result, args[0]);
}

// list.clear()：清空并释放元素（解释器里是 Python list.clear）
static void builtin_list_clear(Value* result, Value** args, int argc) {
    result->tag = VAL_NONE;
    result->i = 0;
    if (argc < 1) return;
    Value* lv = deref_ptr(args[0]);
    if (lv->tag != VAL_LIST) {
        runtime_raise_error("TypeError: clear is only supported on lists");
        return;
    }
    EclList* l = (EclList*)lv->ptr;
    if (!l) return;
    for (int64_t i = 0; i < l->len; i++) {
        value_destroy(&l->items[i]);
        l->items[i].tag = VAL_NULL;
        l->items[i].i = 0;
    }
    l->len = 0;
}

// 兼容旧调用：如果还有地方用 (result, list_val) 两参签名直接调
void runtime_list_pop(Value* result, Value* list_val) {
    list_pop_impl(result, list_val);
}


void runtime_new_dict(Value* out) { out->tag = VAL_DICT; out->ptr = dict_new(); }
void runtime_dict_set(Value* dict_val, Value* key, Value* val) {
    if (dict_val->tag != VAL_DICT) return;
    dict_put_raw((EclDict*)dict_val->ptr, value_clone(key), value_clone(val));
}
void runtime_dict_set_move(Value* dict_val, Value* key, Value* val) {
    if (dict_val->tag != VAL_DICT) return;
    dict_put_raw((EclDict*)dict_val->ptr, value_clone(key), *val);
}
// 下标值：int / i64 / i32 / bool 都当整数用（与 NORMALIZE_VALUE 一致）
static int value_as_index(Value* v, int64_t* out) {
    if (v->tag == VAL_INT || v->tag == VAL_I64 ||
        v->tag == VAL_I32 || v->tag == VAL_BOOL) {
        *out = (int64_t)v->i;
        return 1;
    }
    return 0;
}

// KeyError 的消息要和解释器一样带上 key（str 加引号），例如 KeyError: 'missing'
static void raise_key_error(Value* key) {
    char* k = value_to_cstr(key);
    int64_t n = my_strlen(k);
    int quoted = (key->tag == VAL_STR);
    char* msg = (char*)no_crt_alloc(n + 32);
    my_strcpy(msg, "KeyError: ");
    if (quoted) my_strcpy(msg + 10, "'");
    my_strcpy(msg + 10 + (quoted ? 1 : 0), k);
    my_strcpy(msg + 10 + (quoted ? 1 : 0) + n, quoted ? "'" : "");
    runtime_raise_error(msg);
}

void runtime_get_item(Value* out, Value* obj, Value* idx) {
    obj = deref_ptr(obj);
    idx = deref_ptr(idx);

    int64_t i = 0;
    int is_index = value_as_index(idx, &i);

    if (obj->tag == VAL_BUFFER && is_index) {
        EclBuffer* b = (EclBuffer*)obj->ptr;
        if (i < 0) i += b->size;
        if (i < 0 || i >= b->size) {
            runtime_raise_error("IndexError: buffer index out of range");
        }
        out->tag = VAL_INT;
        out->i = b->data[i];
        return;
    }

    if (obj->tag == VAL_STR && is_index) {
        // 走 str_info 缓存：纯 ASCII 时下标就是字节下标，取单字符也不分配
        ensure_ascii_table();
        StrInfo* si = str_info(obj->s);
        int64_t n = si->chars;
        if (i < 0) i += n;
        if (i < 0 || i >= n) {
            runtime_raise_error("IndexError: string index out of range");
        }
        if (si->ascii) {
            out->tag = VAL_STR;
            out->s = g_ascii_char[(unsigned char)obj->s[i]];
            return;
        }
        const char* p = utf8_at(obj->s, i);
        out->tag = VAL_STR;
        out->s = utf8_substr(p, utf8_seq_len(p));
        return;
    }

    if ((obj->tag == VAL_LIST || obj->tag == VAL_TUPLE) && is_index) {
        EclList* l = (EclList*)obj->ptr;
        if (i < 0) i += l->len;
        if (i < 0 || i >= l->len) {
            runtime_raise_error(obj->tag == VAL_LIST
                                ? "IndexError: list index out of range"
                                : "IndexError: tuple index out of range");
        }
        *out = l->items[i];
        
        return;
    }

    if (obj->tag == VAL_DICT) {
        EclDict* d = (EclDict*)obj->ptr;
        EclDictEntry* e = dict_find(d, *idx);
        if (e) {
            *out = e->val;
            
            return;
        }
        raise_key_error(idx);
        out->tag = VAL_NONE;   // raise 正常不会返回，这里只是兜底
        out->i = 0;
        return;
    }

    runtime_raise_error("TypeError: object does not support subscripting");
    out->tag = VAL_NONE;
    out->i = 0;
}
void runtime_set_item(Value* obj, Value* idx, Value* val) {
    obj = deref_ptr(obj);
    idx = deref_ptr(idx);
    val = deref_ptr(val);

    int64_t i = 0;
    int is_index = value_as_index(idx, &i);

    if (obj->tag == VAL_BUFFER && is_index) {
        EclBuffer* b = (EclBuffer*)obj->ptr;
        if (i < 0) i += b->size;
        if (i < 0 || i >= b->size) {
            runtime_raise_error("IndexError: buffer assignment index out of range");
        }
        b->data[i] = (unsigned char)(dll_to_int(val) & 0xFF);
        return;
    }

    if (obj->tag == VAL_LIST && is_index) {
        EclList* l = (EclList*)obj->ptr;
        if (i < 0) i += l->len;
        if (i < 0 || i >= l->len) {
            runtime_raise_error("IndexError: list assignment index out of range");
        }
        // 值语义：元素深拷贝。
        l->items[i] = value_clone(val);
        return;
    }

    if (obj->tag == VAL_DICT) {
        dict_put_raw((EclDict*)obj->ptr, value_clone(idx), value_clone(val));
        return;
    }

    runtime_raise_error("TypeError: object does not support subscript assignment");
}

// 编译器对新鲜临时值发出的移动版本：移交所有权，不再深拷贝。
void runtime_set_item_move(Value* obj, Value* idx, Value* val) {
    obj = deref_ptr(obj);
    idx = deref_ptr(idx);
    val = deref_ptr(val);
    int64_t i = 0;
    int is_index = value_as_index(idx, &i);
    if (obj->tag == VAL_BUFFER && is_index) {
        EclBuffer* b = (EclBuffer*)obj->ptr;
        if (i < 0) i += b->size;
        if (i < 0 || i >= b->size) {
            runtime_raise_error("IndexError: buffer assignment index out of range");
        }
        b->data[i] = (unsigned char)(dll_to_int(val) & 0xFF);
        return;
    }
    if (obj->tag == VAL_LIST && is_index) {
        EclList* l = (EclList*)obj->ptr;
        if (i < 0) i += l->len;
        if (i < 0 || i >= l->len) {
            runtime_raise_error("IndexError: list assignment index out of range");
        }
        l->items[i] = *val;
        return;
    }
    if (obj->tag == VAL_DICT) {
        dict_put_raw((EclDict*)obj->ptr, value_clone(idx), *val);
        return;
    }
    runtime_raise_error("TypeError: object does not support subscript assignment");
}


// ============================================================
// 内置函数
// ============================================================
static int format_value(Value* v, char* out, int cap, int quote_str) {
    int n = 0;
    // 注意：PUT 一律累加 n，只有 n < cap 时才真的写。
    // 这样 cap = 0 就是「只算需要多长」（runtime_str 先用它算长度再分配）。
#define PUT(ch) do { if (n < cap) out[n] = (char)(ch); n++; } while (0)
#define PUTS(s) do { const char* _s = (s); while (*_s) { char _c = *_s++; PUT(_c); } } while (0)
    switch (v->tag) {
    case VAL_INT:
    case VAL_I64:
    case VAL_I32: {
        char b[32];
        int k = itoa10(v->i, b);
        for (int i = 0; i < k; i++) PUT(b[i]);
        break;
    }
    case VAL_BOOL:
        PUTS(v->i ? "True" : "False");
        break;
    case VAL_FLOAT: {
        char b[64];
        int k = dtoa(v->f, b);
        for (int i = 0; i < k; i++) PUT(b[i]);
    }
    break;
    case VAL_DOUBLE: {
        char b[64];
        int k;
        if (v->f == (double)(int64_t)v->f) k = itoa10((int64_t)v->f, b);
        else k = dtoa(v->f, b);
        for (int i = 0; i < k; i++) PUT(b[i]);
    }
    break;
    case VAL_STR:
        if (quote_str) {
            PUT('\'');
            for (const char* s = v->s; *s; s++) {
                switch (*s) {
                case '\\': PUTS("\\\\"); break;
                case '\'': PUTS("\\'"); break;
                case '\"': PUTS("\\\""); break;
                case '\n': PUTS("\\n"); break;
                case '\t': PUTS("\\t"); break;
                default: PUT(*s); break;
                }
            }
            PUT('\'');
        } else {
            /* 顶层：保持现状，裸输出（print "it's" 不该看到引号） */
            PUTS(v->s);
        }
        break;
    case VAL_NULL: PUTS("null"); break;
    case VAL_NONE: PUTS("none"); break;
    case VAL_ITER: PUTS("<iterator>"); break;
    case VAL_UNKNOWN: PUTS("unknown"); break;
    case VAL_BIGINT: {
        char* s = bi_to_dec((EclBigInt*)v->ptr);
        PUTS(s);
        break;
    }
    case VAL_LIST:
    case VAL_TUPLE: {
        EclList* l = (EclList*)v->ptr;
        PUT(v->tag == VAL_LIST ? '[' : '(');
        for (int64_t i = 0; i < l->len; i++) {
            if (i) { PUT(','); PUT(' '); }
            n += format_value(&l->items[i], out + n, cap - n, 1);
        }
        if (v->tag == VAL_TUPLE && l->len == 1) PUT(',');
        PUT(v->tag == VAL_LIST ? ']' : ')');
        break;
    }
    case VAL_DICT: {
        EclDict* d = (EclDict*)v->ptr;
        int first = 1;
        PUT('{');
        for (EclDictEntry* e = d->head; e; e = e->order_next) {
            if (!first) { PUT(','); PUT(' '); }
            first = 0;
            n += format_value(&e->key, out + n, cap - n, 1);
            PUT(':');
            PUT(' ');
            n += format_value(&e->val, out + n, cap - n, 1);
        }
        PUT('}');
        break;
    }
    case VAL_INSTANCE: {
        EclInstance* inst = (EclInstance*)v->ptr;
        EclMethod* m = find_method(inst->cls, "__str__");
        if (m) {
            Value r;
            // 走 invoke_method：__str__ 可能有闭包捕获（如 dataclass），
            // 裸调 call_bound 会绕过捕获栈，方法内读到 unknown
            invoke_method(&r, m, inst, 0, 0, 0);
            n += format_value(&r, out + n, cap - n, 0);
            
        } else {
            EclAttr* txt = find_attr(inst, "__exc_text__");
            if (txt && txt->value.tag == VAL_STR && txt->value.s) {
                PUTS(txt->value.s);
            } else {
                PUT('<');
                PUTS(inst->cls->name);
                PUTS(" object>");
            }
        }
        break;
    }
    case VAL_CLASS:
        PUT('<');
        PUTS("class ");
        PUTS(((EclClass*)v->ptr)->name);
        PUT('>');
        break;
    case VAL_FUNCTION:
    case VAL_BOUND:
        PUTS("<function>");
        break;
    case VAL_EXC: {
        EclExc* e = (EclExc*)v->ptr;
        if (e->type && e->type[0]) {
            PUTS(e->type);
            if (e->msg && e->msg[0]) {
                PUTS(": ");
                PUTS(e->msg);
            }
        } else if (e->msg) {
            PUTS(e->msg);
        }
        break;
    }
    case VAL_EXCLASS:
        PUT('<');
        PUTS("class ");
        PUTS(v->s);
        PUT('>');
        break;
    case VAL_CODE:
        PUTS("<code>");
        break;
    default:
        PUTS("<value>");
        break;
    }
    if (n < cap) out[n] = 0;
    return n;
#undef PUT
#undef PUTS
}

void runtime_str(Value* result, Value* v) {
    // 先只算长度（cap = 0 不写），再按需分配：字符串可能远大于固定缓冲，
    // 之前写死 8192 字节会让长文本既被截断、又不补 NUL（后续 strlen 跑飞）。
    int need = format_value(v, 0, 0, 0);
    char* buf = (char*)no_crt_alloc((size_t)need + 1);
    if (!buf) {
        result->tag = VAL_STR;
        result->s = my_strdup("");
        return;
    }
    format_value(v, buf, need + 1, 0);
    buf[need] = 0;
    result->tag = VAL_STR;
    result->s = buf;
}

// 把字符串解析成任意精度整数：支持空白、正负号、0x/0o/0b 前缀和下划线。
static int parse_int_bigint(const char* s, EclBigInt* out) {
    while (*s == ' ' || *s == '\t' || *s == '\r' || *s == '\n' ||
           *s == '\v' || *s == '\f') s++;
    int neg = 0;
    if (*s == '+' || *s == '-') { neg = (*s == '-'); s++; }
    int base = 10;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) { base = 16; s += 2; }
    else if (s[0] == '0' && (s[1] == 'o' || s[1] == 'O')) { base = 8; s += 2; }
    else if (s[0] == '0' && (s[1] == 'b' || s[1] == 'B')) { base = 2; s += 2; }

    bi_init(out);
    int digits = 0, last_digit = 0, last_us = 0;
    while (*s) {
        char c = *s;
        if (c == '_') {
            if (!last_digit) goto fail;
            last_digit = 0;
            last_us = 1;
            s++;
            continue;
        }
        int d;
        if (c >= '0' && c <= '9') d = c - '0';
        else if (c >= 'a' && c <= 'f') d = c - 'a' + 10;
        else if (c >= 'A' && c <= 'F') d = c - 'A' + 10;
        else break;
        if (d >= base) break;

        // out = out * base + d
        uint64_t carry = (uint64_t)d;
        for (size_t i = 0; i < out->len; i++) {
            uint64_t cur = (uint64_t)out->limbs[i] * (uint64_t)base + carry;
            out->limbs[i] = (uint32_t)(cur & LIMB_MASK);
            carry = cur >> LIMB_BITS;
        }
        while (carry) {
            bi_reserve(out, out->len + 1);
            out->limbs[out->len++] = (uint32_t)(carry & LIMB_MASK);
            carry >>= LIMB_BITS;
        }
        digits++;
        last_digit = 1;
        last_us = 0;
        s++;
    }
    if (!digits || last_us) goto fail;
    while (*s == ' ' || *s == '\t' || *s == '\r' || *s == '\n' ||
           *s == '\v' || *s == '\f') s++;
    if (*s) goto fail;
    if (out->len > 0) out->sign = neg ? -1 : 1;
    return 1;

fail:
    no_crt_free(out->limbs);
    out->limbs = NULL;
    out->len = 0;
    out->cap = 0;
    out->sign = 0;
    return 0;
}

static int bigint_fits_i64(const EclBigInt* b) {
    if (b->len == 0) return 1;
    if (b->len > 2) return 0;
    uint64_t mag = (uint64_t)b->limbs[0];
    if (b->len == 2) mag |= (uint64_t)b->limbs[1] << 32;
    if (b->sign < 0) return mag <= ((uint64_t)1 << 63);
    return mag <= 0x7FFFFFFFFFFFFFFFULL;
}

static int64_t bigint_low_i64(const EclBigInt* b) {
    uint64_t r = 0;
    if (b->len > 0) r = (uint64_t)b->limbs[0];
    if (b->len > 1) r |= (uint64_t)b->limbs[1] << 32;
    if (b->sign < 0) r = (uint64_t)(0 - r);
    return (int64_t)r;
}

void runtime_int(Value* result, Value* v) {
    v = deref_ptr(v);
    if (v->tag == VAL_INT || v->tag == VAL_I64 || v->tag == VAL_I32 || v->tag == VAL_BOOL) {
        int64_t x = v->i;
        result->tag = VAL_INT;
        result->i = x;
    }
    else if (v->tag == VAL_FLOAT || v->tag == VAL_DOUBLE) {
        int64_t x = (int64_t)v->f;
        result->tag = VAL_INT;
        result->i = x;
    }
    else if (v->tag == VAL_BIGINT) {
        // int(BigInt) 保持任意精度；result == v 时无需处理
        if (result != v) {
            *result = *v;
            
        }
    }
    else if (v->tag == VAL_STR) {
        EclBigInt bi;
        if (!parse_int_bigint(v->s, &bi)) {
            result->tag = VAL_INT;
            result->i = 0;
            runtime_raise_error("TypeError: cannot convert str to int");
            return;
        }
        if (bigint_fits_i64(&bi)) {
            int64_t x = bigint_low_i64(&bi);
            result->tag = VAL_INT;
            result->i = x;
            no_crt_free(bi.limbs);
        }
        else {
            EclBigInt* heap = (EclBigInt*)no_crt_alloc(sizeof(EclBigInt));
            *heap = bi;
            result->tag = VAL_BIGINT;
            result->ptr = heap;
        }
    }
    else {
        result->tag = VAL_INT;
        result->i = 0;
    }
}

void runtime_to_i64(Value* result, Value* v) {
    v = deref_ptr(v);
    if (v->tag == VAL_BIGINT) {
        result->tag = VAL_I64;
        result->i = bigint_low_i64((EclBigInt*)v->ptr);
        return;
    }
    if (v->tag == VAL_STR) {
        EclBigInt bi;
        if (!parse_int_bigint(v->s, &bi)) {
            result->tag = VAL_I64;
            result->i = 0;
            runtime_raise_error("TypeError: cannot convert str to i64");
            return;
        }
        result->tag = VAL_I64;
        result->i = bigint_low_i64(&bi);
        no_crt_free(bi.limbs);
        return;
    }
    runtime_int(result, v);
    result->tag = VAL_I64;
}

void runtime_to_i32(Value* result, Value* v) {
    runtime_to_i64(result, v);
    result->tag = VAL_I32;
    result->i = (int32_t)result->i;
}

void runtime_float(Value* result, Value* v) {
    v = deref_ptr(v);
    // result 可能和 v 是同一个槽（函数入口就地转换参数），先把源值拷出来
    Value src = *v;
    result->tag = VAL_FLOAT;
    if (src.tag == VAL_FLOAT || src.tag == VAL_DOUBLE) {
        result->f = src.f;
    }
    else if (src.tag == VAL_INT || src.tag == VAL_I64 || src.tag == VAL_I32 || src.tag == VAL_BOOL) {
        result->f = (double)src.i;
    }
    else if (src.tag == VAL_BIGINT) {
        EclBigInt* b = (EclBigInt*)src.ptr;
        double r = 0.0;
        for (size_t i = b->len; i-- > 0; ) {
            r = r * 4294967296.0 + b->limbs[i];
        }
        result->f = b->sign < 0 ? -r : r;
    }
    else if (src.tag == VAL_STR) {
        // 和解释器一致：float("3.5") 解析字符串（以前这里直接给 0.0）
        if (load_ucrt() && g_strtod) {
            result->f = g_strtod(src.s, 0);
        } else {
            result->f = 0.0;
        }
    }
    else {
        result->f = 0.0;
    }
}

void runtime_len(Value* result, Value* v) {
    v = deref_ptr(v);
    result->tag = VAL_INT;
    if (v->tag == VAL_STR) {
        result->i = str_info(v->s)->chars;
    }
    else if (v->tag == VAL_LIST || v->tag == VAL_TUPLE) {
        result->i = ((EclList*)v->ptr)->len;
    }
    else if (v->tag == VAL_DICT) {
        result->i = ((EclDict*)v->ptr)->size;
    }
    else if (v->tag == VAL_BUFFER) {
        result->i = ((EclBuffer*)v->ptr)->size;
    }
    else {
        result->i = 0;
    }
}

void runtime_bool(Value* result, Value* v) {
    // 同 runtime_float：result 可能是 v 自己，先取值再写标签
    Value src = *v;
    result->tag = VAL_BOOL;
    result->i = runtime_truthy(&src);
}



void runtime_type(Value* result, Value* v) {
    result->tag = VAL_STR;
    switch (v->tag) {
    case VAL_INT:      result->s = my_strdup("int"); break;
    case VAL_I64:      result->s = my_strdup("i64"); break;
    case VAL_I32:      result->s = my_strdup("i32"); break;
    case VAL_BOOL:     result->s = my_strdup("bool"); break;
    case VAL_FLOAT:    result->s = my_strdup("float"); break;
    case VAL_DOUBLE:   result->s = my_strdup("double"); break;
    case VAL_STR:      result->s = my_strdup("str"); break;
    case VAL_BUFFER:   result->s = my_strdup("buffer"); break;
    case VAL_ITER:     result->s = my_strdup("iterator"); break;
    case VAL_STRUCT:   result->s = my_strdup(((EclStruct*)v->ptr)->type_name); break;
    case VAL_WSTR:     result->s = my_strdup("wstr"); break;
    case VAL_LIST:     result->s = my_strdup("list"); break;
    case VAL_TUPLE:    result->s = my_strdup("tuple"); break;
    case VAL_DICT:     result->s = my_strdup("dict"); break;
    case VAL_NULL:     result->s = my_strdup("null"); break;
    case VAL_NONE:     result->s = my_strdup("none"); break;
    case VAL_UNKNOWN:  result->s = my_strdup("unknown"); break;
    case VAL_EXC:      result->s = my_strdup(((EclExc*)v->ptr)->type); break;
    case VAL_BASEPROXY:result->s = my_strdup(((EclBaseProxy*)v->ptr)->base->name); break;
    case VAL_EXCLASS:
        // ★ 返回类型自己的名字（str/int/...），和 print_value_inner
        //   的 "<class 名>" 渲染一致；旧版硬编码 "class" 会让
        //   type(str) 打出 "class"。
        result->s = my_strdup(v->s ? v->s : "class");
        break;
    case VAL_CODE:     result->s = my_strdup("code"); break;
    case VAL_FUNCTION:
    case VAL_BOUND:    result->s = my_strdup("function"); break;
    case VAL_CLASS:    result->s = my_strdup("class"); break;
    case VAL_BIGINT:   result->s = my_strdup("bi"); break;
    case VAL_INSTANCE: {
        EclClass* cls = ((EclInstance*)v->ptr)->cls;
        // 编译器降级的生成器类带 __generator__ 标记方法
        result->s = my_strdup(find_method(cls, "__generator__")
                              ? "generator" : cls->name);
        break;
    }
    default:           result->s = my_strdup("unknown"); break;
    }
}

void runtime_range(Value* result, Value* start, Value* end, int64_t step) {
    int64_t a = (start->tag == VAL_INT || start->tag == VAL_I64 ||
                 start->tag == VAL_I32) ? start->i : 0;
    int64_t b = (end->tag == VAL_INT || end->tag == VAL_I64 ||
                 end->tag == VAL_I32) ? end->i : 0;
    if (step == 0) step = 1;
    EclList* l = list_new();
    if (step > 0) {
        for (int64_t i = a; i < b; i += step) {
            Value v; v.tag = VAL_INT; v.i = i;
            list_push_raw(l, v);
        }
    } else {
        for (int64_t i = a; i > b; i += step) {
            Value v; v.tag = VAL_INT; v.i = i;
            list_push_raw(l, v);
        }
    }
    result->tag = VAL_LIST;
    result->ptr = l;
}

// ============================================================
// chr / ord：码点 <-> UTF-8 字符串（和解释器的 chr/ord 一致）
// ============================================================
void runtime_chr(Value* out, Value* v) {
    int64_t cp = 0;
    v = deref_ptr(v);
    if (v->tag == VAL_INT || v->tag == VAL_I64 || v->tag == VAL_I32 ||
        v->tag == VAL_BOOL) {
        cp = v->i;
    } else if (v->tag == VAL_FLOAT || v->tag == VAL_DOUBLE) {
        cp = (int64_t)v->f;
    } else {
        out->tag = VAL_STR;
        out->s = my_strdup("");
        runtime_raise_error("TypeError: chr() requires an integer");
        return;
    }
    if (cp < 0 || cp > 0x10FFFF) {
        out->tag = VAL_STR;
        out->s = my_strdup("");
        runtime_raise_error("ValueError: chr() argument out of range");
        return;
    }
    if (cp == 0) {
        // AOT 的字符串是 NUL 结尾，装不下 \0 这个字符本身
        out->tag = VAL_STR;
        out->s = my_strdup("");
        runtime_raise_error(
            "ValueError: chr(0) is not supported in AOT (strings are NUL-terminated)");
        return;
    }
    char buf[5];
    int n = 0;
    if (cp < 0x80) {
        buf[n++] = (char)cp;
    } else if (cp < 0x800) {
        buf[n++] = (char)(0xC0 | (cp >> 6));
        buf[n++] = (char)(0x80 | (cp & 0x3F));
    } else if (cp < 0x10000) {
        buf[n++] = (char)(0xE0 | (cp >> 12));
        buf[n++] = (char)(0x80 | ((cp >> 6) & 0x3F));
        buf[n++] = (char)(0x80 | (cp & 0x3F));
    } else {
        buf[n++] = (char)(0xF0 | (cp >> 18));
        buf[n++] = (char)(0x80 | ((cp >> 12) & 0x3F));
        buf[n++] = (char)(0x80 | ((cp >> 6) & 0x3F));
        buf[n++] = (char)(0x80 | (cp & 0x3F));
    }
    buf[n] = 0;
    out->tag = VAL_STR;
    out->s = utf8_substr(buf, n);
}

void runtime_ord(Value* out, Value* v) {
    out->tag = VAL_INT;
    out->i = 0;
    v = deref_ptr(v);
    if (v->tag != VAL_STR || !v->s) {
        runtime_raise_error("TypeError: ord() requires a str");
        return;
    }
    const unsigned char* s = (const unsigned char*)v->s;
    if (!*s) {
        runtime_raise_error("TypeError: ord() requires a string of length 1");
        return;
    }
    int n = utf8_seq_len((const char*)s);
    int64_t cp;
    if (n == 1) {
        cp = s[0];
    } else if (n == 2) {
        cp = ((int64_t)(s[0] & 0x1F) << 6) | (s[1] & 0x3F);
    } else if (n == 3) {
        cp = ((int64_t)(s[0] & 0x0F) << 12) |
             ((int64_t)(s[1] & 0x3F) << 6) | (s[2] & 0x3F);
    } else {
        cp = ((int64_t)(s[0] & 0x07) << 18) |
             ((int64_t)(s[1] & 0x3F) << 12) |
             ((int64_t)(s[2] & 0x3F) << 6) | (s[3] & 0x3F);
    }
    out->i = cp;
}

// ============================================================
// 复合构造（tuple / 解包 / match / using 等）
// ============================================================
static int numeric_value(Value* v, double* out) {
    if (v->tag == VAL_INT || v->tag == VAL_I64 || v->tag == VAL_I32 || v->tag == VAL_BOOL) { *out = (double)v->i; return 1; }
    if (v->tag == VAL_FLOAT || v->tag == VAL_DOUBLE) { *out = v->f; return 1; }
    if (v->tag == VAL_BIGINT) {
        EclBigInt* b = (EclBigInt*)v->ptr;
        double r = 0.0;
        for (size_t i = b->len; i-- > 0;)
            r = r * 4294967296.0 + b->limbs[i];
        *out = b->sign < 0 ? -r : r;
        return 1;
    }
    return 0;
}

int64_t runtime_values_equal(Value* a, Value* b) {
    if (a->tag == VAL_UNKNOWN || b->tag == VAL_UNKNOWN)
        return a->tag == b->tag;
    if (a->tag == b->tag) return value_eq_raw(*a, *b);
    double x, y;
    if (numeric_value(a, &x) && numeric_value(b, &y)) return x == y;
    return 0;
}

void runtime_match_eq(Value* out, Value* a, Value* b) {
    out->tag = VAL_BOOL;
    out->i = runtime_values_equal(a, b);
}

// `is` 的类链判断：类名 / 内建异常基类名 / ECL 基类（递归）。
// 注意和 except 的区别：这里没有 "Exception 匹配一切" 的免费通道。
static int is_class_a(EclClass* cls, const char* name, int depth) {
    if (!cls || depth > 32) return 0;
    if (my_strcmp(cls->name, name) == 0) return 1;
    for (int i = 0; i < cls->exc_base_count; i++) {
        if (cls->exc_bases[i] && my_strcmp(cls->exc_bases[i], name) == 0)
            return 1;
    }
    for (int i = 0; i < cls->base_count; i++) {
        if (is_class_a(cls->bases[i], name, depth + 1)) return 1;
    }
    return 0;
}

void runtime_is_type(Value* out, Value* v, const char* name) {
    int r = 0;
    if (my_strcmp(name, "any") == 0) r = 1;
    else if (my_strcmp(name, "unknown") == 0) r = (v->tag == VAL_UNKNOWN);
    else if (my_strcmp(name, "none") == 0) r = (v->tag == VAL_NONE);
    else if (my_strcmp(name, "null") == 0) r = (v->tag == VAL_NULL);
    else if (my_strcmp(name, "int") == 0)
        r = (v->tag == VAL_INT || v->tag == VAL_BIGINT);
    else if (my_strcmp(name, "i64") == 0) r = (v->tag == VAL_I64);
    else if (my_strcmp(name, "i32") == 0) r = (v->tag == VAL_I32);
    else if (my_strcmp(name, "bi") == 0) r = (v->tag == VAL_BIGINT);
    else if (my_strcmp(name, "cstr") == 0) r = (v->tag == VAL_STR);
    else if (my_strcmp(name, "ptr") == 0) r = (v->tag == VAL_INT);
    else if (my_strcmp(name, "bool") == 0) r = (v->tag == VAL_BOOL);
    else if (my_strcmp(name, "float") == 0) r = (v->tag == VAL_FLOAT);
    else if (my_strcmp(name, "double") == 0) r = (v->tag == VAL_DOUBLE);
    else if (my_strcmp(name, "str") == 0) r = (v->tag == VAL_STR);
    else if (my_strcmp(name, "list") == 0) r = (v->tag == VAL_LIST);
    else if (my_strcmp(name, "tuple") == 0) r = (v->tag == VAL_TUPLE);
    else if (my_strcmp(name, "dict") == 0) r = (v->tag == VAL_DICT);
    else if (my_strcmp(name, "code") == 0) r = (v->tag == VAL_CODE);
    else if (my_strcmp(name, "buffer") == 0) r = (v->tag == VAL_BUFFER);
    else if (my_strcmp(name, "wstr") == 0) r = (v->tag == VAL_WSTR);
    else if (my_strcmp(name, "iterator") == 0) r = (v->tag == VAL_ITER);
    else if (my_strcmp(name, "generator") == 0) {
        if (v->tag == VAL_INSTANCE)
            r = find_method(((EclInstance*)v->ptr)->cls, "__generator__") != 0;
    }
    else if (my_strcmp(name, "function") == 0)
        r = (v->tag == VAL_FUNCTION || v->tag == VAL_BOUND);
    else if (v->tag == VAL_INSTANCE)
        r = is_class_a(((EclInstance*)v->ptr)->cls, name, 0);
    else if (v->tag == VAL_CLASS)
        r = is_class_a((EclClass*)v->ptr, name, 0);
    else if (v->tag == VAL_EXC)
        r = (my_strcmp(((EclExc*)v->ptr)->type, name) == 0
             || my_strcmp(name, "Exception") == 0);
    else if (v->tag == VAL_EXCLASS)
        r = (my_strcmp(v->s, name) == 0
             || my_strcmp(name, "Exception") == 0);
    else if (v->tag == VAL_STRUCT)
        r = (my_strcmp(((EclStruct*)v->ptr)->type_name, name) == 0);
    out->tag = VAL_BOOL;
    out->i = r;
}

void runtime_to_tuple(Value* out, Value* src) {
    EclList* l = (EclList*)src->ptr;
    EclList* t = list_new();
    for (int64_t i = 0; i < l->len; i++) list_push_raw(t, l->items[i]);
    out->tag = VAL_TUPLE;
    out->ptr = t;
}

void runtime_iter_list(Value* out, Value* v) {
    EclList* l = list_new();
    if (v->tag == VAL_LIST || v->tag == VAL_TUPLE) {
        EclList* src = (EclList*)v->ptr;
        for (int64_t i = 0; i < src->len; i++) list_push_raw(l, src->items[i]);
    } else if (v->tag == VAL_STR) {
        push_str_chars(l, v->s);
    } else if (v->tag == VAL_DICT) {
        EclDict* d = (EclDict*)v->ptr;
        for (EclDictEntry* e = d->head; e; e = e->order_next)
            list_push_raw(l, e->key);
    } else if (v->tag == VAL_BUFFER) {
        EclBuffer* b = (EclBuffer*)v->ptr;
        for (int64_t i = 0; i < b->size; i++) {
            Value item; item.tag = VAL_INT; item.i = b->data[i];
            list_push_raw(l, item);
        }
    } else {
        runtime_raise_error("TypeError: object is not iterable");
    }
    out->tag = VAL_LIST;
    out->ptr = l;
}

void runtime_list_extend(Value* dest, Value* src) {
    if (dest->tag != VAL_LIST) return;
    if (src->tag != VAL_LIST && src->tag != VAL_TUPLE) {
        runtime_raise_error("TypeError: * unpacking requires a list or tuple");
        return;
    }
    EclList* d = (EclList*)dest->ptr;
    EclList* s = (EclList*)src->ptr;
    for (int64_t i = 0; i < s->len; i++)
        list_push_raw(d, value_clone(&s->items[i]));
}

void runtime_dict_update(Value* dest, Value* src, int64_t strict) {
    if (dest->tag != VAL_DICT) return;
    if (src->tag != VAL_DICT) {
        runtime_raise_error("TypeError: ** unpacking requires a dict");
        return;
    }
    EclDict* d = (EclDict*)dest->ptr;
    EclDict* s = (EclDict*)src->ptr;
    for (EclDictEntry* e = s->head; e; e = e->order_next) {
        if (strict) {
            if (e->key.tag != VAL_STR) {
                runtime_raise_error("TypeError: ** unpacked keys must be str");
                return;
            }
        }
        dict_put_raw(d, value_clone(&e->key), value_clone(&e->val));
    }
}

void runtime_expect_len(Value* v, int64_t expected) {
    if (v->tag != VAL_LIST && v->tag != VAL_TUPLE && v->tag != VAL_STR) return;
    int64_t actual = (v->tag == VAL_STR) ? my_strlen(v->s)
                                         : ((EclList*)v->ptr)->len;
    if (actual != expected) {
        runtime_raise_error("ValueError: fixed-length list element count mismatch");
    }
}

void runtime_convert(Value* out, Value* v, const char* type) {
    // out 可能是 v 自己（函数入口就地把实参转成声明的参数类型），
    // 先拷一份再派发，避免「先改标签再读标签」的别名问题。
    Value srcv = *deref_ptr(v);
    Value* vv = &srcv;
    if (my_strcmp(type, "int") == 0) {
        runtime_int(out, vv);
    } else if (my_strcmp(type, "i64") == 0) {
        runtime_to_i64(out, vv);
    } else if (my_strcmp(type, "i32") == 0) {
        runtime_to_i32(out, vv);
    } else if (my_strcmp(type, "float") == 0) {
        runtime_float(out, vv);
    } else if (my_strcmp(type, "double") == 0) {
        runtime_float(out, vv);
        out->tag = VAL_DOUBLE;
    } else if (my_strcmp(type, "str") == 0) {
        runtime_str(out, vv);
    } else if (my_strcmp(type, "cstr") == 0) {
        // cstr 是外部传入的 UTF-8 字节指针，原样保留，不做任何转换
        *out = *vv;
    } else if (my_strcmp(type, "ptr") == 0) {
        *out = *vv;
    } else if (my_strcmp(type, "bool") == 0) {
        runtime_bool(out, vv);
    } else {
        *out = *vv;
        
    }
}

void runtime_using_enter(Value* out, Value* v) {    if (v->tag != VAL_INSTANCE && v->tag != VAL_CLASS &&
        v->tag != VAL_BASEPROXY) {
        runtime_raise_error("TypeError: using target must be an instance or class");
        out->tag = VAL_NONE; out->i = 0;
        return;
    }
    *out = *v;
    
}

void runtime_with_enter(Value* entered, Value* leave_out, Value* obj) {
    if (obj->tag != VAL_INSTANCE && obj->tag != VAL_BASEPROXY) {
        runtime_raise_error("TypeError: with target must implement __enter__ and __leave__");
        return;
    }
    Value enter_fn, leave_fn;
    runtime_get_attr(&enter_fn, obj, "__enter__");
    runtime_get_attr(&leave_fn, obj, "__leave__");
    if (enter_fn.tag == VAL_NULL || enter_fn.tag == VAL_NONE ||
        leave_fn.tag == VAL_NULL || leave_fn.tag == VAL_NONE) {
        runtime_raise_error("TypeError: with target must implement __enter__ and __leave__");
        return;
    }
    runtime_call(entered, &enter_fn, 0, 0);
    *leave_out = leave_fn;
    
}

int64_t runtime_get_attr_opt(Value* out, Value* obj, const char* name) {
    char probe[1];
    (void)probe;
    if (obj->tag == VAL_INSTANCE) {
        EclInstance* inst = (EclInstance*)obj->ptr;
        EclAttr* a = find_attr(inst, name);
        if (a) { *out = a->value;  return 1; }
        EclMethod* m = find_method(inst->cls, name);
        if (m) {
            out->tag = VAL_BOUND;
            out->ptr = make_bound(inst, m);
            
            return 1;
        }
        return 0;
    }
    if (obj->tag == VAL_CLASS) {
        EclClass* cls = (EclClass*)obj->ptr;
        EclMethod* m = find_method(cls, name);
        if (m) { runtime_get_attr(out, obj, name); return 1; }
        return 0;
    }
    if (obj->tag == VAL_BASEPROXY) {
        runtime_get_attr(out, obj, name);
        return out->tag != VAL_NONE;
    }
    return 0;
}

void runtime_class_add_base(EclClass* cls, Value* base) {
    if (!cls || !base) return;
    if (base->tag == VAL_CLASS) {
        if (cls->base_count >= 64) return;
        cls->bases[cls->base_count++] = (EclClass*)base->ptr;
        return;
    }
    if (base->tag == VAL_EXCLASS) {
        // 内建异常类型（Exception/ValueError/...）：不是 EclClass，
        // 但要参与 except 的类型匹配，所以记下名字。
        if (cls->exc_base_count >= 8) return;
        cls->exc_bases[cls->exc_base_count++] = my_strdup(base->s);
    }
}

void runtime_base_view(Value* out, Value* self, const char* base_name) {
    if (self->tag != VAL_INSTANCE) {
        out->tag = VAL_NONE; out->i = 0;
        return;
    }
    Value* cls_val = get_var(base_name);
    if (cls_val && cls_val->tag == VAL_CLASS) {
        EclBaseProxy* p = (EclBaseProxy*)no_crt_alloc(sizeof(EclBaseProxy));
        p->inst = (EclInstance*)self->ptr;
        p->base = (EclClass*)cls_val->ptr;
        out->tag = VAL_BASEPROXY;
        out->ptr = p;
    } else {
        out->tag = VAL_NONE; out->i = 0;
    }
}

// ============================================================
// 异常
// ============================================================
typedef struct {
    int64_t rbx, rbp, rdi, rsi, rsp, r12, r13, r14, r15, rip;
} jmp_buf_t;

int64_t runtime_setjmp(jmp_buf_t* env);
void runtime_longjmp(jmp_buf_t* env, int64_t val);

#define MAX_TRY_DEPTH 32
static jmp_buf_t* exception_stack[MAX_TRY_DEPTH];
static int exception_depth = 0;
static int exc_active = 0;
static char* exc_type = 0;
static char* exc_message = 0;
// 自定义异常：raise 的是某个 ECL 类实例时，这里保存实例和它的类，
// 以便 `except MyErr as e` 拿到真对象、`except 基类名` 沿类链匹配。
static Value exc_value;
static int exc_value_set = 0;
static EclClass* exc_class = 0;
// 当前执行到的源码位置：生成的代码在每条语句（和调用/下标）前更新，
// 未捕获异常打印时带上「[行 X, 列 Y]」。
// release 构建（编译时 -DECL_RELEASE）里这套代码整个不编进来：
// 生成的代码也不会发 pos 指令，报错只剩「类型: 消息」。
#ifdef ECL_RELEASE
void runtime_set_pos(int64_t line, int64_t col) {
    (void)line; (void)col;   // release：位置不记录（保留符号，便于混链）
}
#else
static int64_t cur_line = 0;
static int64_t cur_col = 0;

void runtime_set_pos(int64_t line, int64_t col) {
    cur_line = line;
    cur_col = col;
}

// 打印 "[行 X, 列 Y] "（位置未知时不打印）
static void write_pos(void) {
    char buf[32];
    int n;
    if (cur_line <= 0) return;
    write_str("[Line ", 6);
    n = itoa10(cur_line, buf);
    write_str(buf, n);
    write_str(", Col ", 6);
    n = itoa10(cur_col, buf);
    write_str(buf, n);
    write_str("] ", 2);
}
#endif

static void clear_exc_value(void) {
    exc_value_set = 0;
    exc_class = 0;
}

static void set_current_exception(const char* msg, const char* forced_type) {
    const char* colon = 0;
    for (const char* p = msg; *p; p++) {
        if (*p == ':') { colon = p; break; }
    }
    clear_exc_value();
    if (forced_type) {
        exc_type = my_strdup(forced_type);
        exc_message = my_strdup(msg);
    } else if (colon) {
        int64_t n = colon - msg;
        exc_type = (char*)no_crt_alloc(n + 1);
        for (int64_t i = 0; i < n; i++) exc_type[i] = msg[i];
        exc_type[n] = 0;
        const char* rest = colon + 1;
        if (*rest == ' ') rest++;
        exc_message = my_strdup(rest);
    } else {
        exc_type = my_strdup(msg);
        exc_message = my_strdup("");
    }
    exc_active = 1;
}

// 自定义异常：类型名固定是类名，消息是 str(实例)（有 __str__ 就用它）
static void set_current_instance_exception(Value* v, EclClass* cls) {
    Value text;
    runtime_str(&text, v);
    exc_type = cls ? my_strdup(cls->name) : my_strdup("Exception");
    exc_message = text.tag == VAL_STR ? text.s : my_strdup("");
    exc_value = *v;
    exc_value_set = 1;
    exc_class = cls;
    exc_active = 1;
}

// 类链匹配：类名 / 内建异常基类名 / ECL 基类（递归）
static int exc_class_matches(EclClass* cls, const char* wanted, int depth) {
    if (!cls || depth > 32) return 0;
    if (my_strcmp(cls->name, wanted) == 0) return 1;
    for (int i = 0; i < cls->exc_base_count; i++) {
        if (cls->exc_bases[i] && my_strcmp(cls->exc_bases[i], wanted) == 0)
            return 1;
    }
    for (int i = 0; i < cls->base_count; i++) {
        if (exc_class_matches(cls->bases[i], wanted, depth + 1)) return 1;
    }
    return 0;
}

void runtime_raise_error(const char* msg) {
    set_current_exception(msg, 0);
    if (exception_depth > 0) {
        exception_depth--;
        runtime_longjmp(exception_stack[exception_depth], 1);
    }
    write_str("Unhandled Exception: ", 21);
#ifndef ECL_RELEASE
    write_pos();
#endif
    write_str(msg, my_strlen(msg));
    write_str("\n", 1);
    runtime_shutdown();
    ExitProcess(1);
}

// 未捕获异常的统一输出：位置 + 类型 + 消息（release 里没有位置）
static void report_unhandled(void) {
    write_str("Unhandled Exception: ", 21);
#ifndef ECL_RELEASE
    write_pos();
#endif
    write_str(exc_type ? exc_type : "Exception",
              my_strlen(exc_type ? exc_type : "Exception"));
    if (exc_message && exc_message[0]) {
        write_str(": ", 2);
        write_str(exc_message, my_strlen(exc_message));
    }
    write_str("\n", 1);
    runtime_shutdown();
    ExitProcess(1);
}

void runtime_raise_value(Value* v) {
    if (v->tag == VAL_EXC) {
        EclExc* e = (EclExc*)v->ptr;
        set_current_exception(e->msg, e->type);
    } else if (v->tag == VAL_EXCLASS) {
        set_current_exception("", v->s);
    } else if (v->tag == VAL_INSTANCE) {
        // 自定义异常：raise MyErr("TypeError", "boom")
        EclClass* cls = ((EclInstance*)v->ptr)->cls;
        set_current_instance_exception(v, cls);
    } else if (v->tag == VAL_CLASS) {
        // raise MyErr（抛类本身）：只有类型名，没有实例
        EclClass* cls = (EclClass*)v->ptr;
        clear_exc_value();
        exc_type = cls ? my_strdup(cls->name) : my_strdup("Exception");
        exc_message = my_strdup("");
        exc_class = cls;
        exc_active = 1;
    } else if (v->tag == VAL_STR) {
        set_current_exception(v->s, 0);
    } else {
        set_current_exception("Exception", 0);
    }
    if (exception_depth > 0) {
        exception_depth--;
        runtime_longjmp(exception_stack[exception_depth], 1);
    }
    report_unhandled();
}

void runtime_reraise(void) {
    if (!exc_active) runtime_raise_error("RuntimeError: no active exception to reraise");
    if (exception_depth > 0) {
        exception_depth--;
        runtime_longjmp(exception_stack[exception_depth], 1);
    }
    report_unhandled();
}

// 基类内建异常的 __init__（Python 里 super().__init__(msg) 的写法）：
// ECL 没有 args 元组，把文本记到实例的隐藏属性 __exc_text__ 上；
// 类没定义 __str__ 时用它当 str(实例) 的结果。
void runtime_exc_init(Value* self, Value* msg) {
    if (!self) return;
    const char* text = "";
    if (msg) {
        Value s;
        runtime_str(&s, msg);
        if (s.tag == VAL_STR && s.s) text = s.s;
    }
    if (self->tag == VAL_INSTANCE) {
        Value v;
        v.tag = VAL_STR;
        v.s = my_strdup(text);
        runtime_set_attr(self, "__exc_text__", &v);
        return;
    }
    if (self->tag == VAL_EXC) {
        EclExc* e = (EclExc*)self->ptr;
        e->msg = my_strdup(text);
        return;
    }
}

void runtime_exc_match(Value* out, const char* wanted) {
    int r = 0;
    if (exc_active) {
        if (!wanted) r = 1;
        else if (my_strcmp(wanted, "Exception") == 0) r = 1;
        else if (exc_value_set && exc_class) r = exc_class_matches(exc_class, wanted, 0);
        else if (exc_class) r = exc_class_matches(exc_class, wanted, 0);
        else r = (my_strcmp(exc_type, wanted) == 0);
    }
    out->tag = VAL_BOOL;
    out->i = r;
}

void runtime_get_exc_value(Value* out) {
    if (exc_value_set) {
        // 自定义异常：把 raise 的那个实例原样交出去
        *out = exc_value;
        
        return;
    }
    EclExc* e = (EclExc*)no_crt_alloc(sizeof(EclExc));
    e->type = exc_active ? exc_type : my_strdup("none");
    e->msg = exc_active ? exc_message : my_strdup("");
    out->tag = VAL_EXC;
    out->ptr = e;
}

void runtime_get_exc_type(Value* out) {
    if (exc_active) {
        out->tag = VAL_EXCLASS;
        out->s = exc_type;
    } else {
        out->tag = VAL_NONE;
        out->i = 0;
    }
}
void runtime_push_exception(jmp_buf_t* env) {
    if (exception_depth < MAX_TRY_DEPTH) exception_stack[exception_depth++] = env;
}
void runtime_pop_exception() {
    if (exception_depth > 0) exception_depth--;
}

// ============================================================
// 迭代协议（__iter__ / __next__）与内建容器迭代器
// ============================================================
static void iter_msg_raise(const char* a, const char* b, const char* c) {
    char buf[320];
    int n = 0;
    const char* parts[3];
    parts[0] = a; parts[1] = b; parts[2] = c;
    for (int i = 0; i < 3; i++) {
        const char* p = parts[i];
        if (!p) continue;
        while (*p && n < 310) buf[n++] = *p++;
    }
    buf[n] = 0;
    runtime_raise_error(buf);
}

static EclIter* make_native_iter(Value* v) {
    EclIter* it = (EclIter*)no_crt_alloc(sizeof(EclIter));
    it->index = 0;
    it->source = *v;
    
    if (v->tag == VAL_STR) it->kind = 1;
    else if (v->tag == VAL_DICT) it->kind = 2;
    else if (v->tag == VAL_BUFFER) it->kind = 3;
    else it->kind = 0;
    return it;
}

static void iter_method_iter(Value* result, Value** args, int argc) {
    result->tag = VAL_NONE;
    result->i = 0;
    if (argc < 1) return;
    Value* v = args[0];
    if (v->tag == VAL_ITER) {
        *result = *v;
        
        return;
    }
    if (v->tag == VAL_LIST || v->tag == VAL_TUPLE || v->tag == VAL_STR ||
        v->tag == VAL_DICT || v->tag == VAL_BUFFER) {
        result->tag = VAL_ITER;
        result->ptr = make_native_iter(v);
        return;
    }
    runtime_raise_error("TypeError: object is not iterable");
}

static void iter_method_next(Value* result, Value** args, int argc) {
    result->tag = VAL_NONE;
    result->i = 0;
    if (argc < 1) return;
    if (!runtime_iter_next(result, args[0])) {
        runtime_raise_error("StopIteration: iterator exhausted");
    }
}

void runtime_get_iter(Value* out, Value* obj) {
    out->tag = VAL_NONE;
    out->i = 0;
    if (!obj) {
        runtime_raise_error("TypeError: object is not iterable");
        return;
    }
    if (obj->tag == VAL_ITER) {
        *out = *obj;
        
        return;
    }
    if (obj->tag == VAL_LIST || obj->tag == VAL_TUPLE || obj->tag == VAL_STR ||
        obj->tag == VAL_DICT || obj->tag == VAL_BUFFER) {
        out->tag = VAL_ITER;
        out->ptr = make_native_iter(obj);
        return;
    }
    if (obj->tag == VAL_INSTANCE) {
        Value m;
        runtime_get_attr(&m, obj, "__iter__");
        if (m.tag == VAL_NULL || m.tag == VAL_NONE) {
            const char* cls_name = ((EclInstance*)obj->ptr)->cls->name;
            iter_msg_raise("TypeError: object '", cls_name,
                           "' is not iterable (no __iter__)");
            return;
        }
        runtime_call(out, &m, 0, 0);
        return;
    }
    if (obj->tag == VAL_EXCLASS) {
        iter_msg_raise("TypeError: ", obj->s, " is not iterable");
        return;
    }
    {
        Value tn;
        runtime_type(&tn, obj);
        iter_msg_raise("TypeError: ", tn.tag == VAL_STR ? tn.s : "object",
                       " is not iterable");
    }
}

int64_t runtime_iter_next(Value* out, Value* it) {
    out->tag = VAL_NONE;
    out->i = 0;
    if (!it) {
        runtime_raise_error("TypeError: object is not an iterator");
        return 0;
    }
    if (it->tag == VAL_ITER) {
        EclIter* iter = (EclIter*)it->ptr;
        if (iter->kind == 0) {
            EclList* l = (EclList*)iter->source.ptr;
            if (iter->index >= l->len) return 0;
            *out = l->items[iter->index++];
            
            return 1;
        }
        if (iter->kind == 1) {
            const char* s = iter->source.s ? iter->source.s : "";
            int64_t n = utf8_len(s);
            if (iter->index >= n) return 0;
            const char* p = utf8_at(s, iter->index);
            int len = p ? utf8_seq_len(p) : 0;
            out->tag = VAL_STR;
            out->s = utf8_substr(p ? p : "", len);
            iter->index++;
            return 1;
        }
        if (iter->kind == 2) {
            EclDict* d = (EclDict*)iter->source.ptr;
            EclDictEntry* e = d->head;
            for (int64_t i = 0; i < iter->index && e; i++)
                e = e->order_next;
            if (!e) return 0;
            *out = e->key;
            
            iter->index++;
            return 1;
        }
        if (iter->kind == 3) {
            EclBuffer* b = (EclBuffer*)iter->source.ptr;
            if (iter->index >= b->size) return 0;
            out->tag = VAL_INT;
            out->i = b->data[iter->index++];
            return 1;
        }
        return 0;
    }
    {
        Value m;
        runtime_get_attr(&m, it, "__next__");
        if (m.tag == VAL_NULL || m.tag == VAL_NONE) {
            Value tn;
            runtime_type(&tn, it);
            iter_msg_raise("TypeError: ", tn.tag == VAL_STR ? tn.s : "object",
                           " is not an iterator (no __next__)");
            return 0;
        }
        // 自定义 __next__ / 生成器 __next__ 可能抛 StopIteration：
        // 在这里就地捕获它，返回 0 给 for 循环；其它异常继续向外抛。
        jmp_buf_t env;
        if (runtime_setjmp(&env) == 0) {
            runtime_push_exception(&env);
            runtime_call(out, &m, 0, 0);
            runtime_pop_exception();
            return 1;
        }
        if (exc_active && exc_type &&
            my_strcmp(exc_type, "StopIteration") == 0) {
            exc_active = 0;
            clear_exc_value();
            return 0;
        }
        runtime_reraise();
        return 0;
    }
}

// ============================================================
// free / store_clone / shutdown
// ============================================================
void runtime_new_buffer(Value* result, Value* size) {
    int64_t n = dll_to_int(size);
    if (n <= 0) n = 1;
    EclBuffer* b = (EclBuffer*)no_crt_alloc(sizeof(EclBuffer));
    b->size = n;
    b->data = (unsigned char*)no_crt_alloc((size_t)n);
    memset(b->data, 0, (uint64_t)n);
    result->tag = VAL_BUFFER;
    result->ptr = b;
}

void runtime_buffer_address(Value* result, Value* buf) {
    if (buf && buf->tag == VAL_STRUCT) {
        runtime_struct_address(result, buf);
        return;
    }
    if (buf && buf->tag == VAL_STR) {
        result->tag = VAL_INT;
        result->i = (int64_t)(uintptr_t)(buf->s ? buf->s : "");
        return;
    }
    result->tag = VAL_INT;
    result->i = (buf && buf->tag == VAL_BUFFER)
        ? (int64_t)(uintptr_t)((EclBuffer*)buf->ptr)->data : 0;
}

void runtime_free(Value* v) {
    // free 立刻物理释放该槽位指向的堆内存，并置为 null
    value_destroy(v);
    v->tag = VAL_NULL;
    v->i = 0;
}

void runtime_free_item(Value* container, Value* idx) {
    if (!container || !idx) return;
    if (container->tag == VAL_LIST || container->tag == VAL_TUPLE) {
        EclList* l = (EclList*)container->ptr;
        if (idx->tag == VAL_INT) {
            int64_t i = idx->i;
            if (i < 0) i += l->len;
            if (i >= 0 && i < l->len) {
                value_destroy(&l->items[i]);
                l->items[i].tag = VAL_NULL;
                l->items[i].i = 0;
            }
        }
    } else if (container->tag == VAL_DICT) {
        EclDict* d = (EclDict*)container->ptr;
        EclDictEntry* e = dict_find(d, *idx);
        if (e) {
            value_destroy(&e->val);
            e->val.tag = VAL_NULL;
            e->val.i = 0;
        }
    }
}

void runtime_free_attr(Value* obj, const char* name) {
    if (!obj) return;
    if (obj->tag == VAL_INSTANCE) {
        EclInstance* inst = (EclInstance*)obj->ptr;
        for (EclAttr* a = inst->attrs; a; a = a->next) {
            if (my_strcmp(a->name, name) == 0) {
                value_destroy(&a->value);
                a->value.tag = VAL_NULL;
                a->value.i = 0;
                return;
            }
        }
    } else if (obj->tag == VAL_DICT) {
        Value key;
        key.tag = VAL_STR;
        key.s = (char*)name;
        EclDictEntry* e = dict_find((EclDict*)obj->ptr, key);
        if (e) {
            value_destroy(&e->val);
            e->val.tag = VAL_NULL;
            e->val.i = 0;
        }
    }
}

void runtime_store_clone(Value* slot, Value* src) {
    // `<-` 语义：深拷贝。
    Value* dst = deref_ptr(slot);
    if (src->tag == VAL_NULL) {
        dst->tag = VAL_NULL;
        dst->i = 0;
        return;
    }
    *dst = value_clone(src);
}

// 编译器对新鲜临时值（new_buffer/字面量/构造器）发出的移动版本：
// 临时值本来就没有别的变量持有，直接移交所有权，避免克隆泄漏。
void runtime_store_move(Value* slot, Value* src) {
    Value* dst = deref_ptr(slot);
    if (src->tag == VAL_NULL) {
        dst->tag = VAL_NULL;
        dst->i = 0;
        return;
    }
    *dst = *src;
}

// 内部保留：绑定引用（with 资源 / 生成器状态恢复），不用于 `<-`。
void runtime_store_share(Value* slot, Value* src) {
    Value* dst = deref_ptr(slot);
    if (src->tag == VAL_NULL) { dst->tag = VAL_NULL; dst->i = 0; return; }
    *dst = *src;          // 直接共享，不 clone
}

void runtime_shutdown(void) {
    for (int i = 0; i < g_alloc_count; i++) {
        VirtualFree(g_allocs[i], 0, MEM_RELEASE);
    }
    g_alloc_count = 0;
}

// ============================================================
// dll_import：运行时动态调用
// ============================================================
uint64_t ecl_xmm0_result = 0;
extern uint64_t ecl_invoke(void* fn, uint64_t* slots, uint64_t types,
                           int64_t nargs);

#define DLL_MAX_LAYOUTS 64
#define DLL_MAX_FIELDS  32
#define DLL_MAX_LIBS    16

typedef struct {
    char name[64];
    int nfields;
    char ftype[DLL_MAX_FIELDS][32];
    char fname[DLL_MAX_FIELDS][32];
    int foffset[DLL_MAX_FIELDS];
    int fsize[DLL_MAX_FIELDS];
    int falign[DLL_MAX_FIELDS];
    int size, align, resolved, resolving;
} DllLayout;

static DllLayout dll_layouts[DLL_MAX_LAYOUTS];
static int dll_layout_count = 0;

typedef struct {
    char path[260];
    HANDLE handle;
} DllLib;
static DllLib dll_libs[DLL_MAX_LIBS];
static int dll_lib_count = 0;

static int dll_type_size(const char* t) {
    if (my_strcmp(t, "bool") == 0 || my_strcmp(t, "i32") == 0 ||
        my_strcmp(t, "float") == 0) return 4;
    return 8;
}
static int dll_type_align(const char* t) { return dll_type_size(t); }

static DllLayout* dll_find_layout(const char* name) {
    for (int i = 0; i < dll_layout_count; i++) {
        if (my_strcmp(dll_layouts[i].name, name) == 0) return &dll_layouts[i];
    }
    return 0;
}

static void dll_copy_name(char* dst, int cap, const char** pp, char stop1,
                          char stop2) {
    const char* p = *pp;
    int n = 0;
    while (*p && *p != stop1 && *p != stop2 && n < cap - 1) dst[n++] = *p++;
    dst[n] = 0;
    *pp = p;
}

static void dll_resolve_layout(DllLayout* L) {
    if (L->resolved) return;
    if (L->resolving) { L->resolved = 1; L->size = 0; L->align = 1; return; }
    L->resolving = 1;
    int off = 0, maxa = 1;
    for (int i = 0; i < L->nfields; i++) {
        int sz, al;
        DllLayout* sub = dll_find_layout(L->ftype[i]);
        if (sub) {
            dll_resolve_layout(sub);
            sz = sub->size;
            al = sub->align;
        } else {
            sz = dll_type_size(L->ftype[i]);
            al = dll_type_align(L->ftype[i]);
        }
        if (al < 1) al = 1;
        off = (off + al - 1) / al * al;
        L->foffset[i] = off;
        L->fsize[i] = sz;
        L->falign[i] = al;
        off += sz;
        if (al > maxa) maxa = al;
    }
    L->size = (off + maxa - 1) / maxa * maxa;
    L->align = maxa;
    L->resolving = 0;
    L->resolved = 1;
}

void runtime_dll_register_layouts(const char* spec) {
    dll_layout_count = 0;
    const char* p = spec;
    while (*p && dll_layout_count < DLL_MAX_LAYOUTS) {
        DllLayout* L = &dll_layouts[dll_layout_count++];
        memset(L, 0, sizeof(DllLayout));
        dll_copy_name(L->name, 64, &p, ':', ';');
        if (*p == ':') p++;
        while (*p && *p != ';' && L->nfields < DLL_MAX_FIELDS) {
            while (*p == ' ' || *p == ',') p++;
            if (*p == ';' || !*p) break;
            dll_copy_name(L->ftype[L->nfields], 32, &p, ' ', ',');
            while (*p == ' ') p++;
            dll_copy_name(L->fname[L->nfields], 32, &p, ',', ';');
            L->nfields++;
            while (*p == ' ') p++;
        }
        if (*p == ';') p++;
    }
    /* 全部登记后再解析，支持 struct 声明顺序任意/嵌套后声明 */
    for (int i = 0; i < dll_layout_count; i++) {
        dll_resolve_layout(&dll_layouts[i]);
    }
}

static wchar_t* dll_utf8_to_utf16(const char* s) {
    if (!s) s = "";
    int n = MultiByteToWideChar(CP_UTF8, 0, s, -1, 0, 0);
    if (n <= 0) return 0;
    wchar_t* w = (wchar_t*)no_crt_alloc((size_t)n * 2);
    if (!w) return 0;
    MultiByteToWideChar(CP_UTF8, 0, s, -1, w, n);
    return w;
}

static char* dll_utf16_to_utf8(const wchar_t* w) {
    if (!w) return my_strdup("");
    int n = WideCharToMultiByte(CP_UTF8, 0, w, -1, 0, 0, 0, 0);
    if (n <= 0) return my_strdup("");
    char* s = (char*)no_crt_alloc((size_t)n);
    if (!s) return my_strdup("");
    WideCharToMultiByte(CP_UTF8, 0, w, -1, s, n, 0, 0);
    return s;
}

// ============================================================
// 真 struct 值（缓冲区 + 编译期布局）
// ============================================================
static DllLayout* struct_layout(Value* st) {
    if (!st || st->tag != VAL_STRUCT) return 0;
    EclStruct* s = (EclStruct*)st->ptr;
    return s ? dll_find_layout(s->type_name) : 0;
}

static int struct_field_index(DllLayout* L, const char* name) {
    for (int i = 0; i < L->nfields; i++) {
        if (my_strcmp(L->fname[i], name) == 0) return i;
    }
    return -1;
}

void runtime_struct_new(Value* result, const char* name) {
    DllLayout* L = dll_find_layout(name);
    if (!L) {
        runtime_raise_error("TypeError: unknown struct type");
        result->tag = VAL_NONE;
        return;
    }
    EclStruct* s = (EclStruct*)no_crt_alloc(sizeof(EclStruct));
    s->type_name = my_strdup(name);
    s->size = L->size;
    s->data = (unsigned char*)no_crt_alloc((size_t)(L->size > 0 ? L->size : 1));
    memset(s->data, 0, (uint64_t)L->size);
    s->owned = 1;
    result->tag = VAL_STRUCT;
    result->ptr = s;
}

void runtime_struct_address(Value* result, Value* st) {
    result->tag = VAL_INT;
    result->i = 0;
    if (st && st->tag == VAL_STRUCT) {
        EclStruct* s = (EclStruct*)st->ptr;
        result->i = (int64_t)(uintptr_t)s->data;
    }
}

void runtime_struct_get_field(Value* out, Value* st, const char* name) {
    DllLayout* L = struct_layout(st);
    if (!L) { out->tag = VAL_NONE; out->i = 0; return; }
    int idx = struct_field_index(L, name);
    if (idx < 0) {
        runtime_raise_error("AttributeError: struct has no such field");
        out->tag = VAL_NONE;
        return;
    }
    EclStruct* s = (EclStruct*)st->ptr;
    unsigned char* p = s->data + L->foffset[idx];
    const char* t = L->ftype[idx];
    if (my_strcmp(t, "bool") == 0) {
        out->tag = VAL_BOOL; out->i = *(int32_t*)p != 0;
    } else if (my_strcmp(t, "i32") == 0) {
        out->tag = VAL_I32; out->i = *(int32_t*)p;
    } else if (my_strcmp(t, "i64") == 0) {
        out->tag = VAL_I64; out->i = *(int64_t*)p;
    } else if (my_strcmp(t, "int") == 0) {
        out->tag = VAL_INT; out->i = *(int64_t*)p;
    } else if (my_strcmp(t, "float") == 0) {
        out->tag = VAL_FLOAT; out->f = *(float*)p;
    } else if (my_strcmp(t, "double") == 0) {
        out->tag = VAL_DOUBLE; out->f = *(double*)p;
    } else if (my_strcmp(t, "ptr") == 0) {
        out->tag = VAL_INT; out->i = (int64_t)(intptr_t)(*(void**)p);
    } else if (my_strcmp(t, "str") == 0) {
        char* sval = *(char**)p;
        out->tag = VAL_STR; out->s = my_strdup(sval ? sval : "");
    } else if (my_strcmp(t, "wstr") == 0) {
        out->tag = VAL_WSTR;
        out->ptr = *(void**)p;
    } else if (my_strcmp(t, "cstr") == 0) {
        out->tag = VAL_STR;
        out->s = my_strdup(*(char**)p ? *(char**)p : "");
    } else {
        DllLayout* sub = dll_find_layout(t);
        if (sub) {
            EclStruct* ns = (EclStruct*)no_crt_alloc(sizeof(EclStruct));
            ns->type_name = my_strdup(t);
            ns->data = p;
            ns->size = sub->size;
            ns->owned = 0;
            out->tag = VAL_STRUCT;
            out->ptr = ns;
        } else {
            out->tag = VAL_NONE; out->i = 0;
        }
    }
}

void runtime_struct_set_field(Value* st, const char* name, Value* v) {
    DllLayout* L = struct_layout(st);
    if (!L) return;
    int idx = struct_field_index(L, name);
    if (idx < 0) {
        runtime_raise_error("AttributeError: struct has no such field");
        return;
    }
    EclStruct* s = (EclStruct*)st->ptr;
    unsigned char* p = s->data + L->foffset[idx];
    const char* t = L->ftype[idx];
    if (my_strcmp(t, "bool") == 0) {
        *(int32_t*)p = dll_to_int(v) != 0;
    } else if (my_strcmp(t, "i32") == 0) {
        *(int32_t*)p = (int32_t)dll_to_int(v);
    } else if (my_strcmp(t, "i64") == 0 || my_strcmp(t, "int") == 0) {
        *(int64_t*)p = dll_to_int(v);
    } else if (my_strcmp(t, "float") == 0) {
        *(float*)p = (float)dll_to_double(v);
    } else if (my_strcmp(t, "double") == 0) {
        *(double*)p = dll_to_double(v);
    } else if (my_strcmp(t, "ptr") == 0) {
        *(void**)p = (void*)(intptr_t)dll_to_int(v);
    } else if (my_strcmp(t, "str") == 0 || my_strcmp(t, "cstr") == 0) {
        char* old = *(char**)p;
        no_crt_free(old);
        *(char**)p = (v && v->tag == VAL_STR) ? my_strdup(v->s) : my_strdup("");
    } else if (my_strcmp(t, "wstr") == 0) {
        wchar_t* old = *(wchar_t**)p;
        no_crt_free(old);
        wchar_t* dst = 0;
        if (v && v->tag == VAL_WSTR) {
            wchar_t* src = (wchar_t*)v->ptr;
            int64_t n = 0; while (src && src[n]) n++;
            dst = (wchar_t*)no_crt_alloc((size_t)(n + 1) * 2);
            for (int64_t i = 0; i <= n; i++) dst[i] = src[i];
        } else if (v && v->tag == VAL_STR) {
            dst = dll_utf8_to_utf16(v->s);
        } else {
            dst = dll_utf8_to_utf16("");
        }
        *(wchar_t**)p = dst;
    }
}

// DLL 导出边界：C wchar_t* -> ECL UTF-8；ECL UTF-8 -> C wchar_t*
char* runtime_export_from_wide(const wchar_t* w) {
    return dll_utf16_to_utf8(w);
}
wchar_t* runtime_export_to_wide(Value* v) {
    if (!v || v->tag != VAL_STR) return dll_utf8_to_utf16("");
    return dll_utf8_to_utf16(v->s);
}

static int64_t dll_to_int(Value* v) {
    if (!v) return 0;
    switch (v->tag) {
        case VAL_INT: case VAL_I64: case VAL_I32: case VAL_BOOL:
            return v->i;
        case VAL_FLOAT: case VAL_DOUBLE:
            return (int64_t)v->f;
        case VAL_STR: {
            int64_t r = 0; int neg = 0; const char* s = v->s;
            if (*s == '-') { neg = 1; s++; }
            while (*s >= '0' && *s <= '9') { r = r * 10 + (*s - '0'); s++; }
            return neg ? -r : r;
        }
        default: return 0;
    }
}
static double dll_to_double(Value* v) {
    if (!v) return 0.0;
    switch (v->tag) {
        case VAL_FLOAT: case VAL_DOUBLE: return v->f;
        case VAL_INT: case VAL_I64: case VAL_I32: case VAL_BOOL:
            return (double)v->i;
        default: return 0.0;
    }
}

static char* dll_fill_struct(DllLayout* L, Value* v) {
	char* buf = (char*)no_crt_alloc((size_t)(L->size > 0 ? L->size : 1));
	if (!buf) return 0;
	memset(buf, 0, (size_t)L->size);
	if (!v || v->tag != VAL_DICT) return buf;
	EclDict* d = (EclDict*)v->ptr;
	for (int i = 0; i < L->nfields; i++) {
		Value key;
		key.tag = VAL_STR;
		key.s = L->fname[i];
		EclDictEntry* e = dict_find(d, key);
		if (!e) continue;
		Value* fv = &e->val;
		char* dst = buf + L->foffset[i];
		const char* t = L->ftype[i];
		DllLayout* sub = dll_find_layout(t);
		if (sub) {
			char* nested = dll_fill_struct(sub, fv);
			if (nested) memcpy(dst, nested, (uint64_t)sub->size);
		}
		else if (my_strcmp(t, "bool") == 0 || my_strcmp(t, "i32") == 0) {
			*(int32_t*)dst = (int32_t)dll_to_int(fv);
		}
		else if (my_strcmp(t, "i64") == 0 || my_strcmp(t, "int") == 0) {
			*(int64_t*)dst = dll_to_int(fv);
		}
		else if (my_strcmp(t, "float") == 0) {
			*(float*)dst = (float)dll_to_double(fv);
		}
		else if (my_strcmp(t, "double") == 0) {
			*(double*)dst = dll_to_double(fv);
		}
		else if (my_strcmp(t, "str") == 0) {
			if (fv->tag == VAL_STR) {
				wchar_t* w = dll_utf8_to_utf16(fv->s);
				if (!w) {
					runtime_raise_error("RuntimeError: failed to convert struct str field to UTF-16");
				}
				*(wchar_t**)dst = w;
			}
		}
		else if (my_strcmp(t, "cstr") == 0) {
			if (fv->tag == VAL_STR) *(char**)dst = fv->s;
		}
		else if (my_strcmp(t, "ptr") == 0) {
			*(void**)dst = (void*)(intptr_t)dll_to_int(fv);
		}
	}
	return buf;
}

/* 校验 struct 缓冲区中指定字段是否非 NULL（用于必填指针字段） */
static void dll_check_nonnull(DllLayout* L, char* buf, const char* field,
                              const char* struct_name) {
	int idx = struct_field_index(L, field);
	if (idx < 0) return;
	char* p = buf + L->foffset[idx];
	if (*(void**)p == 0) {
		char mbuf[192];
		char* msg = "ValueError: struct missing required field ";
		char* q = mbuf;
		while (*msg) *q++ = *msg++;
		const char* n1 = struct_name;
		while (*n1 && q < mbuf + 150) *q++ = *n1++;
		*q++ = '.';
		const char* n2 = field;
		while (*n2 && q < mbuf + 185) *q++ = *n2++;
		*q = 0;
		runtime_raise_error(mbuf);
	}
}

static void dll_dict_set_str(Value* dict, const char* key, Value* val) {
    Value k;
    k.tag = VAL_STR;
    k.s = (char*)key;
    runtime_dict_set(dict, &k, val);
}

static void dll_read_struct(DllLayout* L, char* buf, Value* dict) {
    for (int i = 0; i < L->nfields; i++) {
        char* src = buf + L->foffset[i];
        const char* t = L->ftype[i];
        Value out;
        DllLayout* sub = dll_find_layout(t);
        if (sub) {
            out.tag = VAL_DICT;
            out.ptr = dict_new();
            dll_read_struct(sub, src, &out);
        } else if (my_strcmp(t, "bool") == 0) {
            out.tag = VAL_BOOL;
            out.i = (*(int32_t*)src) != 0;
        } else if (my_strcmp(t, "i32") == 0) {
            out.tag = VAL_I32;
            out.i = (int32_t)(*(int32_t*)src);
        } else if (my_strcmp(t, "i64") == 0 || my_strcmp(t, "int") == 0) {
            out.tag = (my_strcmp(t, "i64") == 0) ? VAL_I64 : VAL_INT;
            out.i = *(int64_t*)src;
        } else if (my_strcmp(t, "float") == 0) {
            out.tag = VAL_FLOAT;
            out.f = (double)(*(float*)src);
        } else if (my_strcmp(t, "double") == 0) {
            out.tag = VAL_DOUBLE;
            out.f = *(double*)src;
        } else if (my_strcmp(t, "str") == 0) {
            out.tag = VAL_STR;
            out.s = dll_utf16_to_utf8(*(wchar_t**)src);
        } else if (my_strcmp(t, "cstr") == 0) {
            char* s = *(char**)src;
            out.tag = VAL_STR;
            out.s = my_strdup(s ? s : "");
        } else if (my_strcmp(t, "ptr") == 0) {
            out.tag = VAL_INT;
            out.i = (int64_t)(intptr_t)(*(void**)src);
        } else {
            out.tag = VAL_NONE;
            out.i = 0;
        }
        dll_dict_set_str(dict, L->fname[i], &out);
    }
}

static HANDLE dll_load_lib(const char* path) {
    for (int i = 0; i < dll_lib_count; i++) {
        if (my_strcmp(dll_libs[i].path, path) == 0) return dll_libs[i].handle;
    }
    HANDLE h = LoadLibraryW(dll_utf8_to_utf16(path));
    if (!h) {
        char buf[512];
        char* msg = "DllNotFoundError: failed to load DLL '";
        char* p = buf;
        while (*msg) *p++ = *msg++;
        while (*path) *p++ = *path++;
        *p++ = '\'';
        *p = 0;
        runtime_raise_error(buf);
        return 0;
    }
    if (dll_lib_count < DLL_MAX_LIBS) {
        DllLib* lib = &dll_libs[dll_lib_count++];
        int n = 0;
        while (path[n] && n < 259) { lib->path[n] = path[n]; n++; }
        lib->path[n] = 0;
        lib->handle = h;
    }
    return h;
}

void runtime_dll_call(Value* dest, const char* spec, Value** args, int64_t nargs) {
	char path[260], fname[128], ret[32];
	const char* p = spec;
	dll_copy_name(path, 260, &p, '|', '|');
	if (*p == '|') p++;
	dll_copy_name(fname, 128, &p, '|', '|');
	if (*p == '|') p++;
	dll_copy_name(ret, 32, &p, '|', '|');
	if (*p == '|') p++;
	char ptypes[16][32];
	int pmods[16];
	int np = 0;
	while (*p && np < 16) {
		dll_copy_name(ptypes[np], 32, &p, ':', ';');
		pmods[np] = 0;
		if (*p == ':') {
			p++;
			char mod[16];
			dll_copy_name(mod, 16, &p, ';', '|');
			if (my_strcmp(mod, "ptr") == 0) pmods[np] = 1;
			else if (my_strcmp(mod, "in") == 0) pmods[np] = 2;
			else if (my_strcmp(mod, "out") == 0) pmods[np] = 3;
		}
		np++;
		if (*p == ';') p++;
	}
	if (nargs != np) runtime_raise_error("TypeError: DLL argument count mismatch");
	HANDLE h = dll_load_lib(path);
	void* fn = GetProcAddress(h, fname);
	if (!fn) {
		char buf[256];
		char* msg = "AttributeError: DLL function not found '";
		char* q = buf;
		while (*msg) *q++ = *msg++;
		p = fname;
		while (*p) *q++ = *p++;
		*q++ = '\'';
		*q = 0;
		runtime_raise_error(buf);
		return;
	}
	uint64_t slots[32];
	uint64_t types = 0;
	char* struct_bufs[32];
	Value* struct_dicts[32];
	int struct_mods[32];
	DllLayout* struct_layouts[32];
	int struct_count = 0;
	uint64_t allocs[64];
	int alloc_count = 0;
	for (int i = 0; i < np; i++) {
		const char* t = ptypes[i];
		int mod = pmods[i];
		Value* v = args[i];
		DllLayout* L = dll_find_layout(t);
		if (!L) {
			/* 未注册 struct：不再静默传 NULL（会把 NULL 传给 DLL 直接崩进程），
			   只有确实是基础类型时才继续走后面的分支 */
			int is_base = 0;
			static const char* base_types[] = {
				"bool", "i32", "i64", "int", "float", "double",
				"str", "wstr", "cstr", "ptr", 0
			};
			for (int b = 0; base_types[b]; b++) {
				if (my_strcmp(t, base_types[b]) == 0) { is_base = 1; break; }
			}
			if (!is_base) {
				char buf[128];
				char* msg = "TypeError: dll argument type is not a registered struct: '";
				char* q = buf;
				while (*msg) *q++ = *msg++;
				const char* n = t;
				while (*n && q < buf + 110) *q++ = *n++;
				*q++ = '\'';
				*q = 0;
				runtime_raise_error(buf);
				return;
			}
		}
		if (L) {
			char* buf;
			if (mod == 3) {
				buf = (char*)no_crt_alloc((size_t)(L->size > 0 ? L->size : 1));
				memset(buf, 0, (size_t)L->size);
			} else {
				buf = dll_fill_struct(L, v);
				/* 必填指针字段校验：传 NULL 会直接崩在被调 DLL 里 */
				if (buf && my_strcmp(t, "OPENFILENAMEW") == 0) {
					dll_check_nonnull(L, buf, "lpstrFile", t);
				}
			}
			allocs[alloc_count++] = (uint64_t)(uintptr_t)buf;
			if (mod == 0 && (L->size == 1 || L->size == 2 || L->size == 4 || L->size == 8)) {
				/* 小结构体按值放在整数寄存器里 */
				if (L->size == 1) slots[i] = *(uint8_t*)buf;
				else if (L->size == 2) slots[i] = *(uint16_t*)buf;
				else if (L->size == 4) slots[i] = *(uint32_t*)buf;
				else slots[i] = *(uint64_t*)buf;
			} else {
				slots[i] = (uint64_t)(uintptr_t)buf;
			}
			if (mod == 1 || mod == 3) {
				struct_bufs[struct_count] = buf;
				struct_dicts[struct_count] = v;
				struct_mods[struct_count] = mod;
				struct_layouts[struct_count] = L;
				struct_count++;
			}
			types |= 0ULL << (i * 2);
		}
		else if (my_strcmp(t, "float") == 0) {
			float f = (float)dll_to_double(v);
			uint32_t bits;
			memcpy(&bits, &f, 4);
			slots[i] = bits;
			if (i < 4) types |= 1ULL << (i * 2);
		}
		else if (my_strcmp(t, "double") == 0) {
			double d = dll_to_double(v);
			memcpy(&slots[i], &d, 8);
			if (i < 4) types |= 2ULL << (i * 2);
		}
		else if (my_strcmp(t, "str") == 0) {
			wchar_t* w = (v && v->tag == VAL_STR) ? dll_utf8_to_utf16(v->s) : dll_utf8_to_utf16("");
			allocs[alloc_count++] = (uint64_t)(uintptr_t)w;
			slots[i] = (uint64_t)(uintptr_t)w;
		}
		else if (my_strcmp(t, "wstr") == 0) {
			if (v && v->tag == VAL_WSTR) {
				slots[i] = (uint64_t)(uintptr_t)v->ptr;
			} else {
				wchar_t* w = dll_utf8_to_utf16(
					(v && v->tag == VAL_STR) ? v->s : "");
				allocs[alloc_count++] = (uint64_t)(uintptr_t)w;
				slots[i] = (uint64_t)(uintptr_t)w;
			}
		}
		else if (my_strcmp(t, "cstr") == 0) {
			if (v && v->tag == VAL_INT) {
				slots[i] = (uint64_t)v->i;
			} else {
				const char* s = (v && v->tag == VAL_STR) ? v->s : "";
				slots[i] = (uint64_t)(uintptr_t)s;
			}
		}
		else if (my_strcmp(t, "ptr") == 0) {
			slots[i] = (uint64_t)dll_to_int(v);
		}
		else {
			slots[i] = (uint64_t)dll_to_int(v);
		}
	}
	uint64_t raw = ecl_invoke(fn, slots, types, np);
	for (int i = 0; i < struct_count; i++) {
		if (struct_dicts[i] && struct_dicts[i]->tag == VAL_DICT) {
			dll_read_struct(struct_layouts[i], struct_bufs[i], struct_dicts[i]);
		}
	}
	(void)allocs;
	(void)alloc_count;
	if (my_strcmp(ret, "none") == 0) {
		dest->tag = VAL_NONE;
		dest->i = 0;
	}
	else if (my_strcmp(ret, "bool") == 0) {
		dest->tag = VAL_BOOL;
		dest->i = (int32_t)raw != 0;
	}
	else if (my_strcmp(ret, "i32") == 0) {
		dest->tag = VAL_I32;
		dest->i = (int32_t)raw;
	}
	else if (my_strcmp(ret, "i64") == 0) {
		dest->tag = VAL_I64;
		dest->i = (int64_t)raw;
	}
	else if (my_strcmp(ret, "int") == 0) {
		dest->tag = VAL_INT;
		dest->i = (int64_t)raw;
	}
	else if (my_strcmp(ret, "float") == 0) {
		float f;
		uint32_t bits = (uint32_t)ecl_xmm0_result;
		memcpy(&f, &bits, 4);
		dest->tag = VAL_FLOAT;
		dest->f = (double)f;
	}
	else if (my_strcmp(ret, "double") == 0) {
		double d;
		memcpy(&d, &ecl_xmm0_result, 8);
		dest->tag = VAL_DOUBLE;
		dest->f = d;
	}
	else if (my_strcmp(ret, "str") == 0) {
		dest->tag = VAL_STR;
		dest->s = dll_utf16_to_utf8((const wchar_t*)(uintptr_t)raw);
	}
	else if (my_strcmp(ret, "cstr") == 0) {
		const char* s = (const char*)(uintptr_t)raw;
		dest->tag = VAL_STR;
		dest->s = my_strdup(s ? s : "");
	}
	else if (my_strcmp(ret, "ptr") == 0) {
		dest->tag = VAL_INT;
		dest->i = (int64_t)raw;
	}
	else {
		dest->tag = VAL_NONE;
		dest->i = 0;
	}
}


// ============================================================
// 入口
// ============================================================
__declspec(noreturn) void startup(void);
extern int main(void);
__declspec(noreturn) void startup(void) {
    int r = main();
    runtime_shutdown();
    ExitProcess((DWORD)r);
}