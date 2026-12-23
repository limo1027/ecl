from class_and_vars import (
    # 程序结构
    CompoundStmt, FuncDefStmt, ClassDefStmt, StructDefStmt,
    DecoratorStmt,
    ImportStmt, UsingStmt, DllImportStmt,
    # 语句
    IfStmt, WhileStmt, ForStmt, TryStmt, WithStmt, MatchStmt,
    MatchWildcard, MatchType, MatchLiteral, MatchMulti,
    BreakStmt, ContinueStmt, GotoStmt, LabelStmt, ReturnStmt, RaiseStmt,
    ExprStmt, Assign, UnpackAssignStmt, Swap, DefineStmt,
    ExternalExec,
    # 表达式
    Binary, Unary, Call, Literal, WStr, TupleExpr, ListExpr, DictExpr,
    RangeExpr, IfExpr, Attribute, Subscript, IsCheck, AddressOf,
    Variable, Starred, CodeLiteral, YieldExpr,
    # 值
    NULL, UNKNOWN, I64, contains_yield
)
from struct_layout import compute_layouts
import copy
import pathlib
import re
from decimal import Decimal
from ast_parse import Parser
from token_parse import split_token
from errors import ParseError, LexerError
import os


class CompileError(Exception):
    def __init__(self, message, node=None):
        self.message = message
        self.node = node
        if node and hasattr(node, 'line'):
            super().__init__(f"[Line {node.line}, Col {node.col}] {message}")
        else:
            super().__init__(message)


# 「默认参数不是可折叠常量」的哨兵（不能进 IR）
_NO_CONST = object()


