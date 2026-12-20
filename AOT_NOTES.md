# ECL 0.1.0 实现说明

本目录是 ECL（Easy Control Language）解释器 + AOT 原生编译器。

## 运行

```powershell
python ecl.py run example/general_test.ecl     # 解释执行
python ecl.py run example/dll_test.ecl         # dll_import 示例
python ecl.py run example/ask_dialog.ecl       # 是/否询问框
python ecl.py run example/file_dialog.ecl      # 文件选择框（纯 ECL + struct）
python ecl.py example/general_test.ecl         # 同上（旧写法）
python ecl.py                                  # REPL
python ecl.py compile example/simple.ecl --target asm
python ecl.py compile example/simple.ecl --target exe
python ecl.py compile example/simple.ecl --target dll
python ecl.py compile example/fs.ecl --target dll
python ecl.py compile example/fs.ecl --target dll --remove-output
python ecl.py run example/fs_usage.ecl
```

- `example/testdll.c` 是示例 DLL 的源码；`example/testdll.dll` 已随目录提供。
  重新编译：`python example/build_testdll.py`（需要 MSVC）。
- `example/test.ecl` 是 `--target dll` 的导出示例；`example/simple.ecl` 是加载它的宿主示例。
- `compile --target asm` 只需要项目目录内的 `uasm64.exe`。
- `compile --target exe/dll` 使用项目目录内的 `uasm64.exe` + `lld-link.exe` 完成汇编/链接。
  `runtime.c` 由项目目录内的 `clang-cl.exe` 编译（`cl.exe` 仅作为后备）。
  没有编译器时，如果已有 `runtime.obj`，会直接使用预编译对象。
- `compile --target dll` 生成无 CRT 的 `.dll`，只导出 `public def` 的顶层函数
  （C ABI 包装 + `.def`）；同时生成 `.lib` / `.exp`。
- `compile --remove-output` 在成功链接后删除本次生成的中间文件
  （`.asm` / `.obj` / `.def` / `.lib` / `.exp` / `.eclc`），只保留最终 `.exe` / `.dll`。
  `--target asm` 时保留 `.asm`，只清理编译缓存。
- AOT 运行时会动态加载 `ucrtbase.dll`（Windows 自带）里的 `_gcvt` / `strtod` / `sqrt`，
  用于生成和 Python `repr` 一致的“最短 round-trip”浮点字符串。
- `run --no-dll` / REPL 的 `--no-dll` 会禁用 `dll_import`。
- `.eclc` 缓存会检查源文件内容 hash，以及源文件、被 `import` 的模块与缓存的
  修改时间：任一源文件比缓存新就自动重编。
  `--used-cache` 强制使用现有缓存（即使 `.ecl` 已更新）。
  `--no-cache` 完全跳过缓存；两者同时给出时以 `--no-cache` 为准。

## 测试

```powershell
cd test
python test_all.py        # 对 test1..test18 各跑一遍：AOT 与解释器逐行比对
```

`test_all.py` 对每个 `testN.ecl`：`compile --remove-output -o temp/testN.exe` →
跑 exe 取 stdout → `ecl.py run` 同一份源码取 stdout → 两份输出逐行比对
（统一 CRLF/LF：解释器走 Python 文本流是 CRLF，AOT 直接写 LF）。
`test11` / `test12` 是**预期编译失败**的负例，脚本改为断言编译失败 +
报错信息里含约定文本。exe 和两份 stdout 都落在 `test/temp/`。

`test/ecl` 脚本全部基于 `test/unittest.ecl` 的 `check(name, cond)` / `finish()`，
输出统一是 `[PASS] …` + `通过: N 失败: 0` + `ALL TESTS PASSED`：

