from errors import EclException, LexerError, ReturnSignal, YieldSignal
from class_and_vars import (NULL, UNKNOWN, Cell, EclInstance, Program,
                            EclFunction, EclClass, EclOverload, BaseProxy,
                            ScopeView, I64, EclStruct,
                            clone_value, destroy_value)


class GlobalView:
    """code 对象执行后返回的全局视图"""

    def __init__(self, cells, interpreter):
        self.cells = cells          # dict[str, Cell]
        self.interpreter = interpreter

    def get(self, name):
        if name in self.cells:
            return self.cells[name].value
        return None

    def set(self, name, value):
        if name in self.cells:
            self.cells[name].value = value
        else:
            self.cells[name] = Cell(value)

    def keys(self):
        return list(self.cells.keys())

    def __repr__(self):
        return f"<global {list(self.cells.keys())}>"


class CodeObject:
    """code 类型的值：延迟解析的代码块"""

    def __init__(self, source, scope, interpreter, line=0, col=0):
        self.source = source
        self.scope = scope
        self.interpreter = interpreter
        self.line = line
        self.col = col
        self._stmts = None

    def _parse(self):
        if self._stmts is not None:
            return self._stmts
        try:
            from token_parse import split_token
            from ast_parse import Parser
            tokens = split_token(self.source)
            parser = Parser(tokens)
            program = parser.parse()
        except (LexerError, Exception) as e:
            self.interpreter.error(
                f"code object parse failed: {e}", self, 'SyntaxError')
        self._stmts = program.body
        return self._stmts

    def run(self):
        from compiler import Compiler
        stmts = self._parse()
        code_globals = {}
        parent_scope = dict(self.scope)
        for k, v in parent_scope.items():
            code_globals[k] = v
        for k, v in self.interpreter.globals.items():
            if k not in code_globals:
                code_globals[k] = v
        compiler = Compiler()
        code, exception_table = compiler.compile_program(Program(stmts), '.')
        vm = VM(code, exception_table, code_globals,
                self.interpreter, parent_scope=parent_scope)
        try:
            vm.run()
        except YieldSignal:
            self.interpreter.error(
                "yield can only be used inside a function body", None, 'SyntaxError')
        new_cells = {k: v for k, v in code_globals.items()
                     if k not in parent_scope
                     and k not in self.interpreter.globals}
        return GlobalView(new_cells, self.interpreter)

    def __repr__(self):
        return f"<code object at {self.line}:{self.col}>"