class Compiler:
    """AST -> 三地址码 IR"""

    # 内建异常类型名：类可以继承它们，方法里也能写 Exception.__init__(msg)
    EXC_BASE_NAMES = {
        'Exception', 'ValueError', 'TypeError', 'IndexError', 'KeyError',
        'ZeroDivisionError', 'RuntimeError', 'NameError', 'AttributeError',
        'ConstChangingError', 'SyntaxError', 'DllNotFoundError', 'OSError',
        'StopIteration',
    }

    # AOT 后端（asm.py）已经支持的指令
    BUILTIN_CALLS = {'print', 'str', 'len',
                     'int', 'float', 'bool',
                     'type', 'range', 'free', 'chr', 'ord'}

    # 只由解释器 VM 实现的内置函数
    VM_BUILTINS = {
        'write', 'eprint', 'input', 'i64', 'double', 'bi', 'code',
        'list', 'tuple', 'dict', 'slice',
        'abs', 'max', 'min', 'sum', 'pow', 'sqrt', 'floor', 'ceil',
        'round', 'random', 'clone', 'id', 'hash', 'exit',
        'new_buffer', 'sizeof', 'str_from_ptr',
    }

    BUILTIN_RET_TYPES = {
        'print': 'none', 'write': 'none', 'eprint': 'none',
        'input': 'str', 'str': 'str', 'len': 'int', 'int': 'int',
        'i64': 'i64', 'float': 'float', 'double': 'double', 'bool': 'bool',
        'bi': 'bi', 'type': 'str', 'range': 'list', 'free': 'none',
        'list': 'list', 'tuple': 'tuple', 'dict': 'dict', 'slice': 'list',
        'abs': None, 'max': None, 'min': None, 'sum': None, 'pow': None,
        'sqrt': None, 'floor': 'int', 'ceil': 'int', 'round': None,
        'random': None, 'clone': None, 'id': 'int', 'hash': 'int',
        'exit': 'none', 'code': 'code',
        'new_buffer': 'buffer', 'sizeof': 'int', 'str_from_ptr': 'str',
        'chr': 'str', 'ord': 'int',
    }

    BASIC_TYPES = {'int', 'i64', 'float', 'double', 'str', 'bool'}

    def __init__(self, parent=None, aot_mode=False, release=False):
        self._parent = parent
        if parent is not None:
            self.aot_mode = parent.aot_mode
            self.release = parent.release
            self.var_types = dict(parent.var_types)
            self.func_sigs = parent.func_sigs
            self.func_names = parent.func_names
            self.concrete_overloads = parent.concrete_overloads
            self.generic_methods = parent.generic_methods
            self.generic_method_by_name = parent.generic_method_by_name
            self.known_classes = parent.known_classes
            self.known_structs = parent.known_structs
            self.struct_layouts = parent.struct_layouts
            self.classes_with_asm = parent.classes_with_asm
            self.class_info = parent.class_info
        else:
            self.aot_mode = aot_mode
            # release：AOT 构建里去掉运行时错误的行列号（不发 pos 指令）
            self.release = release
            self.var_types = {}
            self.func_sigs = {}
            self.func_names = set()
            # 普通（非泛型）函数的重载元数据：name -> [meta, ...]
            self.concrete_overloads = {}
            # 类内泛型方法：类名 -> 方法名 -> [FuncDefStmt, ...]
            self.generic_methods = {}
            # 泛型方法反查：方法名 -> [类名, ...]
            self.generic_method_by_name = {}
            self.known_classes = set()
            self.known_structs = {}
            self.struct_layouts = {}
            self.classes_with_asm = set()
            self.class_info = {}
            self.fallthrough = False
            # 新鲜临时值：来自字面量/构造器/分配型内置，未与任何变量共享。
            # 赋给变量/插入容器时可以直接移交所有权（move），无需深拷贝。
            self.fresh_temps = set()
            # 泛型模板：name -> [FuncDefStmt, ...]
            self.generic_templates = {}
            # 已经特化出来的函数：(id(模板), 具体类型) -> 特化后的函数名
            self.specialized = {}
            # 公开泛型特化的导出信息
            self.public_generic_exports = []
            self.specialize_depth = 0
            # 名字被重新绑定过的函数（装饰器等）：AOT 下不能再用直接 call
            self.reassigned_funcs = set()
        self.code = []
        self.exception_table = []
        self.temp_counter = 0
        self.label_counter = 0
        self.code_counter = 0
        self.break_label = None
        self.continue_label = None
        self.loop_depth = 0
        self.break_depth = 0
        self.aot_with_stack = []
        self.temp_type = {}
        self.int_mode = False
        self._int_func_name = None
        self.last_expr_temp = None
        # using 引入的成员（栈，元素是保存对象的临时变量名）
        self.using_stack = []
        # 当前作用域里已知绑定的名字（参数、self、基类名）
        self.bound_names = set()
        # 类体方法可用的基类名
        self.base_names = set()
        # 当前函数/code 对象里定义过的变量名
        self.assigned_names = set()
        self.assigned_order = []
        # 被嵌套函数通过 last.x 捕获的变量：AOT 下提升为全局槽
        self.force_globals = {}
        # 本函数的 last.x 映射到上层函数的捕获槽
        self.last_name_map = {}

    # ---------- 工具 ----------

    @staticmethod
    def _const_default_value(node):
        """默认参数能折叠成常量就返回常量，否则返回 _NO_CONST。"""
        if isinstance(node, Literal):
            return node.value
        if isinstance(node, Unary) and isinstance(node.right, Literal):
            v = node.right.value
            if node.op == '-':
                return -v
            if node.op == 'not':
                return not v
        return _NO_CONST

    def _clean_params(self, stmt):
        """把 stmt.params 清洗成 IR 安全的 params + defaults。

        params 里 default 只存 bool（有没有默认值），
        defaults 里存默认值的来源：
          - 常量（字面量 / 一元字面量）：直接存值，缓存友好；
          - 其它表达式：在**定义处**求值一次，存 ('tmp', 临时变量)，
            和 Python 一样（默认值只在 def 执行时算一次）。
        AST 节点不能进 IR。
        """
        clean_params = []
        defaults = {}
        for p in stmt.params:
            d = p.get('default')
            has_default = d is not None
            if has_default:
                const = self._const_default_value(d)
                if const is not _NO_CONST:
                    defaults[p['name']] = const
                else:
                    defaults[p['name']] = ('tmp', self.compile_expr(d))
            clean_params.append({
                'name': p['name'],
                'type': p.get('type'),
                'default': has_default,
            })
        # 把 *args / **kwargs 作为参数列表里的标记，VM 绑定参数时按位置处理
        if stmt.varargs:
            idx = stmt.varargs_index
            if idx is None:
                idx = len(clean_params)
            clean_params.insert(idx, {
                'name': stmt.varargs,
                'type': getattr(stmt, 'varargs_type', None),
                'default': False,
                'varargs': True,
            })
        if stmt.kwargs:
            clean_params.append({
                'name': stmt.kwargs,
                'type': getattr(stmt, 'kwargs_type', None),
                'default': False,
                'kwargs': True,
            })
        return clean_params, defaults

    def _root(self):
        c = self
        while c._parent is not None:
            c = c._parent
        return c

    def new_temp(self, type_name=None):
        root = self._root()
        root.temp_counter += 1
        t = f"t{root.temp_counter}"
        if type_name is not None:
            root.temp_type[t] = type_name
        return t

    def mark_fresh(self, t):
        """标记 t 持有独占的新分配值（可以 move，不必深拷贝）。"""
        self._root().fresh_temps.add(t)

    def is_fresh(self, t):
        return t in self._root().fresh_temps

    def _emit_store(self, name, src):
        """`name <- src`：普通值深拷贝；新鲜临时值直接移交所有权。"""
        if self.is_fresh(src):
            self.emit('store_move', name, src)
        else:
            self.emit('store', name, src)

    def new_label(self):
        root = self._root()
        root.label_counter += 1
        return f"L{root.label_counter}"

    def set_type(self, t, type_name):
        self._root().temp_type[t] = type_name

    def get_type(self, t):
        return self._root().temp_type.get(t)

    def _mark_assigned(self, name):
        if name not in self.assigned_names:
            self.assigned_names.add(name)
            self.assigned_order.append(name)

    def _mark_reassigned_func(self, name):
        """函数名被重新绑定（例如装饰器 desugar 的 f <- deco(f)）。"""
        self._root().reassigned_funcs.add(name)

    def _record_concrete_func(self, stmt, name=None, ret_type=None):
        """登记普通函数/重载的签名与参数元数据（供泛型重载决议用）。"""
        name = name or stmt.name
        if ret_type is None:
            ret_type = ('generator' if contains_yield(stmt.body)
                        else stmt.return_type)
        self.func_names.add(name)
        self.func_sigs.setdefault(name, []).append((
            [p.get('type') for p in stmt.params], ret_type,
        ))
        params = stmt.params
        self.concrete_overloads.setdefault(name, []).append({
            'name': name,
            'param_names': [p['name'] for p in params],
            'param_types': [p.get('type') for p in params],
            'param_defaults': [p.get('default') is not None for p in params],
            'varargs': stmt.varargs,
            'varargs_type': getattr(stmt, 'varargs_type', None),
            'varargs_index': getattr(stmt, 'varargs_index', None),
            'kwargs': stmt.kwargs,
            'kwargs_type': getattr(stmt, 'kwargs_type', None),
            'return_type': ret_type,
        })

    def _record_generic_method(self, class_name, stmt):
        """登记类里的泛型方法模板（类编译时预生成特化方法）。"""
        root = self._root()
        methods = root.generic_methods.setdefault(class_name, {})
        lst = methods.setdefault(stmt.name, [])
        if not any(t is stmt for t in lst):
            lst.append(stmt)
        by_name = root.generic_method_by_name.setdefault(stmt.name, [])
        if class_name not in by_name:
            by_name.append(class_name)

    def _collect_last_attrs(self, node, out):
        if node is None or isinstance(node, (str, int, float, bool)):
            return
        if isinstance(node, (list, tuple)):
            for item in node:
                self._collect_last_attrs(item, out)
            return
        if isinstance(node, dict):
            for item in node.values():
                self._collect_last_attrs(item, out)
            return
        if isinstance(node, Attribute) and isinstance(node.obj, Variable) \
                and node.obj.name == 'last':
            out.add(node.attr)
        fields = getattr(node, '__dataclass_fields__', None)
        if fields:
            for fname in fields:
                if fname in ('line', 'col'):
                    continue
                self._collect_last_attrs(getattr(node, fname, None), out)

    def _emit_global_get(self, name):
        vt = self.var_types.get(name)
        t = self.new_temp(vt)
        self.emit('global_get', t, name)
        return t

    def _emit_global_set(self, name, val):
        self.emit('global_set', name, val)

    def emit(self, *instr):
        self.code.append(instr)

    def emit_label(self, name):
        self.code.append(('label', name))

    # ---------- 入口 ----------
    def compile_program(self, program, dir_name=None):
        # 泛型模板：主文件 + import 进来的模块（名字按 import 规则扁平化）
        self.generic_templates = {}

        def load_module_ast(module_name):
            """加载模块 AST，每次调用都重新读取和解析文件"""
            # 搜索模块文件
            search_paths = [pathlib.Path(os.path.dirname(__file__)), pathlib.Path(
                os.path.dirname(__file__) + "/lib"),]
            if dir_name:
                search_paths.append(pathlib.Path(dir_name))
            module_path = None
            for base in search_paths:
                candidate = base / (module_name + '.ecl')
                if candidate.exists():
                    module_path = candidate
                    break

            if not module_path:
                print(f"Warning: module '{module_name}' not found")
                return None

            # 读取并解析
            mod_code = module_path.read_text(encoding='utf-8')
            mod_parser = Parser(split_token(mod_code))
            try:
                mod_program = mod_parser.parse()
            except (ParseError, LexerError) as e:
                raise CompileError(
                    f"Failed to parse module '{module_name}' ({module_path}): {e}")

            # 本模块自己声明的类名（导入时这些类会被加前缀，
            # 模块内部 class A(B) 的基类引用也要同步改名）
            own_class_names = {s.name for s in mod_program.body
                               if isinstance(s, ClassDefStmt)}
            # 模块自己声明的函数名：装饰器 @deco 里的 deco 也要跟着加前缀
            own_func_names = set()
            for s in mod_program.body:
                if isinstance(s, FuncDefStmt):
                    own_func_names.add(s.name)
                elif isinstance(s, DecoratorStmt) and s.func is not None:
                    own_func_names.add(s.func.name)

            # 递归处理模块内部的 import
            resolved_body = []
            for stmt in mod_program.body:
                if isinstance(stmt, ImportStmt):
                    resolved_body.extend(resolve_import(stmt))
                else:
                    resolved_body.append(stmt)

            return (resolved_body, own_class_names, own_func_names,
                    dict(mod_program.generic_templates or {}))

        def resolve_import(import_stmt):
            """处理单个 import 或 from-import，返回要注入 AST 的语句列表"""
            module_name = import_stmt.module

            # 加载模块 AST
            loaded = load_module_ast(module_name)
            if loaded is None:
                return []
            mod_body, own_class_names, own_func_names, mod_generics = loaded

            # 建立别名映射
            # e.g., from math import cube as c -> {"cube": "c"}
            from_imports = {}
            if import_stmt.names:
                for orig, alias in import_stmt.names:
                    from_imports[orig] = alias if alias else orig

            # 决定前缀
            if import_stmt.names:
                prefix = ""  # from-import 模式下函数名保持原名或别名
            elif import_stmt.alias:
                prefix = import_stmt.alias + "_"
            else:
                prefix = module_name + "_"

            expanded_body = []
            for stmt in mod_body:
                if isinstance(stmt, DecoratorStmt) and stmt.func is not None:
                    # 被装饰的函数名和装饰器引用遵循同一套扁平命名
                    orig_name = stmt.func.name
                    if import_stmt.names:
                        if orig_name in from_imports:
                            stmt.func.name = from_imports[orig_name]
                        stmt.target = from_imports.get(stmt.target, stmt.target)
                    else:
                        stmt.func.name = prefix + orig_name
                        if stmt.target in own_func_names \
                                or stmt.target in own_class_names:
                            stmt.target = prefix + stmt.target
                    expanded_body.append(stmt)
                elif isinstance(stmt, (FuncDefStmt, ClassDefStmt)):
                    orig_name = stmt.name

                    if import_stmt.names:
                        # from-import 模式：如果在导入名单里，直接改名
                        if orig_name in from_imports:
                            stmt.name = from_imports[orig_name]
                    else:
                        # 普通 import 模式：全部加上前缀
                        stmt.name = prefix + orig_name

                    if isinstance(stmt, ClassDefStmt):
                        # 基类引用遵循同一套扁平命名：
                        # 模块内部的 class A(B) -> class mod_A(mod_B)
                        if import_stmt.names:
                            stmt.bases = [from_imports.get(b, b)
                                          for b in stmt.bases]
                        else:
                            stmt.bases = [
                                prefix + b if b in own_class_names else b
                                for b in stmt.bases]

                    expanded_body.append(stmt)
                else:
                    expanded_body.append(stmt)

            # 模块里的泛型模板：名字同样按 import 规则扁平化
            for gname, gtempls in mod_generics.items():
                if import_stmt.names:
                    if gname not in from_imports:
                        continue
                    new_name = from_imports[gname]
                else:
                    new_name = prefix + gname
                for gtempl in (gtempls if isinstance(gtempls, list)
                               else [gtempls]):
                    if import_stmt.names:
                        gtempl.type_whitelist = [from_imports.get(t, t)
                                                 for t in gtempl.type_whitelist]
                    else:
                        gtempl.type_whitelist = [
                            prefix + t if t in own_class_names else t
                            for t in gtempl.type_whitelist]
                    gtempl.name = new_name
                    self.generic_templates.setdefault(
                        new_name, []).append(gtempl)

            return expanded_body

        # ---------- 主循环：处理顶层 AST ----------
        new_body = []
        for stmt in program.body:
            if isinstance(stmt, ImportStmt):
                new_body.extend(resolve_import(stmt))
            else:
                new_body.append(stmt)

        program.body = new_body

        # 主文件里的泛型模板（Parser 已从 body 里摘出来）
        for gname, gtempls in (getattr(program, 'generic_templates', {})
                               or {}).items():
            for gtempl in (gtempls if isinstance(gtempls, list)
                           else [gtempls]):
                self.generic_templates.setdefault(
                    gname, []).append(gtempl)

        # ---------- 收集带 __asm__ 的类（@@ 编译期内联路由用） ----------
        # 必须先于 compile_block：类可能写在 @@ 之后，而路由只认类自身的
        # __asm__ 方法（继承来的不算，和 asm.py 的 func_<类名>__asm__ 一致）。
        # class_info 另外记下基类链，解释执行时可以回退到继承来的 __exec__。
        self.class_info = {}
        for stmt in program.body:
            if isinstance(stmt, ClassDefStmt):
                self.class_info[stmt.name] = (
                    list(stmt.bases),
                    {s.name for s in stmt.body if isinstance(s, FuncDefStmt)})
        self.classes_with_asm = {name for name, (_, methods)
                                 in self.class_info.items()
                                 if '__asm__' in methods}

        # ---------- 收集 struct 布局 ----------
        for stmt in program.body:
            if isinstance(stmt, StructDefStmt):
                self.known_structs[stmt.name] = [
                    (f.type_name, f.name) for f in stmt.fields]
        self.struct_layouts = compute_layouts(self.known_structs)

        # ---------- 收集函数签名（支持同名重载） ----------
        self.func_names = set()
        for stmt in program.body:
            if isinstance(stmt, DecoratorStmt) and stmt.func is not None:
                # 装饰器脱糖：def f ... end; f <- deco(f)
                fn = stmt.func
                if fn.is_generic:
                    # 装饰泛型：每个特化都会套一次装饰器
                    self.generic_templates.setdefault(
                        fn.name, []).append(fn)
                    fn.is_decorated = True
                    for t in fn.type_whitelist:
                        self._mark_reassigned_func(f"{fn.name}__{t}")
                else:
                    self._record_concrete_func(fn)
                    self._mark_reassigned_func(fn.name)
            elif isinstance(stmt, FuncDefStmt):
                if stmt.is_generic:
                    self.generic_templates.setdefault(
                        stmt.name, []).append(stmt)
                else:
                    self._record_concrete_func(stmt)
            elif isinstance(stmt, ClassDefStmt):
                self.known_classes.add(stmt.name)
                for s in stmt.body:
                    if isinstance(s, FuncDefStmt) and s.is_generic:
                        self._record_generic_method(stmt.name, s)

        # ---------- FALLTHROUGH 是程序级开关 ----------
        self._root().fallthrough = self._scan_fallthrough(program.body)

        # ---------- public 泛型：预生成所有白名单特化供 DLL 导出 ----------
        for gname in list(self.generic_templates):
            for templ in list(self.generic_templates[gname]):
                if templ.visibility == 'public':
                    for concrete in templ.type_whitelist:
                        self._specialize_generic(
                            gname, templ, concrete, templ)

        # ---------- 生成 IR ----------
        self.last_expr_temp = None
        # struct 先全部登记，dll_import 的签名可以在声明之前引用
        for stmt in program.body:
            if isinstance(stmt, StructDefStmt):
                self.emit('struct_def', stmt.name,
                          [(f.type_name, f.name) for f in stmt.fields])
        self.compile_block(program.body)
        # DLL 导出信息（--target dll 用）
        exports = []
        for stmt in program.body:
            if isinstance(stmt, FuncDefStmt) and stmt.visibility == 'public':
                exports.append((
                    stmt.name,
                    [(p['name'], p.get('type')) for p in stmt.params],
                    stmt.return_type))
        for exp in getattr(self._root(), 'public_generic_exports', []):
            if exp not in exports:
                exports.append(exp)
        if exports:
            self.emit('exports', exports)
        self.emit('halt')
        return self.code, self.exception_table

    def _scan_fallthrough(self, stmts):
        for stmt in stmts:
            if isinstance(stmt, DefineStmt):
                if stmt.name == 'FALLTHROUGH' and stmt.is_const:
                    return True
            for field_name in ('body', 'else_body', 'finally_body'):
                sub = getattr(stmt, field_name, None)
                if isinstance(sub, list) and self._scan_fallthrough(sub):
                    return True
            if isinstance(stmt, CompoundStmt) and self._scan_fallthrough(stmt.stmts):
                return True
            if isinstance(stmt, MatchStmt):
                for c in stmt.cases:
                    if self._scan_fallthrough(c.body):
                        return True
            if isinstance(stmt, TryStmt):
                for ec in stmt.excepts:
                    if self._scan_fallthrough(ec['body']):
                        return True
            if isinstance(stmt, IfStmt):
                for _, eb in stmt.elifs:
                    if self._scan_fallthrough(eb):
                        return True
        return False

    # ---------- 块（using 作用域） ----------

    def compile_block(self, stmts):
        saved = len(self.using_stack)
        try:
            for stmt in stmts:
                if isinstance(stmt, UsingStmt):
                    src = self.compile_expr(stmt.expr)
                    tmp = self.new_temp('any')
                    self.emit('using_enter', tmp, src)
                    self.using_stack.append(tmp)
                else:
                    self.compile_stmt(stmt)
        finally:
            del self.using_stack[saved:]

    def _emit_pos(self, line, col):
        """运行时错误定位指令。

        debug（默认）：发 ('pos', 行, 列)，报错时带 [行 X, 列 Y]。
        release（仅 AOT）：整条指令都不发，报错只有类型和消息，代码更小更快。
        """
        if not line:
            return
        if self.aot_mode and self.release:
            return
        self.emit('pos', line, col)

    def compile_stmt(self, stmt):
        if self.int_mode:
            return self.compile_stmt_int(stmt)

        # 运行时错误定位：每条语句（和调用/下标）前记一下位置，
        # VM 存在 self.cur_line/cur_col，AOT 走 runtime_set_pos。
        self._emit_pos(getattr(stmt, 'line', 0), getattr(stmt, 'col', 0))

        if isinstance(stmt, ExprStmt):
            self.compile_expr(stmt.expr)
            return
        if isinstance(stmt, DefineStmt):
            return self.compile_define(stmt)
        if isinstance(stmt, FuncDefStmt):
            return self.compile_func_def(stmt)
        if isinstance(stmt, DecoratorStmt):
            return self.compile_decorator(stmt)
        if isinstance(stmt, ClassDefStmt):
            return self.compile_class_def(stmt)
        if isinstance(stmt, IfStmt):
            return self.compile_if(stmt)
        if isinstance(stmt, WhileStmt):
            return self.compile_while(stmt)
        if isinstance(stmt, ForStmt):
            return self.compile_for(stmt)
        if isinstance(stmt, ReturnStmt):
            self._emit_aot_cleanup(None)
            if stmt.value is not None:
                src = self.compile_expr(stmt.value)
                self.emit('return', src)
            else:
                self.emit('return_none')
            return
        if isinstance(stmt, BreakStmt):
            if self.break_label is None:
                raise CompileError("'break' must be used inside a loop", stmt)
            self._emit_aot_cleanup(self.break_depth)
            self.emit('goto', self.break_label)
            return
        if isinstance(stmt, ContinueStmt):
            if self.continue_label is None:
                raise CompileError("'continue' must be used inside a loop", stmt)
            self._emit_aot_cleanup(self.break_depth)
            self.emit('goto', self.continue_label)
            return
        if isinstance(stmt, GotoStmt):
            self._emit_aot_cleanup(None)
            self.emit('goto', f"label_{stmt.label}")
            return
        if isinstance(stmt, LabelStmt):
            self.emit_label(f"label_{stmt.name}")
            return
        if isinstance(stmt, TryStmt):
            return self.compile_try(stmt)
        if isinstance(stmt, RaiseStmt):
            src = self.compile_expr(stmt.exception)
            self.emit('raise', src)
            return
        if isinstance(stmt, CompoundStmt):
            for s in stmt.stmts:
                self.compile_stmt(s)
            return
        if isinstance(stmt, StructDefStmt):
            # 程序开头已经统一登记，这里不重复生成
            return
        if isinstance(stmt, DllImportStmt):
            descs = []
            for f in stmt.funcs:
                descs.append((
                    f.name,
                    [(p['name'], p.get('type'), p.get('modifier'))
                     for p in f.params],
                    f.return_type))
            self.emit('dll_import', stmt.path, descs)
            return
        if isinstance(stmt, UnpackAssignStmt):
            return self.compile_unpack_assign(stmt)
        if isinstance(stmt, MatchStmt):
            return self.compile_match(stmt)
        if isinstance(stmt, WithStmt):
            return self.compile_with(stmt)
        if isinstance(stmt, UsingStmt):
            raise CompileError("using can only be used inside a statement block", stmt)
        if isinstance(stmt, ImportStmt):
            return
        raise NotImplementedError(f"Unimplemented statement: {type(stmt).__name__}")

    def compile_stmt_int(self, stmt):
        if isinstance(stmt, ReturnStmt):
            if stmt.value is not None:
                src = self.compile_expr_int(stmt.value)
                self.emit('int_ret', src)
            else:
                self.emit('int_ret_zero')
            return
        if isinstance(stmt, DefineStmt):
            if stmt.value is not None:
                src = self.compile_expr_int(stmt.value)
            else:
                src = ('imm', 0)
            self.emit('int_store_var', stmt.name, src)
            return
        if isinstance(stmt, IfStmt):
            end_label = self.new_label()
            cond = self.compile_expr_int(stmt.condition)
            next_label = self.new_label()
            self.emit('int_jz', cond, next_label)
            for s in stmt.body:
                self.compile_stmt_int(s)
            self.emit('goto', end_label)
            self.emit_label(next_label)
            for ec, eb in stmt.elifs:
                cond = self.compile_expr_int(ec)
                next_label = self.new_label()
                self.emit('int_jz', cond, next_label)
                for s in eb:
                    self.compile_stmt_int(s)
                self.emit('goto', end_label)
                self.emit_label(next_label)
            if stmt.else_body:
                for s in stmt.else_body:
                    self.compile_stmt_int(s)
            self.emit_label(end_label)
            return
        if isinstance(stmt, WhileStmt):
            start_label = self.new_label()
            end_label = self.new_label()
            self.emit_label(start_label)
            cond = self.compile_expr_int(stmt.condition)
            self.emit('int_jz', cond, end_label)
            for s in stmt.body:
                self.compile_stmt_int(s)
            self.emit('goto', start_label)
            self.emit_label(end_label)
            return
        if isinstance(stmt, ExprStmt):
            self.compile_expr_int(stmt.expr)
            return
        raise NotImplementedError(f"Statement not supported in int_mode: {type(stmt).__name__}")

    # ---------- 定义 ----------

    def compile_define(self, stmt):
        # FALLTHROUGH 是编译期开关
        if stmt.name == 'FALLTHROUGH' and stmt.is_const:
            return
        self._mark_assigned(stmt.name)
        if self.aot_mode and stmt.name in self.force_globals \
                and stmt.value is not None:
            src = self.compile_expr(stmt.value)
            if stmt.type_name:
                base = stmt.type_name.split('[')[0].strip().split()[0]
                src = self._maybe_convert(src, base)
                self.var_types[stmt.name] = base
            self._emit_global_set(self.force_globals[stmt.name], src)
            return
        if stmt.is_ref:
            raise CompileError(
                "ref has been removed (ECL 0.1.0 new memory model); use a <- b directly for a deep copy", stmt)
        if stmt.value is not None:
            src = self.compile_expr(stmt.value)
        else:
            # define any x：只声明，赋值为 null
            src = self.new_temp('null')
            self.emit('const', src, NULL)
        if stmt.type_name and stmt.type_name != 'global':
            base_type = stmt.type_name.split('[')[0].strip().split()[0]
            if base_type == 'bi':
                bi_t = self.new_temp('bi')
                self.emit('to_bi', bi_t, src)
                src = bi_t
                self.var_types[stmt.name] = 'bi'
            else:
                src = self._maybe_convert(src, base_type)
                self.var_types[stmt.name] = base_type
                fixed = self._fixed_length(stmt.type_name)
                if fixed is not None:
                    self.emit('expect_len', src, fixed)
        elif self.get_type(src):
            self.var_types[stmt.name] = self.get_type(src)
        self._emit_store(stmt.name, src)

    @staticmethod
    def _fixed_length(type_name):
        """解析 list[5] 里的固定长度 5。"""
        if not type_name:
            return None
        m = re.match(r'list\[(\d+)\]', type_name)
        if m:
            return int(m.group(1))
        return None

    def _maybe_convert(self, src, target_base):
        """注解类型与表达式类型不同时插入运行时转换指令。"""
        if target_base not in self.BASIC_TYPES:
            return src
        src_type = self.get_type(src)
        if src_type in (None, 'unknown', 'any'):
            return src
        if src_type == target_base:
            # i64/double 在原生运算后可能丢失标签，赋值时重新标注
            if target_base in ('i64', 'double'):
                t = self.new_temp(target_base)
                self.emit('convert_type', t, src, target_base)
                return t
            return src
        if src_type not in self.BASIC_TYPES and src_type != 'none':
            return src
        t = self.new_temp(target_base)
        self.emit('convert_type', t, src, target_base)
        return t

    # ---------- 函数 ----------

    def _generic_templates(self):
        """泛型模板表挂在根编译器上（子编译器共享同一份）。"""
        return self._root().generic_templates

    # ---------- 泛型特化 ----------

    # 特化嵌套层数上限：泛型之间互相递归（类型还会变）时防止死循环
    GENERIC_MAX_DEPTH = 50

    # AST 里表示「类型名」的字段：特化时只替换这些字段，不碰字符串字面量
    TYPE_FIELDS = ('type_name', 'return_type', 'varargs_type', 'kwargs_type')

    def _merge_generic_type(self, templ, current, actual, node):
        """把一个实参类型并进泛型占位符的具体类型。"""
        if actual in (None, 'any', 'unknown'):
            raise CompileError(
                f"Generic function '{templ.name}' does not accept the type "
                f"'{actual or 'unknown'}'; use a concrete type", node)
        if current is None:
            return actual
        if current == actual:
            return actual
        if current in ('int', 'float') and actual in ('int', 'float'):
            # int + float 混着传时按 float 特化
            return 'float'
        raise CompileError(
            f"Type mismatch in generic function '{templ.name}': {current} vs {actual}"
            f" (the same {templ.type_param} must be the same concrete type)", node)

    def _substitute_types(self, node, tparam, concrete):
        """深拷贝出来的 AST 里，把所有 T 类型的字段替换成具体类型。"""
        if node is None or isinstance(node, (str, int, float, bool)):
            return
        if isinstance(node, (list, tuple)):
            for item in node:
                self._substitute_types(item, tparam, concrete)
            return
        if isinstance(node, dict):
            for key, val in list(node.items()):
                if key == 'type' and val == tparam:
                    node[key] = concrete
                else:
                    self._substitute_types(val, tparam, concrete)
            return
        fields = getattr(node, '__dataclass_fields__', None)
        if fields:
            for fname in fields:
                if fname in ('line', 'col'):
                    continue
                val = getattr(node, fname, None)
                if fname in self.TYPE_FIELDS and isinstance(val, str):
                    if val == tparam:
                        setattr(node, fname, concrete)
                else:
                    self._substitute_types(val, tparam, concrete)

    def _specialize_generic(self, fname, templ, concrete, node):
        """拿到（或首次生成）f 的特化函数名，返回 (特化函数名, 返回类型)。"""
        root = self._root()
        spec_name = f"{fname}__{concrete}"
        key = (id(templ), concrete)
        ret_type = concrete if templ.return_type == templ.type_param \
            else templ.return_type
        if key in root.specialized:
            return spec_name, ret_type
        if root.specialize_depth >= self.GENERIC_MAX_DEPTH:
            raise CompileError(
                f"Generic specialization is nested too deeply (more than {self.GENERIC_MAX_DEPTH} levels): "
                f"check whether '{fname}' calls itself recursively through generics", node)
        # 先登记再编函数体：函数体里递归调用自己时直接命中缓存
        root.specialized[key] = spec_name
        clone = copy.deepcopy(templ)
        clone.name = spec_name
        clone.type_param = None
        clone.type_whitelist = []
        if getattr(templ, 'is_decorated', False):
            clone.is_decorated = True
        self._substitute_types(clone, templ.type_param, concrete)
        root.func_names.add(spec_name)
        root.func_sigs.setdefault(spec_name, []).append((
            [p.get('type') for p in clone.params],
            clone.return_type,
        ))
        if clone.visibility == 'public':
            export = (spec_name,
                      [(p['name'], p.get('type')) for p in clone.params],
                      clone.return_type)
            if export not in root.public_generic_exports:
                root.public_generic_exports.append(export)
        root.specialize_depth += 1
        try:
            root.compile_func_def(clone)
        finally:
            root.specialize_depth -= 1
        return spec_name, ret_type

    def _generic_candidate_concrete(self, fname, templ, node,
                                    arg_types, kwarg_types):
        """试算一个泛型模板能否接受本次调用；不能则抛 CompileError。"""
        params = templ.params
        pnames = [p['name'] for p in params]
        if len(arg_types) > len(params):
            raise CompileError(
                f"Too many arguments in call to generic function '{fname}': at most {len(params)}, "
                f"but got {len(arg_types)}", node)
        supplied = {}
        for i, at in enumerate(arg_types):
            supplied[i] = at
        for key, at in kwarg_types.items():
            if key not in pnames:
                raise CompileError(
                    f"Unknown keyword argument in call to generic function '{fname}': '{key}'", node)
            idx = pnames.index(key)
            if idx in supplied:
                raise CompileError(
                    f"Argument '{key}' given more than once in call to generic function '{fname}'",
                    node)
            supplied[idx] = at
        for i, p in enumerate(params):
            if i not in supplied and p.get('default') is None:
                raise CompileError(
                    f"Missing argument '{p['name']}' in call to generic function '{fname}'", node)
        concrete = None
        for i, at in supplied.items():
            if params[i].get('type') != templ.type_param:
                continue
            concrete = self._merge_generic_type(templ, concrete, at, node)
        if concrete is None:
            raise CompileError(
                f"Cannot infer a concrete type for {templ.type_param} in generic function '{fname}': "
                f"at least one argument of type {templ.type_param} is required", node)
        if concrete not in templ.type_whitelist:
            raise CompileError(
                f"Generic function '{fname}' does not support type '{concrete}'"
                f" ({templ.type_param} allows: "
                f"{', '.join(templ.type_whitelist)})", node)
        return concrete

    def _resolve_generic_overload(self, fname, templates, node,
                                  arg_types, kwarg_types):
        """在多个同名泛型模板里按实参类型选出唯一候选。"""
        matches = []
        errors = []
        for templ in templates:
            try:
                concrete = self._generic_candidate_concrete(
                    fname, templ, node, arg_types, kwarg_types)
            except CompileError as e:
                errors.append(e)
                continue
            matches.append((templ, concrete))
        if len(matches) > 1:
            desc = " and ".join(
                f"{t.type_param}[{', '.join(t.type_whitelist)}]"
                for t, _ in matches)
            types_text = ", ".join(str(t) for t in arg_types)
            raise CompileError(
                f"Overload resolution is ambiguous for generic function '{fname}': "
                f"argument types ({types_text}) match generic candidates {desc}",
                node)
        if not matches:
            if errors:
                raise errors[0]
            raise CompileError(
                f"No matching generic template for '{fname}'", node)
        return matches[0]

    def _concrete_overload_strict_match(self, meta, arg_types, kwarg_types):
        """具体重载是否精确匹配实参类型（用于“具体优先于泛型”）。

        数值之间不做隐式兼容：int 重载不接 float 实参，交给泛型。
        """
        ptypes = meta['param_types']
        pnames = meta['param_names']
        defaults = meta['param_defaults']
        has_varargs = bool(meta.get('varargs'))
        varidx = meta.get('varargs_index')
        if has_varargs and varidx is None:
            varidx = len(pnames)
        supplied_types = {}
        for i, at in enumerate(arg_types):
            if has_varargs and varidx is not None and i >= varidx:
                vt = meta.get('varargs_type')
                if vt not in (None, 'any') and at != vt:
                    return False
                continue
            if i >= len(pnames):
                return False
            supplied_types[pnames[i]] = at
        for key, at in kwarg_types.items():
            if key in supplied_types:
                return False
            if key in pnames:
                supplied_types[key] = at
            elif meta.get('kwargs'):
                kt = meta.get('kwargs_type')
                if kt not in (None, 'any') and at != kt:
                    return False
            else:
                return False
        for i, pname in enumerate(pnames):
            if pname in supplied_types:
                expected = ptypes[i]
                actual = supplied_types[pname]
                if expected not in (None, 'any'):
                    if actual in (None, 'unknown', 'any') or actual != expected:
                        return False
            elif not defaults[i]:
                return False
        return True

    def _concrete_call_takes_priority(self, expr, fname):
        metas = self.concrete_overloads.get(fname)
        if not metas:
            return False
        if any(isinstance(a, Starred) for a in expr.args):
            return False
        arg_types = [self._static_type(a) for a in expr.args]
        kwarg_types = {k: self._static_type(v) for k, v in expr.kwargs}
        return any(self._concrete_overload_strict_match(meta, arg_types, kwarg_types)
                   for meta in metas)

    def compile_generic_call(self, expr, fname, templates=None):
        """f(args...) 里 f 是泛型模板：按实参类型特化成普通函数再 call。"""
        if templates is None:
            templates = self._generic_templates().get(fname, [])
        if any(isinstance(a, Starred) for a in expr.args):
            raise CompileError(
                f"Generic function '{fname}' does not support * / ** unpacking", expr)
        args = [self.compile_expr(a) for a in expr.args]
        kwargs = {k: self.compile_expr(v) for k, v in expr.kwargs}
        arg_types = [
            self.get_type(src) or self._static_type(expr.args[i])
            for i, src in enumerate(args)
        ]
        kwarg_types = {}
        for k, src in kwargs.items():
            kw_expr = next(v for kk, v in expr.kwargs if kk == k)
            kwarg_types[k] = self.get_type(src) or self._static_type(kw_expr)
        templ, concrete = self._resolve_generic_overload(
            fname, templates, expr, arg_types, kwarg_types)
        params = templ.params
        pnames = [p['name'] for p in params]
        spec_name, ret_type = self._specialize_generic(
            fname, templ, concrete, expr)
        # 实参按特化后的参数类型做一次转换（T 已经变成具体类型）：
        # max2(4, 2.5) 特化成 max2__float，4 要先转成 float。

        def spec_param_type(i):
            if i >= len(params):
                return None
            ptype = params[i].get('type')
            return concrete if ptype == templ.type_param else ptype

        args = [self._maybe_convert(src, spec_param_type(i))
                if spec_param_type(i) else src
                for i, src in enumerate(args)]
        kwargs = {k: (self._maybe_convert(src, spec_param_type(pnames.index(k)))
                      if spec_param_type(pnames.index(k)) else src)
                  for k, src in kwargs.items()}
        func = self.compile_variable(spec_name)
        t = self.new_temp(ret_type)
        self.emit('call', t, func, args, kwargs)
        return t

    def _lookup_generic_method_templates(self, class_name, method_name,
                                         seen=None):
        root = self._root()
        if seen is None:
            seen = set()
        if class_name in seen:
            return None
        seen.add(class_name)
        methods = root.generic_methods.get(class_name, {})
        if method_name in methods:
            return methods[method_name]
        bases, _ = root.class_info.get(class_name, ([], set()))
        for base in bases:
            found = self._lookup_generic_method_templates(
                base, method_name, seen)
            if found:
                return found
        return None

    def _try_compile_generic_method_call(self, expr):
        """c.m(args) 里 m 是类内泛型方法：特化成 c.m__int(args)。"""
        attr = expr.func.attr
        root = self._root()
        if attr not in root.generic_method_by_name:
            return None
        rtype = self._static_type(expr.func.obj)
        templates = None
        if rtype:
            templates = self._lookup_generic_method_templates(rtype, attr)
        if not templates:
            if rtype:
                return None
            classes = root.generic_method_by_name.get(attr, [])
            templates = []
            for cname in classes:
                templates.extend(
                    root.generic_methods.get(cname, {}).get(attr, []))
            if not templates:
                return None
        if any(isinstance(a, Starred) for a in expr.args):
            raise CompileError(
                f"Generic method '{attr}' does not support * / ** unpacking", expr)
        # 保持对象表达式先于实参求值
        obj_t = self.compile_expr(expr.func.obj)
        args = [self.compile_expr(a) for a in expr.args]
        kwargs = {k: self.compile_expr(v) for k, v in expr.kwargs}
        arg_types = [
            self.get_type(src) or self._static_type(expr.args[i])
            for i, src in enumerate(args)
        ]
        kwarg_types = {}
        for k, src in kwargs.items():
            kw_expr = next(v for kk, v in expr.kwargs if kk == k)
            kwarg_types[k] = self.get_type(src) or self._static_type(kw_expr)
        templ, concrete = self._resolve_generic_overload(
            attr, templates, expr, arg_types, kwarg_types)
        params = templ.params
        pnames = [p['name'] for p in params]

        def spec_param_type(i):
            if i >= len(params):
                return None
            ptype = params[i].get('type')
            return concrete if ptype == templ.type_param else ptype

        args = [self._maybe_convert(src, spec_param_type(i))
                if spec_param_type(i) else src
                for i, src in enumerate(args)]
        kwargs = {k: (self._maybe_convert(src, spec_param_type(pnames.index(k)))
                      if spec_param_type(pnames.index(k)) else src)
                  for k, src in kwargs.items()}
        spec_attr = f"{attr}__{concrete}"
        func = self.new_temp(None)
        self.emit('get_attr', func, obj_t, spec_attr)
        ret_type = concrete if templ.return_type == templ.type_param \
            else templ.return_type
        t = self.new_temp(ret_type)
        self.emit('call', t, func, args, kwargs)
        return t

    # ---------- 生成器：降级成「类 + __state 字段 + __next__ 状态分支」 ----------

    @staticmethod
    def _collect_ir_temps(ops):
        """收集一段 IR 代码（不含嵌套函数体）里用到的 tN 临时变量名。"""
        temps = set()

        def walk(arg):
            if isinstance(arg, str):
                if re.match(r'^t\d+$', arg):
                    temps.add(arg)
            elif isinstance(arg, (list, tuple)):
                for x in arg:
                    walk(x)
            elif isinstance(arg, dict):
                for v in arg.values():
                    walk(v)

        for op in ops:
            if not isinstance(op, tuple) or not op:
                continue
            kind = op[0]
            if kind == 'class':
                continue
            skip_idx = set()
            if kind == 'func':
                skip_idx = {2}
            elif kind == 'method_func':
                skip_idx = {3}
            for i, arg in enumerate(op):
                if i == 0 or i in skip_idx:
                    continue
                walk(arg)
        return temps

    @staticmethod
    def _rename_ir_names(ops, mapping):
        """把 IR 里 var/store 的变量名按 mapping 改名（用来把方法里的 self 变成 owner）。"""
        if not mapping:
            return ops
        out = []
        for op in ops:
            kind = op[0] if isinstance(op, tuple) and op else None
            if kind == 'var' and len(op) > 2 and op[2] in mapping:
                out.append(('var', op[1], mapping[op[2]]))
            elif kind in ('store', 'store_move', 'store_share') and len(op) > 2 \
                    and op[1] in mapping:
                out.append((kind, mapping[op[1]], op[2]))
            elif kind == 'free_var' and len(op) > 2 and op[2] in mapping:
                out.append(('free_var', op[1], mapping[op[2]]))
            elif kind == 'func':
                new = list(op)
                new[2] = Compiler._rename_ir_names(op[2], mapping)
                out.append(tuple(new))
            elif kind == 'method_func':
                new = list(op)
                new[3] = Compiler._rename_ir_names(op[3], mapping)
                out.append(tuple(new))
            else:
                out.append(op)
        return out

    @staticmethod
    def _neutralize_try_across_yield(ops):
        """生成器状态机里不能把 try/end_try 的 setjmp 帧跨 yield 留在栈上。

        对「内部含 yield 的 try 区间」：丢弃 try（不压运行时异常帧），
        把 end_try 改成普通 goto normal_label（正常路径照常走 else/finally）。
        不跨 yield 的 try/except 保持原样。
        """
        active = []
        skip_try = set()
        end_map = {}
        for i, op in enumerate(ops):
            if not isinstance(op, tuple) or not op:
                continue
            kind = op[0]
            if kind == 'try':
                active.append({'start': i, 'yield': False})
            elif kind == 'yield':
                for a in active:
                    a['yield'] = True
            elif kind == 'end_try':
                if active:
                    a = active.pop()
                    if a['yield']:
                        skip_try.add(a['start'])
                        end_map[i] = op[1]  # normal_label
        if not skip_try and not end_map:
            return ops
        out = []
        for i, op in enumerate(ops):
            if i in skip_try:
                continue
            if i in end_map:
                out.append(('goto', end_map[i]))
            else:
                out.append(op)
        return out

    def _generator_wrapper_code(self, helper_name, clean_params, is_method):
        """生成调用内部生成器类的包装函数/方法体。"""
        code = []
        cls_t = self.new_temp('any')
        code.append(('var', cls_t, helper_name))
        args = []
        if is_method:
            # 方法体里的 self 是外层类的实例，要一起带进生成器对象
            owner_t = self.new_temp('any')
            code.append(('var', owner_t, 'self'))
            args.append(owner_t)
        for p in clean_params:
            arg_t = self.new_temp(p.get('type'))
            code.append(('var', arg_t, p['name']))
            args.append(arg_t)
        res_t = self.new_temp('generator')
        code.append(('call', res_t, cls_t, args, {}))
        code.append(('return', res_t))
        code.append(('halt',))
        return code

    def _build_generator_machine(self, stmt, is_method=False, base_names=()):
        """把生成器函数体降级成一个内部类：

        class __ecl_gen_name_N:
            __state 字段：0=入口，1..n=第 n 个 yield 之后，-1=耗尽
            __gv_* 字段：原函数的局部变量/参数（挂起时保存）
            __gt_* 字段：IR 临时变量（yield 表达式中间值，挂起时保存）
            __init__ 初始化字段；__iter__ 返回 self；__next__ 状态机
        返回 (helper_class_name, clean_params, defaults)。
        """
        root = self._root()
        root.gen_counter = getattr(root, 'gen_counter', 0) + 1
        helper_name = f"__ecl_gen_{stmt.name}_{root.gen_counter}"
        clean_params, defaults = self._clean_params(stmt)

        # 1) 先把原函数体按正常函数/方法编译成 IR（含 yield 指令）
        sub = Compiler(parent=self)
        captured = set()
        self._collect_last_attrs(stmt.body, captured)
        capture_map = {n: f"__cap_{helper_name}_{n}" for n in captured}
        sub.last_name_map = dict(self.force_globals)
        sub.force_globals = capture_map
        owner_local = (f'__ecl_owner_{root.gen_counter}'
                       if is_method else None)
        if is_method:
            sub.var_types['self'] = None
            sub.bound_names.add('self')
            sub.base_names = set(base_names)
            for base in base_names:
                sub.bound_names.add(base)
        for p in stmt.params:
            if p.get('type'):
                sub.var_types[p['name']] = p['type']
            sub.bound_names.add(p['name'])
            if p['name'] in captured and self.aot_mode:
                t = sub.new_temp(p.get('type'))
                sub.emit('var', t, p['name'])
                sub.emit('global_set', capture_map[p['name']], t)
        if stmt.varargs:
            sub.var_types[stmt.varargs] = 'list'
            sub.bound_names.add(stmt.varargs)
        if stmt.kwargs:
            sub.var_types[stmt.kwargs] = 'dict'
            sub.bound_names.add(stmt.kwargs)
        sub.compile_block(stmt.body)
        sub.emit('return_none')
        body_code = sub.code
        if owner_local:
            body_code = self._rename_ir_names(body_code, {'self': owner_local})
        body_code = self._neutralize_try_across_yield(body_code)

        # 2) 需要跨 yield 保存的名字：参数 + 局部变量 + 临时变量
        local_names = {p['name'] for p in stmt.params}
        if stmt.varargs:
            local_names.add(stmt.varargs)
        if stmt.kwargs:
            local_names.add(stmt.kwargs)
        if owner_local:
            local_names.add(owner_local)
        for op in body_code:
            if not isinstance(op, tuple) or not op:
                continue
            if op[0] in ('store', 'store_move', 'store_share') and len(op) > 1:
                local_names.add(op[1])
            elif op[0] == 'free_var' and len(op) > 2:
                local_names.add(op[2])
        temp_names = sorted(self._collect_ir_temps(body_code))

        # 3) 给每个 yield 分配恢复状态：yield -> (state_id, resume_label)
        yield_info = {}
        state_count = 0
        for idx, op in enumerate(body_code):
            if isinstance(op, tuple) and op and op[0] == 'yield':
                state_count += 1
                yield_info[idx] = (state_count, self.new_label())
        state0_label = self.new_label()
        exhausted_label = self.new_label()
        state_labels = {0: state0_label}
        for sid, resume_label in yield_info.values():
            state_labels[sid] = resume_label

        # 4) 拼 __next__ 状态机体
        next_code = []
        self_t = self.new_temp('any')
        state_t = self.new_temp('any')
        next_code.append(('var', self_t, 'self'))
        # 进入任意状态前：把上次挂起保存的局部变量/临时变量恢复回来
        for name in sorted(local_names):
            load_t = self.new_temp('any')
            next_code.append(('get_attr', load_t, self_t, f'__gv_{name}'))
            # 恢复挂起值必须共享引用（不能深拷贝，否则实例/列表跨 yield 丢失身份）
            next_code.append(('store_share', name, load_t))
        for tname in temp_names:
            next_code.append(('get_attr', tname, self_t, f'__gt_{tname}'))
        next_code.append(('get_attr', state_t, self_t, '__gs'))
        for sid in range(0, state_count + 1):
            c_t = self.new_temp('int')
            cmp_t = self.new_temp('bool')
            next_code.append(('const', c_t, sid))
            next_code.append(('eq', cmp_t, state_t, c_t))
            next_code.append(('if_goto', cmp_t, state_labels[sid]))
        next_code.append(('goto', exhausted_label))
        next_code.append(('label', state0_label))

        def emit_persist():
            for name in sorted(local_names):
                t = self.new_temp('any')
                next_code.append(('var', t, name))
                next_code.append(('set_attr_share', self_t, f'__gv_{name}', t))
            for tname in temp_names:
                next_code.append(('set_attr_share', self_t, f'__gt_{tname}', tname))

        for idx, op in enumerate(body_code):
            if not isinstance(op, tuple) or not op:
                next_code.append(op)
                continue
            kind = op[0]
            if kind == 'yield':
                _, dest, src = op
                if src is None:
                    src_t = self.new_temp('none')
                    next_code.append(('const', src_t, None))
                else:
                    src_t = src
                if dest:
                    # yield 表达式本身的值：暂不支持 send，恢复后得到 none
                    next_code.append(('const', dest, None))
                sid, resume_label = yield_info[idx]
                c_t = self.new_temp('int')
                next_code.append(('const', c_t, sid))
                next_code.append(('set_attr_share', self_t, '__gs', c_t))
                emit_persist()
                next_code.append(('return', src_t))
                next_code.append(('label', resume_label))
            elif kind in ('return', 'return_none', 'return_null'):
                c_t = self.new_temp('int')
                next_code.append(('const', c_t, -1))
                next_code.append(('set_attr_share', self_t, '__gs', c_t))
                next_code.append(('goto', exhausted_label))
            elif kind == 'halt':
                next_code.append(('goto', exhausted_label))
            else:
                next_code.append(op)
        # 耗尽/return 分支：状态置 -1 后抛 StopIteration
        next_code.append(('label', exhausted_label))
        exc_t = self.new_temp('any')
        next_code.append(('var', exc_t, 'StopIteration'))
        next_code.append(('raise', exc_t))
        next_code.append(('halt',))

        # 5) __init__：参数写入字段，局部/状态/临时变量初始化
        value_params = []
        if is_method:
            value_params.append({'name': owner_local, 'type': None,
                                 'default': False})
        for p in clean_params:
            if p.get('varargs'):
                value_params.append({'name': p['name'], 'type': 'list',
                                     'default': False})
            elif p.get('kwargs'):
                value_params.append({'name': p['name'], 'type': 'dict',
                                     'default': False})
            else:
                value_params.append({'name': p['name'], 'type': p.get('type'),
                                     'default': False})
        init_params = [{'name': 'self', 'type': None, 'default': False}]
        init_params += value_params
        init_code = []
        init_self = self.new_temp('any')
        init_code.append(('var', init_self, 'self'))
        param_names = set()
        for p in value_params:
            pname = p['name']
            param_names.add(pname)
            t = self.new_temp(p.get('type'))
            init_code.append(('var', t, pname))
            init_code.append(('set_attr_share', init_self, f'__gv_{pname}', t))
        none_t = self.new_temp('none')
        init_code.append(('const', none_t, None))
        for name in sorted(local_names):
            if name not in param_names:
                init_code.append(('set_attr_share', init_self, f'__gv_{name}', none_t))
        zero_t = self.new_temp('int')
        init_code.append(('const', zero_t, 0))
        init_code.append(('set_attr_share', init_self, '__gs', zero_t))
        for tname in temp_names:
            init_code.append(('set_attr_share', init_self, f'__gt_{tname}', none_t))
        init_code.append(('return_none',))
        init_code.append(('halt',))

        # 6) __iter__ / 标记方法
        iter_t = self.new_temp('any')
        iter_code = [('var', iter_t, 'self'), ('return', iter_t), ('halt',)]
        marker_t = self.new_temp('bool')
        marker_code = [
            ('const', marker_t, True), ('return', marker_t), ('halt',),
        ]
        self_param = [{'name': 'self', 'type': None, 'default': False}]
        helper_methods = {
            '__init__': (init_code, init_params, None, None, 'none', {}),
            '__iter__': (iter_code, self_param, None, None, 'any', {}),
            '__next__': (next_code, self_param, None, None, 'any', {}),
            '__generator__': (marker_code, self_param, None, None, 'bool', {}),
        }
        # 先把方法体作为 method_func 发出去（asm 需要它生成函数），再发 class
        for mname, minfo in helper_methods.items():
            code, params, varargs, kwargs, ret, mdefs = minfo
            self.emit('method_func', helper_name, mname, code, params,
                      varargs, kwargs, ret, mdefs)
        self.emit('class', helper_name, [], helper_methods)
        return helper_name, clean_params, defaults

    def compile_func_def(self, stmt):
        if stmt.is_generic:
            raise CompileError("Generic functions can only be defined at top level", stmt)
        is_generator = contains_yield(stmt.body)
        if is_generator:
            self.func_names.add(stmt.name)
            helper_name, clean_params, defaults = \
                self._build_generator_machine(stmt, is_method=False)
            wrapper_code = self._generator_wrapper_code(
                helper_name, clean_params, is_method=False)
            self.emit('func', stmt.name, wrapper_code, clean_params,
                      stmt.varargs, stmt.kwargs, 'generator', defaults)
            return
        self.func_names.add(stmt.name)
        captured = set()
        self._collect_last_attrs(stmt.body, captured)
        capture_map = {n: f"__cap_{stmt.name}_{n}" for n in captured}
        sub = Compiler(parent=self)
        sub.last_name_map = dict(self.force_globals)
        sub.force_globals = capture_map
        for p in stmt.params:
            if p.get('type'):
                sub.var_types[p['name']] = p['type']
            sub.bound_names.add(p['name'])
            if p['name'] in captured and self.aot_mode:
                t = sub.new_temp(p.get('type'))
                sub.emit('var', t, p['name'])
                sub.emit('global_set', capture_map[p['name']], t)
        if stmt.varargs:
            sub.var_types[stmt.varargs] = 'list'
            sub.bound_names.add(stmt.varargs)
        if stmt.kwargs:
            sub.var_types[stmt.kwargs] = 'dict'
            sub.bound_names.add(stmt.kwargs)

        # int 特化会生成独立 ABI 的函数，导致 *args/**kwargs/变量调用取不到
        # 函数值；AOT 以行为一致优先，关闭特化。
        is_int_func = (not is_generator) and self._is_int_func(stmt)
        if is_int_func:
            sub.int_mode = True
            sub._int_func_name = stmt.name
            old_break = self.break_label
            old_continue = self.continue_label
            self.break_label = None
            self.continue_label = None
            for s in stmt.body:
                sub.compile_stmt_int(s)
            self.break_label = old_break
            self.continue_label = old_continue
            sub.emit('int_ret_zero')
            sub.emit('halt')
            clean_params, _ = self._clean_params(stmt)
            self.emit('func_int', stmt.name, sub.code, clean_params,
                      stmt.return_type)
            return

        old_break = self.break_label
        old_continue = self.continue_label
        self.break_label = None
        self.continue_label = None
        sub.compile_block(stmt.body)
        self.break_label = old_break
        self.continue_label = old_continue
        sub.emit('return_none')
        sub.emit('halt')
        clean_params, defaults = self._clean_params(stmt)
        ret_type = 'generator' if is_generator else stmt.return_type
        self.emit('func', stmt.name, sub.code, clean_params,
                  stmt.varargs, stmt.kwargs, ret_type, defaults)

    def _apply_decorator_to_name(self, stmt, func_name):
        target_expr = Variable(stmt.target, line=stmt.line, col=stmt.col)
        if stmt.name:
            target_expr = Attribute(target_expr, stmt.name,
                                    line=stmt.line, col=stmt.col)
        func_expr = Variable(func_name, line=stmt.line, col=stmt.col)
        decorator_call = Call(target_expr, [func_expr], [],
                              line=stmt.line, col=stmt.col)
        assign = Assign(
            Variable(func_name, line=stmt.line, col=stmt.col),
            decorator_call,
            line=stmt.line, col=stmt.col)
        self.compile_expr(assign)

    def compile_decorator(self, stmt):
        """@something 脱糖为：先定义 def 函数，再 f <- something(f)。

        装饰器支持 @something 和 @something.name 两种写法。
        泛型模板没有单一运行时函数：对每个白名单特化分别套装饰器。
        """
        func = stmt.func
        if func is None:
            raise CompileError("Malformed decorator statement", stmt)
        if self.int_mode:
            raise CompileError(
                "Decorators are not supported in int_mode functions", stmt)
        if func.is_generic:
            func.is_decorated = True
            if not any(t is func for t in
                       self.generic_templates.get(func.name, [])):
                self.generic_templates.setdefault(
                    func.name, []).append(func)
            for concrete in func.type_whitelist:
                spec_name = f"{func.name}__{concrete}"
                self._mark_reassigned_func(spec_name)
                self._specialize_generic(
                    func.name, func, concrete, stmt)
                self._apply_decorator_to_name(stmt, spec_name)
            return
        # 函数名之后会被重新绑定，AOT 调用必须走运行时函数值，
        # 不能走 func_<name> 的直接调用优化。
        self._mark_reassigned_func(func.name)
        # 装饰后的函数不做 int 特化：int_call 会绕过新的函数值。
        func.is_decorated = True
        self.compile_func_def(func)
        self._apply_decorator_to_name(stmt, func.name)

    def _is_int_func(self, stmt):
        if getattr(stmt, 'is_decorated', False):
            return False
        # 同名重载 / 泛型和具体重载共存时不能走 int 特化：
        # func_<name>__int 这一条直接调用会绕过重载决议。
        if len(self.concrete_overloads.get(stmt.name, [])) > 1:
            return False
        if stmt.name in self._generic_templates():
            return False
        if stmt.varargs or stmt.kwargs:
            return False
        # 带默认参数的不做 int 特化：int 版本没有默认值机制，
        # 少传参数时必须走通用调用路径让默认值生效。
        if any(p.get('default') is not None for p in stmt.params):
            return False
        if len(stmt.params) > 4:
            return False
        if stmt.return_type != 'i64':
            return False
        for p in stmt.params:
            if p.get('type') != 'i64':
                return False
        return self._body_is_int_only(stmt.body, stmt.name)

    def _body_is_int_only(self, stmts, fname):
        for s in stmts:
            if isinstance(s, ReturnStmt):
                if s.value is None:
                    return False
                if not self._expr_is_int_only(s.value, fname):
                    return False
            elif isinstance(s, DefineStmt):
                if s.type_name is None:
                    return False
                base = s.type_name.split('[')[0].strip().split()[0]
                if base != 'int':
                    return False
                if s.value is not None and not self._expr_is_int_only(s.value, fname):
                    return False
            elif isinstance(s, IfStmt):
                if not self._expr_is_int_only(s.condition, fname):
                    return False
                if not self._body_is_int_only(s.body, fname):
                    return False
                for ec, eb in s.elifs:
                    if not self._expr_is_int_only(ec, fname):
                        return False
                    if not self._body_is_int_only(eb, fname):
                        return False
                if not self._body_is_int_only(s.else_body, fname):
                    return False
            elif isinstance(s, WhileStmt):
                if not self._expr_is_int_only(s.condition, fname):
                    return False
                if not self._body_is_int_only(s.body, fname):
                    return False
            elif isinstance(s, ExprStmt):
                if not self._expr_is_int_only(s.expr, fname):
                    return False
            else:
                return False
        return True

    def _expr_is_int_only(self, expr, fname):
        if isinstance(expr, Literal):
            return isinstance(expr.value, int) and not isinstance(expr.value, bool)
        if isinstance(expr, Variable):
            return True
        if isinstance(expr, Binary):
            if expr.op not in ('+', '-', '*', '<', '>', '<=', '>=', '==', '!=', 'and', 'or'):
                return False
            return (self._expr_is_int_only(expr.left, fname) and
                    self._expr_is_int_only(expr.right, fname))
        if isinstance(expr, Unary):
            return expr.op in ('-', 'not') and self._expr_is_int_only(expr.right, fname)
        if isinstance(expr, IfExpr):
            return (self._expr_is_int_only(expr.condition, fname) and
                    self._expr_is_int_only(expr.then_expr, fname) and
                    self._expr_is_int_only(expr.else_expr, fname))
        if isinstance(expr, Assign):
            return (isinstance(expr.name, Variable) and
                    self._expr_is_int_only(expr.value, fname))
        if isinstance(expr, Call):
            if isinstance(expr.func, Variable) and expr.func.name == fname:
                return all(self._expr_is_int_only(a, fname) for a in expr.args)
            return False
        return False

    # ---------- 类 ----------

    def _make_specialized_method(self, method_stmt, concrete):
        """深拷贝泛型方法模板并把 T 替换成具体类型。"""
        clone = copy.deepcopy(method_stmt)
        clone.name = f"{method_stmt.name}__{concrete}"
        clone.type_param = None
        clone.type_whitelist = []
        self._substitute_types(clone, method_stmt.type_param, concrete)
        return clone

    def compile_class_def(self, stmt):
        self.known_classes.add(stmt.name)
        methods = {}
        # 类体里的变量声明 -> 实例初始属性
        class_defs = [s for s in stmt.body if isinstance(s, DefineStmt)]
        # 泛型方法模板不直接发射，按白名单预生成 m__int / m__float 等方法
        method_stmts = []
        for s in stmt.body:
            if isinstance(s, FuncDefStmt) and s.is_generic:
                self._record_generic_method(stmt.name, s)
                for concrete in s.type_whitelist:
                    method_stmts.append(
                        self._make_specialized_method(s, concrete))
            elif isinstance(s, FuncDefStmt):
                method_stmts.append(s)
        for s in method_stmts:
            if isinstance(s, FuncDefStmt):
                is_gen = contains_yield(s.body)
                method_params = [
                    {'name': 'self', 'type': None, 'default': False}]
                if is_gen:
                    # 生成器方法：内部 helper 类保存状态，方法本身只负责造
                    # 生成器实例（owner 一起带进去）
                    helper_name, clean_params, defaults = \
                        self._build_generator_machine(
                            s, is_method=True, base_names=stmt.bases)
                    wrapper_code = self._generator_wrapper_code(
                        helper_name, clean_params, is_method=True)
                    all_params = method_params + clean_params
                    methods[s.name] = (wrapper_code, all_params, s.varargs,
                                       s.kwargs, 'generator', defaults)
                    self.emit('method_func', stmt.name, s.name, wrapper_code,
                              all_params, s.varargs, s.kwargs, 'generator',
                              defaults)
                    continue
                sub = Compiler(parent=self)
                # ★ 方法参数前插入 self（default 用 False，和 _clean_params 语义一致）
                method_params = [
                    {'name': 'self', 'type': None, 'default': False}]
                sub.var_types['self'] = None
                sub.bound_names.add('self')
                sub.base_names = set(stmt.bases)
                for base in stmt.bases:
                    sub.bound_names.add(base)
                captured = set()
                self._collect_last_attrs(s.body, captured)
                capture_map = {n: f"__cap_{stmt.name}_{s.name}_{n}"
                               for n in captured}
                sub.force_globals = capture_map
                sub.last_name_map = dict(self.force_globals)
                for p in s.params:
                    if p.get('type'):
                        sub.var_types[p['name']] = p['type']
                    sub.bound_names.add(p['name'])
                    if p['name'] in captured and self.aot_mode:
                        t = sub.new_temp(p.get('type'))
                        sub.emit('var', t, p['name'])
                        sub.emit('global_set', capture_map[p['name']], t)
                if s.varargs:
                    sub.var_types[s.varargs] = 'list'
                    sub.bound_names.add(s.varargs)
                if s.kwargs:
                    sub.var_types[s.kwargs] = 'dict'
                    sub.bound_names.add(s.kwargs)
                old_break = self.break_label
                old_continue = self.continue_label
                self.break_label = None
                self.continue_label = None
                sub.compile_block(s.body)
                self.break_label = old_break
                self.continue_label = old_continue
                sub.emit('return_none')
                sub.emit('halt')
                clean_params, defaults = self._clean_params(s)
                all_params = method_params + clean_params
                mret = 'generator' if is_gen else s.return_type
                methods[s.name] = (sub.code, all_params, s.varargs,
                                   s.kwargs, mret, defaults)
                self.emit('method_func', stmt.name, s.name, sub.code,
                          all_params, s.varargs, s.kwargs, mret, defaults)
        if class_defs:
            sub = Compiler(parent=self)
            sub.var_types['self'] = None
            sub.bound_names.add('self')
            self_tmp = sub.new_temp('any')
            sub.emit('var', self_tmp, 'self')
            for d in class_defs:
                if d.value is not None:
                    val = sub.compile_expr(d.value)
                else:
                    val = sub.new_temp('null')
                    sub.emit('const', val, NULL)
                if d.type_name:
                    base = d.type_name.split('[')[0].strip().split()[0]
                    val = sub._maybe_convert(val, base)
                if sub.is_fresh(val):
                    sub.emit('set_attr_move', self_tmp, d.name, val)
                else:
                    sub.emit('set_attr', self_tmp, d.name, val)
            sub.emit('return_none')
            sub.emit('halt')
            body_params = [{'name': 'self', 'type': None, 'default': False}]
            methods['__class_body__'] = (sub.code, body_params, None, None,
                                         'none', {})
            self.emit('method_func', stmt.name, '__class_body__', sub.code,
                      body_params, None, None, 'none', {})
        self.emit('class', stmt.name, stmt.bases, methods)
    # ---------- if ----------

    def compile_if(self, stmt):
        end_label = self.new_label()
        cond = self.compile_expr(stmt.condition)
        next_label = self.new_label()
        self.emit('if_not_goto', cond, next_label)
        self.compile_block(stmt.body)
        self.emit('goto', end_label)
        self.emit_label(next_label)
        for ec, eb in stmt.elifs:
            cond = self.compile_expr(ec)
            next_label = self.new_label()
            self.emit('if_not_goto', cond, next_label)
            self.compile_block(eb)
            self.emit('goto', end_label)
            self.emit_label(next_label)
        if stmt.else_body:
            self.compile_block(stmt.else_body)
        self.emit_label(end_label)

    # ---------- while ----------

    def compile_while(self, stmt):
        start = self.new_label()
        end = self.new_label()
        self.emit_label(start)
        cond = self.compile_expr(stmt.condition)
        self.emit('if_not_goto', cond, end)
        old_break, old_continue = self.break_label, self.continue_label
        self.break_label = end
        self.continue_label = start
        self.loop_depth += 1
        self.break_depth += 1
        self.compile_block(stmt.body)
        self.loop_depth -= 1
        self.break_depth -= 1
        self.break_label, self.continue_label = old_break, old_continue
        self.emit('goto', start)
        self.emit_label(end)

    # ---------- for ----------

    def compile_for(self, stmt):
        start = self.new_label()
        end = self.new_label()
        continue_label = self.new_label()
        old_break, old_continue = self.break_label, self.continue_label
        self.break_label = end
        self.continue_label = continue_label
        self.loop_depth += 1
        self.break_depth += 1

        if stmt.count is not None:
            count_src = self.compile_expr(stmt.count)
            iter_tmp = self.new_temp('int')
            self.emit('const', iter_tmp, 0)
            self.emit_label(start)
            cmp_tmp = self.new_temp('bool')
            self.emit('lt', cmp_tmp, iter_tmp, count_src)
            self.emit('if_not_goto', cmp_tmp, end)
            self.compile_block(stmt.body)
            self.emit_label(continue_label)
            one = self.new_temp('int')
            self.emit('const', one, 1)
            next_tmp = self.new_temp('int')
            self.emit('add', next_tmp, iter_tmp, one)
            self.emit('assign', iter_tmp, next_tmp)
            self.emit('goto', start)
            self.emit_label(end)

        elif stmt.range_expr is not None:
            r = stmt.range_expr
            start_src = self.compile_expr(r.start)
            end_src = self.compile_expr(r.end)
            step_src = self.compile_expr(r.step) if r.step else None
            if step_src is None:
                step_src = self.new_temp('int')
                self.emit('const', step_src, 1)
            iter_tmp = self.new_temp('int')
            self.emit('assign', iter_tmp, start_src)
            self.emit_label(start)
            cmp_tmp = self.new_temp('bool')
            op = 'le' if r.inclusive else 'lt'
            self.emit(op, cmp_tmp, iter_tmp, end_src)
            self.emit('if_not_goto', cmp_tmp, end)
            self._emit_store(stmt.variable, iter_tmp)
            self._mark_assigned(stmt.variable)
            self.var_types[stmt.variable] = self.get_type(iter_tmp) or 'int'
            self.compile_block(stmt.body)
            self.emit_label(continue_label)
            next_tmp = self.new_temp('int')
            self.emit('add', next_tmp, iter_tmp, step_src)
            self.emit('assign', iter_tmp, next_tmp)
            self.emit('goto', start)
            self.emit_label(end)

        else:
            # 按迭代协议脱糖（解释器/AOT 共用同一份 IR）：
            #   it <- obj.__iter__()
            #   while true: x <- it.__next__() / 耗尽: break
            iterable_src = self.compile_expr(stmt.iterable)
            it_tmp = self.new_temp('any')
            self.emit('iter', it_tmp, iterable_src)
            self.emit_label(start)
            item_tmp = self.new_temp('any')
            self.emit('iter_next', item_tmp, it_tmp, end)
            self._emit_store(stmt.variable, item_tmp)
            vt = self.get_type(item_tmp)
            if vt:
                self.var_types[stmt.variable] = vt
            self.compile_block(stmt.body)
            self.emit_label(continue_label)
            self.emit('goto', start)
            self.emit_label(end)

        self.loop_depth -= 1
        self.break_depth -= 1
        self.break_label, self.continue_label = old_break, old_continue
    # ---------- try ----------

    def _compile_with_aot(self, stmt):
        ctxs = []
        for expr, name in stmt.items:
            src = self.compile_expr(expr)
            obj = self.new_temp('any')
            self.emit('assign', obj, src)
            entered = self.new_temp('any')
            leave = self.new_temp('any')
            self.emit('with_enter', entered, leave, obj)
            if name:
                self.emit('store_share', name, entered)
                self._mark_assigned(name)
            ctxs.append({'leave': leave, 'break_depth': self.break_depth})

        except_label = self.new_label()
        finally_label = self.new_label()
        normal_label = self.new_label()
        end_label = self.new_label()
        self.emit('try', except_label, finally_label)
        saved = self.aot_with_stack
        self.aot_with_stack = saved + ctxs
        try:
            self.compile_block(stmt.body)
        finally:
            self.aot_with_stack = saved
        self.emit('end_try', normal_label, finally_label)

        # 异常路径：先 leave（LIFO），只要有 leave 返回 true 就吞掉异常
        self.emit_label(except_label)
        exc = self.new_temp('any')
        self.emit('current_exc', exc)
        etype = self.new_temp('any')
        self.emit('current_exc_type', etype)
        swallowed = self.new_temp('bool')
        self.emit('const', swallowed, False)
        for ctx in reversed(ctxs):
            r = self.new_temp('any')
            self.emit('call', r, ctx['leave'], [etype, exc], {})
            combined = self.new_temp('bool')
            self.emit('bor', combined, swallowed, r)
            self.emit('assign', swallowed, combined)
        reraise_label = self.new_label()
        self.emit('jz', swallowed, reraise_label)
        self.emit('goto', end_label)
        self.emit_label(reraise_label)
        self.emit('reraise')

        # 正常路径：leave(none, none)
        self.emit_label(normal_label)
        for ctx in reversed(ctxs):
            n1 = self.new_temp('none')
            self.emit('const', n1, None)
            n2 = self.new_temp('none')
            self.emit('const', n2, None)
            res = self.new_temp('any')
            self.emit('call', res, ctx['leave'], [n1, n2], {})
        self.emit_label(end_label)
        self.emit_label(finally_label)

    def _emit_aot_cleanup(self, break_depth):
        """AOT：跳转/返回前对已进入的 with 调用 __leave__（正常参数）。"""
        if not self.aot_mode:
            return
        for ctx in reversed(self.aot_with_stack):
            if break_depth is not None and ctx['break_depth'] < break_depth:
                continue
            self.emit('pop_try')
            n1 = self.new_temp('none')
            self.emit('const', n1, None)
            n2 = self.new_temp('none')
            self.emit('const', n2, None)
            res = self.new_temp('any')
            self.emit('call', res, ctx['leave'], [n1, n2], {})

    def compile_try(self, stmt):
        except_label = self.new_label()
        finally_label = self.new_label()
        end_label = self.new_label()
        else_label = self.new_label() if stmt.else_body is not None else None
        normal_label = else_label or finally_label

        if self.aot_mode:
            # AOT：try/except 用 setjmp；handler 里按异常类型分派
            finally_label = self.new_label()
            end_label = self.new_label()
            normal_label = else_label or finally_label
            self.emit('try', except_label, finally_label)
            self.compile_block(stmt.body)
            self.emit('end_try', normal_label, finally_label)
            self.emit_label(except_label)
            for ec in stmt.excepts:
                cond = self.new_temp('bool')
                self.emit('exc_match', cond, ec['type'])
                nxt = self.new_label()
                self.emit('if_not_goto', cond, nxt)
                if ec['name']:
                    exc_val = self.new_temp('any')
                    self.emit('current_exc', exc_val)
                    self._emit_store(ec['name'], exc_val)
                self.compile_block(ec['body'])
                self.emit('goto', finally_label)
                self.emit_label(nxt)
            # 没有匹配的 except：先执行 finally，再继续抛出
            if stmt.finally_body:
                self.compile_block(stmt.finally_body)
            self.emit('reraise')
            if else_label is not None:
                self.emit_label(else_label)
                self.compile_block(stmt.else_body)
                self.emit('goto', finally_label)
            self.emit_label(finally_label)
            if stmt.finally_body:
                self.compile_block(stmt.finally_body)
            self.emit_label(end_label)
            return

        self.emit('try', except_label, finally_label)
        body_start = len(self.code)
        self.compile_block(stmt.body)
        body_end = len(self.code) - 1
        # VM 在正常结束时跳到 normal_label
        self.emit('end_try', normal_label, finally_label)

        # ---- except 分派 ----
        self.emit_label(except_label)
        handler_start = len(self.code)
        for ec in stmt.excepts:
            cond = self.new_temp('bool')
            self.emit('exc_match', cond, ec['type'])
            nxt = self.new_label()
            self.emit('if_not_goto', cond, nxt)
            if ec['name']:
                self.emit('store_exc', ec['name'])
            self.compile_block(ec['body'])
            self.emit('goto', finally_label)
            self.emit_label(nxt)
        self.emit('reraise')
        handler_end = len(self.code) - 1

        # ---- else ----
        else_start = else_end = None
        if else_label is not None:
            self.emit_label(else_label)
            else_start = len(self.code)
            self.compile_block(stmt.else_body)
            else_end = len(self.code) - 1
            self.emit('goto', finally_label)

        # ---- finally（正常路径） ----
        self.emit_label(finally_label)
        fin_start = len(self.code)
        if stmt.finally_body:
            self.compile_block(stmt.finally_body)
        fin_end = len(self.code) - 1
        self.emit('goto', end_label)

        # ---- finally（异常路径：执行完 finally 后继续抛出） ----
        fr_label = self.new_label()
        self.emit_label(fr_label)
        fr_start = len(self.code)
        if stmt.finally_body:
            self.compile_block(stmt.finally_body)
        fr_end = len(self.code) - 1
        self.emit('reraise')
        self.emit_label(end_label)

        # ---- 异常表（标签由 VM 解析成 pc） ----
        def add_region(start, end, handler):
            if end >= start:
                self.exception_table.append({
                    'try_start': start + 1,
                    'try_end': end + 1,
                    'handler_label': handler,
                    'exc_type': None,
                    'exc_name': None,
                })

        add_region(body_start, body_end, except_label)
        add_region(handler_start, handler_end, fr_label)
        if else_start is not None:
            add_region(else_start, else_end, fr_label)
        add_region(fin_start, fin_end, fr_label)
        add_region(fr_start, fr_end, fr_label)

    # ---------- unpack 赋值 ----------

    def compile_unpack_assign(self, stmt):
        src = self.compile_expr(stmt.value)
        targets = [(t.name, t.is_star) for t in stmt.targets]
        if not self.aot_mode:
            self.emit('unpack_assign', src, targets)
            for t in stmt.targets:
                self.var_types[t.name] = self.get_type(src) or 'any'
            return
        # AOT：把解包降级为 len/get_item/store 组合
        length = self.new_temp('int')
        self.emit('len', length, [src])
        star_idx = next((i for i, (_, s) in enumerate(targets) if s), None)

        def const_int(v):
            t = self.new_temp('int')
            self.emit('const', t, v)
            return t

        def raise_msg(msg):
            self.emit('raise_error', msg)

        if star_idx is None:
            ok = self.new_label()
            eq_t = self.new_temp('bool')
            self.emit('eq', eq_t, length, const_int(len(targets)))
            self.emit('if_goto', eq_t, ok)
            raise_msg("ValueError: Unpacking assignment element count mismatch")
            self.emit_label(ok)
            for i, (name, _) in enumerate(targets):
                item = self.new_temp()
                self.emit('get_item', item, src, const_int(i))
                self._emit_store(name, item)
        else:
            pre = targets[:star_idx]
            post = targets[star_idx + 1:]
            need = len(pre) + len(post)
            ok = self.new_label()
            lt_t = self.new_temp('bool')
            self.emit('lt', lt_t, length, const_int(need))
            nxt = self.new_label()
            self.emit('if_not_goto', lt_t, nxt)
            raise_msg("ValueError: Not enough elements to unpack")
            self.emit_label(nxt)
            self.emit_label(ok)
            for i, (name, _) in enumerate(pre):
                item = self.new_temp()
                self.emit('get_item', item, src, const_int(i))
                self._emit_store(name, item)
            for j, (name, _) in enumerate(post):
                idx = self.new_temp('int')
                self.emit('sub', idx, length, const_int(len(post) - j))
                item = self.new_temp()
                self.emit('get_item', item, src, idx)
                self._emit_store(name, item)
            # star = src[pre : len-post]
            star_name = targets[star_idx][0]
            star_list = self.new_temp('list')
            self.emit('new_list', star_list)
            idx = self.new_temp('int')
            self.emit('assign', idx, const_int(len(pre)))
            limit = self.new_temp('int')
            self.emit('sub', limit, length, const_int(len(post)))
            loop = self.new_label()
            done = self.new_label()
            self.emit_label(loop)
            cond = self.new_temp('bool')
            self.emit('lt', cond, idx, limit)
            self.emit('if_not_goto', cond, done)
            item = self.new_temp()
            self.emit('get_item', item, src, idx)
            self.emit('list_append', star_list, item)
            one = const_int(1)
            nxt = self.new_temp('int')
            self.emit('add', nxt, idx, one)
            self.emit('assign', idx, nxt)
            self.emit('goto', loop)
            self.emit_label(done)
            self._emit_store(star_name, star_list)
        for t in stmt.targets:
            self.var_types[t.name] = 'any'
            self._mark_assigned(t.name)

    # ---------- match ----------

    def compile_pattern(self, pattern, value_src):
        if isinstance(pattern, MatchWildcard):
            t = self.new_temp('bool')
            self.emit('const', t, True)
            return t
        if isinstance(pattern, MatchLiteral):
            lit = self.new_temp(self._infer_literal_type(pattern.value))
            self.emit('const', lit, pattern.value)
            t = self.new_temp('bool')
            self.emit('match_eq', t, value_src, lit)
            return t
        if isinstance(pattern, MatchMulti):
            first = pattern.values[0]
            lit = self.new_temp(self._infer_literal_type(first))
            self.emit('const', lit, first)
            t = self.new_temp('bool')
            self.emit('match_eq', t, value_src, lit)
            for value in pattern.values[1:]:
                lit = self.new_temp(self._infer_literal_type(value))
                self.emit('const', lit, value)
                part = self.new_temp('bool')
                self.emit('match_eq', part, value_src, lit)
                combined = self.new_temp('bool')
                self.emit('bor', combined, t, part)
                t = combined
            return t
        if isinstance(pattern, MatchType):
            t = self.new_temp('bool')
            self.emit('is_type', t, value_src, pattern.type_name)
            return t
        raise CompileError(f"Unknown match pattern: {type(pattern).__name__}")

    def compile_match(self, stmt):
        value_src = self.compile_expr(stmt.value)
        end_label = self.new_label()
        body_labels = [self.new_label() for _ in stmt.cases]
        fallthrough = self._root().fallthrough

        old_break, old_continue = self.break_label, self.continue_label
        self.break_label = end_label
        self.continue_label = None
        self.break_depth += 1
        try:
            # 分派：找到第一个匹配的 case
            for i, case in enumerate(stmt.cases):
                cond = self.compile_pattern(case.pattern, value_src)
                nxt = self.new_label()
                self.emit('if_not_goto', cond, nxt)
                if case.guard is not None:
                    guard = self.compile_expr(case.guard)
                    self.emit('if_not_goto', guard, nxt)
                self.emit('goto', body_labels[i])
                self.emit_label(nxt)
            self.emit('goto', end_label)

            # case 体：fallthrough 时顺序掉落，默认执行完跳出
            for i, case in enumerate(stmt.cases):
                self.emit_label(body_labels[i])
                self.compile_block(case.body)
                if not fallthrough:
                    self.emit('goto', end_label)
            self.emit_label(end_label)
        finally:
            self.break_depth -= 1
            self.break_label, self.continue_label = old_break, old_continue

    # ---------- with ----------

    def compile_with(self, stmt):
        if self.aot_mode:
            return self._compile_with_aot(stmt)
        end_labels = [self.new_label() for _ in stmt.items]
        for (expr, name), end in zip(stmt.items, end_labels):
            src = self.compile_expr(expr)
            obj = self.new_temp('any')
            self.emit('with_begin', obj, src, name, end)
        self.compile_block(stmt.body)
        for end in reversed(end_labels):
            self.emit('with_end')
            self.emit_label(end)

    # ---------- 二元运算 ----------

    @staticmethod
    def _infer_binop_type(op, lt_type, rt_type):
        numeric = {'int', 'i64', 'i32', 'float', 'double', 'bi'}
        if op in ('+', '-', '*', '/', '//', '%', '**'):
            if lt_type in numeric and rt_type in numeric:
                if 'double' in (lt_type, rt_type):
                    return 'double'
                if 'float' in (lt_type, rt_type):
                    return 'float'
                if 'i64' in (lt_type, rt_type):
                    return 'i64'
                if 'i32' in (lt_type, rt_type):
                    return 'i32'
                if 'bi' in (lt_type, rt_type):
                    return 'bi'
                return 'int'
            if op == '+' and lt_type == 'str' and rt_type == 'str':
                return 'str'
            if op == '+' and lt_type == 'list' and rt_type == 'list':
                return 'list'
            return None
        if op in ('==', '=', '!=', '<', '>', '<=', '>=', 'and', 'or'):
            return 'bool'
        if op in ('|', '&', '^', '<<', '>>'):
            if lt_type in numeric and rt_type in numeric:
                if 'i64' in (lt_type, rt_type):
                    return 'i64'
                if 'i32' in (lt_type, rt_type):
                    return 'i32'
                if 'bi' in (lt_type, rt_type):
                    return 'bi'
                return 'int'
            return None
        return None

    @staticmethod
    def _can_inline(lt_type, rt_type):
        builtin = {'int', 'i64', 'i32', 'float', 'double', 'bi', 'str', 'bool',
                   'list', 'dict', 'tuple', 'unknown', 'null', 'none'}
        return lt_type in builtin and rt_type in builtin

    def compile_binary(self, expr):
        op = expr.op
        lt = self.compile_expr(expr.left)
        rt = self.compile_expr(expr.right)

        if op == 'and':
            t = self.new_temp('bool')
            end_label = self.new_label()
            end2 = self.new_label()
            self.emit('jz', lt, end_label)
            self.emit('assign', t, rt)
            self.emit('goto', end2)
            self.emit_label(end_label)
            self.emit('assign', t, lt)
            self.emit_label(end2)
            return t

        if op == 'or':
            t = self.new_temp('bool')
            end_label = self.new_label()
            end2 = self.new_label()
            self.emit('jnz', lt, end_label)
            self.emit('assign', t, rt)
            self.emit('goto', end2)
            self.emit_label(end_label)
            self.emit('assign', t, lt)
            self.emit_label(end2)
            return t

        lt_type = self.get_type(lt)
        rt_type = self.get_type(rt)
        result_type = self._infer_binop_type(op, lt_type, rt_type)

        method_map = {
            '+': ('__add__', '__radd__', 'add'),
            '-': ('__sub__', '__rsub__', 'sub'),
            '*': ('__mul__', '__rmul__', 'mul'),
            '/': ('__div__', '__rdiv__', 'div'),
            '//': ('__floordiv__', '__rfloordiv__', 'floordiv'),
            '%': ('__mod__', '__rmod__', 'mod'),
            '**': ('__pow__', '__rpow__', 'pow'),
            '=': ('__eq__', '__eq__', 'eq'),
            '==': ('__eq__', '__eq__', 'eq'),
            '!=': ('__ne__', '__ne__', 'ne'),
            '<': ('__lt__', '__gt__', 'lt'),
            '>': ('__gt__', '__lt__', 'gt'),
            '<=': ('__le__', '__ge__', 'le'),
            '>=': ('__ge__', '__le__', 'ge'),
            '|': ('__bor__', '__ror__', 'bor'),
            '&': ('__band__', '__rand__', 'band'),
            '^': ('__xor__', '__rxor__', 'xor'),
            '<<': ('__lshift__', '__rlshift__', 'lshift'),
            '>>': ('__rshift__', '__rrshift__', 'rshift'),
        }
        if op not in method_map:
            raise CompileError(f"Unknown binary operator: {op}", expr)
        m, rm, native = method_map[op]
        return self._compile_binary_with_magic(lt, rt, m, rm, native,
                                               lt_type, rt_type, result_type)

    def _compile_binary_with_magic(self, lt, rt, method, reverse_method,
                                   native_op, lt_type, rt_type, result_type):
        if self._can_inline(lt_type, rt_type):
            t = self.new_temp(result_type)
            self.emit(native_op, t, lt, rt)
            # 字符串/容器运算结果总是新分配的值（a+b / a*b 等）：
            # 赋值给变量时可以直接移交所有权，避免中间结果泄漏。
            produces_fresh = (
                result_type in ('list', 'tuple', 'str', 'dict')
                or (native_op in ('add', 'mul') and (
                    lt_type in ('list', 'tuple', 'str')
                    or rt_type in ('list', 'tuple', 'str'))))
            if produces_fresh:
                self.mark_fresh(t)
                # 运算结果已独立分配；吞掉不再被引用的新鲜操作数，
                # 避免 `[1] * N` 这类表达式每轮泄漏一个临时容器。
                if self.is_fresh(lt):
                    self.emit('release', lt)
                    self._root().fresh_temps.discard(lt)
                if self.is_fresh(rt):
                    self.emit('release', rt)
                    self._root().fresh_temps.discard(rt)
            return t

        t = self.new_temp(result_type)
        end_label = self.new_label()

        m = self.new_temp()
        self.emit('get_attr', m, lt, method)
        no_m = self.new_label()
        self.emit('jz', m, no_m)
        r = self.new_temp()
        self.emit('call', r, m, [rt], {})
        ni_1 = self.new_label()
        self.emit('jni', r, ni_1)
        self.emit('assign', t, r)
        self.emit('goto', end_label)
        self.emit_label(ni_1)
        self.emit_label(no_m)

        rm = self.new_temp()
        self.emit('get_attr', rm, rt, reverse_method)
        no_rm = self.new_label()
        self.emit('jz', rm, no_rm)
        r2 = self.new_temp()
        self.emit('call', r2, rm, [lt], {})
        ni_2 = self.new_label()
        self.emit('jni', r2, ni_2)
        self.emit('assign', t, r2)
        self.emit('goto', end_label)
        self.emit_label(ni_2)
        self.emit_label(no_rm)

        self.emit(native_op, t, lt, rt)
        self.emit_label(end_label)
        return t

    def _compile_code_object(self, source):
        """AOT：把静态代码字符串编译成隐藏函数，run() 返回其变量字典。"""
        try:
            program = Parser(split_token(source)).parse()
        except Exception as e:
            raise CompileError(f"Failed to compile code string: {e}")
        root = self._root()
        root.code_counter += 1
        name = f"__code_{root.code_counter}"
        sub = Compiler(parent=self, aot_mode=True)
        sub.code_object_mode = True
        for stmt in program.body:
            sub.compile_stmt(stmt)
        d = sub.new_temp('dict')
        sub.emit('new_dict', d)
        for vname in sub.assigned_order:
            key = sub.new_temp('str')
            sub.emit('const', key, vname)
            val = sub.new_temp()
            sub.emit('var', val, vname)
            sub.emit('dict_set', d, key, val)
        sub.emit('return', d)
        sub.emit('halt')
        self.emit('func', name, sub.code, [], None, None, 'any', {})
        t = self.new_temp('code')
        self.emit('make_code', t, name)
        return t

    # ---------- 表达式（Value 版） ----------

    def compile_variable(self, name):
        """变量读取：当前作用域 -> using 成员 -> 全局变量"""
        if self.aot_mode and name in self.force_globals:
            return self._emit_global_get(self.force_globals[name])
        if self.aot_mode and name in self.base_names:
            self_tmp = self.new_temp('any')
            self.emit('var', self_tmp, 'self')
            t = self.new_temp('any')
            self.emit('base_view', t, self_tmp, name)
            return t
        vt = self.var_types.get(name)
        t = self.new_temp(vt)
        known = (name in self.var_types
                 or name in self.bound_names
                 or name in self.func_names
                 or name in self.known_classes
                 or name in ('global', 'last'))
        if known or not self.using_stack:
            self.emit('var', t, name)
            if name in self._root().reassigned_funcs:
                # 名字已被装饰器重新绑定：AOT 直接 call func_<name> 会绕过
                # 新的函数值，这里多经一次 assign，让调用走 runtime_call。
                alias = self.new_temp(vt)
                self.emit('assign', alias, t)
                return alias
            return t

        # using 链：后 using 的成员优先
        end_label = self.new_label()
        fallback_label = self.new_label()
        stack = list(reversed(self.using_stack))
        for i, obj_tmp in enumerate(stack):
            v = self.new_temp('any')
            found = self.new_temp('bool')
            self.emit('get_attr_opt', v, obj_tmp, name, found)
            nxt = self.new_label() if i < len(stack) - 1 else fallback_label
            self.emit('jz', found, nxt)
            self.emit('assign', t, v)
            self.emit('goto', end_label)
            if i < len(stack) - 1:
                self.emit_label(nxt)
        self.emit_label(fallback_label)
        self.emit('var', t, name)
        self.emit_label(end_label)
        return t

    def _class_has_method(self, name, method, seen=None):
        """类（含基类链）是否声明了某个方法，只看 __asm__ 路由用的类表。"""
        if seen is None:
            seen = set()
        if name in seen:
            return False
        seen.add(name)
        bases, methods = self.class_info.get(name, ([], set()))
        if method in methods:
            return True
        return any(self._class_has_method(base, method, seen)
                   for base in bases)

    def compile_external_asm(self, expr):
        """@@X(args...) 且 X 实现 __asm__：编译期路由到 func_X__asm__。

        __asm__ 已经在 AOT 编译期由解释器执行过一次（asm.py），
        这里不再实例化目标类，只把实参按 Value 打包交给它：
        IR 是 ('asm_call', dest, 类名, [实参临时变量])。

        解释执行（非 AOT）没有原生的可 call 目标：目标类同时实现了
        __exec__ 时回退到旧脱糖语义，否则报错。
        """
        name = expr.class_name
        if not self.aot_mode:
            if self._class_has_method(name, '__exec__'):
                return self.compile_expr(expr.desugar())
            raise CompileError(
                f"__asm__ on @@{name}(...) is compile-time inline and is only supported by AOT compilation"
                " (--target asm/exe/dll); for interpreted execution, also implement __exec__",
                expr)
        if expr.kwargs:
            raise CompileError(
                f"__asm__ inline on @@{name}(...) does not support keyword arguments", expr)
        args = []
        for a in expr.args:
            if isinstance(a, Starred):
                raise CompileError(
                    f"__asm__ inline on @@{name}(...) does not support * / ** unpacking", expr)
            args.append(self.compile_expr(a))
        t = self.new_temp('none')
        self.emit('asm_call', t, name, args)
        return t

    def compile_expr(self, expr):
        # @@X(code)：X 有 __asm__ → 编译期内联（asm_call）；否则脱糖为
        # X().__exec__(code)（旧语义，纯语法糖）。
        if isinstance(expr, ExternalExec):
            if expr.class_name in self.classes_with_asm:
                return self.compile_external_asm(expr)
            return self.compile_expr(expr.desugar())

        if isinstance(expr, YieldExpr):
            # yield 是表达式：挂起并产出值，表达式本身的值是 none（暂不支持 send）
            src = self.compile_expr(expr.value) if expr.value is not None \
                else None
            t = self.new_temp('any')
            self.emit('yield', t, src)
            return t

        if isinstance(expr, Literal):
            v = expr.value
            t = self.new_temp(self._infer_literal_type(v))
            self.emit('const', t, v)
            return t

        if isinstance(expr, Variable):
            return self.compile_variable(expr.name)

        if isinstance(expr, Binary):
            return self.compile_binary(expr)

        if isinstance(expr, Unary):
            src = self.compile_expr(expr.right)
            src_type = self.get_type(src)
            t = self.new_temp(src_type)
            if expr.op in ('-', '~'):
                method = '__neg__' if expr.op == '-' else '__invert__'
                native = 'neg' if expr.op == '-' else 'invert'
                m = self.new_temp()
                self.emit('get_attr', m, src, method)
                no_m = self.new_label()
                end_label = self.new_label()
                self.emit('jz', m, no_m)
                r = self.new_temp()
                self.emit('call', r, m, [], {})
                self.emit('jni', r, no_m)
                self.emit('assign', t, r)
                self.emit('goto', end_label)
                self.emit_label(no_m)
                self.emit(native, t, src)
                self.emit_label(end_label)
            elif expr.op in ('!', 'not'):
                self.emit('not', t, src)
            else:
                raise CompileError(f"Unknown unary operator: {expr.op}", expr)
            return t

        if isinstance(expr, IsCheck):
            src = self.compile_expr(expr.value)
            t = self.new_temp('bool')
            self.emit('is_type', t, src, expr.type_name)
            if expr.negate:
                n = self.new_temp('bool')
                self.emit('not', n, t)
                return n
            return t

        if isinstance(expr, Assign):
            val = self.compile_expr(expr.value)
            val_type = self.get_type(val)
            if isinstance(expr.name, Variable):
                name = expr.name.name
                self._mark_assigned(name)
                if name in self.func_names:
                    # 函数名被赋值（包括装饰器 desugar）后按变量值调用
                    self._mark_reassigned_func(name)
                known = (name in self.var_types
                         or name in self.bound_names
                         or name in self.func_names
                         or name in self.known_classes
                         or name in ('global', 'last'))
                if not known and self.using_stack:
                    # using obj 下的写操作 == obj.name <- value
                    if self.is_fresh(val):
                        self.emit('set_attr_move', self.using_stack[-1],
                                  name, val)
                    else:
                        self.emit('set_attr', self.using_stack[-1], name, val)
                    return val
                if self.aot_mode and name in self.force_globals:
                    self._emit_global_set(self.force_globals[name], val)
                    if val_type:
                        self.var_types[name] = val_type
                    return val
                target = self.var_types.get(name)
                if target:
                    val = self._maybe_convert(val, target)
                self._emit_store(name, val)
                if val_type:
                    self.var_types[name] = val_type
            elif isinstance(expr.name, Attribute):
                if self.aot_mode and isinstance(expr.name.obj, Variable) \
                        and expr.name.obj.name == 'global':
                    self.emit('global_set', expr.name.attr, val)
                    return val
                if self.aot_mode and isinstance(expr.name.obj, Variable) \
                        and expr.name.obj.name == 'last':
                    self.emit('global_set',
                              self.last_name_map.get(expr.name.attr,
                                                     expr.name.attr), val)
                    return val
                obj = self.compile_expr(expr.name.obj)
                if self.is_fresh(val):
                    self.emit('set_attr_move', obj, expr.name.attr, val)
                else:
                    self.emit('set_attr', obj, expr.name.attr, val)
            elif isinstance(expr.name, Subscript):
                obj_src = self.compile_expr(expr.name.obj)
                idx_src = self.compile_expr(expr.name.index)
                if self.is_fresh(val):
                    self.emit('set_item_move', obj_src, idx_src, val)
                else:
                    self.emit('set_item', obj_src, idx_src, val)
            return val

        if isinstance(expr, Call):
            # 调用点位置：报错时能指到具体是哪一行哪一列的调用
            self._emit_pos(getattr(expr, 'line', 0), getattr(expr, 'col', 0))
            if (isinstance(expr.func, Variable)
                    and expr.func.name == 'code'
                    and len(expr.args) == 1 and not expr.kwargs
                    and not isinstance(expr.args[0], Starred)
                    and isinstance(expr.args[0], Literal)
                    and isinstance(expr.args[0].value, str)):
                if self.aot_mode:
                    return self._compile_code_object(expr.args[0].value)
                src = expr.args[0].value
                t = self.new_temp('code')
                self.emit('new_code', t, src)
                self.mark_fresh(t)
                return t
            if (isinstance(expr.func, Variable)
                    and expr.func.name == 'code'
                    and len(expr.args) == 1 and not expr.kwargs
                    and not isinstance(expr.args[0], Starred)
                    and not (isinstance(expr.args[0], Literal)
                             and isinstance(expr.args[0].value, str))):
                if self.aot_mode:
                    arg = self.compile_expr(expr.args[0])
                    t = self.new_temp('code')
                    self.emit('builtin_call', t, 'code', [arg], {})
                    return t
                arg = self.compile_expr(expr.args[0])
                t = self.new_temp('code')
                self.emit('new_code_var', t, arg)
                return t

            has_spread = any(isinstance(a, Starred) for a in expr.args)
            # 类内泛型方法调用：c.m(x) -> c.m__int(x)（编译期特化）
            if isinstance(expr.func, Attribute) and not has_spread:
                generic_method_result = \
                    self._try_compile_generic_method_call(expr)
                if generic_method_result is not None:
                    return generic_method_result
            # 泛型模板调用：先按实参类型特化成普通函数，再走普通 call。
            # 有具体重载且精确匹配时，具体重载优先，泛型不参与。
            if isinstance(expr.func, Variable) \
                    and expr.func.name in self._generic_templates() \
                    and not self._concrete_call_takes_priority(
                        expr, expr.func.name):
                return self.compile_generic_call(expr, expr.func.name)
            # 基类内建异常的 __init__：Python 里 super().__init__(msg) 的写法。
            # ECL 没有 args 元组，就记到实例的隐藏属性 __exc_text__ 上，
            # 类没定义 __str__ 时用它当 str(实例) 的结果。
            if (isinstance(expr.func, Attribute)
                    and isinstance(expr.func.obj, Variable)
                    and expr.func.attr == '__init__'
                    and expr.func.obj.name in self.base_names
                    and expr.func.obj.name in self.EXC_BASE_NAMES
                    and expr.func.obj.name not in self.known_classes
                    and len(expr.args) <= 1 and not expr.kwargs
                    and not has_spread):
                self_t = self.compile_variable('self')
                arg_t = self.compile_expr(expr.args[0]) if expr.args else None
                t = self.new_temp('none')
                self.emit('exc_init', t, self_t, arg_t)
                return t
            ret_type = self._call_ret_type(expr.func)

            if has_spread:
                pos = self.new_temp('list')
                self.emit('new_list', pos)
                for a in expr.args:
                    if isinstance(a, Starred):
                        src = self.compile_expr(a.value)
                        if a.double:
                            continue
                        self.emit('list_extend', pos, src)
                    else:
                        self.emit('list_append', pos,
                                  self.compile_expr(a))
                kwd = self.new_temp('dict')
                self.emit('new_dict', kwd)
                for k, v in expr.kwargs:
                    self.emit('dict_set', kwd, self._const_str(k),
                              self.compile_expr(v))
                for a in expr.args:
                    if isinstance(a, Starred) and a.double:
                        self.emit('dict_update_strict', kwd,
                                  self.compile_expr(a.value))
                func = self.compile_expr(expr.func)
                t = self.new_temp(ret_type)
                self.emit('call_spread', t, func, pos, kwd)
                return t

            fname = expr.func.name if isinstance(expr.func, Variable) else None
            if fname in self.known_structs and not expr.args and not expr.kwargs:
                t = self.new_temp(fname)
                self.emit('struct_new', t, fname)
                self.mark_fresh(t)
                return t
            if fname == 'sizeof' and len(expr.args) == 1:
                arg = expr.args[0]
                if isinstance(arg, Variable) and arg.name in self.struct_layouts:
                    size = self.struct_layouts[arg.name]['size']
                    t = self.new_temp('int')
                    self.emit('const', t, size)
                    return t
            if fname in self.BUILTIN_CALLS and not expr.kwargs:
                if fname == 'free' and len(expr.args) == 1:
                    target = expr.args[0]
                    t = self.new_temp('null')
                    if isinstance(target, Variable):
                        self.compile_expr(target)
                        self.emit('free_var', t, target.name)
                        return t
                    if isinstance(target, Subscript):
                        cont = self.compile_expr(target.obj)
                        idx = self.compile_expr(target.index)
                        self.emit('free_item', t, cont, idx)
                        return t
                    if isinstance(target, Attribute):
                        obj = self.compile_expr(target.obj)
                        self.emit('free_attr', t, obj, target.attr)
                        return t
                args = [self.compile_expr(a) for a in expr.args]
                if fname == 'free':
                    t = self.new_temp('none')
                    self.emit('free', t, args)
                    return t
                t = self.new_temp(self.BUILTIN_RET_TYPES.get(fname))
                self.emit(fname, t, args)
                if fname in ('str', 'range', 'chr'):
                    self.mark_fresh(t)
                return t
            if fname in self.VM_BUILTINS:
                args = [self.compile_expr(a) for a in expr.args]
                kwargs = {k: self.compile_expr(v) for k, v in expr.kwargs}
                t = self.new_temp(self.BUILTIN_RET_TYPES.get(fname))
                self.emit('builtin_call', t, fname, args, kwargs)
                if fname in ('new_buffer', 'clone', 'list', 'tuple', 'dict',
                             'slice', 'str', 'input', 'code'):
                    self.mark_fresh(t)
                return t

            func = self.compile_expr(expr.func)
            args = [self.compile_expr(a) for a in expr.args]
            kwargs = {k: self.compile_expr(v) for k, v in expr.kwargs}
            t = self.new_temp(ret_type)
            self.emit('call', t, func, args, kwargs)
            if fname in self.known_classes:
                # 类构造器总是返回新实例
                self.mark_fresh(t)
            return t

        if isinstance(expr, AddressOf):
            src = self.compile_expr(expr.right)
            t = self.new_temp('ptr')
            self.emit('address_of', t, src)
            return t

        if isinstance(expr, Attribute):
            if self.aot_mode and isinstance(expr.obj, Variable) \
                    and expr.obj.name == 'global':
                t = self.new_temp(None)
                self.emit('global_get', t, expr.attr)
                return t
            if self.aot_mode and isinstance(expr.obj, Variable) \
                    and expr.obj.name == 'last':
                t = self.new_temp(None)
                self.emit('global_get',
                          t, self.last_name_map.get(expr.attr, expr.attr))
                return t
            obj = self.compile_expr(expr.obj)
            t = self.new_temp(None)
            self.emit('get_attr', t, obj, expr.attr)
            return t

        if isinstance(expr, IfExpr):
            cond = self.compile_expr(expr.condition)
            t = self.new_temp(None)
            else_label = self.new_label()
            end_label = self.new_label()
            self.emit('if_not_goto', cond, else_label)
            then_src = self.compile_expr(expr.then_expr)
            self.emit('assign', t, then_src)
            self.emit('goto', end_label)
            self.emit_label(else_label)
            else_src = self.compile_expr(expr.else_expr)
            self.emit('assign', t, else_src)
            self.emit_label(end_label)
            return t

        if isinstance(expr, ListExpr):
            t = self.new_temp('list')
            self.emit('new_list', t)
            self.mark_fresh(t)
            for e in expr.elements:
                if isinstance(e, Starred):
                    self.emit('list_extend', t, self.compile_expr(e.value))
                else:
                    src = self.compile_expr(e)
                    if self.is_fresh(src):
                        self.emit('list_append_move', t, src)
                    else:
                        self.emit('list_append', t, src)
            return t

        if isinstance(expr, TupleExpr):
            ltmp = self.new_temp('list')
            self.emit('new_list', ltmp)
            for e in expr.elements:
                if isinstance(e, Starred):
                    self.emit('list_extend', ltmp, self.compile_expr(e.value))
                else:
                    src = self.compile_expr(e)
                    if self.is_fresh(src):
                        self.emit('list_append_move', ltmp, src)
                    else:
                        self.emit('list_append', ltmp, src)
            t = self.new_temp('tuple')
            self.emit('to_tuple', t, ltmp)
            self.mark_fresh(t)
            return t

        if isinstance(expr, DictExpr):
            t = self.new_temp('dict')
            self.emit('new_dict', t)
            self.mark_fresh(t)
            for k, v in expr.items:
                if isinstance(k, Starred):
                    self.emit('dict_update', t, self.compile_expr(k.value))
                else:
                    k_src = self.compile_expr(k)
                    v_src = self.compile_expr(v)
                    if self.is_fresh(v_src):
                        self.emit('dict_set_move', t, k_src, v_src)
                    else:
                        self.emit('dict_set', t, k_src, v_src)
            return t

        if isinstance(expr, Subscript):
            # 下标位置：越界/缺 key 时能指到具体的 a[i] 表达式
            self._emit_pos(getattr(expr, 'line', 0), getattr(expr, 'col', 0))
            obj = self.compile_expr(expr.obj)
            idx = self.compile_expr(expr.index)
            t = self.new_temp(None)
            obj_type = self.get_type(obj)
            if obj_type in ('list', 'dict', 'tuple', 'str'):
                self.emit('get_item', t, obj, idx)
                return t
            # 先尝试 __getitem__ 魔术方法，再退回原生下标
            m = self.new_temp()
            self.emit('get_attr', m, obj, '__getitem__')
            no_m = self.new_label()
            end_label = self.new_label()
            self.emit('jz', m, no_m)
            r = self.new_temp()
            self.emit('call', r, m, [idx], {})
            self.emit('assign', t, r)
            self.emit('goto', end_label)
            self.emit_label(no_m)
            self.emit('get_item', t, obj, idx)
            self.emit_label(end_label)
            return t

        if isinstance(expr, RangeExpr):
            start = self.compile_expr(expr.start)
            end = self.compile_expr(expr.end)
            step = self.compile_expr(expr.step) if expr.step else None
            t = self.new_temp('list')
            self.emit('new_range', t, start, end, expr.inclusive, step)
            self.mark_fresh(t)
            return t

        if isinstance(expr, CodeLiteral):
            if self.aot_mode:
                return self._compile_code_object(expr.source)
            t = self.new_temp('code')
            self.emit('new_code', t, expr.source)
            self.mark_fresh(t)
            return t

        if isinstance(expr, Swap):
            lt = self.new_temp(None)
            self.emit('var', lt, expr.left)
            rt = self.new_temp(None)
            self.emit('var', rt, expr.right)
            self._emit_store(expr.left, rt)
            self._emit_store(expr.right, lt)
            return lt

        raise NotImplementedError(f"Unimplemented expression: {type(expr).__name__}")

    def _const_str(self, s):
        t = self.new_temp('str')
        self.emit('const', t, s)
        return t

    def _call_ret_type(self, func):
        if isinstance(func, Variable):
            sigs = self.func_sigs.get(func.name)
            if sigs:
                return sigs[0][1]
            # 类构造调用 Pt(1, 2)：值类型就是 Pt（泛型实参推断要用）
            if func.name in self.known_classes:
                return func.name
            return self.BUILTIN_RET_TYPES.get(func.name)
        return None

    def _static_type(self, expr):
        """尽量从 AST 静态推断表达式类型（编译期泛型实参用）。"""
        if expr is None:
            return None
        if isinstance(expr, Literal):
            return self._infer_literal_type(expr.value)
        if isinstance(expr, Variable):
            return self.var_types.get(expr.name)
        if isinstance(expr, IsCheck):
            return 'bool'
        if isinstance(expr, Call):
            if isinstance(expr.func, Variable):
                name = expr.func.name
                sigs = self.func_sigs.get(name)
                if sigs:
                    return sigs[0][1]
                if name in self.known_classes:
                    return name
                templates = self._generic_templates().get(name)
                if templates:
                    templ = templates[0]
                    ret = templ.return_type
                    if ret and ret == templ.type_param:
                        return None
                    return ret
                return self.BUILTIN_RET_TYPES.get(name)
            return None
        if isinstance(expr, ListExpr):
            return 'list'
        if isinstance(expr, TupleExpr):
            return 'tuple'
        if isinstance(expr, DictExpr):
            return 'dict'
        if isinstance(expr, RangeExpr):
            return 'list'
        if isinstance(expr, Unary):
            if expr.op in ('!', 'not'):
                return 'bool'
            return self._static_type(expr.right)
        if isinstance(expr, Binary):
            if expr.op in ('==', '=', '!=', '<', '>', '<=', '>=',
                           'and', 'or'):
                return 'bool'
            lt = self._static_type(expr.left)
            rt = self._static_type(expr.right)
            if expr.op == '+' and lt == 'str' and rt == 'str':
                return 'str'
            numeric = ('int', 'i64', 'i32', 'float', 'double', 'bi')
            if lt in numeric and rt in numeric:
                for t in ('double', 'float', 'i64', 'i32', 'bi'):
                    if t in (lt, rt):
                        return t
                return 'int'
            return None
        if isinstance(expr, IfExpr):
            t1 = self._static_type(expr.then_expr)
            t2 = self._static_type(expr.else_expr)
            return t1 if t1 == t2 else (t1 or t2)
        return None

    @staticmethod
    def _infer_literal_type(value):
        if isinstance(value, bool):
            return 'bool'
        if isinstance(value, I64):
            return 'i64'
        if isinstance(value, int):
            return 'int'
        if isinstance(value, Decimal):
            return 'double'
        if isinstance(value, float):
            return 'float'
        if isinstance(value, WStr):
            return 'wstr'
        if isinstance(value, str):
            return 'str'
        if isinstance(value, tuple):
            return 'tuple'
        if isinstance(value, list):
            return 'list'
        if isinstance(value, dict):
            return 'dict'
        if value is None:
            return 'none'
        if value is NULL:
            return 'null'
        if value is UNKNOWN:
            return 'unknown'
        return None

    # ---------- 表达式（int 特化） ----------

    def compile_expr_int(self, expr):
        if isinstance(expr, ExternalExec):
            raise CompileError(
                "int_mode does not support @@ external language execution", expr)

        if isinstance(expr, YieldExpr):
            raise CompileError(
                "int_mode does not support yield (generators cannot be int-specialized)", expr)

        if isinstance(expr, Literal):
            if isinstance(expr.value, bool):
                return ('imm', int(expr.value))
            return ('imm', expr.value)

        if isinstance(expr, Variable):
            return ('reg', expr.name)

        if isinstance(expr, Binary):
            op = expr.op
            if op in ('+', '-', '*', '<', '>', '<=', '>=', '==', '!='):
                lt = self.compile_expr_int(expr.left)
                rt = self.compile_expr_int(expr.right)
                t = self.new_temp('int')
                int_op = {
                    '+': 'int_add', '-': 'int_sub', '*': 'int_mul',
                    '<': 'int_lt', '>': 'int_gt', '<=': 'int_le',
                    '>=': 'int_ge', '==': 'int_eq', '!=': 'int_ne',
                }[op]
                self.emit(int_op, t, lt, rt)
                return ('tmp', t)
            if op == 'and':
                lt = self.compile_expr_int(expr.left)
                rt = self.compile_expr_int(expr.right)
                t = self.new_temp('int')
                self.emit('int_and', t, lt, rt)
                return ('tmp', t)
            if op == 'or':
                lt = self.compile_expr_int(expr.left)
                rt = self.compile_expr_int(expr.right)
                t = self.new_temp('int')
                self.emit('int_or', t, lt, rt)
                return ('tmp', t)
            raise CompileError(f"Binary operator not supported in int_mode: {op}", expr)

        if isinstance(expr, Unary):
            src = self.compile_expr_int(expr.right)
            t = self.new_temp('int')
            if expr.op == '-':
                self.emit('int_neg', t, src)
            elif expr.op == 'not':
                self.emit('int_not', t, src)
            else:
                raise CompileError(f"Unary operator not supported in int_mode: {expr.op}", expr)
            return ('tmp', t)

        if isinstance(expr, IsCheck):
            raise CompileError(
                "int_mode does not support is checks (change the function to a normal return type)", expr)

        if isinstance(expr, IfExpr):
            cond = self.compile_expr_int(expr.condition)
            t = self.new_temp('int')
            else_label = self.new_label()
            end_label = self.new_label()
            self.emit('int_jz', cond, else_label)
            then_src = self.compile_expr_int(expr.then_expr)
            self.emit('int_assign', t, then_src)
            self.emit('goto', end_label)
            self.emit_label(else_label)
            else_src = self.compile_expr_int(expr.else_expr)
            self.emit('int_assign', t, else_src)
            self.emit_label(end_label)
            return ('tmp', t)

        if isinstance(expr, Assign):
            val = self.compile_expr_int(expr.value)
            if isinstance(expr.name, Variable):
                self.emit('int_store_var', expr.name.name, val)
            return val

        if isinstance(expr, Call):
            if isinstance(expr.func, Variable):
                fname = expr.func.name
                if fname == self._int_func_name:
                    args = [self.compile_expr_int(a) for a in expr.args]
                    t = self.new_temp('int')
                    self.emit('int_call', t, fname, args)
                    return ('tmp', t)
            raise CompileError(
                "Unsupported call in int_mode (only recursive calls to itself are supported)", expr)

        raise CompileError(f"Expression not supported in int_mode: {type(expr).__name__}", expr)