| 文件 | 内容 | 项数 |
| --- | --- | --- |
| `test/test1.ecl` | 主回归（语言各节，含 `code().run()`） | 65 |
| `test/test2.ecl` | 边界回归（重载/with/闭包/range） | 9 |
| `test/test3.ecl` | `__asm__` 最小 ABI（rcx 写返回值） | 3 |
| `test/test4.ecl` | `__asm__` 参数 ABI（rcx/rdx/r8、16 字节步长、str tag） | 5 |
| `test/test5.ecl` | `__asm__` 编译期求值（for 拼接 + print 副作用） | 3 |
| `test/test6.ecl` | `__asm__` 综合（多实参/零实参/普通方法混用） | 6 |
| `test/test7.ecl` | `__exec__` + `__asm__` 双模式（两条路径互斥） | 3 |
| `test/test8.ecl` | 类方法默认参数（`__init__`/普通方法/`__str__`） | 6 |
| `test/test9.ecl` | str 码点语义 / list·str 重复 / slice / chr·ord | 12 |
| `test/test10.ecl` | 下标越界 / 缺 key / 不可下标异常 | 10 |
| `test/test11.ecl` | 负例：`__asm__` 返回 int（有 `-> str` 注解） | 期望编译失败 |
| `test/test12.ecl` | 负例：`__asm__` 返回 int（无注解，A3 兜底） | 期望编译失败 |
| `test/test13.ecl` | 默认参数（字面量 / `None` / 表达式 / 类方法） | 10 |
| `test/test14.ecl` | 自定义异常类型（raise / except / 基类链 / `as e`） | 16 |
| `test/test15.ecl` | `is` / `is not`（isinstance 语义，内置类型 + 类链 + 异常） | 50 |
| `test/test16.ecl` | 泛型函数（编译期特化成 `max2__int` / `max2__float`） | 30 |
| `test/test17.ecl` | 负例：泛型函数拒绝 `any` 实参 | 期望编译失败 |
| `test/test18.ecl` | 负例：实参类型不在泛型白名单里 | 期望编译失败 |

另外 `self_hosting/` 下是用 ECL 重写工具链的移植（见 `self_hosting/README.md`），
`python self_hosting/test_token_parse.py` 会把 ECL 版词法器与 Python 版逐
token 对比。

`test1` ～ `test10` 的测试类都同时写了 `__exec__`（解释执行走它）和
`__asm__`（AOT 走内联），所以同一份脚本两种模式都能跑、输出逐行相同；
`test5` / `test6` 的 `[compile-time] …` 只出现在 AOT **编译**输出里，
不属于运行输出，因此不影响比对。

`test11` / `test12` 是例外：它们只有 `__asm__`，因为要测的就是**编译期报错**
（`test11` 来自检查器的返回类型检查，`test12` 来自 `asm.py` 求值时的
「必须返回 str」）。里面的 `check` / `finish` 永远不会执行，只为保持格式统一。
`test12` 不能补 `__exec__`：补上之后 `run` 模式会回退到 `__exec__` 并成功运行，
它就不再是负例了。

回归前请确认 `uasm64.exe`、`lld-link.exe` 和 `clang-cl.exe`（或已有
`runtime.obj`）存在；缺工具时 `compile` 会直接失败。

## AOT 架构

`token_parse → ast_parse → checker → compiler(IR) → asm.py(汇编) → uasm64/lld-link`
配合 `runtime.c` 的动态值运行时（Value 标签 + BigInt + list/dict/class/instance +
异常 setjmp）。解释器路径是同一份 IR 交 `vm.py` 执行。

### 函数局部变量 / 默认参数

- **局部变量**：函数体里被赋值的名字（除参数外）也是局部变量，和解释器一致
  （VM 的 `set_var`：赋值优先写当前作用域、不隐式改全局）。`asm.py` 在
  `_gen_value_function` 里预先扫描 `store`/`store_move`/`store_share`/`free_var`，给这些
  名字分配栈槽，并在进入函数时把同名全局槽的当前值拷进来（等价于「没赋值时
  读全局」）。想改全局就得显式写 `global.x <-`。
- **默认参数**：`compiler._clean_params` 里，默认值能折叠成常量就存常量
  （缓存友好），否则编译成表达式、在**定义处**求值一次并存入 `('tmp', 临时变量)`；
  `asm.py::_emit_defaults_array` / `vm.py::_resolve_defaults` 负责把它落到
  栈数组 / `EclFunction.defaults`。所以默认值可以是 `g + 1`、`f()` 之类，
  语义和 Python 一样「只算一次」。带默认参数的函数不做 int 特化。

### 泛型函数（编译期特化）

`def T[int, float] max2(T a, T b) -> T:` 是模板，不进 `Program.body`，而是放在
`Program.generic_templates` 里（解析器在 `parse()` 顶层就把它摘出去了）。
调用点 `max2(3, 7)` 由 `compiler.compile_generic_call` 处理：

