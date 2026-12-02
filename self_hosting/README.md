# self-hosting —— 用 ECL 重写 ECL 的工具链

目标：把 `token_parse.py / ast_parse.py / checker.py / compiler.py / asm.py`
逐个移植成 ECL，最终让移植后的编译器**编译它自己**：

```
self-hosting/*.ecl  ──(正式编译器 AOT)──▶  stage1.exe
stage1.exe < self-hosting/*.ecl        ──▶  stage1.asm      （自己编自己）
stage1.asm + runtime.obj ──(uasm64/lld-link)──▶ stage2.exe
stage2.exe < self-hosting/*.ecl        ──▶  stage2.asm
stage1.asm == stage2.asm  ⇒  自举成立（不动点）
```

`stage2.exe` 完全是原生程序：只依赖 `runtime.obj`（`runtime_*` 系列函数），
不依赖 Python。

## 模块（按依赖顺序拼接，不用 import）

| 文件 | 对应 Python 版 | 状态 |
| --- | --- | --- |
| `errors.ecl` | `errors.py` | 已有（EclException / Error / CheckError / ParseError / ReturnSignal） |
| `token_parse.ecl` | `token_parse.py` | **已完成**，与 Python 版逐 token 一致 |
| `ast_parse.ecl` | `ast_parse.py` | 待做 |
| `checker.ecl` | `checker.py` | 待做 |
| `compiler.ecl` | `compiler.py` | 待做 |
| `asm.ecl` | `asm.py` | 待做 |
| `dump_tokens.ecl` | — | 测试驱动：stdin 读源码 → 每行一个 token |

为什么不用 `import`：最终自举时「被编译的源码」就是这些模块拼起来的一个编译
单元，移植后的编译器只要会编「一个大文件」就能编自己（也省掉 import 语义）。

## 验证

```powershell
python self-hosting\test_token_parse.py          # 词法器逐 token 对比 Python 版
python self-hosting\test_token_parse.py --keep   # 保留 temp/ 里的中间产物
```

`test_token_parse.py` 会：

1. 拼接 `errors.ecl + token_parse.ecl + dump_tokens.ecl`，用正式编译器 AOT 出
   `temp/dump_tokens.exe`
2. 对仓库里**所有** `.ecl`（含本目录）以及一组内联片段（插值、三引号、
   `w"..."`、代码字符串、进制数、`d` 后缀、块注释、分号、转义……）两边各切一次词
3. 逐 token 比较 `TYPE / value / line / col`（数值按数值比较）
4. 再跑一组「应当报错」的片段，检查两边的错误信息一致

已知差异：AOT 的字符串是 NUL 结尾，字面量里的 `\0` 转义无法保存，
这类 token 只比较类型与位置（脚本会单独统计）。

## 移植过程中修掉的语言/运行时问题

移植等于把 ECL 自己当用户跑一遍，这一路修出来的问题（都在主仓里）：

- 默认参数支持任意表达式（定义处求值一次）、大写 `None` 别名
- 函数内赋值的名字是**局部变量**（此前 AOT 当成全局，递归会串味）
- `str` 的 `len/s[i]/迭代/slice` 按 UTF-8 码点；`s[i]`、`len(s)` 走
  「字符串元信息缓存」（AOT 里逐字符扫描曾退化成 O(n²)）
- `runtime_str` 按需分配（原来固定 8192 字节：长文本被截断且不补 NUL，
  `PUTS` 宏还会在缓冲满时死循环）
- `float("3.5")` 在 AOT 里解析字符串（以前直接返回 0.0）
- `eprint` 补换行；`input()` 读到 EOF 返回 `none`（空行仍是 `""`）
- 新增 `is` / `is not` 类型判断（isinstance 语义）：`token_parse.ecl` 的
  KEYWORDS 已同步加入 `is`
