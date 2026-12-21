from decimal import Decimal
from class_and_vars import I64, WStr, NULL
from interpreter import Interpreter
import sys


class AsmGenerator:
    """IR -> MASM 64 位汇编（Windows x64 ABI，无 CRT）"""

    BUILTIN_CALLS = {'print', 'str', 'len',
                     'int', 'float', 'bool', 'type', 'range',
                     'chr', 'ord'}
    SCALAR_TYPES = {'int', 'i64', 'i32', 'float',
                    'double', 'str', 'bool', 'cstr', 'ptr'}
    BINOP_MAGIC = {
        '__add__': 'add', '__sub__': 'sub', '__mul__': 'mul',
        '__div__': 'div', '__floordiv__': 'floordiv', '__mod__': 'mod',
        '__pow__': 'pow', '__eq__': 'eq', '__ne__': 'ne',
        '__lt__': 'lt', '__gt__': 'gt', '__le__': 'le', '__ge__': 'ge',
    }

    def __init__(self, ir, target='exe', asm=True):
        self.ir = ir
        self.target = target
        self.lines = []
        self.temp_offset = {}
        self.temp_counter = 0
        self.strings = {}
        self.wstrings = {}
        self.float_consts = {}
        self.label_counter = 0
        self.func_labels = {}
        self.int_funcs = set()
        self.result_off = 0
        self.args_off = 0
        self.argc_off = 0
        self.local_vars = {}
        self.in_function = False
        self.temp_var_name = {}
        self.extra_data = []
        self.sig_counter = 0
        self.func_label_by_id = {}
        self.funcs_with_defaults = set()
        self.func_caps = {}
        self.current_func_caps = set()
        self.dll_specs = {}
        self.struct_specs = []
        self.export_funcs = []
        self.export_symbols = []
        # 实现了 __asm__ 的类名（编译期内联，不生成运行期方法）
        self.asm_classes = set()
        self._asm_interp = None
        self.asm = asm

    def alloc_raw(self, name, size):
        if name not in self.temp_offset:
            n = (size + 7) // 8
            self.temp_counter += n
            self.temp_offset[name] = -8 * self.temp_counter
        return self.temp_offset[name]

    def alloc_temp(self, name):
        if name not in self.temp_offset:
            self.temp_counter += 2
            self.temp_offset[name] = -8 * self.temp_counter
        return self.temp_offset[name]

    def alloc_local(self, name):
        if name not in self.local_vars:
            self.temp_counter += 2
            self.local_vars[name] = -8 * self.temp_counter
        return self.local_vars[name]

    def emit(self, line):
        self.lines.append(line)

    def new_label(self, prefix="L"):
        self.label_counter += 1
        return f"{prefix}{self.label_counter}"

    def get_string_label(self, s):
        if s not in self.strings:
            self.strings[s] = f"str_{len(self.strings)}"
        return self.strings[s]

    def get_wstring_label(self, s):
        if s not in self.wstrings:
            self.wstrings[s] = f"wstr_{len(self.wstrings)}"
        return self.wstrings[s]

    def get_float_label(self, f):
        key = repr(f)
        if key not in self.float_consts:
            self.float_consts[key] = f"flt_{len(self.float_consts)}"
        return self.float_consts[key]

    @staticmethod
    def _method_label(cls_name, mname):
        return f"func_{cls_name}__{mname}"

    def generate(self):
        for op in self.ir:
            if op[0] == 'struct_def':
                self.struct_specs.append(op)
            elif op[0] == 'dll_import':
                path = op[1]
                for fname, params, ret in op[2]:
                    parts = []
                    for p in params:
                        mod = p[2]
                        parts.append(p[1] + (':' + mod if mod else ''))
                    spec = f"{path}|{fname}|{ret}|" + ';'.join(parts)
                    self.dll_specs[fname] = spec
            elif op[0] == 'exports':
                self.export_funcs = list(op[1])

        func_ops = []
        main_ops = []
        for op in self.ir:
            if op[0] in ('func', 'func_int', 'method_func'):
                func_ops.append(op)
                main_ops.append(op)
            else:
                main_ops.append(op)

        nested_ops = []

        def collect_nested(sub):
            for o in sub:
                if o[0] == 'func':
                    nested_ops.append(o)
                    collect_nested(o[2])
                elif o[0] == 'method_func':
                    nested_ops.append(o)
                    collect_nested(o[3])

        for op in func_ops:
            if op[0] == 'func':
                collect_nested(op[2])
            elif op[0] == 'method_func':
                collect_nested(op[3])

        for op in func_ops + nested_ops:
            if op[0] == 'func_int':
                self.int_funcs.add(op[1])
            elif op[0] == 'func':
                params = op[3]
                needs_bind = bool(op[7]) or any(
                    p.get('varargs') or p.get('kwargs') for p in params)
                if needs_bind:
                    self.funcs_with_defaults.add(op[1])
            elif op[0] == 'method_func' and op[2] == '__asm__':
                self.asm_classes.add(op[1])

        self.emit("; MASM 64-bit generated by ECL (no CRT)")
        for name in [
                'get_var', 'get_var_slot',
                'runtime_add', 'runtime_sub', 'runtime_mul', 'runtime_div',
                'runtime_floordiv', 'runtime_mod', 'runtime_pow',
                'runtime_eq', 'runtime_ne', 'runtime_lt', 'runtime_gt',
                'runtime_le', 'runtime_ge', 'runtime_print',
                'runtime_write', 'runtime_write_space', 'runtime_truthy',
                'runtime_chr', 'runtime_ord',
                'runtime_new_function', 'runtime_func_set_defaults',
                'runtime_call', 'runtime_str', 'runtime_len', 'runtime_int',
                'runtime_float', 'runtime_bool', 'runtime_type',
                'runtime_range', 'runtime_to_i64', 'runtime_to_i32',
                'runtime_new_class', 'runtime_class_add_method',
                'runtime_get_attr', 'runtime_set_attr', 'runtime_set_attr_share',
                'runtime_set_attr_move', 'runtime_new_list',
                'runtime_list_append', 'runtime_list_append_move',
                'runtime_new_dict', 'runtime_dict_set', 'runtime_dict_set_move',
                'runtime_get_item', 'runtime_set_item', 'runtime_set_item_move',
                'runtime_setjmp',
                'runtime_longjmp', 'runtime_push_exception',
                'runtime_pop_exception', 'runtime_raise_error',
                'runtime_to_bi', 'runtime_store_share', 'runtime_store_move',
                'runtime_free',
                'runtime_match_eq', 'runtime_is_type', 'runtime_to_tuple',
                'runtime_iter_list', 'runtime_get_iter', 'runtime_iter_next',
                'runtime_list_extend',
                'runtime_dict_update', 'runtime_expect_len',
                'runtime_convert', 'runtime_using_enter',
                'runtime_get_attr_opt', 'runtime_class_add_base',
                'runtime_base_view', 'runtime_raise_value', 'runtime_reraise',
                'runtime_exc_match', 'runtime_exc_init',
                'runtime_get_exc_value', 'runtime_with_enter',
                'runtime_define_function', 'runtime_class_add_method_ex',
                'runtime_class_method_defaults', 'runtime_call_kw',
                'runtime_call_spread', 'runtime_builtin_call',
                'runtime_new_code',
                'runtime_bigint_from_dec', 'runtime_get_exc_type',
                'runtime_neg', 'runtime_invert', 'runtime_dll_call',
                'runtime_dll_register_layouts', 'runtime_export_from_wide',
                'runtime_export_to_wide', 'runtime_i32_pair',
                'runtime_i32_unary', 'runtime_store_clone', 'runtime_free_item',
                'runtime_free_attr', 'runtime_deref',
                'runtime_buffer_address', 'runtime_struct_new',
                'runtime_func_captures', 'runtime_cap_get', 'runtime_cap_set',
                'runtime_method_captures', 'runtime_set_pos']:
            self.emit(f"EXTERN {name}:PROC")

        self.emit("")
        self.emit(".code")
        self.emit("")

        for op in func_ops:
            if op[0] == 'method_func':
                self.func_labels[(op[1], op[2])] = self._method_label(
                    op[1], op[2])
            elif op[0] == 'func_int':
                self.func_labels[op[1]] = f"func_{op[1]}__int"
            else:
                self.func_labels[op[1]] = f"func_{op[1]}"

        overload_counts = {}
        for op in func_ops:
            if op[0] == 'func':
                overload_counts[op[1]] = overload_counts.get(op[1], 0) + 1

        overload_seen = {}
        for op in func_ops:
            if op[0] != 'func':
                continue
            name = op[1]
            if overload_counts.get(name, 0) > 1:
                idx = overload_seen.get(name, 0)
                overload_seen[name] = idx + 1
                self.func_label_by_id[id(op)] = f"func_{name}__ov{idx}"
                if name in self.func_labels:
                    del self.func_labels[name]
            else:
                self.func_label_by_id[id(op)] = f"func_{name}"

        for op in nested_ops:
            self.nested_counter = getattr(self, 'nested_counter', 0) + 1
            if op[0] == 'func':
                self.func_label_by_id[id(op)] = (
                    f"func_{op[1]}__n{self.nested_counter}")
            else:
                self.func_label_by_id[id(op)] = (
                    f"func_{op[1]}__{op[2]}__n{self.nested_counter}")

        self.method_op_by_name = {}
        for op in func_ops + nested_ops:
            if op[0] == 'method_func':
                self.method_op_by_name[(op[1], op[2])] = op

        self.captures_by_id = {}
        for op in func_ops + nested_ops:
            if op[0] == 'func':
                caps = self._collect_cap_names(op[2])
                if caps:
                    self.captures_by_id[id(op)] = sorted(caps)
            elif op[0] == 'method_func':
                caps = self._collect_cap_names(op[3])
                if caps:
                    self.captures_by_id[id(op)] = sorted(caps)

        # ★ 后端补捕获：方法自由变量分析（不改 compiler）。
        # compiler 只认 last.x 语法，工厂函数里 class 方法体用裸名引用
        # 外层参数（如 dataclass(name, args)），IR 里不会出现 __cap_ 名，
        # 上面的 captures_by_id 恒为空。这里在后端自己算自由变量名单，
        # gen_class 打包时从包围函数栈槽快照，方法体读时走 runtime_cap_get。
        self._compute_method_caps(func_ops, nested_ops, main_ops)
        self._compute_func_caps(func_ops, nested_ops, main_ops)

        for op in func_ops + nested_ops:
            if op[0] == 'method_func' and op[2] == '__asm__':
                asm_text = self.eval_asm_method(op)
                self.gen_asm_method(op, asm_text)
            elif op[0] == 'method_func':
                self.gen_method_function(op)
            elif op[0] == 'func_int':
                self.gen_int_function(op)
            else:
                self.gen_function(op)

        self.gen_main(main_ops)

        if self.target == 'dll':
            for name, params, ret in self.export_funcs:
                self.gen_export_wrapper(name, params, ret)

        if self.target == 'dll' and self.export_funcs:
            self.emit("")
            self.emit(".data")
            self.emit("ecl_module_inited dq 0")

        if self.strings:
            self.emit("")
            self.emit(".data")
            for s, label in self.strings.items():
                raw = s.encode('utf-8')
                if not raw:
                    self.emit(f'{label} db 0')
                    continue
                byte_list = [str(b) for b in raw] + ['0']
                chunk_size = 16
                for i in range(0, len(byte_list), chunk_size):
                    chunk = byte_list[i:i + chunk_size]
                    prefix = f'{label} db ' if i == 0 else ' db '
                    self.emit(prefix + ', '.join(chunk))

        if self.wstrings:
            self.emit("")
            self.emit(".data")
            for s, label in self.wstrings.items():
                raw = s.encode('utf-16-le') + b'\x00\x00'
                units = [str(int.from_bytes(raw[i:i + 2], 'little'))
                         for i in range(0, len(raw), 2)]
                chunk_size = 16
                for i in range(0, len(units), chunk_size):
                    chunk = ','.join(units[i:i + chunk_size])
                    prefix = f'{label} dw ' if i == 0 else ' dw '
                    self.emit(prefix + chunk)

        if self.extra_data:
            self.emit("")
            self.emit(".data")
            for line in self.extra_data:
                self.emit(line)

        if self.float_consts:
            import struct as _struct
            self.emit("")
            self.emit(".data")
            for key, label in self.float_consts.items():
                bits = int.from_bytes(
                    _struct.pack('<d', float(key)), 'little')
                self.emit(f"{label} dq 0x{bits:X}")

        self.emit("")
        self.emit("END")
        return "\n".join(self.lines)

    _BUILTIN_NAMES = {
        'print', 'str', 'len', 'int', 'float', 'bool', 'type', 'range',
        'free', 'write', 'eprint', 'input', 'i64', 'double', 'bi', 'code',
        'list', 'tuple', 'dict', 'slice', 'abs', 'max', 'min', 'sum', 'pow',
        'sqrt', 'floor', 'ceil', 'round', 'random', 'clone', 'id', 'hash',
        'exit', 'new_buffer', 'sizeof', 'str_from_ptr', 'global', 'last', 'self',
        'Exception', 'ValueError', 'TypeError', 'IndexError', 'KeyError',
        'ZeroDivisionError', 'RuntimeError', 'NameError', 'AttributeError',
        'ConstChangingError', 'SyntaxError', 'DllNotFoundError', 'OSError',
        'StopIteration',
    }

    def _compute_method_caps(self, func_ops, nested_ops, main_ops):
        """不改 compiler 的补捕获：对每个 method_func 做自由变量分析。
        方法体里 var/store/store_share 引用的名字，减去：
          - 方法自己的参数（op[4] 全参含 self、varargs、kwargs）
          - 方法体内被 store 过的名字（局部变量，含嵌套 func 内的 store）
          - 程序级全局：函数名、类名、顶层 store 的名字、内建名
          - 已有的 __cap_ 捕获名、编译器临时名（t 开头）、标签名（L 开头）
        剩下的就是方法要从包围函数捕获的自由变量。
        结果存 self.method_caps[(类名, 方法名)] = 排序后的名单。"""
        func_names = set()
        for k, v in self.func_labels.items():
            if isinstance(v, str):
                func_names.add(k)
        cls_names = {op[1] for op in func_ops + nested_ops
                     if op[0] == 'method_func'}
        top_globals = set()
        for op in main_ops:
            if op[0] in ('store', 'store_move', 'store_share') \
                    and len(op) > 1:
                top_globals.add(op[1])

        known = func_names | cls_names | top_globals | self._BUILTIN_NAMES

        def collect_refs(ops, out):
            for o in ops:
                kind = o[0]
                if kind == 'var' and len(o) > 2:
                    out.add(o[2])
                elif kind in ('store', 'store_move', 'store_share') \
                        and len(o) > 1:
                    out.add(o[1])
                elif kind == 'func':
                    collect_refs(o[2], out)
                elif kind == 'method_func':
                    collect_refs(o[3], out)

        def collect_body_stores(ops, out):
            for o in ops:
                kind = o[0]
                if kind in ('store', 'store_move', 'store_share') \
                        and len(o) > 1:
                    out.add(o[1])
                elif kind == 'func':
                    collect_body_stores(o[2], out)

        self.method_caps = {}
        for op in func_ops + nested_ops:
            if op[0] != 'method_func':
                continue
            cls, meth = op[1], op[2]
            params = set()
            for p in (op[4] or []):
                params.add(p['name'])
            if op[5]:
                params.add(op[5])
            if op[6]:
                params.add(op[6])
            body_stores = set()
            collect_body_stores(op[3], body_stores)
            refs = set()
            collect_refs(op[3], refs)
            free = refs - params - body_stores - known
            free = {n for n in free
                    if not n.startswith('__cap_')
                    and not n.startswith('t')
                    and not n.startswith('L')}
            if free:
                self.method_caps[(cls, meth)] = sorted(free)

    def _compute_func_caps(self, func_ops, nested_ops, main_ops):
        """计算嵌套普通函数的自由变量捕获名单。

        普通函数体里用裸名引用外层函数的参数/局部变量时，AOT 需要像方法一样
        把这些值快照进函数对象的捕获字典。这里按 IR 的嵌套关系做词法作用域
        分析：只把祖先函数真正拥有的局部名算作捕获，其余保持全局读取。
        """
        children = {}
        local_names = {}
        direct_refs = {}
        seen = set()

        def scan(op, parent_id):
            fid = id(op)
            if fid in seen:
                return
            seen.add(fid)
            children[fid] = []
            if parent_id is not None:
                children[parent_id].append(fid)
            loc = set()
            for p in (op[3] or []):
                loc.add(p['name'])
            if op[4]:
                loc.add(op[4])
            if op[5]:
                loc.add(op[5])
            refs = set()
            for o in op[2]:
                kind = o[0]
                if kind == 'func':
                    scan(o, fid)
                    continue
                if kind == 'method_func':
                    # 方法捕获由 _compute_method_caps / gen_class 单独处理
                    continue
                if kind in ('store', 'store_move', 'store_share') \
                        and len(o) > 1:
                    loc.add(o[1])
                    refs.add(o[1])
                elif kind == 'free_var' and len(o) > 2:
                    loc.add(o[2])
                    refs.add(o[2])
                elif kind == 'var' and len(o) > 2:
                    refs.add(o[2])
            local_names[fid] = loc
            direct_refs[fid] = refs

        for op in func_ops:
            if op[0] == 'func':
                scan(op, None)

        free_total = {}

        def compute_free(fid):
            if fid in free_total:
                return
            loc = local_names[fid]
            result = set(direct_refs[fid]) - loc
            for cid in children.get(fid, []):
                compute_free(cid)
                # 子函数需要的名字若已被当前函数声明为局部，由子函数从当前
                # 函数捕获；否则需要从更外层传下来。
                result |= (free_total[cid] - loc)
            free_total[fid] = result

        for fid in local_names:
            compute_free(fid)

        caps = {}

        def assign(fid, available):
            fcaps = free_total[fid] & available
            caps[fid] = fcaps
            child_available = available | local_names[fid] | fcaps
            for cid in children.get(fid, []):
                assign(cid, child_available)

        for op in func_ops:
            if op[0] == 'func':
                assign(id(op), set())

        self.func_caps = {
            fid: sorted(names) for fid, names in caps.items() if names
        }

    def _make_sig(self, params):
        """生成 EclSig 静态数据：count / names / types / varargs / kwargs。"""
        self.sig_counter += 1
        n = self.sig_counter
        sig_label = f"sig_{n}"
        names_label = f"signames_{n}"
        types_label = f"sigtypes_{n}"
        name_refs = [self.get_string_label(p['name']) for p in params]
        type_refs = []
        for p in params:
            t = p.get('type')
            type_refs.append(self.get_string_label(t) if t else '0')
        self.extra_data.append(
            f"{names_label} dq " + (", ".join(name_refs) if name_refs else "0"))
        self.extra_data.append(
            f"{types_label} dq " + (", ".join(type_refs) if type_refs else "0"))
        varargs_index = -1
        kwargs_index = -1
        for i, p in enumerate(params):
            if p.get('varargs'):
                varargs_index = i
            elif p.get('kwargs'):
                kwargs_index = i
        self.extra_data.append(
            f"{sig_label} dq {len(params)}, {names_label}, {types_label}, "
            f"{varargs_index}, {kwargs_index}")
        return sig_label

    # ---------- 函数生成 ----------

    def gen_int_function(self, func_op):
        _, name, sub_code, params, ret_type = func_op
        func_label = f"func_{name}__int"
        old = (self.temp_counter, self.temp_offset, self.local_vars,
               self.in_function, self.temp_var_name)
        self.temp_counter = 0
        self.temp_offset = {}
        self.local_vars = {}
        self.in_function = True
        self.temp_var_name = {}
        self.emit(f"; ---------- 函数 {name}（int 特化） ----------")
        self.emit(f"{func_label} PROC")
        self.emit("    push rbp\n    mov rbp, rsp")
        frame_pos = len(self.lines)
        self.emit("    sub rsp, 0")
        regs = ['rcx', 'rdx', 'r8', 'r9']
        for i, p in enumerate(params):
            self.emit(
                f"    mov qword ptr [rbp{self.alloc_local(p['name'])}], {regs[i]}")
        for op in sub_code:
            if op[0] == 'int_store_var':
                self.alloc_local(op[1])
        for op in sub_code:
            self.gen_int_op(op)
        self.emit("    xor eax, eax\n    leave\n    ret")
        frame_size = ((self.temp_counter * 8 + 15) // 16) * 16
        self.lines[frame_pos] = f"    sub rsp, {frame_size}"
        self.emit(f"{func_label} ENDP\n")
        self.temp_counter, self.temp_offset, self.local_vars, \
            self.in_function, self.temp_var_name = old

    def int_load(self, operand, dst_reg):
        kind, val = operand
        if kind == 'reg':
            slot = self.local_vars.get(val)
            if slot is not None:
                self.emit(f"    mov {dst_reg}, qword ptr [rbp{slot}]")
            else:
                label = self.get_string_label(val)
                self.emit(
                    "    push rax\n    push rcx\n    push rdx\n    push r11")
                self.emit(f"    lea rcx, [{label}]\n    call get_var")
                self.emit("    mov r10, qword ptr [rax + 8]")
                self.emit("    pop r11\n    pop rdx\n    pop rcx\n    pop rax")
                self.emit(f"    mov {dst_reg}, r10")
        elif kind == 'imm':
            self.emit(f"    mov {dst_reg}, {val}")
        elif kind == 'tmp':
            slot = self.alloc_temp(val)
            self.emit(f"    mov {dst_reg}, qword ptr [rbp{slot}]")

    def int_store(self, dest_tmp, src_reg):
        slot = self.alloc_temp(dest_tmp)
        self.emit(f"    mov qword ptr [rbp{slot}], {src_reg}")

    def gen_int_op(self, op):
        kind = op[0]
        if kind in ('int_add', 'int_sub', 'int_mul', 'int_lt', 'int_gt',
                    'int_le', 'int_ge', 'int_eq', 'int_ne'):
            _, dest, lt, rt = op
            self.int_load(lt, 'rax')
            self.int_load(rt, 'rcx')
            if kind == 'int_add':
                self.emit("    add rax, rcx")
            elif kind == 'int_sub':
                self.emit("    sub rax, rcx")
            elif kind == 'int_mul':
                self.emit("    imul rax, rcx")
            else:
                self.emit("    cmp rax, rcx")
                cond = {'int_lt': 'setl', 'int_gt': 'setg', 'int_le': 'setle',
                        'int_ge': 'setge', 'int_eq': 'sete',
                        'int_ne': 'setne'}[kind]
                self.emit(f"    {cond} al\n    movzx rax, al")
            self.int_store(dest, 'rax')
        elif kind == 'int_and':
            _, dest, lt, rt = op
            self.int_load(lt, 'rax')
            self.int_load(rt, 'rcx')
            self.emit("    test rax, rax\n    setne al\n    movzx rax, al")
            self.emit("    test rcx, rcx\n    setne cl\n    movzx rcx, cl")
            self.emit("    and rax, rcx")
            self.int_store(dest, 'rax')
        elif kind == 'int_or':
            _, dest, lt, rt = op
            self.int_load(lt, 'rax')
            self.int_load(rt, 'rcx')
            self.emit("    or rax, rcx\n    setne al\n    movzx rax, al")
            self.int_store(dest, 'rax')
        elif kind == 'int_neg':
            _, dest, src = op
            self.int_load(src, 'rax')
            self.emit("    neg rax")
            self.int_store(dest, 'rax')
        elif kind == 'int_not':
            _, dest, src = op
            self.int_load(src, 'rax')
            self.emit("    test rax, rax\n    sete al\n    movzx rax, al")
            self.int_store(dest, 'rax')
        elif kind in ('int_jz', 'int_jnz'):
            _, cond, label = op
            self.int_load(cond, 'rax')
            self.emit(
                f"    test rax, rax\n    {'jz' if kind == 'int_jz' else 'jnz'} {label}")
        elif kind == 'int_assign':
            _, dest, src = op
            self.int_load(src, 'rax')
            self.int_store(dest, 'rax')
        elif kind == 'int_store_var':
            _, name, src = op
            self.int_load(src, 'rax')
            slot = self.local_vars.get(name)
            if slot is not None:
                self.emit(f"    mov qword ptr [rbp{slot}], rax")
            else:
                label = self.get_string_label(name)
                self.emit("    push rax\n"
                          f"    lea rcx, [{label}]\n    call get_var")
                self.emit("    mov r10, rax\n    pop rax\n"
                          "    mov qword ptr [r10 + 8], rax")
        elif kind in ('int_ret', 'int_ret_zero'):
            if kind == 'int_ret':
                _, src = op
                self.int_load(src, 'rax')
            else:
                self.emit("    xor eax, eax")
            self.emit("    leave\n    ret")
        elif kind == 'int_call':
            _, dest, fname, args = op
            regs = ['rcx', 'rdx', 'r8', 'r9']
            for i, a in enumerate(args):
                self.int_load(a, regs[i])
            self.emit(f"    call func_{fname}__int")
            self.int_store(dest, 'rax')
        elif kind == 'goto':
            _, label = op
            self.emit(f"    jmp {label}")
        elif kind == 'label':
            _, label = op
            self.emit(f"{label}:")
        elif kind == 'pos':
            self.gen_pos(op)
        elif kind == 'halt':
            self.emit("    xor eax, eax\n    leave\n    ret")

    def gen_function(self, func_op):
        _, name, sub_code, params, varargs, kwargs, ret_type, defaults = func_op
        saved_caps = self.current_func_caps
        self.current_func_caps = set(self.func_caps.get(id(func_op), ()))
        self._gen_value_function(
            self.func_label_by_id.get(id(func_op), f"func_{name}"),
            name, sub_code, params, varargs, kwargs, ret_type, defaults)
        self.current_func_caps = saved_caps

    def gen_method_function(self, op):
        _, cls_name, mname, sub_code, params, varargs, kwargs, ret_type, \
            defaults = op
        # ★ 后端补捕获：这个方法体里要读的自由变量名单。
        # gen_var / gen_store 会按名单把裸名读/写路由到 runtime_cap_get/set。
        saved_caps = getattr(self, 'current_method_caps', None)
        self.current_method_caps = set(
            self.method_caps.get((cls_name, mname), ()))
        self._gen_value_function(self._method_label(cls_name, mname),
                                 f"{cls_name}.{mname}",
                                 sub_code, params, varargs, kwargs,
                                 ret_type, defaults)
        self.current_method_caps = saved_caps

    # ---------- __asm__ 编译期内联 ----------

    @staticmethod
    def _asm_label(cls_name):
        return f"func_{cls_name}__asm__"

    def _asm_interpolator(self):
        """编译期求值用的解释器（加载 DLL，纯 ECL 求值）。"""
        if self._asm_interp is None:
            self._asm_interp = Interpreter(allow_dll=True)
        return self._asm_interp

    def eval_asm_method(self, op):
        """编译期用解释器执行 __asm__ 方法体，返回它生成的 MASM 文本。

        op 是 method_func IR：('method_func', cls, name, sub_code, params, ...)
        方法体在空环境里跑一次（没有 self、没有实参），只能依赖编译期常量；
        它的副作用（print 等）在编译期体现。
        """
        if not self.asm:
            print("asm compilation error: __asm__ magic methods cannot be used with --no-asm", file=sys.stderr)
            sys.exit(1)
        cls_name, mname, sub_code = op[1], op[2], op[3]
        try:
            value = self._asm_interpolator().run_ops(sub_code)
        except Exception as e:
            raise NotImplementedError(
                f"{cls_name}.{mname} failed during compile-time execution: "
                f"{type(e).__name__}: {e}") from e
        if not isinstance(value, str):
            raise NotImplementedError(
                f"{cls_name}.{mname} must return str"
                f" (got {type(value).__name__})")
        return value

    def gen_asm_method(self, op, asm_text):
        """把 __asm__ 返回的 MASM 文本原样内联成 func_<类名>__asm__ PROC。

        调用约定与 EclFunc 一致（手写者自行负责栈帧/shadow space）：
          rcx = 结果 Value 指针（16 字节 tag+val，由 asm 写入返回值）
          rdx = 参数 Value 数组指针（每项 16 字节，args[0] = @@ 第一个实参）
          r8  = 参数个数
        """
        cls_name = op[1]
        func_label = self._asm_label(cls_name)
        old = (self.temp_counter, self.temp_offset, self.local_vars,
               self.in_function, self.temp_var_name)
        self.temp_counter = 0
        self.temp_offset = {}
        self.local_vars = {}
        self.in_function = True
        self.temp_var_name = {}
        self.emit(f"; ---------- {cls_name}.__asm__ 编译期内联 ----------")
        self.emit(f"{func_label} PROC")
        self.emit("    push rbp\n    mov rbp, rsp")
        self.emit("    sub rsp, 32")
        self.emit("    ; rcx = 结果 Value 指针, rdx = 参数 Value 数组, "
                  "r8 = 参数个数")
        for line in asm_text.splitlines():
            if line.strip():
                self.emit(line)
            else:
                self.emit("")
        self.emit("    leave\n    ret")
        self.emit(f"{func_label} ENDP")
        self.emit("")
        self.temp_counter, self.temp_offset, self.local_vars, \
            self.in_function, self.temp_var_name = old

    def _gen_value_function(self, func_label, display_name, sub_code, params,
                            varargs, kwargs, ret_type, defaults):
        old = (self.temp_counter, self.temp_offset, self.local_vars,
               self.in_function, self.temp_var_name)
        self.temp_counter = 0
        self.temp_offset = {}
        self.local_vars = {}
        self.in_function = True
        self.temp_var_name = {}
        self.emit(f"; ---------- 函数 {display_name} ----------")
        self.emit(f"{func_label} PROC")
        self.emit("    push rbp\n    mov rbp, rsp")
        frame_pos = len(self.lines)
        self.emit("    sub rsp, 0")
        self.result_off = self.alloc_temp("__result__")
        self.args_off = self.alloc_temp("__args__")
        self.argc_off = self.alloc_temp("__argc__")
        self.emit(f"    mov qword ptr [rbp{self.result_off}], rcx")
        self.emit(f"    mov qword ptr [rbp{self.args_off}], rdx")
        self.emit(f"    mov qword ptr [rbp{self.argc_off}], r8")
        for i, p in enumerate(params):
            slot = self.alloc_local(p['name'])
            self.emit(f"    mov rdx, qword ptr [rbp{self.args_off}]")
            self.emit(f"    mov rdx, qword ptr [rdx + {i * 8}]")
            self.emit(f"    mov rax, qword ptr [rdx]")
            self.emit(f"    mov qword ptr [rbp{slot}], rax")
            self.emit(f"    mov rax, qword ptr [rdx + 8]")
            self.emit(f"    mov qword ptr [rbp{slot + 8}], rax")
            ptype = p.get('type')
            if ptype in self.SCALAR_TYPES and ptype != 'cstr' \
                    and ptype != 'ptr' \
                    and not p.get('varargs') and not p.get('kwargs'):
                tlabel = self.get_string_label(ptype)
                self.emit(
                    f"    lea rcx, [rbp{slot}]\n"
                    f"    lea rdx, [rbp{slot}]\n"
                    f"    lea r8, [{tlabel}]\n"
                    f"    call runtime_convert")
        # ★ 函数内的局部变量：函数体里被赋值的名字（除参数外）也是局部变量，
        #   和解释器一致（VM 的 set_var：赋值优先写当前作用域，不隐式改全局）。
        #   进入函数时先把同名全局槽的当前值拷进来，等价于「没赋值时读全局」。
        hoisted = []
        for op in sub_code:
            if op[0] in ('store', 'store_move', 'store_share'):
                lname = op[1]
            elif op[0] == 'free_var':
                lname = op[2]
            else:
                continue
            if lname in self.local_vars or lname in hoisted:
                continue
            hoisted.append(lname)
        for lname in hoisted:
            slot = self.alloc_local(lname)
            glabel = self.get_string_label(lname)
            self.emit(
                f"    lea rcx, [{glabel}]\n"
                f"    call get_var\n"
                f"    mov rdx, qword ptr [rax]\n"
                f"    mov qword ptr [rbp{slot}], rdx\n"
                f"    mov rdx, qword ptr [rax + 8]\n"
                f"    mov qword ptr [rbp{slot + 8}], rdx")
        old_ret = getattr(self, 'current_ret_type', None)
        self.current_ret_type = ret_type
        for op in sub_code:
            self.gen_op(op)
        self.current_ret_type = old_ret
        self.emit(
            f"    mov rcx, qword ptr [rbp{self.result_off}]\n"
            f"    mov qword ptr [rcx], 3\n"
            f"    mov qword ptr [rcx + 8], 0")
        self.emit("    leave\n    ret")
        frame_size = ((self.temp_counter * 8 + 15) // 16) * 16 + 64
        self.lines[frame_pos] = f"    sub rsp, {frame_size}"
        self.emit(f"{func_label} ENDP\n")
        self.temp_counter, self.temp_offset, self.local_vars, \
            self.in_function, self.temp_var_name = old

    def gen_main(self, main_ops):
        self.in_function = False
        self.local_vars = {}
        self.temp_var_name = {}
        self.emit("main PROC")
        self.emit("    push rbp\n    mov rbp, rsp")
        frame_pos = len(self.lines)
        self.emit("    sub rsp, 0")
        if self.struct_specs:
            parts = []
            for _, name, fields in self.struct_specs:
                flist = ','.join(f'{t} {n}' for t, n in fields)
                parts.append(f'{name}:{flist}')
            label = self.get_string_label(';'.join(parts))
            self.emit(f"    lea rcx, [{label}]")
            self.emit("    call runtime_dll_register_layouts")
        for op in main_ops:
            if op[0] == 'halt':
                self.gen_halt()
                break
            self.gen_op(op)
        frame_size = ((self.temp_counter * 8 + 15) // 16) * 16 + 64
        self.lines[frame_pos] = f"    sub rsp, {frame_size}"
        self.emit("    xor eax, eax\n    leave\n    ret")
        self.emit("main ENDP\n")

    def gen_export_wrapper(self, name, params, ret):
        """为 --target dll 生成 C ABI 导出包装。"""
        wrapper = f"ecl_export_{name}"
        self.export_symbols.append((name, wrapper))
        n = len(params)
        save_i = {i: -8 * (i + 1) for i in range(4)}
        save_f = {i: -40 - 8 * i for i in range(4)}
        args_base = -64 - 16 * n
        ptr_base = args_base - 8 * n
        res_off = ptr_base - 16
        frame = ((abs(res_off) + 15) // 16) * 16
        self.emit(f"{wrapper} PROC")
        self.emit("    push rbp\n    mov rbp, rsp")
        self.emit(f"    sub rsp, {frame}")
        for i, reg in enumerate(('rcx', 'rdx', 'r8', 'r9')):
            self.emit(f"    mov qword ptr [rbp{save_i[i]}], {reg}")
        for i in range(4):
            self.emit(f"    movsd qword ptr [rbp{save_f[i]}], xmm{i}")
        init_label = self.new_label("dll_inited")
        self.emit("    cmp qword ptr [ecl_module_inited], 0")
        self.emit(f"    jne {init_label}")
        self.emit("    mov qword ptr [ecl_module_inited], 1")
        self.emit("    call main")
        self.emit(f"{init_label}:")
        if self.struct_specs:
            parts = []
            for _, sname, fields in self.struct_specs:
                flist = ','.join(f'{t} {n}' for t, n in fields)
                parts.append(f'{sname}:{flist}')
            label = self.get_string_label(';'.join(parts))
            self.emit(f"    lea rcx, [{label}]")
            self.emit("    call runtime_dll_register_layouts")

        def src(i, ptype):
            if i < 4:
                if ptype in ('float', 'double'):
                    return f"qword ptr {self._mem(save_f[i])}"
                return f"qword ptr {self._mem(save_i[i])}"
            return f"qword ptr {self._mem(48 + 8 * (i - 4))}"

        for i, p in enumerate(params):
            t = p[1]
            dst = args_base + 16 * i
            if t == 'i64':
                self.emit(f"    mov qword ptr [rbp{dst}], 20")
                self.emit(f"    mov rax, {src(i, t)}")
                self.emit(f"    mov qword ptr [rbp{dst + 8}], rax")
            elif t == 'i32':
                self.emit(f"    mov qword ptr [rbp{dst}], 22")
                self.emit(
                    f"    movsxd rax, dword ptr {self._mem(self._src_off(i, t, save_i, save_f))}")
                self.emit(f"    mov qword ptr [rbp{dst + 8}], rax")
            elif t == 'bool':
                self.emit(f"    mov qword ptr [rbp{dst}], 19")
                self.emit(
                    f"    mov eax, dword ptr {self._mem(self._src_off(i, t, save_i, save_f))}")
                self.emit(f"    mov qword ptr [rbp{dst + 8}], rax")
            elif t == 'float':
                self.emit(f"    mov qword ptr [rbp{dst}], 1")
                off = save_f[i] if i < 4 else 48 + 8 * (i - 4)
                self.emit(f"    movss xmm0, dword ptr {self._mem(off)}")
                self.emit("    cvtss2sd xmm0, xmm0")
                self.emit(f"    movsd qword ptr [rbp{dst + 8}], xmm0")
            elif t == 'double':
                self.emit(f"    mov qword ptr [rbp{dst}], 21")
                off = save_f[i] if i < 4 else 48 + 8 * (i - 4)
                self.emit(f"    mov rax, qword ptr {self._mem(off)}")
                self.emit(f"    mov qword ptr [rbp{dst + 8}], rax")
            elif t == 'str':
                self.emit(f"    mov qword ptr [rbp{dst}], 2")
                if i < 4:
                    self.emit(f"    mov rcx, qword ptr [rbp{save_i[i]}]")
                else:
                    self.emit(
                        f"    mov rcx, qword ptr {self._mem(48 + 8 * (i - 4))}")
                self.emit("    call runtime_export_from_wide")
                self.emit(f"    mov qword ptr [rbp{dst + 8}], rax")
            elif t == 'cstr':
                self.emit(f"    mov qword ptr [rbp{dst}], 2")
                self.emit(f"    mov rax, {src(i, t)}")
                self.emit(f"    mov qword ptr [rbp{dst + 8}], rax")
            else:  # int / ptr
                self.emit(f"    mov qword ptr [rbp{dst}], 0")
                self.emit(f"    mov rax, {src(i, t)}")
                self.emit(f"    mov qword ptr [rbp{dst + 8}], rax")
            self.emit(f"    lea rax, [rbp{dst}]")
            self.emit(f"    mov qword ptr [rbp{ptr_base + 8 * i}], rax")
        label = self.func_labels.get(name, f"func_{name}")
        self.emit(f"    lea rcx, [rbp{res_off}]")
        self.emit(f"    lea rdx, [rbp{ptr_base}]")
        self.emit(f"    mov r8, {n}")
        self.emit(f"    call {label}")
        if ret in ('int', 'i64', 'ptr', 'cstr'):
            self.emit(f"    mov rax, qword ptr [rbp{res_off + 8}]")
        elif ret == 'i32':
            self.emit(f"    mov eax, dword ptr [rbp{res_off + 8}]")
        elif ret == 'bool':
            self.emit(f"    mov eax, dword ptr [rbp{res_off + 8}]")
        elif ret == 'float':
            self.emit(f"    movsd xmm0, qword ptr [rbp{res_off + 8}]")
            self.emit("    cvtsd2ss xmm0, xmm0")
        elif ret == 'double':
            self.emit(f"    movsd xmm0, qword ptr [rbp{res_off + 8}]")
        elif ret == 'str':
            self.emit(f"    lea rcx, [rbp{res_off}]")
            self.emit("    call runtime_export_to_wide")
        else:  # none
            self.emit("    xor eax, eax")
        self.emit("    leave\n    ret")
        self.emit(f"{wrapper} ENDP\n")

    @staticmethod
    def _mem(off):
        return f"[rbp{off}]" if off < 0 else f"[rbp+{off}]"

    @staticmethod
    def _src_off(i, ptype, save_i, save_f):
        if i < 4:
            return save_f[i] if ptype in ('float', 'double') else save_i[i]
        return 48 + 8 * (i - 4)

    def gen_op(self, op):
        kind = op[0]
        if kind in ('func_int', 'method_func'):
            return
        if kind in ('struct_def', 'dll_import', 'exports'):
            return
        if kind == 'pos':
            self.gen_pos(op)
            return
        if kind == 'const':
            self.gen_const(op)
        elif kind == 'var':
            self.gen_var(op)
        elif kind in ('store', 'store_move'):
            self.gen_store(op)
        elif kind == 'assign':
            self.gen_assign(op)
        elif kind in ('add', 'sub', 'mul', 'div', 'floordiv', 'mod', 'pow',
                      'eq', 'ne', 'lt', 'gt', 'le', 'ge'):
            self.gen_binop(op)
        elif kind == 'bor':
            self.gen_bitwise(op, "or")
        elif kind == 'band':
            self.gen_bitwise(op, "and")
        elif kind == 'xor':
            self.gen_bitwise(op, "xor")
        elif kind == 'lshift':
            self.gen_shift(op, "shl")
        elif kind == 'rshift':
            self.gen_shift(op, "shr")
        elif kind == 'neg':
            self.gen_runtime_unary(op, "runtime_neg")
        elif kind == 'invert':
            self.gen_runtime_unary(op, "runtime_invert")
        elif kind == 'not':
            self.gen_not(op)
        elif kind == 'jni':
            pass
        elif kind == 'goto':
            self.gen_goto(op)
        elif kind == 'if_goto':
            self.gen_if_goto(op, jump_if_true=True)
        elif kind == 'if_not_goto':
            self.gen_if_goto(op, jump_if_true=False)
        elif kind == 'jz':
            self.gen_jz(op, jump_if_false=True)
        elif kind == 'jnz':
            self.gen_jz(op, jump_if_false=False)
        elif kind == 'label':
            self.gen_label(op)
        elif kind == 'call':
            self.gen_call(op)
        elif kind == 'asm_call':
            self.gen_asm_call(op)
        elif kind in self.BUILTIN_CALLS:
            self.gen_builtin(op)
        elif kind == 'return':
            self.gen_return(op)
        elif kind == 'return_none':
            self.gen_return_const(4)
        elif kind == 'return_null':
            self.gen_return_const(3)
        elif kind == 'new_list':
            self.gen_new_list(op)
        elif kind in ('list_append', 'list_append_move'):
            self.gen_list_append(op)
        elif kind == 'list_extend':
            self.gen_list_extend(op)
        elif kind == 'iter_list':
            self.gen_iter_list(op)
        elif kind == 'iter':
            self.gen_iter(op)
        elif kind == 'iter_next':
            self.gen_iter_next(op)
        elif kind == 'to_tuple':
            self.gen_to_tuple(op)
        elif kind == 'dict_update':
            self.gen_dict_update(op, 0)
        elif kind == 'dict_update_strict':
            self.gen_dict_update(op, 1)
        elif kind == 'expect_len':
            self.gen_expect_len(op)
        elif kind == 'match_eq':
            self.gen_match_eq(op)
        elif kind == 'is_type':
            self.gen_is_type(op)
        elif kind == 'convert_type':
            self.gen_convert_type(op)
        elif kind == 'using_enter':
            self.gen_using_enter(op)
        elif kind == 'get_attr_opt':
            self.gen_get_attr_opt(op)
        elif kind == 'base_view':
            self.gen_base_view(op)
        elif kind == 'exc_match':
            self.gen_exc_match(op)
        elif kind == 'exc_init':
            self.gen_exc_init(op)
        elif kind == 'current_exc':
            self.gen_current_exc(op)
        elif kind == 'current_exc_type':
            self.gen_current_exc_type(op)
        elif kind == 'reraise':
            self.emit("    call runtime_reraise")
        elif kind == 'raise':
            self.gen_raise(op)
        elif kind == 'raise_error':
            label = self.get_string_label(op[1])
            self.emit(f"    lea rcx, [{label}]\n    call runtime_raise_error")
        elif kind == 'with_enter':
            self.gen_with_enter(op)
        elif kind == 'pop_try':
            self.emit("    call runtime_pop_exception")
        elif kind == 'call_spread':
            self.gen_call_spread(op)
        elif kind == 'builtin_call':
            self.gen_builtin_call(op)
        elif kind == 'global_get':
            self.gen_global_get(op)
        elif kind == 'global_set':
            self.gen_global_set(op)
        elif kind == 'store_share':
            _, name, src = op
            off = self.alloc_temp(src)
            if self.in_function and name in self.local_vars:
                self.emit(f" lea rcx, [rbp{self.local_vars[name]}]")
            else:
                label = self.get_string_label(name)
                self.emit(f" lea rcx, [{label}]\n call get_var")
                self.emit(" mov rcx, rax")
            self.emit(f" lea rdx, [rbp{off}]")
            self.emit(" call runtime_store_share")

        elif kind == 'make_code':
            offd = self.alloc_temp(op[1])
            label = self.func_labels.get(op[2], f"func_{op[2]}")
            self.emit(
                f"    lea rcx, [rbp{offd}]\n"
                f"    lea rdx, [{label}]\n"
                f"    call runtime_new_code")
        elif kind == 'new_dict':
            self.gen_new_dict(op)
        elif kind in ('dict_set', 'dict_set_move'):
            self.gen_dict_set(op)
        elif kind == 'get_item':
            self.gen_get_item(op)
        elif kind in ('set_item', 'set_item_move'):
            self.gen_set_item(op)
        elif kind == 'address_of':
            _, dest, src = op
            offd = self.alloc_temp(dest)
            offs = self.alloc_temp(src)
            self.emit(
                f"    lea rcx, [rbp{offd}]\n"
                f"    lea rdx, [rbp{offs}]\n"
                f"    call runtime_buffer_address")
        elif kind == 'struct_new':
            _, dest, name = op
            offd = self.alloc_temp(dest)
            label = self.get_string_label(name)
            self.emit(
                f"    lea rcx, [rbp{offd}]\n"
                f"    lea rdx, [{label}]\n"
                f"    call runtime_struct_new")
        elif kind == 'get_attr':
            self.gen_get_attr(op)
        elif kind in ('set_attr', 'set_attr_move', 'set_attr_share'):
            self.gen_set_attr(op)
        elif kind == 'func':
            self.gen_func(op)
        elif kind == 'class':
            self.gen_class(op)
        elif kind == 'to_bi':
            self.gen_to_bi(op)
        elif kind == 'try':
            except_label, finally_label = op[1], op[2]
            env_off = self.alloc_raw(f"__env_{except_label}", 80)
            self.emit(f"    lea rcx, [rbp{env_off}]")
            self.emit(f"    call runtime_setjmp")
            self.emit(f"    test rax, rax")
            self.emit(f"    jnz {except_label}")
            self.emit(f"    lea rcx, [rbp{env_off}]")
            self.emit(f"    call runtime_push_exception")
        elif kind == 'end_try':
            normal_label, finally_label = op[1], op[2]
            self.emit("    call runtime_pop_exception")
            self.emit(f"    jmp {normal_label}")
        elif kind == 'except':
            pass
        elif kind == 'finally':
            pass
        elif kind == 'halt':
            self.gen_halt()
        elif kind == 'free':
            self.gen_free(op)
        elif kind == 'release':
            off = self.alloc_temp(op[1])
            self.emit(f"    lea rcx, [rbp{off}]\n    call runtime_free")
        elif kind == 'free_var':
            self.gen_free_var(op)
        elif kind == 'free_item':
            self.gen_free_item(op)
        elif kind == 'free_attr':
            self.gen_free_attr(op)
        else:
            raise NotImplementedError(
                f"AOT backend does not support instruction '{kind}' yet (this feature is currently interpreter-only)")

    def gen_free(self, op):
        _, dest, args = op
        offd = self.alloc_temp(dest)
        if args:
            name = self.temp_var_name.get(args[0])
            if name:
                if self.in_function and name in self.local_vars:
                    self.emit(f"    lea rcx, [rbp{self.local_vars[name]}]")
                else:
                    label = self.get_string_label(name)
                    self.emit(f"    lea rcx, [{label}]")
                    self.emit("    call get_var_slot")
                self.emit("    mov rcx, rax")
                self.emit("    call runtime_free")
            else:
                aoff = self.alloc_temp(args[0])
                self.emit(f"    lea rcx, [rbp{aoff}]")
                self.emit("    call runtime_free")
        self.emit(
            f"    mov qword ptr [rbp{offd}], 3\n"
            f"    mov qword ptr [rbp{offd + 8}], 0")

    def gen_free_var(self, op):
        _, dest, name = op
        offd = self.alloc_temp(dest)
        if self.in_function and name in self.local_vars:
            self.emit(f"    lea rcx, [rbp{self.local_vars[name]}]")
        else:
            label = self.get_string_label(name)
            self.emit(f"    lea rcx, [{label}]")
            self.emit("    call get_var_slot")
        self.emit("    mov rcx, rax")
        self.emit("    call runtime_free")
        self.emit(
            f"    mov qword ptr [rbp{offd}], 3\n"
            f"    mov qword ptr [rbp{offd + 8}], 0")

    def gen_free_item(self, op):
        _, dest, container, idx = op
        offd = self.alloc_temp(dest)
        offc = self.alloc_temp(container)
        offi = self.alloc_temp(idx)
        self.emit(
            f"    lea rcx, [rbp{offc}]\n"
            f"    lea rdx, [rbp{offi}]\n"
            f"    call runtime_free_item")
        self.emit(
            f"    mov qword ptr [rbp{offd}], 3\n"
            f"    mov qword ptr [rbp{offd + 8}], 0")

    def gen_free_attr(self, op):
        _, dest, obj, name = op
        offd = self.alloc_temp(dest)
        offo = self.alloc_temp(obj)
        nlabel = self.get_string_label(name)
        self.emit(
            f"    lea rcx, [rbp{offo}]\n"
            f"    lea rdx, [{nlabel}]\n"
            f"    call runtime_free_attr")
        self.emit(
            f"    mov qword ptr [rbp{offd}], 3\n"
            f"    mov qword ptr [rbp{offd + 8}], 0")

    def gen_to_bi(self, op):
        _, dest, src = op
        offs = self.alloc_temp(src)
        offd = self.alloc_temp(dest)
        self.emit(f"    lea rcx, [rbp{offd}]")
        self.emit(f"    lea rdx, [rbp{offs}]")
        self.emit(f"    call runtime_to_bi")

    def _emit_int_payload(self, off, value):
        if -(1 << 31) <= value < (1 << 31):
            self.emit(
                f"    mov qword ptr [rbp{off}], 0\n"
                f"    mov qword ptr [rbp{off + 8}], {value}")
        else:
            self.emit(
                f"    mov qword ptr [rbp{off}], 0\n"
                f"    mov rax, {value}\n"
                f"    mov qword ptr [rbp{off + 8}], rax")

    def gen_pos(self, op):
        """运行时错误定位：把当前语句/调用的行列号告诉运行时。"""
        _, line, col = op
        self.emit(
            f"    mov ecx, {line}\n"
            f"    mov edx, {col}\n"
            f"    call runtime_set_pos")

    def gen_const(self, op):
        _, dest, value = op
        off = self.alloc_temp(dest)
        if isinstance(value, bool):
            self.emit(
                f"    mov qword ptr [rbp{off}], 19\n"
                f"    mov qword ptr [rbp{off + 8}], {int(value)}")
        elif isinstance(value, I64):
            self._emit_int_payload(off, int(value))
        elif isinstance(value, Decimal):
            flabel = self.get_float_label(float(value))
            self.emit(
                f"    mov qword ptr [rbp{off}], 21\n"
                f"    mov rax, qword ptr [{flabel}]\n"
                f"    mov qword ptr [rbp{off + 8}], rax")
        elif isinstance(value, int):
            if -(1 << 63) <= value < (1 << 63):
                self._emit_int_payload(off, value)
            else:
                slabel = self.get_string_label(str(value))
                self.emit(
                    f"    lea rcx, [rbp{off}]\n"
                    f"    lea rdx, [{slabel}]\n"
                    f"    call runtime_bigint_from_dec")
        elif isinstance(value, float):
            flabel = self.get_float_label(value)
            self.emit(
                f"    mov qword ptr [rbp{off}], 1\n"
                f"    mov rax, qword ptr [{flabel}]\n"
                f"    mov qword ptr [rbp{off + 8}], rax")
        elif isinstance(value, WStr):
            slabel = self.get_wstring_label(str(value))
            self.emit(
                f"    mov qword ptr [rbp{off}], 26\n"
                f"    lea rax, [{slabel}]\n"
                f"    mov qword ptr [rbp{off + 8}], rax")
        elif isinstance(value, str):
            slabel = self.get_string_label(value)
            self.emit(
                f"    mov qword ptr [rbp{off}], 2\n"
                f"    lea rax, [{slabel}]\n"
                f"    mov qword ptr [rbp{off + 8}], rax")
        elif value is None:
            self.emit(
                f"    mov qword ptr [rbp{off}], 4\n"
                f"    mov qword ptr [rbp{off + 8}], 0")
        else:
            self.emit(
                f"    mov qword ptr [rbp{off}], 3\n"
                f"    mov qword ptr [rbp{off + 8}], 0")

    def gen_var(self, op):
        _, dest, name = op
        off = self.alloc_temp(dest)
        self.temp_var_name[dest] = name
        if getattr(self, 'current_method_caps', None) \
                and name in self.current_method_caps:
            # 方法捕获读：沿捕获栈找共享字典。
            # 必须放在 local_vars 检查之前——方法体里 store 过的名字
            # 会被 hoist 进 local_vars，但跨方法共享名必须走字典，
            # 否则读到的是本方法局部槽的初始 unknown。
            label = self.get_string_label(name)
            self.emit(f" lea rcx, [{label}]\n call runtime_cap_get")
            self.emit(" mov rcx, rax")
            self.emit(
                f" mov rax, qword ptr [rcx]\n"
                f" mov qword ptr [rbp{off}], rax")
            self.emit(
                f" mov rax, qword ptr [rcx + 8]\n"
                f" mov qword ptr [rbp{off + 8}], rax")
            return
        if self.current_func_caps and name in self.current_func_caps:
            # 嵌套普通函数的裸名捕获读：沿函数对象的捕获字典读取
            label = self.get_string_label(name)
            self.emit(f" lea rcx, [{label}]\n call runtime_cap_get")
            self.emit(" mov rcx, rax")
            self.emit(
                f" mov rax, qword ptr [rcx]\n"
                f" mov qword ptr [rbp{off}], rax")
            self.emit(
                f" mov rax, qword ptr [rcx + 8]\n"
                f" mov qword ptr [rbp{off + 8}], rax")
            return
        if name.startswith('__cap_'):
            # compiler 侧改名捕获读
            label = self.get_string_label(name)
            self.emit(f" lea rcx, [{label}]\n call runtime_cap_get")
            self.emit(" mov rcx, rax")
            self.emit(
                f" mov rax, qword ptr [rcx]\n"
                f" mov qword ptr [rbp{off}], rax")
            self.emit(
                f" mov rax, qword ptr [rcx + 8]\n"
                f" mov qword ptr [rbp{off + 8}], rax")
            return
        if self.in_function and name in self.local_vars:
            slot = self.local_vars[name]
            self.emit(f" lea rcx, [rbp{slot}]\n call runtime_deref")
            self.emit(" mov rcx, rax")
            self.emit(
                f" mov rax, qword ptr [rcx]\n"
                f" mov qword ptr [rbp{off}], rax")
            self.emit(
                f" mov rax, qword ptr [rcx + 8]\n"
                f" mov qword ptr [rbp{off + 8}], rax")
        else:
            label = self.get_string_label(name)
            self.emit(
                f" lea rcx, [{label}]\n"
                f" call get_var\n"
                f" mov rcx, rax")
            self.emit(
                f" mov rax, qword ptr [rcx]\n"
                f" mov qword ptr [rbp{off}], rax")
            self.emit(
                f" mov rax, qword ptr [rcx + 8]\n"
                f" mov qword ptr [rbp{off + 8}], rax")

    def gen_store(self, op):
        kind, name, src = op
        store_fn = "runtime_store_move" if kind == 'store_move' \
            else "runtime_store_clone"
        off = self.alloc_temp(src)
        if getattr(self, 'current_method_caps', None) \
                and name in self.current_method_caps:
            # 方法捕获写：局部槽照写（本方法后续若有非捕获读路径仍可用），
            # 再同步进捕获字典。必须放在 local_vars 检查之前，
            # 否则 hoisted 局部名只会写局部槽，其他方法看不见。
            if self.in_function and name in self.local_vars:
                slot = self.local_vars[name]
                self.emit(f" lea rcx, [rbp{slot}]")
                self.emit(f" lea rdx, [rbp{off}]")
                self.emit(f" call {store_fn}")
            label = self.get_string_label(name)
            self.emit(f" lea rcx, [{label}]")
            self.emit(f" lea rdx, [rbp{off}]")
            self.emit(" call runtime_cap_set")
            return
        if self.current_func_caps and name in self.current_func_caps:
            # 嵌套普通函数的裸名捕获写：局部槽（若存在）与捕获字典同步
            if self.in_function and name in self.local_vars:
                slot = self.local_vars[name]
                self.emit(f" lea rcx, [rbp{slot}]")
                self.emit(f" lea rdx, [rbp{off}]")
                self.emit(f" call {store_fn}")
            label = self.get_string_label(name)
            self.emit(f" lea rcx, [{label}]")
            self.emit(f" lea rdx, [rbp{off}]")
            self.emit(" call runtime_cap_set")
            return
        if name.startswith('__cap_'):
            # compiler 侧改名捕获写
            label = self.get_string_label(name)
            self.emit(f" lea rcx, [{label}]")
            self.emit(f" lea rdx, [rbp{off}]")
            self.emit(" call runtime_cap_set")
            return
        if self.in_function and name in self.local_vars:
            slot = self.local_vars[name]
            self.emit(f" lea rcx, [rbp{slot}]")
            self.emit(f" lea rdx, [rbp{off}]")
            self.emit(f" call {store_fn}")
        else:
            label = self.get_string_label(name)
            self.emit(f" lea rcx, [{label}]\n call get_var")
            self.emit(" mov rcx, rax")
            self.emit(f" lea rdx, [rbp{off}]")
            self.emit(f" call {store_fn}")

    def _var_slot_addr(self, name, reg):
        if self.in_function and name in self.local_vars:
            self.emit(f"    lea {reg}, [rbp{self.local_vars[name]}]")
        else:
            label = self.get_string_label(name)
            self.emit(f"    lea rcx, [{label}]\n    call get_var_slot")
            self.emit(f"    mov {reg}, rax")

    def gen_assign(self, op):
        _, dest, src = op
        offd = self.alloc_temp(dest)
        offs = self.alloc_temp(src)
        self.emit(
            f"    mov rax, qword ptr [rbp{offs}]\n"
            f"    mov qword ptr [rbp{offd}], rax")
        self.emit(
            f"    mov rax, qword ptr [rbp{offs + 8}]\n"
            f"    mov qword ptr [rbp{offd + 8}], rax")

    def gen_binop(self, op):
        _, dest, src1, src2 = op
        kind = op[0]
        off1 = self.alloc_temp(src1)
        off2 = self.alloc_temp(src2)
        offd = self.alloc_temp(dest)
        runtime_label = self.new_label("runtime")
        end_label = self.new_label("end")

        if kind in ('add', 'sub', 'mul', 'lt', 'gt', 'le', 'ge', 'eq', 'ne'):
            # fast path 前提：两个操作数都是 tag=0 的简单值（< 2^64）
            self.emit(f" mov rax, qword ptr [rbp{off1}]")
            self.emit(f" test rax, rax")
            self.emit(f" jnz {runtime_label}")
            self.emit(f" mov rcx, qword ptr [rbp{off2}]")
            self.emit(f" test rcx, rcx")
            self.emit(f" jnz {runtime_label}")
            self.emit(f" mov rax, qword ptr [rbp{off1 + 8}]")

            if kind == 'add':
                ok_label = self.new_label("ok")
                self.emit(f" add rax, qword ptr [rbp{off2 + 8}]")
                # CF 置位 = 和超出 2^64，tag=0 双字表示不了 → runtime
                self.emit(f" jc {runtime_label}")
                self.emit(f" mov qword ptr [rbp{offd}], 0")
                self.emit(f" mov qword ptr [rbp{offd + 8}], rax")
                self.emit(f" jmp {end_label}")
            elif kind == 'sub':
                # 借位 = 结果为负，tag=0 双字存不了负数 → runtime
                self.emit(f" sub rax, qword ptr [rbp{off2 + 8}]")
                self.emit(f" jc {runtime_label}")
                self.emit(f" mov qword ptr [rbp{offd}], 0")
                self.emit(f" mov qword ptr [rbp{offd + 8}], rax")
                self.emit(f" jmp {end_label}")
            elif kind == 'mul':
                ok_label = self.new_label("ok")
                self.emit(f" mov r10, qword ptr [rbp{off2 + 8}]")
                # 无符号 128 位乘，RDX:RAX 是完整积
                self.emit(f" mul r10")
                # RDX 非零 = 积超出 2^64，tag=0 双字表示不了 → runtime
                # 注意：绝不能把 RDX 写进 tag 槽，那是类型标记不是高字
                self.emit(f" jnz {runtime_label}")
                self.emit(f" mov qword ptr [rbp{offd}], 0")
                self.emit(f" mov qword ptr [rbp{offd + 8}], rax")
                self.emit(f" jmp {end_label}")
            else:
                # 比较类：cmp 不丢信息，直接用
                self.emit(f" cmp rax, qword ptr [rbp{off2 + 8}]")
                cond = {'lt': 'setl', 'gt': 'setg', 'le': 'setle',
                        'ge': 'setge', 'eq': 'sete', 'ne': 'setne'}[kind]
                self.emit(f" {cond} al\n movzx rax, al")
                self.emit(
                    f" mov qword ptr [rbp{offd}], 19\n"
                    f" mov qword ptr [rbp{offd + 8}], rax\n"
                    f" jmp {end_label}")

            # 统一的 runtime 出口：操作数原封不动还在栈上，
            # runtime 自己重读并构造真正的 bigint
            self.emit(f"{runtime_label}:")
            self.emit(
                f" lea rcx, [rbp{offd}]\n"
                f" lea rdx, [rbp{off1}]\n"
                f" lea r8, [rbp{off2}]\n"
                f" call runtime_{kind}")
            self.emit(f"{end_label}:")
        else:
            # div, floordiv, mod, pow：全部走 runtime
            self.emit(
                f" lea rcx, [rbp{offd}]\n"
                f" lea rdx, [rbp{off1}]\n"
                f" lea r8, [rbp{off2}]\n"
                f" call runtime_{kind}")

    def gen_bitwise(self, op, asm_op):
        _, dest, src1, src2 = op
        off1 = self.alloc_temp(src1)
        off2 = self.alloc_temp(src2)
        offd = self.alloc_temp(dest)
        self.emit(
            f"    mov rax, qword ptr [rbp{off1 + 8}]\n"
            f"    {asm_op} rax, qword ptr [rbp{off2 + 8}]")
        self.emit(
            f"    mov qword ptr [rbp{offd}], 0\n"
            f"    mov qword ptr [rbp{offd + 8}], rax")
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{off1}]\n"
            f"    lea r8, [rbp{off2}]\n"
            f"    call runtime_i32_pair")

    def gen_shift(self, op, asm_op):
        _, dest, src1, src2 = op
        off1 = self.alloc_temp(src1)
        off2 = self.alloc_temp(src2)
        offd = self.alloc_temp(dest)
        self.emit(
            f"    mov rax, qword ptr [rbp{off1 + 8}]\n"
            f"    mov rcx, qword ptr [rbp{off2 + 8}]\n"
            f"    {asm_op} rax, cl")
        self.emit(
            f"    mov qword ptr [rbp{offd}], 0\n"
            f"    mov qword ptr [rbp{offd + 8}], rax")
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{off1}]\n"
            f"    lea r8, [rbp{off2}]\n"
            f"    call runtime_i32_pair")

    def gen_unary(self, op, asm_op):
        _, dest, src = op
        offs = self.alloc_temp(src)
        offd = self.alloc_temp(dest)
        self.emit(
            f"    mov rax, qword ptr [rbp{offs + 8}]\n"
            f"    {asm_op} rax")
        self.emit(
            f"    mov qword ptr [rbp{offd}], 0\n"
            f"    mov qword ptr [rbp{offd + 8}], rax")

    def gen_runtime_unary(self, op, runtime_name):
        _, dest, src = op
        offs = self.alloc_temp(src)
        offd = self.alloc_temp(dest)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offs}]\n"
            f"    call {runtime_name}")
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offs}]\n"
            f"    call runtime_i32_unary")

    def gen_not(self, op):
        _, dest, src = op
        offs = self.alloc_temp(src)
        offd = self.alloc_temp(dest)
        slow = self.new_label("slow")
        done = self.new_label("done")
        self.emit(f"    cmp qword ptr [rbp{offs}], 0\n    jne {slow}")
        self.emit(
            f"    cmp qword ptr [rbp{offs + 8}], 0\n"
            f"    sete al\n    movzx rax, al")
        self.emit(
            f"    mov qword ptr [rbp{offd}], 19\n"
            f"    mov qword ptr [rbp{offd + 8}], rax\n"
            f"    jmp {done}")
        self.emit(
            f"{slow}:\n"
            f"    lea rcx, [rbp{offs}]\n"
            f"    call runtime_truthy")
        self.emit(f"    test rax, rax\n    sete al\n    movzx rax, al")
        self.emit(
            f"    mov qword ptr [rbp{offd}], 19\n"
            f"    mov qword ptr [rbp{offd + 8}], rax")
        self.emit(f"{done}:")

    def gen_goto(self, op):
        self.emit(f"    jmp {op[1]}")

    def gen_label(self, op):
        self.emit(f"{op[1]}:")

    @staticmethod
    def _collect_cap_names(sub_code):
        """收集子代码里引用的所有捕获名（__cap_ 前缀）。
        读指令可能是 global_get 或 var，写指令可能是 global_set /
        store / store_share——都要收，漏一种名单就不全。
        method_func 体也要递归。"""
        names = set()

        def walk(ops):
            for o in ops:
                kind = o[0]
                name = None
                if kind == 'global_get' and len(o) > 2:
                    name = o[2]
                elif kind == 'var' and len(o) > 2:
                    name = o[2]
                elif kind == 'global_set' and len(o) > 1:
                    name = o[1]
                elif kind in ('store', 'store_move') and len(o) > 1:
                    name = o[1]
                elif kind == 'store_share' and len(o) > 1:
                    name = o[1]
                if name and name.startswith('__cap_'):
                    names.add(name)
                elif kind == 'func':
                    walk(o[2])
                elif kind == 'method_func':
                    walk(o[3])

        walk(sub_code)
        return names

    def gen_if_goto(self, op, jump_if_true):
        _, src, label = op
        off = self.alloc_temp(src)
        slow = self.new_label("slow")
        done = self.new_label("done")
        self.emit(f"    cmp qword ptr [rbp{off}], 0\n    jne {slow}")
        self.emit(f"    cmp qword ptr [rbp{off + 8}], 0")
        self.emit(
            f"    {'jne' if jump_if_true else 'je'} {label}\n"
            f"    jmp {done}")
        self.emit(
            f"{slow}:\n"
            f"    lea rcx, [rbp{off}]\n"
            f"    call runtime_truthy\n"
            f"    test rax, rax")
        self.emit(f"    {'jnz' if jump_if_true else 'jz'} {label}")
        self.emit(f"{done}:")

    def gen_jz(self, op, jump_if_false):
        _, src, label = op
        off = self.alloc_temp(src)
        slow = self.new_label("slow")
        done = self.new_label("done")
        self.emit(f"    cmp qword ptr [rbp{off}], 0\n    jne {slow}")
        self.emit(f"    cmp qword ptr [rbp{off + 8}], 0")
        self.emit(
            f"    {'je' if jump_if_false else 'jne'} {label}\n"
            f"    jmp {done}")
        self.emit(
            f"{slow}:\n"
            f"    lea rcx, [rbp{off}]\n"
            f"    call runtime_truthy\n"
            f"    test rax, rax")
        self.emit(f"    {'jz' if jump_if_false else 'jnz'} {label}")
        self.emit(f"{done}:")

    def _emit_defaults_array(self, key, params, defaults):
        """在栈上铺一个「默认值数组」（每参数 16 字节 Value），返回它的偏移。

        协议与 runtime_func_set_defaults / runtime_class_method_defaults 一致：
        第 i 项 tag = -1 表示该参数没有默认值。
        """
        defaults_off = self.alloc_raw(key, len(params) * 16)
        for i, p in enumerate(params):
            pname = p['name']
            off_i = defaults_off + i * 16
            if pname not in defaults:
                self.emit(
                    f" mov qword ptr [rbp{off_i}], -1\n"
                    f" mov qword ptr [rbp{off_i + 8}], 0")
                continue
            val = defaults[pname]
            if isinstance(val, tuple) and len(val) == 2 and val[0] == 'tmp':
                # 非字面量默认值：定义处已经算好放在临时变量里，搬过来即可
                aoff = self.alloc_temp(val[1])
                self.emit(
                    f" mov rax, qword ptr [rbp{aoff}]\n"
                    f" mov qword ptr [rbp{off_i}], rax\n"
                    f" mov rax, qword ptr [rbp{aoff + 8}]\n"
                    f" mov qword ptr [rbp{off_i + 8}], rax")
                continue
            if p.get('type') == 'bi':
                self.emit(f" mov qword ptr [rbp{off_i}], 0")
                if isinstance(val, int) and not isinstance(val, bool):
                    self.emit(
                        f" mov qword ptr [rbp{off_i + 8}], {val}")
                elif isinstance(val, bool):
                    self.emit(
                        f" mov qword ptr [rbp{off_i + 8}], {int(val)}")
                else:
                    self.emit(
                        f" mov qword ptr [rbp{off_i + 8}], 0")
                self.emit(f" lea rcx, [rbp{off_i}]")
                self.emit(f" lea rdx, [rbp{off_i}]")
                self.emit(f" call runtime_to_bi")
            elif isinstance(val, bool):
                self.emit(
                    f" mov qword ptr [rbp{off_i}], 0\n"
                    f" mov qword ptr [rbp{off_i + 8}], {int(val)}")
            elif isinstance(val, int):
                self.emit(
                    f" mov qword ptr [rbp{off_i}], 0\n"
                    f" mov qword ptr [rbp{off_i + 8}], {val}")
            elif isinstance(val, Decimal):
                flabel = self.get_float_label(float(val))
                self.emit(
                    f" mov qword ptr [rbp{off_i}], 21\n"
                    f" mov rax, qword ptr [{flabel}]\n"
                    f" mov qword ptr [rbp{off_i + 8}], rax")
            elif isinstance(val, float):
                flabel = self.get_float_label(val)
                self.emit(
                    f" mov qword ptr [rbp{off_i}], 1\n"
                    f" mov rax, qword ptr [{flabel}]\n"
                    f" mov qword ptr [rbp{off_i + 8}], rax")
            elif isinstance(val, WStr):
                slabel = self.get_wstring_label(str(val))
                self.emit(
                    f" mov qword ptr [rbp{off_i}], 26\n"
                    f" lea rax, [{slabel}]\n"
                    f" mov qword ptr [rbp{off_i + 8}], rax")
            elif isinstance(val, str):
                slabel = self.get_string_label(val)
                self.emit(
                    f" mov qword ptr [rbp{off_i}], 2\n"
                    f" lea rax, [{slabel}]\n"
                    f" mov qword ptr [rbp{off_i + 8}], rax")
            elif val is None:
                self.emit(
                    f" mov qword ptr [rbp{off_i}], 4\n"
                    f" mov qword ptr [rbp{off_i + 8}], 0")
            elif val is NULL:
                self.emit(
                    f" mov qword ptr [rbp{off_i}], 3\n"
                    f" mov qword ptr [rbp{off_i + 8}], 0")
            else:
                self.emit(
                    f" mov qword ptr [rbp{off_i}], -1\n"
                    f" mov qword ptr [rbp{off_i + 8}], 0")
        return defaults_off

    def gen_func(self, op):
        _, name, sub_code, params, varargs, kwargs, ret_type, defaults = op
        func_label = self.func_label_by_id.get(
            id(op), self.func_labels.get(name, f"func_{name}"))
        off = self.alloc_temp(f"__fn_{name}")
        label = self.get_string_label(name)
        sig_label = self._make_sig(params)
        self.emit(
            f" lea rcx, [rbp{off}]\n"
            f" lea rdx, [{label}]\n"
            f" lea r8, [{func_label}]\n"
            f" lea r9, [{sig_label}]\n"
            f" call runtime_new_function")
        if defaults:
            defaults_off = self._emit_defaults_array(
                f"__defs_{name}", params, defaults)
            self.emit(f" lea rcx, [rbp{off}]")
            self.emit(f" lea rdx, [rbp{defaults_off}]")
            self.emit(f" call runtime_func_set_defaults")
        # ★ 挂接点：闭包捕获打包（必须在 define_function 之前）
        self.gen_cap_dict(op, off, name)
        self.emit(f" lea rcx, [rbp{off}]")
        self.emit(f" lea rdx, [{label}]")
        self.emit(" call runtime_define_function")

    def gen_dll_call(self, dest, func_name, args):
        nargs = len(args)
        offd = self.alloc_temp(dest)
        spec_label = self.get_string_label(self.dll_specs[func_name])
        if nargs > 0:
            args_arr_off = self.alloc_raw(f"__dllargs_{offd}", nargs * 8)
        else:
            args_arr_off = 0
        for i, a in enumerate(args):
            aoff = self.alloc_temp(a)
            self.emit(
                f"    lea rax, [rbp{aoff}]\n"
                f"    mov qword ptr [rbp{args_arr_off + i * 8}], rax")
        self.emit(f"    lea rcx, [rbp{offd}]")
        self.emit(f"    lea rdx, [{spec_label}]")
        if nargs > 0:
            self.emit(f"    lea r8, [rbp{args_arr_off}]")
        else:
            self.emit("    xor r8, r8")
        self.emit(f"    mov r9, {nargs}")
        self.emit("    call runtime_dll_call")

    def gen_cap_dict(self, op, fn_off, name):
        caps = list(self.captures_by_id.get(id(op), ()))
        for cname in self.func_caps.get(id(op), ()):
            if cname not in caps:
                caps.append(cname)
        if not caps:
            return
        dict_off = self.alloc_temp(f"__caps_{name}")
        self.emit(f" lea rcx, [rbp{dict_off}]")
        self.emit(" call runtime_new_dict")
        for cname in caps:
            clabel = self.get_string_label(cname)
            voff = self.alloc_temp(f"__capv_{name}_{cname}")
            koff = self.alloc_temp(f"__capk_{name}_{cname}")
            if cname.startswith('__cap_'):
                # compiler 侧全局捕获槽：get_var 返回槽指针(rax)
                self.emit(f" lea rcx, [{clabel}]")
                self.emit(" call get_var")
                self.emit(" mov rdx, qword ptr [rax]")
                self.emit(f" mov qword ptr [rbp{voff}], rdx")
                self.emit(" mov rdx, qword ptr [rax + 8]")
                self.emit(f" mov qword ptr [rbp{voff + 8}], rdx")
            elif self.current_func_caps and cname in self.current_func_caps:
                # 当前函数自身也是闭包：从当前函数的捕获栈取值
                self.emit(f" lea rcx, [{clabel}]")
                self.emit(" call runtime_cap_get")
                self.emit(" mov rcx, rax")
                self.emit(
                    f" mov rdx, qword ptr [rcx]\n"
                    f" mov qword ptr [rbp{voff}], rdx")
                self.emit(
                    f" mov rdx, qword ptr [rcx + 8]\n"
                    f" mov qword ptr [rbp{voff + 8}], rdx")
            elif self.in_function and cname in self.local_vars:
                # 包围函数的局部槽：快照当前值
                slot = self.local_vars[cname]
                self.emit(f" lea rcx, [rbp{slot}]")
                self.emit(" call runtime_deref")
                self.emit(" mov rcx, rax")
                self.emit(
                    f" mov rdx, qword ptr [rcx]\n"
                    f" mov qword ptr [rbp{voff}], rdx")
                self.emit(
                    f" mov rdx, qword ptr [rcx + 8]\n"
                    f" mov qword ptr [rbp{voff + 8}], rdx")
            else:
                # 兜底：普通全局槽
                self.emit(f" lea rcx, [{clabel}]")
                self.emit(" call get_var")
                self.emit(" mov rdx, qword ptr [rax]")
                self.emit(f" mov qword ptr [rbp{voff}], rdx")
                self.emit(" mov rdx, qword ptr [rax + 8]")
                self.emit(f" mov qword ptr [rbp{voff + 8}], rdx")
            # key = 字符串名
            self.emit(f" mov qword ptr [rbp{koff}], 2")
            self.emit(f" lea rax, [{clabel}]")
            self.emit(f" mov qword ptr [rbp{koff + 8}], rax")
            self.emit(f" lea rcx, [rbp{dict_off}]")
            self.emit(f" lea rdx, [rbp{koff}]")
            self.emit(f" lea r8, [rbp{voff}]")
            self.emit(" call runtime_dict_set")
        # fn->captures = dict
        self.emit(f" lea rcx, [rbp{fn_off}]")
        self.emit(f" lea rdx, [rbp{dict_off}]")
        self.emit(" call runtime_func_captures")

    def gen_call(self, op):
        _, dest, func_src, args, kwargs = op
        func_name = self.temp_var_name.get(func_src)
        if isinstance(func_name, str) and func_name in self.BUILTIN_CALLS \
                and not kwargs:
            self.gen_builtin((func_name, dest, args))
            return
        if isinstance(func_name, str) and func_name in self.dll_specs \
                and not kwargs:
            self.gen_dll_call(dest, func_name, args)
            return
        nargs = len(args)
        offd = self.alloc_temp(dest)
        off_func = self.alloc_temp(func_src)
        if isinstance(func_name, str) and func_name in self.int_funcs \
                and not kwargs and nargs <= 4:
            if func_name not in self.funcs_with_defaults:
                regs = ['rcx', 'rdx', 'r8', 'r9']
                for i, a in enumerate(args):
                    aoff = self.alloc_temp(a)
                    self.emit(
                        f"    mov {regs[i]}, qword ptr [rbp{aoff + 8}]")
                self.emit(f"    call func_{func_name}__int")
                self.emit(
                    f"    mov qword ptr [rbp{offd}], 0\n"
                    f"    mov qword ptr [rbp{offd + 8}], rax")
                return
        direct_label = None
        if isinstance(func_name, str) and func_name in self.func_labels \
                and isinstance(self.func_labels[func_name], str) and not kwargs:
            if func_name not in self.funcs_with_defaults:
                direct_label = self.func_labels[func_name]
        if nargs > 0:
            args_arr_off = self.alloc_raw(f"__argsarr_{offd}", nargs * 8)
        else:
            args_arr_off = 0
        for i, a in enumerate(args):
            aoff = self.alloc_temp(a)
            self.emit(
                f"    lea rax, [rbp{aoff}]\n"
                f"    mov qword ptr [rbp{args_arr_off + i * 8}], rax")
        kw_off = 0
        kw_pair_off = 0
        if kwargs:
            kw_off = self.alloc_temp(f"__kw_{offd}")
            kw_pair_off = self.alloc_raw(f"__kwpair_{offd}", 16)
            self.emit(f"    lea rcx, [rbp{kw_off}]\n    call runtime_new_dict")
            for k, v in kwargs.items():
                koff = self.alloc_temp(f"__kwkey_{offd}_{k}")
                kl = self.get_string_label(k)
                self.emit(
                    f"    mov qword ptr [rbp{koff}], 2\n"
                    f"    lea rax, [{kl}]\n"
                    f"    mov qword ptr [rbp{koff + 8}], rax")
                voff = self.alloc_temp(v)
                self.emit(
                    f"    lea rcx, [rbp{kw_off}]\n"
                    f"    lea rdx, [rbp{koff}]\n"
                    f"    lea r8, [rbp{voff}]\n"
                    f"    call runtime_dict_set")
            self.emit(f"    mov qword ptr [rbp{kw_pair_off}], {nargs}")
            self.emit(
                f"    lea rax, [rbp{kw_off}]\n"
                f"    mov qword ptr [rbp{kw_pair_off + 8}], rax")
        self.emit(f"    lea rcx, [rbp{offd}]")
        if direct_label is not None:
            if nargs > 0:
                self.emit(f"    lea rdx, [rbp{args_arr_off}]")
            else:
                self.emit(f"    xor rdx, rdx")
            self.emit(f"    mov r8, {nargs}\n    call {direct_label}")
        elif kwargs:
            self.emit(f"    lea rdx, [rbp{off_func}]")
            if nargs > 0:
                self.emit(f"    lea r8, [rbp{args_arr_off}]")
            else:
                self.emit(f"    xor r8, r8")
            self.emit(f"    lea r9, [rbp{kw_pair_off}]")
            self.emit("    call runtime_call_kw")
        else:
            self.emit(f"    lea rdx, [rbp{off_func}]")
            if nargs > 0:
                self.emit(f"    lea r8, [rbp{args_arr_off}]")
            else:
                self.emit(f"    xor r8, r8")
            self.emit(f"    mov r9, {nargs}\n    call runtime_call")

    def gen_asm_call(self, op):
        """('asm_call', dest, cls_name, args)：直接 call 编译期内联的 asm。

        ABI（EclFunc 约定）：
          rcx = 结果 Value 指针
          rdx = 参数 Value 数组指针（连续排布，每项 16 字节）
          r8  = 参数个数
        """
        _, dest, cls_name, args = op
        nargs = len(args)
        offd = self.alloc_temp(dest)
        if nargs > 0:
            args_arr_off = self.alloc_raw(f"__asmargs_{offd}", nargs * 16)
            for i, a in enumerate(args):
                aoff = self.alloc_temp(a)
                base = args_arr_off + i * 16
                self.emit(
                    f"    mov rax, qword ptr [rbp{aoff}]\n"
                    f"    mov qword ptr [rbp{base}], rax\n"
                    f"    mov rax, qword ptr [rbp{aoff + 8}]\n"
                    f"    mov qword ptr [rbp{base + 8}], rax")
        else:
            args_arr_off = 0
        self.emit(f"    lea rcx, [rbp{offd}]")
        if nargs > 0:
            self.emit(f"    lea rdx, [rbp{args_arr_off}]")
        else:
            self.emit("    xor rdx, rdx")
        self.emit(f"    mov r8, {nargs}")
        self.emit(f"    call {self._asm_label(cls_name)}")

    def gen_builtin(self, op):
        kind, dest, args = op
        offd = self.alloc_temp(dest)
        if kind == 'print':
            nargs = len(args)
            if nargs == 0:
                self.emit(
                    f"    mov qword ptr [rbp{offd}], 2\n"
                    f"    lea rax, [{self.get_string_label('')}]\n"
                    f"    mov qword ptr [rbp{offd + 8}], rax")
            else:
                for i, a in enumerate(args):
                    aoff = self.alloc_temp(a)
                    self.emit(f"    lea rcx, [rbp{aoff}]")
                    if i < nargs - 1:
                        self.emit("    call runtime_write")
                        self.emit("    call runtime_write_space")
                    else:
                        self.emit("    call runtime_print")
            self.emit(
                f"    mov qword ptr [rbp{offd}], 4\n"
                f"    mov qword ptr [rbp{offd + 8}], 0")
        elif kind in ('str', 'len', 'int', 'float', 'bool', 'type',
                      'chr', 'ord'):
            if args:
                aoff = self.alloc_temp(args[0])
                self.emit(
                    f"    lea rcx, [rbp{offd}]\n"
                    f"    lea rdx, [rbp{aoff}]\n"
                    f"    call runtime_{kind}")
            else:
                if kind == 'str':
                    self.emit(
                        f"    mov qword ptr [rbp{offd}], 2\n"
                        f"    lea rax, [{self.get_string_label('')}]\n"
                        f"    mov qword ptr [rbp{offd + 8}], rax")
                elif kind == 'len':
                    self.emit(
                        f"    mov qword ptr [rbp{offd}], 0\n"
                        f"    mov qword ptr [rbp{offd + 8}], 0")
                else:
                    self.emit(
                        f"    mov qword ptr [rbp{offd}], 4\n"
                        f"    mov qword ptr [rbp{offd + 8}], 0")
        elif kind == 'range':
            nargs = len(args)
            if nargs == 1:
                aoff = self.alloc_temp(args[0])
                soff = self.alloc_temp(f"__rstart_{offd}")
                self.emit(
                    f" mov qword ptr [rbp{soff}], 0\n"     # tag = VAL_INT
                    f" mov qword ptr [rbp{soff + 8}], 0\n"  # value = 0
                    f" lea rcx, [rbp{offd}]\n"
                    f" lea rdx, [rbp{soff}]\n"             # start = 指针
                    f" lea r8, [rbp{aoff}]\n"
                    f" mov r9, 1\n"
                    f" call runtime_range")

            elif nargs == 2:
                aoff = self.alloc_temp(args[0])
                boff = self.alloc_temp(args[1])
                self.emit(
                    f" lea rcx, [rbp{offd}]\n"
                    f" mov rdx, qword ptr [rbp{aoff + 8}]\n"   # 裸 int64
                    f" mov r8, qword ptr [rbp{boff + 8}]\n"
                    f" mov r9, 1\n"
                    f" call runtime_range")

            elif nargs == 3:
                aoff = self.alloc_temp(args[0])
                boff = self.alloc_temp(args[1])
                coff = self.alloc_temp(args[2])
                self.emit(
                    f" lea rcx, [rbp{offd}]\n"
                    f" lea rdx, [rbp{aoff}]\n"
                    f" lea r8, [rbp{boff}]\n"
                    f" mov r9, qword ptr [rbp{coff + 8}]\n"
                    f" call runtime_range")
            else:
                self.emit(
                    f"    mov qword ptr [rbp{offd}], 4\n"
                    f"    mov qword ptr [rbp{offd + 8}], 0")

    def gen_return(self, op):
        _, src = op
        off = self.alloc_temp(src)
        rtype = getattr(self, 'current_ret_type', None)
        if rtype in self.SCALAR_TYPES:
            tmp = self.alloc_temp(f"__retconv_{off}")
            label = self.get_string_label(rtype)
            self.emit(
                f"    lea rcx, [rbp{tmp}]\n"
                f"    lea rdx, [rbp{off}]\n"
                f"    lea r8, [{label}]\n"
                f"    call runtime_convert")
            off = tmp
        self.emit(
            f"    mov rcx, qword ptr [rbp{self.result_off}]\n"
            f"    mov rax, qword ptr [rbp{off}]\n"
            f"    mov qword ptr [rcx], rax")
        self.emit(
            f"    mov rax, qword ptr [rbp{off + 8}]\n"
            f"    mov qword ptr [rcx + 8], rax")
        self.emit("    leave\n    ret")

    def gen_return_const(self, tag):
        self.emit(
            f"    mov rcx, qword ptr [rbp{self.result_off}]\n"
            f"    mov qword ptr [rcx], {tag}\n"
            f"    mov qword ptr [rcx + 8], 0")
        self.emit("    leave\n    ret")

    def gen_new_list(self, op):
        offd = self.alloc_temp(op[1])
        self.emit(f"    lea rcx, [rbp{offd}]\n    call runtime_new_list")

    def gen_list_append(self, op):
        kind, dest, src = op
        fn = "runtime_list_append_move" if kind == 'list_append_move' \
            else "runtime_list_append"
        offd = self.alloc_temp(dest)
        offs = self.alloc_temp(src)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offs}]\n"
            f"    call {fn}")

    def gen_new_dict(self, op):
        offd = self.alloc_temp(op[1])
        self.emit(f"    lea rcx, [rbp{offd}]\n    call runtime_new_dict")

    def gen_dict_set(self, op):
        kind, dest, key, val = op
        fn = "runtime_dict_set_move" if kind == 'dict_set_move' \
            else "runtime_dict_set"
        offk = self.alloc_temp(key)
        offv = self.alloc_temp(val)
        self._emit_value_addr(dest, 'rcx')
        self.emit(f"    lea rdx, [rbp{offk}]\n    lea r8, [rbp{offv}]")
        self.emit(f"    call {fn}")

    def gen_list_extend(self, op):
        _, dest, src = op
        offd = self.alloc_temp(dest)
        offs = self.alloc_temp(src)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offs}]\n"
            f"    call runtime_list_extend")

    def gen_iter_list(self, op):
        _, dest, src = op
        offd = self.alloc_temp(dest)
        offs = self.alloc_temp(src)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offs}]\n"
            f"    call runtime_iter_list")

    def gen_iter(self, op):
        # it <- obj.__iter__()（内建容器返回原生迭代器，实例调用其方法）
        _, dest, src = op
        offd = self.alloc_temp(dest)
        offs = self.alloc_temp(src)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offs}]\n"
            f"    call runtime_get_iter")

    def gen_iter_next(self, op):
        # x <- it.__next__()；runtime_iter_next 返回 0 表示 StopIteration
        _, dest, src, end_label = op
        offd = self.alloc_temp(dest)
        offs = self.alloc_temp(src)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offs}]\n"
            f"    call runtime_iter_next")
        self.emit("    test rax, rax")
        self.emit(f"    jz {end_label}")

    def gen_to_tuple(self, op):
        _, dest, src = op
        offd = self.alloc_temp(dest)
        offs = self.alloc_temp(src)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offs}]\n"
            f"    call runtime_to_tuple")

    def gen_dict_update(self, op, strict):
        _, dest, src = op
        offd = self.alloc_temp(dest)
        offs = self.alloc_temp(src)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offs}]\n"
            f"    mov r8, {strict}\n"
            f"    call runtime_dict_update")

    def gen_expect_len(self, op):
        _, src, expected = op
        offs = self.alloc_temp(src)
        self.emit(
            f"    lea rcx, [rbp{offs}]\n"
            f"    mov rdx, {expected}\n"
            f"    call runtime_expect_len")

    def gen_match_eq(self, op):
        _, dest, a, b = op
        offd = self.alloc_temp(dest)
        offa = self.alloc_temp(a)
        offb = self.alloc_temp(b)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offa}]\n"
            f"    lea r8, [rbp{offb}]\n"
            f"    call runtime_match_eq")

    def gen_is_type(self, op):
        _, dest, src, type_name = op
        offd = self.alloc_temp(dest)
        offs = self.alloc_temp(src)
        label = self.get_string_label(type_name)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offs}]\n"
            f"    lea r8, [{label}]\n"
            f"    call runtime_is_type")

    def gen_convert_type(self, op):
        _, dest, src, type_name = op
        offd = self.alloc_temp(dest)
        offs = self.alloc_temp(src)
        label = self.get_string_label(type_name)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offs}]\n"
            f"    lea r8, [{label}]\n"
            f"    call runtime_convert")

    def gen_using_enter(self, op):
        _, dest, src = op
        offd = self.alloc_temp(dest)
        offs = self.alloc_temp(src)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offs}]\n"
            f"    call runtime_using_enter")

    def gen_get_attr_opt(self, op):
        _, dest, obj, name, found = op
        offd = self.alloc_temp(dest)
        offo = self.alloc_temp(obj)
        offf = self.alloc_temp(found)
        label = self.get_string_label(name)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offo}]\n"
            f"    lea r8, [{label}]\n"
            f"    call runtime_get_attr_opt")
        self.emit(
            f"    mov qword ptr [rbp{offf}], 0\n"
            f"    mov qword ptr [rbp{offf + 8}], rax")

    def gen_base_view(self, op):
        _, dest, self_src, base_name = op
        offd = self.alloc_temp(dest)
        offs = self.alloc_temp(self_src)
        label = self.get_string_label(base_name)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offs}]\n"
            f"    lea r8, [{label}]\n"
            f"    call runtime_base_view")

    def gen_exc_init(self, op):
        """基类内建异常的 __init__（super().__init__(msg) 写法）。"""
        _, dest, self_src, msg_src = op
        offs = self.alloc_temp(self_src)
        offd = self.alloc_temp(dest)
        self.emit(f"    lea rcx, [rbp{offs}]")
        if msg_src:
            offm = self.alloc_temp(msg_src)
            self.emit(f"    lea rdx, [rbp{offm}]")
        else:
            self.emit("    xor rdx, rdx")
        self.emit("    call runtime_exc_init")
        self.emit(
            f"    mov qword ptr [rbp{offd}], 4\n"
            f"    mov qword ptr [rbp{offd + 8}], 0")

    def gen_exc_match(self, op):
        _, dest, type_name = op
        offd = self.alloc_temp(dest)
        if type_name:
            label = self.get_string_label(type_name)
            self.emit(
                f"    lea rcx, [rbp{offd}]\n"
                f"    lea rdx, [{label}]\n"
                f"    call runtime_exc_match")
        else:
            self.emit(
                f"    lea rcx, [rbp{offd}]\n"
                f"    xor rdx, rdx\n"
                f"    call runtime_exc_match")

    def gen_current_exc(self, op):
        offd = self.alloc_temp(op[1])
        self.emit(f"    lea rcx, [rbp{offd}]\n    call runtime_get_exc_value")

    def gen_current_exc_type(self, op):
        offd = self.alloc_temp(op[1])
        self.emit(f"    lea rcx, [rbp{offd}]\n    call runtime_get_exc_type")

    def gen_call_spread(self, op):
        _, dest, func_src, pos_src, kw_src = op
        offd = self.alloc_temp(dest)
        off_f = self.alloc_temp(func_src)
        off_p = self.alloc_temp(pos_src)
        off_k = self.alloc_temp(kw_src)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{off_f}]\n"
            f"    lea r8, [rbp{off_p}]\n"
            f"    lea r9, [rbp{off_k}]\n"
            f"    call runtime_call_spread")

    def gen_builtin_call(self, op):
        _, dest, name, args, kwargs = op
        offd = self.alloc_temp(dest)
        if args:
            args_off = self.alloc_raw(f"__bargs_{offd}", len(args) * 8)
            for i, a in enumerate(args):
                aoff = self.alloc_temp(a)
                self.emit(
                    f"    lea rax, [rbp{aoff}]\n"
                    f"    mov qword ptr [rbp{args_off + i * 8}], rax")
        else:
            args_off = 0
        label = self.get_string_label(name)
        self.emit(f"    lea rcx, [rbp{offd}]")
        self.emit(f"    lea rdx, [{label}]")
        if args:
            self.emit(f"    lea r8, [rbp{args_off}]")
        else:
            self.emit("    xor r8, r8")
        self.emit(f"    mov r9, {len(args)}\n    call runtime_builtin_call")

    def gen_global_get(self, op):
        _, dest, name = op
        offd = self.alloc_temp(dest)
        label = self.get_string_label(name)
        if name.startswith('__cap_'):
            # 闭包捕获读：rcx=name，返回槽指针，拷两个 qword 到临时槽
            self.emit(f" lea rcx, [{label}]")
            self.emit(" call runtime_cap_get")
            self.emit(" mov rcx, rax")
            self.emit(f" mov rdx, qword ptr [rcx]")
            self.emit(f" mov qword ptr [rbp{offd}], rdx")
            self.emit(f" mov rdx, qword ptr [rcx + 8]")
            self.emit(f" mov qword ptr [rbp{offd + 8}], rdx")
            return
        self.emit(f" lea rcx, [{label}]\n call get_var")
        self.emit(f" mov rdx, qword ptr [rax]")
        self.emit(f" mov qword ptr [rbp{offd}], rdx")
        self.emit(f" mov rdx, qword ptr [rax + 8]")
        self.emit(f" mov qword ptr [rbp{offd + 8}], rdx")

    def gen_global_set(self, op):
        _, name, src = op
        offs = self.alloc_temp(src)
        label = self.get_string_label(name)
        if name.startswith('__cap_'):
            self.emit(f" lea rcx, [{label}]")
            self.emit(f" lea rdx, [rbp{offs}]")
            self.emit(" call runtime_cap_set")
            return
        self.emit(f" lea rcx, [{label}]\n call get_var")
        self.emit(" mov rcx, rax")
        self.emit(f" lea rdx, [rbp{offs}]")
        self.emit(" call runtime_store_share")

    def gen_with_enter(self, op):
        _, entered, leave, obj = op
        off_e = self.alloc_temp(entered)
        off_l = self.alloc_temp(leave)
        off_o = self.alloc_temp(obj)
        self.emit(
            f"    lea rcx, [rbp{off_e}]\n"
            f"    lea rdx, [rbp{off_l}]\n"
            f"    lea r8, [rbp{off_o}]\n"
            f"    call runtime_with_enter")

    def gen_raise(self, op):
        off = self.alloc_temp(op[1])
        self.emit(f"    lea rcx, [rbp{off}]\n    call runtime_raise_value")

    def gen_get_item(self, op):
        _, dest, obj, idx = op
        offd = self.alloc_temp(dest)
        offo = self.alloc_temp(obj)
        offi = self.alloc_temp(idx)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offo}]\n"
            f"    lea r8, [rbp{offi}]\n"
            f"    call runtime_get_item")

    def gen_set_item(self, op):
        kind, obj, idx, src = op
        fn = "runtime_set_item_move" if kind == 'set_item_move' \
            else "runtime_set_item"
        offi = self.alloc_temp(idx)
        offs = self.alloc_temp(src)
        self._emit_value_addr(obj, 'rcx')
        self.emit(f"    lea rdx, [rbp{offi}]\n    lea r8, [rbp{offs}]")
        self.emit(f"    call {fn}")

    def _emit_value_addr(self, temp, reg='rcx'):
        """把 temp 对应的“值地址”装进 reg（局部变量用栈槽，全局用 get_var）。"""
        name = self.temp_var_name.get(temp)
        if name:
            if self.in_function and name in self.local_vars:
                off = self.local_vars[name]
                self.emit(f"    lea rcx, [rbp{off}]\n    call runtime_deref")
                self.emit(f"    mov {reg}, rax")
                return
            label = self.get_string_label(name)
            self.emit(f"    lea {reg}, [{label}]")
            self.emit("    call get_var")
            self.emit(f"    mov {reg}, rax")
            return
        off = self.alloc_temp(temp)
        self.emit(f"    lea {reg}, [rbp{off}]")

    def gen_get_attr(self, op):
        _, dest, obj, name = op
        offd = self.alloc_temp(dest)
        offo = self.alloc_temp(obj)
        nlabel = self.get_string_label(name)
        self.emit(
            f"    lea rcx, [rbp{offd}]\n"
            f"    lea rdx, [rbp{offo}]\n"
            f"    lea r8, [{nlabel}]\n"
            f"    call runtime_get_attr")

    def gen_set_attr(self, op):
        kind, obj, name, src = op
        fn = {'set_attr_move': "runtime_set_attr_move",
              'set_attr_share': "runtime_set_attr_share"}.get(
                  kind, "runtime_set_attr")
        offs = self.alloc_temp(src)
        nlabel = self.get_string_label(name)
        self._emit_value_addr(obj, 'rcx')
        self.emit(f"    lea rdx, [{nlabel}]\n    lea r8, [rbp{offs}]")
        self.emit(f"    call {fn}")

    def gen_class(self, op):
        _, name, bases, methods = op
        cls_tmp = f"__cls_{name}"
        cls_off = self.alloc_raw(cls_tmp, 8)
        name_label = self.get_string_label(name)
        self.emit(
            f" lea rcx, [rbp{cls_off}]\n"
            f" lea rdx, [{name_label}]\n"
            f" call runtime_new_class")

        for base in bases:
            base_label = self.get_string_label(base)
            self.emit(f" lea rcx, [{base_label}]\n call get_var")
            self.emit(" mov rdx, rax")
            self.emit(f" mov rcx, qword ptr [rbp{cls_off}]")
            self.emit(" call runtime_class_add_base")

        for mname, minfo in methods.items():
            if mname == '__asm__' and name in self.asm_classes:
                # __asm__ 是编译期内联的方法，没有运行期函数体，
                # 不加进类的运行期方法表（否则引用未生成的标签）。
                continue

            fn_label = self._method_label(name, mname)
            sig_label = self._make_sig(minfo[1])
            mname_label = self.get_string_label(mname)
            mdefaults = minfo[5] if len(minfo) > 5 else {}

            if mdefaults:
                defs_off = self._emit_defaults_array(
                    f"__mdefs_{name}_{mname}", minfo[1], mdefaults)

            self.emit(
                f" mov rcx, qword ptr [rbp{cls_off}]\n"
                f" lea rdx, [{mname_label}]\n"
                f" lea r8, [{fn_label}]\n"
                f" lea r9, [{sig_label}]\n"
                f" call runtime_class_add_method_ex")

            if mdefaults:
                # 方法的默认参数：注册完方法后把默认值数组挂上去
                self.emit(
                    f" mov rcx, qword ptr [rbp{cls_off}]\n"
                    f" lea rdx, [{mname_label}]\n"
                    f" lea r8, [rbp{defs_off}]\n"
                    f" call runtime_class_method_defaults")

            # ★ 方法闭包捕获（后端补捕获版）：gen_class 的代码生成在
            # 包围函数帧里，self.local_vars 正是「类创建那一刻」的
            # 实参/局部槽。从栈槽快照 → 挂到 EclMethod.captures。
            # 每次 runtime_new_class 造出新方法，各带各的捕获，
            # 多次调用工厂互不串味。compiler 侧改名的 __cap_ 名
            # （captures_by_id 路径）走原来的全局槽读取，两路并存。
            mop = self.method_op_by_name.get((name, mname))
            caps = None
            if mop is not None:
                caps = self.captures_by_id.get(id(mop))
                if not caps:
                    caps = getattr(self, 'method_caps', {}).get(
                        (name, mname))
            if caps:
                dict_off = self.alloc_temp(f"__mcaps_{name}_{mname}")
                self.emit(f" lea rcx, [rbp{dict_off}]")
                self.emit(" call runtime_new_dict")
                packed_any = False
                for cname in caps:
                    compiler_named = cname.startswith('__cap_')
                    if not compiler_named:
                        # 后端名单：捕获值在包围函数的栈槽里
                        if not (self.in_function
                                and cname in self.local_vars):
                            continue  # 不在包围函数帧里（真全局），跳过
                    packed_any = True
                    clabel = self.get_string_label(cname)
                    voff = self.alloc_temp(
                        f"__mcapv_{name}_{mname}_{cname}")
                    koff = self.alloc_temp(
                        f"__mcapk_{name}_{mname}_{cname}")
                    if compiler_named:
                        # __cap_x 槽在全局变量区：get_var 取槽指针
                        self.emit(f" lea rcx, [{clabel}]")
                        self.emit(" call get_var")
                        self.emit(" mov rdx, qword ptr [rax]")
                        self.emit(f" mov qword ptr [rbp{voff}], rdx")
                        self.emit(" mov rdx, qword ptr [rax + 8]")
                        self.emit(f" mov qword ptr [rbp{voff + 8}], rdx")
                    else:
                        # 包围函数局部槽：deref（恒等）拿 Value，拷 tag/val
                        slot = self.local_vars[cname]
                        self.emit(f" lea rcx, [rbp{slot}]")
                        self.emit(" call runtime_deref")
                        self.emit(" mov rcx, rax")
                        self.emit(
                            f" mov rdx, qword ptr [rcx]\n"
                            f" mov qword ptr [rbp{voff}], rdx")
                        self.emit(
                            f" mov rdx, qword ptr [rcx + 8]\n"
                            f" mov qword ptr [rbp{voff + 8}], rdx")
                    # key = 字符串名
                    self.emit(f" mov qword ptr [rbp{koff}], 2")
                    self.emit(f" lea rax, [{clabel}]")
                    self.emit(f" mov qword ptr [rbp{koff + 8}], rax")
                    self.emit(f" lea rcx, [rbp{dict_off}]")
                    self.emit(f" lea rdx, [rbp{koff}]")
                    self.emit(f" lea r8, [rbp{voff}]")
                    self.emit(" call runtime_dict_set")
                if packed_any:
                    self.emit(f" mov rcx, qword ptr [rbp{cls_off}]")
                    self.emit(f" lea rdx, [{mname_label}]")
                    self.emit(f" lea r8, [rbp{dict_off}]")
                    self.emit(" call runtime_method_captures")

        out_off = self.alloc_temp(f"__clsval_{name}")
        self.emit(
            f" mov qword ptr [rbp{out_off}], 10\n"
            f" mov rax, qword ptr [rbp{cls_off}]\n"
            f" mov qword ptr [rbp{out_off + 8}], rax")
        self.emit(f" lea rcx, [{name_label}]\n call get_var")
        self.emit(
            f" mov rcx, qword ptr [rbp{out_off}]\n"
            f" mov qword ptr [rax], rcx")
        self.emit(
            f" mov rcx, qword ptr [rbp{out_off + 8}]\n"
            f" mov qword ptr [rax + 8], rcx")

    def gen_halt(self):
        self.emit("    xor eax, eax\n    leave\n    ret")