1. 先编译实参，拿到每个实参的编译期类型（`get_type` / `_static_type` 兜底）；
2. 并进占位符 `T` 的具体类型（int+float → float；`any`/推理失败直接报错），
   再和白名单比对；
3. `_specialize_generic` 用 `copy.deepcopy` 克隆模板，`_substitute_types` 只替换
   AST 里的**类型字段**（`type_name` / `return_type` / params 的 `type` …），
   不碰字符串字面量，然后把函数改名成 `max2__int` 交给 `compile_func_def`；
4. 特化结果按 `(泛型名, 具体类型)` 缓存，先登记再编函数体，所以递归/互相调用
   都命中同一份特化，不会无限展开（超过 50 层报「泛型特化层级过深」）。

生成的特化函数落在**根**编译器（`_root()`）的顶层 IR 里，所以从任何函数体里
第一次用到时都会被定义在所有后续代码之前执行。`.eclc` 里存的就是特化后的普通
函数（`IR_VERSION` 因此 +1 到 5，新增 `pos` 指令后又到 6），解释执行和 AOT
共用同一份特化结果；AOT 下
它们就是普通 `func`，走裸汇编。

另外把 AOT 的**函数入口参数转换**修对了：`asm.py` 在函数入口对声明了
`float`/`bool`/`int` 等类型的参数发 `runtime_convert`，且 out 与 src 是同一个
栈槽；`runtime_convert` 以前先改标签再读标签，导致 `f(float x)` 收到 int 时
拿到的是「整数位模式当 double 看」（`half(4)` 输出 `2e-323`）。现在
`runtime_convert` / `runtime_float` / `runtime_bool` 都先把源值拷一份再写结果。

### 运行时错误定位（行号 / 列号）

- 编译器在**每条语句**、以及每个**调用 / 下标表达式**前发一条 `('pos', 行, 列)`
  IR 指令（`compile_stmt` / `compile_expr` 的 Call、Subscript 分支）。
- 解释器：`VM` 执行 `pos` 时记下 `cur_line` / `cur_col`；`VM.run` 捕获
  `EclException` 时调用 `e.set_position(...)` 补上位置（异常构造时还不知道位置）。
  `EclException.__str__` 保持「类型: 消息」，位置只在 `format_with_pos()` 里出现，
  由 `ecl.py` 打印崩溃行时使用——这样 ECL 代码里的 `str(e)` 仍与 AOT 一致。
- AOT：`asm.py::gen_pos` 生成 `runtime_set_pos(line, col)` 调用；`runtime.c` 记录
  `cur_line` / `cur_col`，`runtime_raise_error` 与 `report_unhandled` 打印
  `[行 X, 列 Y] `。`write_pos()` 用 `itoa10` 拼数字，中文部分按 UTF-8 字节数写。
- 输出形态（两端一致，前缀各按自己的风格）：
  - 解释器 `运行时错误: [行 2, 列 8] IndexError: list index out of range`
  - AOT `Unhandled Exception: [行 2, 列 8] IndexError: list index out of range`
- 顺带对齐的几处解释器/AOT 差异：
  - 下标越界 / 缺 key 的解释器消息去掉「下标访问错误: 」前缀，与 AOT 文本一致；
  - `AOT` 调用非可调用对象从「静默返回 none」改成 `TypeError: 对象不可调用`
    （和解释器一致，也暴露了 `list.clear()` 这类方法在 AOT 里缺失的问题）；
  - `list.clear()` 补进 AOT 运行时（`builtin_list_clear`）；
  - AOT 的除零错误消息补上 `除零错误`（原来只有类型名）；
  - `ecl.py run` 遇到运行时错误退出码改为 1（原来看起来「成功」）；
  - `run` 命中缓存那条路径原来会 `traceback.print_exc()` 打印 Python 栈，已删。
- 回归：`test_all.py` 的 `CRASH_CASES` 会跑两个必崩的小程序，断言 AOT 和解释器
  的报错里都出现 `[行 2, 列 8]` / `[行 2, 列 11]`。