class VM:
    def __init__(self, code, exception_table, scope, interpreter,
                 parent_scope=None):
        self.code = code
        self.exception_table = exception_table or []
        self.scope = scope
        self.interpreter = interpreter
        if parent_scope is None:
            self.parent_scope = []
        elif isinstance(parent_scope, dict):
            self.parent_scope = [parent_scope]
        else:
            self.parent_scope = list(parent_scope)
        self.temps = {}
        self.pc = 0
        self.current_exc = None
        # 当前执行到的源码位置（('pos', line, col) 指令更新），
        # 运行时错误没有位置时用它补上行列号。
        self.cur_line = 0
        self.cur_col = 0
        self.with_stack = []
        self.labels = {}
        for i, op in enumerate(code):
            if op[0] == 'label':
                self.labels[op[1]] = i + 1
        # 解析异常表里的标签
        for entry in self.exception_table:
            if 'handler_pc' not in entry:
                label = entry.get('handler_label')
                entry['handler_pc'] = self.labels.get(label)

    # ---------- 默认参数 ----------

    def _resolve_defaults(self, defaults):
        """把 IR 里的默认值来源解析成真正的值。

        默认参数在 IR 里有两种写法：
          - 常量（字面量/一元常量，可直接进缓存）；
          - ('tmp', 临时变量)：非字面量表达式，定义处求值一次（Python 语义）。
        """
        if not defaults:
            return defaults
        out = {}
        for k, v in defaults.items():
            if isinstance(v, tuple) and len(v) == 2 and v[0] == 'tmp':
                out[k] = self.temps.get(v[1])
            else:
                out[k] = v
        return out

    def _resolve_methods(self, methods):
        """类的方法表里每个方法的默认值同样要解析。"""
        if not methods:
            return methods
        out = {}
        for mname, minfo in methods.items():
            if isinstance(minfo, tuple) and len(minfo) >= 6:
                code, params, varargs, kwargs, ret, defaults = minfo[:6]
                out[mname] = (code, params, varargs, kwargs, ret,
                              self._resolve_defaults(defaults))
            else:
                out[mname] = minfo
        return out

    # ---------- 执行循环 ----------

    def run(self):
        while self.pc < len(self.code):
            try:
                op = self.code[self.pc]
                self.pc += 1
                self.exec_op(op)
            except ReturnSignal:
                raise
            except YieldSignal:
                raise
            except EclException as e:
                # 运行时错误补行列号（构造异常时可能还不知道位置）
                e.set_position(self.cur_line, self.cur_col)
                if self._unwind_with_for_exception(e):
                    continue
                if not self.handle_exception(e):
                    raise

    def handle_exception(self, e):
        self.current_exc = e
        for entry in sorted(self.exception_table,
                            key=lambda x: x.get('try_start', 0),
                            reverse=True):
            start = entry.get('try_start', 0)
            end = entry.get('try_end', -1)
            if not (start <= self.pc <= end):
                continue
            exc_type = entry.get('exc_type')
            if exc_type is not None and not self.interpreter.exc_matches(
                    e.exc_type, exc_type, getattr(e, 'cls', None)):
                continue
            handler = entry.get('handler_pc')
            if handler is None:
                continue
            if entry.get('exc_name'):
                self.scope[entry['exc_name']] = Cell(e.binding)
            self.pc = handler
            return True
        return False

    # ---------- 变量 / 作用域 ----------

    def _scope_cell(self, name):
        for scope in [self.scope, self.interpreter.globals]:
            if name in scope:
                return scope[name], scope
        return None, None

    def get_var(self, name):
        cell, _ = self._scope_cell(name)
        if cell is not None:
            return cell.value
        # 闭包：上层作用域（last）
        for parent in self.parent_scope:
            if name in parent:
                return parent[name].value
        if name == 'global':
            return GlobalView(self.interpreter.globals, self.interpreter)
        if name == 'last':
            return ScopeView(self.parent_scope[0] if self.parent_scope else {})
        return UNKNOWN

    def set_var(self, name, value):
        # 赋值优先写当前作用域；函数内不会隐式修改全局变量
        cell = self.scope.get(name)
        if cell is not None:
            if cell.is_const:
                self.interpreter.error(
                    f"cannot reassign constant '{name}'", None, 'ConstChangingError')
            cell.value = value
            return
        self.scope[name] = Cell(value)

    # ---------- with 上下文 ----------

    def _call_leave(self, ctx, exc_type, exc_value):
        result = self.interpreter.call_value(
            ctx['leave'], [exc_type, exc_value], {})
        return self.interpreter._truthy(result)

    def _unwind_with_for_exception(self, e):
        while self.with_stack:
            ctx = self.with_stack.pop()
            exc_type = self.interpreter.exception_type(e.exc_type)
            if self._call_leave(ctx, exc_type, e):
                self.pc = ctx['end_pc']
                return True
        return False

    def _unwind_all_with(self):
        while self.with_stack:
            ctx = self.with_stack.pop()
            self._call_leave(ctx, None, None)

    def _unwind_with_for_jump(self, target):
        while self.with_stack:
            ctx = self.with_stack[-1]
            if ctx['start_pc'] <= target < ctx['end_pc']:
                return
            self.with_stack.pop()
            self._call_leave(ctx, None, None)

    def _jump(self, label):
        target = self.labels[label]
        self._unwind_with_for_jump(target)
        self.pc = target

    def _do_return(self, value):
        self._unwind_all_with()
        raise ReturnSignal(value)

    # ---------- 指令 ----------

    def exec_op(self, op):
        kind = op[0]
        if kind in ('method_func', 'try', 'except', 'finally'):
            return
        if kind == 'pos':
            # 运行时错误定位：记下当前语句/调用的行列号
            _, self.cur_line, self.cur_col = op
            return
        if kind == 'func_int':
            self._register_int_func(op)
            return
        if kind == 'struct_def':
            self.interpreter.register_struct(op[1], op[2])
            return
        if kind == 'struct_new':
            self.temps[op[1]] = self.interpreter.new_struct(op[2])
            return
        if kind == 'dll_import':
            self.interpreter.install_dll(op[1], op[2], self.scope)
            return
        if kind == 'exports':
            return
        elif kind == 'end_try':
            # op = ('end_try', normal_label, finally_label)
            self._jump(op[1])
            return
        elif kind == 'const':
            _, dest, value = op
            self.temps[dest] = value
        elif kind == 'free':
            _, dest, args = op
            if args:
                destroy_value(self.temps[args[0]])
                self.temps[args[0]] = NULL
            self.temps[dest] = NULL
        elif kind == 'release':
            # 编译器确认临时值不再被引用：释放它（新鲜操作数清理）。
            _, src = op
            destroy_value(self.temps[src])
            self.temps[src] = NULL
        elif kind == 'free_var':
            _, dest, name = op
            destroy_value(self.get_var(name))
            self.set_var(name, NULL)
            self.temps[dest] = NULL
        elif kind == 'free_item':
            _, dest, container, idx = op
            self._free_item(self.temps[container], self.temps[idx])
            self.temps[dest] = NULL
        elif kind == 'free_attr':
            _, dest, obj, name = op
            self._free_attr(self.temps[obj], name)
            self.temps[dest] = NULL
        elif kind == 'var':
            _, dest, name = op
            self.temps[dest] = self.get_var(name)
        elif kind == 'store':
            # `<-` 值语义：深拷贝
            _, name, src = op
            self.set_var(name, clone_value(self.temps[src]))
        elif kind in ('store_move', 'store_share'):
            # move：新鲜临时值移交所有权；share：内部绑定引用（with/生成器）
            _, name, src = op
            self.set_var(name, self.temps[src])
        elif kind == 'assign':
            _, dest, src = op
            self.temps[dest] = self.temps[src]
        elif kind in ('add', 'sub', 'mul', 'div', 'floordiv', 'mod',
                      'pow', 'eq', 'ne', 'lt', 'gt', 'le', 'ge',
                      'bor', 'band', 'xor', 'lshift', 'rshift'):
            _, dest, s1, s2 = op
            self.temps[dest] = self.interpreter.native_binop(
                kind, self.temps[s1], self.temps[s2])
        elif kind == 'neg':
            _, dest, src = op
            self.temps[dest] = self.interpreter.native_unary(
                '-', self.temps[src])
        elif kind == 'invert':
            _, dest, src = op
            self.temps[dest] = self.interpreter.native_unary(
                '~', self.temps[src])
        elif kind == 'not':
            _, dest, src = op
            self.temps[dest] = not self.interpreter._truthy(self.temps[src])
        elif kind == 'convert_type':
            _, dest, src, type_name = op
            self.temps[dest] = self.interpreter.convert_type(
                self.temps[src], type_name)
        elif kind == 'to_bi':
            _, dest, src = op
            self.temps[dest] = self.interpreter.convert_type(
                self.temps[src], 'bi')
        elif kind == 'new_code_var':
            _, dest, src = op
            src_val = self.temps[src]
            if isinstance(src_val, str):
                self.temps[dest] = CodeObject(
                    src_val, self.scope, self.interpreter)
            else:
                self.interpreter.error(
                    f"code() argument must be str, got {type(src_val).__name__}",
                    None, 'TypeError')
        elif kind == 'goto':
            self._jump(op[1])
        elif kind in ('if_goto', 'if_not_goto', 'jz', 'jnz'):
            _, src, label = op
            truthy = self.interpreter._truthy(self.temps[src])
            take = {
                'if_goto': truthy,
                'if_not_goto': not truthy,
                'jnz': truthy,
                'jz': not truthy,
            }[kind]
            if take:
                self._jump(label)
        elif kind == 'jni':
            # 魔术方法返回 NotImplemented 时退回原生运算
            _, src, label = op
            if self.temps[src] is NotImplemented:
                self._jump(label)
        elif kind == 'label':
            pass
        elif kind == 'call':
            _, dest, func_src, args, kwargs = op
            func = self.temps[func_src]
            arg_vals = [self.temps[a] for a in args]
            kwarg_vals = {k: self.temps[v] for k, v in kwargs.items()}
            self.temps[dest] = self.interpreter.call_value(
                func, arg_vals, kwarg_vals)
        elif kind == 'call_spread':
            _, dest, func_src, pos_src, kw_src = op
            func = self.temps[func_src]
            pos = self.temps[pos_src]
            kwd = self.temps[kw_src]
            if not isinstance(pos, (list, tuple)):
                self.interpreter.error(
                    f"* unpacking requires list/tuple, got {type(pos).__name__}",
                    None, 'TypeError')
            if not isinstance(kwd, dict):
                self.interpreter.error(
                    f"** unpacking requires dict, got {type(kwd).__name__}",
                    None, 'TypeError')
            for k in kwd:
                if not isinstance(k, str):
                    self.interpreter.error(
                        f"** unpacking keys must be str, got {type(k).__name__}",
                        None, 'TypeError')
            self.temps[dest] = self.interpreter.call_value(
                func, list(pos), dict(kwd))
        elif kind == 'builtin_call':
            _, dest, fname, args, kwargs = op
            fn_cell, _ = self._scope_cell(fname)
            if fn_cell is None:
                self.interpreter.error(
                    f"unknown builtin function: '{fname}'", None, 'NameError')
            arg_vals = [self.temps[a] for a in args]
            kwarg_vals = {k: self.temps[v] for k, v in kwargs.items()}
            self.temps[dest] = self.interpreter.call_value(
                fn_cell.value, arg_vals, kwarg_vals)
        # ---------- 内置函数（AOT 兼容指令） ----------
        elif kind == 'print':
            _, dest, args = op
            out = [self.interpreter._builtin_str(self.temps[a]) for a in args]
            print(' '.join(out))
            self.temps[dest] = None
        elif kind == 'str':
            _, dest, args = op
            self.temps[dest] = self.interpreter._builtin_str(
                self.temps[args[0]]) if args else ""
        elif kind == 'len':
            _, dest, args = op
            self.temps[dest] = self.interpreter._builtin_len(
                self.temps[args[0]]) if args else 0
        elif kind == 'int':
            _, dest, args = op
            self.temps[dest] = self.interpreter._builtin_int(
                self.temps[args[0]]) if args else 0
        elif kind == 'float':
            _, dest, args = op
            self.temps[dest] = self.interpreter._builtin_float(
                self.temps[args[0]]) if args else 0.0
        elif kind == 'bool':
            _, dest, args = op
            self.temps[dest] = self.interpreter._builtin_bool(
                self.temps[args[0]]) if args else False
        elif kind == 'type':
            _, dest, args = op
            self.temps[dest] = self.interpreter._builtin_type(
                self.temps[args[0]]) if args else "none"
        elif kind == 'chr':
            _, dest, args = op
            self.temps[dest] = self.interpreter._builtin_chr(
                self.temps[args[0]]) if args else ""
        elif kind == 'ord':
            _, dest, args = op
            self.temps[dest] = self.interpreter._builtin_ord(
                self.temps[args[0]]) if args else 0
        elif kind == 'range':
            _, dest, args = op
            vals = [self.temps[a] for a in args]
            self.temps[dest] = self.interpreter._builtin_range(*vals)
        elif kind in ('return', 'return_none', 'return_null'):
            if kind == 'return':
                self._do_return(self.temps[op[1]])
            elif kind == 'return_none':
                self._do_return(None)
            else:
                self._do_return(NULL)
        # ---------- 容器 ----------
        elif kind == 'new_list':
            _, dest = op
            self.temps[dest] = []
        elif kind == 'iter_list':
            _, dest, src = op
            val = self.temps[src]
            if isinstance(val, dict):
                self.temps[dest] = list(val.keys())
            elif isinstance(val, (list, tuple, str)):
                self.temps[dest] = list(val)
            else:
                self.interpreter.error(
                    f"{self.interpreter._builtin_type(val)} is not iterable",
                    None, 'TypeError')
        elif kind == 'iter':
            # 迭代协议：obj.__iter__()
            _, dest, src = op
            self.temps[dest] = self.interpreter.get_iter(self.temps[src])
        elif kind == 'iter_next':
            # 迭代协议：x <- it.__next__()；StopIteration 跳到循环末尾
            _, dest, src, end_label = op
            try:
                self.temps[dest] = self.interpreter.iter_next(self.temps[src])
            except EclException as e:
                if e.exc_type == 'StopIteration':
                    self._jump(end_label)
                    return
                raise
        elif kind == 'yield':
            # 挂起生成器：把值交给调用方，恢复时从下一条指令继续。
            # yield 表达式本身的值是调用方 send 的值（暂不支持 send → none）。
            _, dest, src = op
            value = self.temps[src] if src is not None else None
            if dest:
                self.temps[dest] = None
            raise YieldSignal(value)
        elif kind in ('list_append', 'list_append_move'):
            _, dest, src = op
            val = self.temps[src]
            if kind == 'list_append':
                val = clone_value(val)
            self.temps[dest].append(val)
        elif kind == 'list_extend':
            _, dest, src = op
            src_val = self.temps[src]
            if not isinstance(src_val, (list, tuple)):
                self.interpreter.error(
                    f"* unpacking requires list/tuple, got {type(src_val).__name__}",
                    None, 'TypeError')
            self.temps[dest].extend(clone_value(x) for x in src_val)
        elif kind == 'new_dict':
            _, dest = op
            self.temps[dest] = {}
        elif kind in ('dict_set', 'dict_set_move'):
            _, dest, key_src, val_src = op
            key = clone_value(self.temps[key_src])
            val = self.temps[val_src]
            if kind == 'dict_set':
                val = clone_value(val)
            self.temps[dest][key] = val
        elif kind == 'dict_update':
            _, dest, src = op
            src_val = self.temps[src]
            if not isinstance(src_val, dict):
                self.interpreter.error(
                    f"** unpacking requires dict, got {type(src_val).__name__}",
                    None, 'TypeError')
            for k in src_val:
                if not isinstance(k, str):
                    self.interpreter.error(
                        f"** unpacking keys must be str, got {type(k).__name__}",
                        None, 'TypeError')
            self.temps[dest].update({clone_value(k): clone_value(v)
                                     for k, v in src_val.items()})
        elif kind == 'dict_update_strict':
            _, dest, src = op
            src_val = self.temps[src]
            if not isinstance(src_val, dict):
                self.interpreter.error(
                    f"** unpacking requires dict, got {type(src_val).__name__}",
                    None, 'TypeError')
            for k, v in src_val.items():
                if not isinstance(k, str):
                    self.interpreter.error(
                        f"** unpacking keys must be str, got {type(k).__name__}",
                        None, 'TypeError')
                if k in self.temps[dest]:
                    self.interpreter.error(
                        f"duplicate keyword argument: '{k}'", None, 'TypeError')
            self.temps[dest].update({clone_value(k): clone_value(v)
                                     for k, v in src_val.items()})
        elif kind == 'to_tuple':
            _, dest, src = op
            self.temps[dest] = tuple(self.temps[src])
        elif kind == 'expect_len':
            _, src, expected = op
            val = self.temps[src]
            try:
                actual = len(val)
            except TypeError:
                self.interpreter.error(
                    "fixed-length list requires a value that supports len()", None, 'TypeError')
            if actual != expected:
                self.interpreter.error(
                    f"fixed-length list requires {expected} elements, got {actual}",
                    None, 'ValueError')
        elif kind == 'new_range':
            _, dest, start, end, inclusive, step = op
            s = int(self.temps[start])
            e = int(self.temps[end])
            st = int(self.temps[step]) if step else 1
            stop = e + (1 if inclusive else 0)
            self.temps[dest] = list(range(s, stop, st))
        elif kind == 'get_item':
            _, dest, obj, idx = op
            obj_val = self.temps[obj]
            idx_val = self.temps[idx]
            try:
                self.temps[dest] = obj_val[idx_val]
            except (IndexError, KeyError) as e:
                # 消息和 AOT 对齐（runtime_get_item 只写 "类型: 消息"）
                self.interpreter.error(str(e), None, type(e).__name__)
            except TypeError:
                self.interpreter.error(
                    "object does not support indexing", None, 'TypeError')
        elif kind in ('set_item', 'set_item_move'):
            _, obj, idx, src = op
            val = self.temps[src]
            if kind == 'set_item':
                val = clone_value(val)
            try:
                self.temps[obj][self.temps[idx]] = val
            except (IndexError, KeyError) as e:
                self.interpreter.error(str(e), None, type(e).__name__)
            except TypeError:
                self.interpreter.error(
                    "object does not support item assignment", None, 'TypeError')
        elif kind == 'get_attr':
            _, dest, obj, name = op
            self.temps[dest] = self.interpreter.get_attr(
                self.temps[obj], name)
        elif kind == 'address_of':
            _, dest, src = op
            self.temps[dest] = self.interpreter.address_of(self.temps[src])
        elif kind == 'get_attr_opt':
            _, dest, obj, name, found = op
            result = self.interpreter.get_attr_opt(self.temps[obj], name)
            self.temps[dest] = result
            self.temps[found] = result is not NULL
        elif kind in ('set_attr', 'set_attr_move', 'set_attr_share'):
            _, obj, name, src = op
            val = self.temps[src]
            if kind == 'set_attr':
                self.interpreter.set_attr(self.temps[obj], name, val)
            else:
                self.interpreter.set_attr_share(self.temps[obj], name, val)
        # ---------- 函数 / 类 ----------
        elif kind == 'func':
            _, name, sub_code, params, varargs, kwargs_name, ret_type, \
                defaults = op
            defaults = self._resolve_defaults(defaults)
            fn = EclFunction(name, sub_code, params, varargs, kwargs_name,
                             ret_type, self.interpreter, defaults,
                             closure=[self.scope] + self.parent_scope)
            old = self.scope.get(name)
            if old is not None and isinstance(old.value, EclFunction):
                ov = EclOverload(name, self.interpreter)
                ov.add(old.value)
                ov.add(fn)
                self.scope[name] = Cell(ov)
            elif old is not None and isinstance(old.value, EclOverload):
                old.value.add(fn)
            else:
                self.scope[name] = Cell(fn)
        elif kind == 'class':
            _, name, bases, methods = op
            base_classes = []
            exc_bases = []
            for b in bases:
                bv = self.get_var(b)
                if isinstance(bv, EclClass):
                    base_classes.append(bv)
                elif getattr(bv, 'exc_type', None):
                    # 内建异常类型（Exception / ValueError ...）不是 EclClass，
                    # 但 except 时要能按名字匹配，这里记下名字。
                    exc_bases.append(b)
            cls = EclClass(name, base_classes, self._resolve_methods(methods),
                           self.interpreter, exc_bases)
            cls.def_scope = [self.scope] + self.parent_scope
            self.scope[name] = Cell(cls)

        elif kind == 'new_code':
            _, dest, source = op
            self.temps[dest] = CodeObject(source, self.scope,
                                          self.interpreter)
        # ---------- using ----------
        elif kind == 'using_enter':
            _, dest, src = op
            val = self.temps[src]
            if not isinstance(val, (EclInstance, EclClass, BaseProxy)):
                self.interpreter.error(
                    f"using object must be an instance or class, got "
                    f"{self.interpreter._builtin_type(val)}",
                    None, 'TypeError')
            self.temps[dest] = val
        # ---------- with ----------
        elif kind == 'with_begin':
            _, dest, src, name, end_label = op
            obj = self.temps[src]
            enter = self.interpreter.get_attr_opt(obj, '__enter__')
            leave = self.interpreter.get_attr_opt(obj, '__leave__')
            if enter is NULL or leave is NULL:
                self.interpreter.error(
                    "with object must implement __enter__ and __leave__",
                    None, 'TypeError')
            entered = self.interpreter.call_value(enter, [], {})
            self.temps[dest] = entered
            if name:
                self.set_var(name, entered)
            self.with_stack.append({
                'obj': obj,
                'leave': leave,
                'name': name,
                'start_pc': self.pc,
                'end_pc': self.labels.get(end_label, len(self.code)),
            })
        elif kind == 'with_end':
            if self.with_stack:
                ctx = self.with_stack.pop()
                self._call_leave(ctx, None, None)
        # ---------- 异常 ----------
        elif kind == 'raise':
            _, src = op
            exc = self.temps[src]
            if isinstance(exc, EclException):
                raise exc
            if isinstance(exc, EclInstance):
                # 自定义异常类实例：类型名 = 类名，实例本身留给 except X as e
                cls = exc.cls
                msg = ''
                try:
                    msg = self.interpreter._builtin_str(exc)
                except Exception:
                    msg = cls.name
                raise EclException(cls.name, msg, value=exc, cls=cls)
            if isinstance(exc, EclClass):
                # raise MyErr（抛类本身）：只带类型名
                raise EclException(exc.name, '', cls=exc)
            if hasattr(exc, 'exc_type'):
                msg = getattr(exc, 'message', str(exc))
                raise EclException(exc.exc_type, msg)
            if isinstance(exc, str):
                # 与 AOT 的 set_current_exception 一致：
                # "Type: message" 拆成异常类型 + 消息；没有冒号时整个字符串是类型名。
                if ':' in exc:
                    exc_type, msg = exc.split(':', 1)
                    if msg.startswith(' '):
                        msg = msg[1:]
                    raise EclException(exc_type, msg)
                raise EclException(exc, '')
            raise EclException('Exception', str(exc))
        elif kind == 'reraise':
            if self.current_exc is not None:
                raise self.current_exc
            self.interpreter.error("no exception to re-raise", None, 'RuntimeError')
        elif kind == 'exc_match':
            _, dest, type_name = op
            if self.current_exc is None:
                self.temps[dest] = False
            elif type_name is None:
                self.temps[dest] = True
            else:
                self.temps[dest] = self.interpreter.exc_matches(
                    self.current_exc.exc_type, type_name,
                    getattr(self.current_exc, 'cls', None))
        elif kind == 'store_exc':
            _, name = op
            if self.current_exc is None:
                self.set_var(name, None)
            else:
                self.set_var(name, self.current_exc.binding)
        elif kind == 'exc_init':
            # 基类内建异常的 __init__（super().__init__(msg) 写法）
            _, dest, self_src, msg_src = op
            msg = self.temps[msg_src] if msg_src else None
            self.interpreter.exc_base_init(self.temps[self_src], msg)
            self.temps[dest] = None
        # ---------- match ----------
        elif kind == 'match_eq':
            _, dest, src, pat = op
            self.temps[dest] = self.interpreter.match_eq(
                self.temps[src], self.temps[pat])
        elif kind == 'match_multi':
            _, dest, src, values = op
            v = self.temps[src]
            self.temps[dest] = any(
                self.interpreter.match_eq(v, p) for p in values)
        elif kind == 'is_type':
            _, dest, src, type_name = op
            self.temps[dest] = self.interpreter.is_type(
                self.temps[src], type_name)
        # ---------- 赋值解包 ----------
        elif kind == 'unpack_assign':
            _, src, targets = op
            self._unpack_assign(self.temps[src], targets)
        elif kind == 'halt':
            self.pc = len(self.code)
        else:
            raise EclException('RuntimeError', f"unknown instruction: {kind}")

    def _unpack_assign(self, value, targets):
        if not isinstance(value, (list, tuple)):
            self.interpreter.error(
                f"unpacking assignment requires list/tuple, got "
                f"{self.interpreter._builtin_type(value)}",
                None, 'TypeError')
        seq = list(value)
        star_idx = None
        for i, (name, star) in enumerate(targets):
            if star:
                star_idx = i
                break
        if star_idx is None:
            if len(seq) < len(targets):
                self.interpreter.error(
                    f"not enough values to unpack: expected {len(targets)}, "
                    f"got {len(seq)}", None, 'ValueError')
            if len(seq) != len(targets):
                self.interpreter.error(
                    f"wrong number of values to unpack: expected {len(targets)}, "
                    f"got {len(seq)}", None, 'ValueError')
            for (name, _), v in zip(targets, seq):
                self.set_var(name, clone_value(v))
            return
        pre = targets[:star_idx]
        post = targets[star_idx + 1:]
        if len(seq) < len(pre) + len(post):
            self.interpreter.error(
                f"not enough values to unpack: expected at least {len(pre) + len(post)}, "
                f"got {len(seq)}", None, 'ValueError')
        for (name, _), v in zip(pre, seq):
            self.set_var(name, clone_value(v))
        star_name = targets[star_idx][0]
        self.set_var(star_name,
                     clone_value(seq[len(pre):len(seq) - len(post)]))
        for (name, _), v in zip(post, seq[len(seq) - len(post):]):
            self.set_var(name, clone_value(v))

    def _free_item(self, container, idx):
        """free(container[idx])：释放元素并置 null。"""
        if container is NULL or container is None:
            return
        try:
            if isinstance(container, list):
                i = int(idx)
                if i < 0:
                    i += len(container)
                if 0 <= i < len(container):
                    destroy_value(container[i])
                    container[i] = NULL
            elif isinstance(container, dict):
                if idx in container:
                    destroy_value(container[idx])
                    container[idx] = NULL
        except (TypeError, ValueError):
            pass

    def _free_attr(self, obj, name):
        if obj is NULL or obj is None:
            return
        if isinstance(obj, EclInstance):
            if name in obj.attrs:
                destroy_value(obj.attrs[name])
                obj.attrs[name] = NULL
        elif isinstance(obj, EclStruct):
            if name in obj.values:
                destroy_value(obj.values[name])
                obj.values[name] = NULL
                obj._obj = None
        elif isinstance(obj, dict):
            if name in obj:
                destroy_value(obj[name])
                obj[name] = NULL

    # ==========================================================
    # ---------- int 特化函数（与 asm.py gen_int_op 语义对齐） ----------
    # ==========================================================

    _INT_PARAM_TYPES = ('int', 'i64', 'i32', 'bool')

    def _register_int_func(self, op):
        """('func_int', name, body, params, ret_type) -> 注册为可调用函数"""
        _, name, sub_code, params, ret_type = op
        fn = EclFunction(name, sub_code, params, None, None, ret_type,
                         self.interpreter, {},
                         closure=[self.scope] + self.parent_scope)
        fn.is_int_func = True
        # 重载处理与 'func' 指令保持一致
        old = self.scope.get(name)
        if old is not None and isinstance(old.value, EclFunction):
            ov = EclOverload(name, self.interpreter)
            ov.add(old.value)
            ov.add(fn)
            self.scope[name] = Cell(ov)
        elif old is not None and isinstance(old.value, EclOverload):
            old.value.add(fn)
        else:
            self.scope[name] = Cell(fn)

    def _int_load(self, temps, operand):
        """操作数取值：('reg', name) / ('imm', n) / ('tmp', t)"""
        kind, val = operand
        if kind == 'imm':
            return val
        # reg 和 tmp 都按名字存进 temps，取值逻辑一致
        return temps[val]

    def call_int_func(self, fn, args):
        """解释执行 int 特化函数体。指令语义与 asm.py 的 gen_int_op 一一对应。"""
        interpreter = self.interpreter
        params = fn.params

        if len(args) != len(params):
            interpreter.error(
                f"{fn.name}() expects {len(params)} arguments, got {len(args)}",
                None, 'TypeError')

        temps = {}
        for i, p in enumerate(params):
            v = args[i]
            t = p.get('type')
            # 与 AOT 函数入口的 runtime_convert 对齐
            if t in self._INT_PARAM_TYPES:
                v = interpreter.convert_type(v, t)
            temps[p['name']] = v  # ('reg', name) 取值来源

        body = fn.code
        labels = {}
        for i, op in enumerate(body):
            if op[0] == 'label':
                labels[op[1]] = i + 1

        pc = 0
        n = len(body)
        while pc < n:
            op = body[pc]
            pc += 1
            k = op[0]

            if k == 'label':
                continue

            elif k == 'int_assign':
                temps[op[1]] = self._int_load(temps, op[2])

            elif k == 'int_store_var':
                temps[op[1]] = self._int_load(temps, op[2])

            elif k == 'int_add':
                temps[op[1]] = (self._int_load(temps, op[2])
                                + self._int_load(temps, op[3]))
            elif k == 'int_sub':
                temps[op[1]] = (self._int_load(temps, op[2])
                                - self._int_load(temps, op[3]))
            elif k == 'int_mul':
                temps[op[1]] = (self._int_load(temps, op[2])
                                * self._int_load(temps, op[3]))
            elif k == 'int_lt':
                temps[op[1]] = (self._int_load(temps, op[2])
                                < self._int_load(temps, op[3]))
            elif k == 'int_gt':
                temps[op[1]] = (self._int_load(temps, op[2])
                                > self._int_load(temps, op[3]))
            elif k == 'int_le':
                temps[op[1]] = (self._int_load(temps, op[2])
                                <= self._int_load(temps, op[3]))
            elif k == 'int_ge':
                temps[op[1]] = (self._int_load(temps, op[2])
                                >= self._int_load(temps, op[3]))
            elif k == 'int_eq':
                temps[op[1]] = (self._int_load(temps, op[2])
                                == self._int_load(temps, op[3]))
            elif k == 'int_ne':
                temps[op[1]] = (self._int_load(temps, op[2])
                                != self._int_load(temps, op[3]))

            elif k == 'int_and':
                temps[op[1]] = (bool(self._int_load(temps, op[2]))
                                and bool(self._int_load(temps, op[3])))
            elif k == 'int_or':
                temps[op[1]] = (bool(self._int_load(temps, op[2]))
                                or bool(self._int_load(temps, op[3])))

            elif k == 'int_neg':
                temps[op[1]] = -self._int_load(temps, op[2])
            elif k == 'int_not':
                temps[op[1]] = not self._int_load(temps, op[2])

            elif k == 'int_jz':
                if not self._int_load(temps, op[1]):
                    pc = labels[op[2]]
            elif k == 'int_jnz':
                if self._int_load(temps, op[1]):
                    pc = labels[op[2]]

            elif k == 'goto':
                pc = labels[op[1]]

            elif k == 'int_call':
                _, dest, fname, cargs = op
                callee = self.get_var(fname)
                if callee is UNKNOWN:
                    interpreter.error(
                        f"int specialization called undefined function: '{fname}'",
                        None, 'NameError')
                temps[dest] = interpreter.call_value(
                    callee,
                    [self._int_load(temps, a) for a in cargs], {})

            elif k == 'int_ret':
                return self._int_load(temps, op[1])
            elif k == 'int_ret_zero':
                return 0
            elif k == 'halt':
                return 0

            else:
                interpreter.error(
                    f"int specialization does not support instruction yet: {k}", None, 'RuntimeError')

        return 0  # 走到函数末尾，等价 int_ret_zero