- **debug / release（仅 AOT）**：`compile --release` 时编译器（`Compiler.release`）
  的 `_emit_pos` 直接不发 `pos` 指令，于是既没有 `runtime_set_pos` 调用，
  运行时 `cur_line` 一直是 0、`write_pos()` 什么都不打印：
  - debug（默认）：`Unhandled Exception: [行 2, 列 8] IndexError: ...`
  - release：`Unhandled Exception: IndexError: ...`
  - `run`（解释执行）永远是 debug，`--release` 只挂在 `compile` 子命令上。
  - `.eclc` header 的 flags 用 bit1 记 release，`is_valid` / `read_eclc` 都会校验，
    同一个输出路径下 debug 与 release 缓存不会互相命中（会重编）。
  - **runtime.c 也按模式分别编译**：release 时 clang-cl 多带 `/DECL_RELEASE`，
    `runtime.c` 里 `cur_line` / `cur_col` / `write_pos()` 整块用
    `#ifdef ECL_RELEASE` 排除（`runtime_set_pos` 保留成空函数，便于混链），
    产物是独立的 `runtime.release.obj`（debug 用 `runtime.obj`），
    两者按 mtime 各自增量重建；找不到 C 编译器时退回用另一份 .obj 并告警。
  - 实测（test16）：debug exe 118784 B → release **115712 B**；
    release exe 里连 "行" / "列" 这两个字的字面量都搜不到，
    而 debug exe 里在（`write_pos` 的格式串）。`runtime.release.obj` 也比
    `runtime.obj` 小约 1.1 KB。

### struct / dll_import

- `struct` 在 ECL 里就是普通 `dict`；AOT 在 `.data` 里生成布局描述，由
  `runtime_dll_register_layouts` 按 C 对齐规则计算字段偏移。
- `dll_import` 在 AOT 中不参与链接：调用点生成
  `path|函数|返回类型|参数:修饰符` 描述串，运行时 `LoadLibraryW` + `GetProcAddress`，
  用 `setjmp.asm` 的 `ecl_invoke` 按 Windows x64 ABI（rcx/rdx/r8/r9 + xmm0-3，
  第 5 个起走栈）完成动态调用。`str` 做 UTF-8 与 UTF-16 转换，`cstr` 直接传
  UTF-8 指针，`ptr`/`out` 结构体在调用后写回 dict。
- `--target dll` 为每个 `public def` 生成 `ecl_export_<name>` 包装：把 C ABI
  参数转成 ECL `Value`，调用原函数，再按返回类型转换（`str` 转 `wchar_t*`）。
  `.def` 把导出名映射到包装符号；`private def` 不导出。
- DLL 用 `/NOENTRY` 链接，没有 DllMain；导出包装在第一次被调用时执行一次 `main`，
  完成常量、全局变量、函数定义和 struct 布局注册，因此导出函数中的常量、全局变量
  与解释器行为一致。
- `example/fs.ecl` 是纯 ECL 文件系统库（`CreateFileW`/`FindFirstFileW` 等）。
  `example/fs_usage.ecl` 是它的使用测试脚本；`tests/test_fs.py` 会编译成 DLL
  并在解释器与 AOT 下逐字节比对输出。

### 值语义（AOT 运行时，与解释器对齐）

- `str` 的 `len()` / 下标 `s[i]` / `for c in s` / `list(s)` / `slice(s, a, b)`
  都按 UTF-8 **码点**计算（`utf8_len` / `utf8_at` / `push_str_chars`），
  不是字节偏移；`slice` 对 `str` 返回 `str`，对 list/tuple 返回 list。
  下标越界抛 `IndexError`（与解释器一致）。
- `list * int` / `str * int` 在 `runtime_mul` 里实现（`n <= 0` 得空结果），
  两侧顺序都支持（`2 * "ab"` 也行）；重复结果超过 1 GiB 时报
  `RuntimeError: 列表重复后过大`（防止长度溢出、失控分配）。
- 类方法的默认参数：`gen_class` 用 `asm.py::_emit_defaults_array`（与顶层函数
  共用同一套 Value 数组布局）铺好默认值，注册完方法后由
  `runtime_class_method_defaults` 拷进 `EclMethod.defaults`；`call_bound`
  在 `__init__`、普通方法、`__str__` 等所有方法调用点都会补齐默认值。
- 下标越界 / 缺 key 的异常与解释器一致：`list[i]`、`tuple[i]`、`str[i]`、
  `buffer[i]` 越界抛 `IndexError`（赋值用 `list assignment index out of range`），
  `dict[k]` 缺 key 抛 `KeyError`（消息带 key，如 `KeyError: 'missing'`），
  对不可下标的对象下标抛 `TypeError`；下标可以是 `int` / `i64` / `i32` / `bool`。
- 自定义异常类型（`class MyErr(Exception)`）：`runtime_raise_value` 收到
  `VAL_INSTANCE` 时把实例存进 `exc_value`、类型名取类名、消息取 `str(实例)`
  （走类的 `__str__`）；`runtime_exc_match` 沿「类名 → `EclClass.exc_bases`
  （内建异常基类名，由 `runtime_class_add_base` 记录）→ ECL 基类链」匹配；
  `runtime_get_exc_value` 把实例原样交给 `except X as e`。未捕获时输出
  `Unhandled Exception: 类型: 消息`。
- `is` / `is not` 类型判断（isinstance 语义）走 IR 指令 `is_type`
  （`compiler` 里 `IsCheck` → `('is_type', t, src, 类型名)`，`is not` 再套一条 `not`）。
  AOT 的 `runtime_is_type` 与解释器的 `Interpreter.is_type` 对齐：内置类型按 Value
  标签判断，类和异常实例沿继承链（`is_class_a` / `EclClass.has_base_named`）判断。
  和 `except` 的区别是：`is Exception` **没有**「匹配一切」的免费通道。
- 字符串热路径（`self_hosting/` 的移植把 ECL 自己当用户跑了一遍才发现）：
  - `str_info()` 按指针缓存「字节数 / 码点数 / 是否 ASCII」，所以 `len(s)`、
    `s[i]` 都是 O(1)；纯 ASCII 时取单字符直接返回静态表里的 1 字节串（不分配）。
    没有这层缓存，AOT 里逐字符扫源码会退化成 O(n²)（`s[i]` 每次都从头按码点扫）。
  - `runtime_str()` 用 `format_value(cap=0)` 量长度再分配。原来写死 8192 字节，
    超长文本会被截断且**不补 NUL**，后面 `my_strlen`/`PUTS` 就直接跑飞。
  - `format_value` 和 `PUTS` 宏修了「缓冲满后 `_s` 不再前进」导致死循环的老 bug；
    `PUT` 现在一律累加计数（`cap = 0` 即「只量长度」）。
- `float(str)` 在 AOT 里也解析字符串（用 ucrtbase 的 `strtod`），此前直接返回 0.0。
- `eprint` 写完补换行（与解释器一致；`write` 仍然不换行）。
- `input()` 读到 EOF 返回 `none`（空行仍然是 `""`），解释器侧同步，
  这样 `while true: line <- input(); if line == none: break` 两边都能用。

## 已知差异（与解释器不完全一致的地方）

1. **double 精度**：解释器用 `decimal.Decimal`（34 位十进制，近似 binary128）；
   AOT 的 double 是 C `double`（binary64）。因此对 double 做运行期运算时，
   末位可能不同（例如 `0.1d + 0.2d` 解释器为 `0.3`，AOT 可能是
   `0.30000000000000004`）。常量表达式在编译期折叠时两边一致。
2. **任意精度整数**：AOT 已支持 BigInt 的 `+ - * /`、比较、幂（指数较小时）；
   `//` 和 `%` 在 BigInt 上会抛 `NotImplementedError`。普通数值的 `int` 仍是
   64 位；`int("...")` 支持十进制、`0x` / `0o` / `0b` 前缀、正负号和下划线。
   超出 int64 时生成 BigInt，`i64(...)` / `-> i64` 返回时再按 64 位回绕。
3. **动态 `code()`**：静态反引号代码块 / `code("字面量")` 会在 AOT 中编译成隐藏函数，
   `run()` 返回变量字典，行为与解释器一致；`code(变量)` 这种运行期字符串无法在
   AOT 编译，会抛 `NotImplementedError`。
4. **闭包 `last.x`**：AOT 用“函数名 + 变量名”的全局捕获槽实现，普通嵌套函数
   （文档示例）行为一致；递归函数中捕获同一变量会共享槽（解释器是每帧独立）。
5. **random / id / hash**：本身依赖实际随机种子，两边数值不保证相同。
6. **原生异常规则**：`return` 位于 try 体内时 `finally` 不会执行（解释器和 AOT
   行为一致，但和文档“finally 无论是否报错都执行”仍有差距）。
7. **内存模型（ECL 0.1.0）**：
   - `a <- b` 是深拷贝（嵌套 list/dict/struct/instance/str/buffer 一起复制）；
     list/dict/instance/struct 的元素/属性插入容器时同样深拷贝，每个变量/容器
     独占一份数据。
   - `ref` 已移除（`VAL_REF`/`EclRef`/`runtime_make_ref*` 都删除），检查器直接报错。
   - `new_buffer(n)` 创建裸字节缓冲区，`buf[i]` 读写单字节，`&buf` 取地址。
   - `free(x)` 物理释放 `x` 持有的堆内存并把变量槽置 `null`：list/tuple/dict/
     instance 递归释放元素/键/属性值；`str`/`wstr`/`buffer`/`struct`/`bigint`
     释放各自数据和头；标量是 no-op。对已 `null` 的变量再 `free` 是 no-op。
   - `free(a)` 只释放 `a` 的副本，`b <- a` 得到的 `b` 不受影响（不会 double-free）。
   - 无 GC、无引用计数、无 CoW；生命周期由程序员显式 `free` 或进程退出时
     `runtime_shutdown()` 统一释放。追踪表只是分配记录：`no_crt_free` 对未追踪
     指针也一律 `VirtualFree`（非法/已释放地址由系统返回 FALSE 不崩）。
8. **struct 真类型**：
   - `struct P: ... end` + `P()` 构造，字段 `.x` 读写，`sizeof(P)` 编译期常量；
   - 字段按 C 对齐布局，`&p` 得到连续内存地址，可直接传给 `P*` 的 dll_import；
   - `str` 字段是 UTF-8 `char*`，`wstr` 字段是 UTF-16 `wchar_t*`。
9. **指针与 wstr**：
   - `T*` 作为 dll_import 参数类型时按裸地址传递；
   - `w"..."` 是 UTF-16 字面量，`type()` 返回 `wstr`。
10. **@@ 外部语言执行**：

    ```ecl
    import py

    code <- """
    def add(a, b):
        return a + b
    """

    @@py_py(code)             # 脱糖为 py_py().__exec__(code)
    ```

    `@@` 只是语法糖：解析成「实例化扁平类 + 调用 `__exec__`」的普通 AST，
    与手写 `py_py().__exec__(code)` 完全等价，因此解释器和 AOT 走同一份 IR。
    `__exec__` 返回 `none`：代码直接执行，副作用就是输出。
    检查器会校验目标类存在且实现了 `__exec__` 或 `__asm__`；没有 import 或
    类不存在时报错。外部语言的实际解析完全由 ECL 代码自己完成，编译器不认识
    Python/Lua/JS 语法；实现方式可以是纯 ECL 解析（可 AOT），或内部用动态
    `code()` 编译（解释器模式）。`example/py.ecl` 是仓库里的最小示例。

11. **`__asm__` 编译期内联（仅 AOT）**：

    ```ecl
    class asm_hi:
        def __asm__() -> str:
            print("[compile-time] 生成 asm_hi")   # 副作用在编译期体现
            s <- ""
            for i in 1..=3:
                s <- s + "nop\n"
            end
            return s + "mov qword ptr [rcx], 4\nxor rax, rax"
        end
    end

    @@asm_hi("anything")      # 不再实例化，直接 call func_asm_hi__asm__
    ```

    - `asm.py` 在编译期用解释器跑一遍 `__asm__` 的方法体（`Interpreter.run_ops`），
      返回值必须是 `str`，否则报 `编译错误: <类>.__asm__ 必须返回 str`。
    - 生成的 `func_<类名>__asm__ PROC` 遵循 EclFunc ABI：
      `rcx` = 结果 Value 指针，`rdx` = 参数 Value 数组（每项 16 字节，
      `args[0]` 是 `@@` 的第一个实参），`r8` = 参数个数；栈对齐 / shadow space
      由手写者负责（后端只生成 `push rbp / mov rbp,rsp / sub rsp,32` 外壳）。
    - 编译器把 `@@X(args...)` 编译成 IR `('asm_call', dest, 'X', args)`，
      `asm.py` 把它降成 `call func_X__asm__`；目标类的 `__asm__` 不进运行期
      方法表（它没有 ECL 函数体）。
    - 解释执行（`run`）不会内联 `__asm__`：目标类同时实现了 `__exec__` 时回退到
      旧脱糖语义，否则报「只支持 AOT 编译」的编译错误（同一个类可以写
      `__exec__` + `__asm__` 双模式）。
    - 契约见 `语法库.txt` 第十节。
