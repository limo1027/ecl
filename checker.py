"""ECL 静态检查器。

职责：
  - 作用域 / 类型 / 常量 / ref / goto 检查
  - 未定义变量 -> unknown（警告，不中断编译）
  - match / with / using / 解包 / 重载 / null 规则检查
  - 收集 warnings，由 main.py 打印到 stderr
"""

from decimal import Decimal
import pathlib
import os
from class_and_vars import (
    # 程序结构
    CompoundStmt, FuncDefStmt, ClassDefStmt, StructDefStmt,
    DecoratorStmt, ImportStmt, UsingStmt, DllImportStmt,
    # 语句
    IfStmt, WhileStmt, ForStmt, TryStmt, WithStmt, MatchStmt,
    MatchWildcard, MatchType, MatchMulti,
    BreakStmt, ContinueStmt, GotoStmt, LabelStmt, ReturnStmt, RaiseStmt,
    ExprStmt, Assign, UnpackAssignStmt, Swap, DefineStmt,
    ExternalExec,
    # 表达式
    Binary, Unary, Call, Literal, WStr, TupleExpr, ListExpr, DictExpr,
    RangeExpr, IfExpr, Attribute, Subscript, IsCheck, AddressOf,
    Variable, Starred, CodeLiteral, YieldExpr,
    # 值
    NULL, UNKNOWN, BUILTIN_TYPES, contains_yield,

    # 类型
    C_ABI_TYPES, STRUCT_SCALAR_TYPES,
    I32, I64, MATCH_TYPE_NAMES,
)
from ast_parse import ParseError, Parser
from token_parse import split_token, LexerError
from errors import CheckError


BUILTIN_NAMES = {
    'print', 'write', 'eprint', 'input',
    'int', 'i64', 'float', 'double', 'str', 'bool', 'bi', 'type', 'code',
    'len', 'range', 'list', 'tuple', 'dict', 'slice',
    'abs', 'max', 'min', 'sum', 'pow', 'sqrt', 'floor', 'ceil', 'round',
    'random', 'free', 'clone', 'id', 'hash', 'exit', 'chr', 'ord',
    'new_buffer', 'sizeof', 'str_from_ptr',
    'Exception', 'ValueError', 'TypeError', 'IndexError', 'KeyError',
    'ZeroDivisionError', 'RuntimeError', 'NameError', 'AttributeError',
    'ConstChangingError', 'SyntaxError', 'DllNotFoundError', 'OSError',
    'StopIteration'
}

NUMERIC_TYPES = {'int', 'i64', 'i32', 'float', 'double', 'bi'}
SCALAR_TYPES = {'int', 'i64', 'i32', 'float', 'double', 'bi', 'str', 'bool',
                'none', 'null', 'unknown', 'code', 'function', 'list',
                'dict', 'tuple', 'cstr', 'ptr', 'buffer', 'wstr',
                'generator'}


class Checker:
    def __init__(self, source_path=None):
        # 每层作用域: {name: {type, annotated, is_const}}
        self.scope_stack = [{}]
        # 函数签名: name -> [ {param_types, param_names, defaults_count,
        #                       return_type, varargs_type, kwargs_type} ]
        self.function_signatures = {}
        self.current_return_type = None
        self.loop_depth = 0
        self.match_depth = 0
        self.in_function = 0
        self.in_class = 0
        # 当前是否直接处于类体（不是类的方法体里）
        self.class_body_depth = 0
        # 当前函数是否是生成器（嵌套函数各有自己的栈顶）
        self.generator_stack = []
        self.labels = set()
        self.warnings = []
        # using 栈: 每层块一个 frame(list of desc)
        self.using_frames = []
        # 已知类名（用于 match 类型模式 / 基类检查）
        self.known_classes = set()
        # 类名 -> 直接定义的方法名集合 / 基类名列表（@@ 的 __exec__ 检查用）
        self.class_methods = {}
        self.class_bases = {}
        # struct 名 -> [StructField]
        self.known_structs = {}
        # dll_import 声明的函数名 -> DllFuncDecl
        self.dll_functions = {}
        # public 顶层函数（DLL 导出候选）
        self.exports = []
        # 泛型模板：name -> FuncDefStmt（编译期按实参类型特化）
        self.generic_templates = {}
        # 正在检查的泛型函数体里的占位符名（'T'），null 表示普通函数
        self.type_param = None
        self.source_path = source_path
    # ---------- 作用域 ----------

    def push_scope(self):
        self.scope_stack.append({})

    def pop_scope(self):
        self.scope_stack.pop()

    def current_scope(self):
        return self.scope_stack[-1]

    def lookup(self, name):
        for scope in reversed(self.scope_stack):
            if name in scope:
                return scope[name]
        return None

    def warn(self, msg, node=None):
        line = getattr(node, 'line', 0) if node is not None else 0
        col = getattr(node, 'col', 0) if node is not None else 0
        text = f"[Line {line}, Col {col}] Warning: {msg}" if line else f"Warning: {msg}"
        if text not in self.warnings:
            self.warnings.append(text)

    def declare(self, name, type_name, annotated=False, is_const=False, node=None):
        scope = self.current_scope()
        if name in scope:
            line = node.line if node else 0
            col = node.col if node else 0
            raise CheckError(
                f"Identifier '{name}' has already been declared", line=line, col=col)
        scope[name] = {
            'type': type_name,
            'annotated': annotated,
            'is_const': is_const,
        }

    def compatible(self, expected, actual):
        if expected is None or actual is None:
            return True
        # 泛型占位符：函数体里 T 的具体类型未知，一律放行（特化后再查）
        if self.type_param and (expected == self.type_param
                                or actual == self.type_param):
            return True
        if expected in ('any', 'unknown', 'null', 'none') \
                or actual in ('any', 'unknown', 'null', 'none'):
            return True
        if expected == actual:
            return True
        if expected in NUMERIC_TYPES and actual in NUMERIC_TYPES:
            return True
        if expected in self.known_structs:
            return actual == expected or actual == 'dict'
        if expected.endswith('*'):
            return actual in ('ptr', 'int', 'unknown', None, expected)
        if expected in ('list', 'dict', 'tuple') and actual in ('list', 'dict', 'tuple'):
            return expected == actual
        e_base = expected.split('[')[0].strip().split()[0]
        a_base = actual.split('[')[0].strip().split()[0]
        return e_base == a_base

    # ---------- 入口 ----------

    def check(self, program):
        self._collect_labels(program.body)
        # 1) struct 先登记名字，再校验字段（允许嵌套后声明的 struct）
        for stmt in program.body:
            if isinstance(stmt, StructDefStmt):
                if stmt.name in self.known_structs:
                    raise CheckError(
                        f"Redefinition of struct '{stmt.name}'",
                        line=stmt.line, col=stmt.col)
                self.known_structs[stmt.name] = stmt.fields
        for stmt in program.body:
            if isinstance(stmt, StructDefStmt):
                self._check_struct(stmt)
        # 2) 预注册 import 进来的函数/类
        for stmt in program.body:
            if isinstance(stmt, ImportStmt):
                self._register_import(stmt)
        # 3) 预注册顶层函数/类，允许前向引用
        for stmt in program.body:
            if isinstance(stmt, DecoratorStmt) and stmt.func is not None:
                if stmt.func.is_generic:
                    continue
                self._register_signature(stmt.func)
                if stmt.func.visibility == 'public':
                    self._check_export(stmt.func)
            elif isinstance(stmt, FuncDefStmt):
                if stmt.is_generic:
                    continue
                self._register_signature(stmt)
                if stmt.visibility == 'public':
                    self._check_export(stmt)
            elif isinstance(stmt, ClassDefStmt):
                self._register_class_info(stmt, stmt.name, stmt.bases)
        # 4) dll_import 函数（要在 ECL 函数之后，便于检测名字冲突）
        for stmt in program.body:
            if isinstance(stmt, DllImportStmt):
                self._register_dll_import(stmt)
        # 4.5) 泛型模板（放最后：白名单可能引用任意位置声明的类/struct）
        for gname, gtempls in (getattr(program, 'generic_templates', {})
                               or {}).items():
            for gtempl in (gtempls if isinstance(gtempls, list)
                           else [gtempls]):
                self._register_generic(gname, gtempl)
        # 装饰泛型（@deco def T[...] f ...）不在 Program.generic_templates 里
        for stmt in program.body:
            if isinstance(stmt, DecoratorStmt) and stmt.func is not None \
                    and stmt.func.is_generic:
                self._register_generic(stmt.func.name, stmt.func)
        # 4.6) 泛型模板的函数体：占位符 T 按通配符处理，特化后再严格检查
        for gtempls in self.generic_templates.values():
            for gtempl in gtempls:
                self._check_generic_body(gtempl)
        # 导出函数必须唯一（C ABI 没有重载；private 同名重载也不行）
        for name in self.exports:
            if len(self.function_signatures.get(name, [])) > 1:
                raise CheckError(
                    f"Exported function '{name}' cannot be overloaded (no overloading in C ABI)",
                    line=program.body[0].line if program.body else 0,
                    col=0)
        self.using_frames.append(set())
        try:
            for stmt in program.body:
                self.check_statement(stmt)
        finally:
            self.using_frames.pop()
        return self.warnings

    def _check_struct(self, stmt):
        seen = set()
        for f in stmt.fields:
            if f.name in seen:
                raise CheckError(
                    f"Duplicate field '{f.name}' in struct '{stmt.name}'",
                    line=f.line, col=f.col)
            seen.add(f.name)
            if f.type_name not in STRUCT_SCALAR_TYPES \
                    and f.type_name not in self.known_structs \
                    and not f.type_name.endswith('*'):
                raise CheckError(
                    f"Struct field '{f.name}' has unsupported type '{f.type_name}'",
                    line=f.line, col=f.col)

    def _register_dll_import(self, stmt):
        for f in stmt.funcs:
            if f.name in self.dll_functions:
                raise CheckError(
                    f"Duplicate declaration of dll_import function '{f.name}'",
                    line=f.line, col=f.col)
            if f.name in self.function_signatures:
                raise CheckError(
                    f"dll_import function '{f.name}' has the same name as an ECL function",
                    line=f.line, col=f.col)
            if f.name in BUILTIN_NAMES:
                raise CheckError(
                    f"dll_import function '{f.name}' has the same name as a built-in function",
                    line=f.line, col=f.col)
            if self.lookup(f.name) is not None:
                raise CheckError(
                    f"dll_import function '{f.name}' has the same name as a variable",
                    line=f.line, col=f.col)
            for p in f.params:
                t = p.get('type')
                if t not in C_ABI_TYPES and t not in self.known_structs \
                        and not (t or '').endswith('*'):
                    raise CheckError(
                        f"dll_import function '{f.name}' parameter '{p['name']}' "
                        f"has type '{t}' that cannot be used in a DLL call",
                        line=f.line, col=f.col)
                if p.get('modifier') not in (None, 'ptr', 'in', 'out'):
                    raise CheckError(
                        f"Invalid dll_import parameter modifier: {p.get('modifier')}",
                        line=f.line, col=f.col)
            if f.return_type not in C_ABI_TYPES \
                    and not (f.return_type or '').endswith('*'):
                raise CheckError(
                    f"dll_import function '{f.name}' has return type "
                    f"'{f.return_type}' that cannot be used in a DLL call",
                    line=f.line, col=f.col)
            self.dll_functions[f.name] = f

    def _check_export(self, stmt):
        if stmt.name in self.exports:
            raise CheckError(
                f"Exported function '{stmt.name}' cannot be overloaded (C ABI has no overloading)",
                line=stmt.line, col=stmt.col)
        if stmt.varargs or stmt.kwargs:
            raise CheckError(
                f"Exported function '{stmt.name}' cannot use *args/**kwargs",
                line=stmt.line, col=stmt.col)
        for p in stmt.params:
            if p.get('type') not in C_ABI_TYPES:
                raise CheckError(
                    f"Exported function '{stmt.name}' parameter '{p['name']}' must have a "
                    f"C ABI type (int/i64/i32/float/double/bool/str/cstr/"
                    f"ptr/none)", line=stmt.line, col=stmt.col)
        if stmt.return_type not in C_ABI_TYPES:
            raise CheckError(
                f"Exported function '{stmt.name}' must have a C ABI return type",
                line=stmt.line, col=stmt.col)
        self.exports.append(stmt.name)

    def _register_import(self, stmt):
        """把模块里的函数签名 / 类名注册进当前检查器。"""
        search_paths = [pathlib.Path(os.path.dirname(__file__)), pathlib.Path(
            os.path.dirname(__file__) + "/lib"),]
        if self.source_path:
            search_paths.append(pathlib.Path(self.source_path))
        module_path = None
        for base in search_paths:
            candidate = base / (stmt.module + '.ecl')
            if candidate.exists():
                module_path = candidate
                break
        if module_path is None:
            self.warn(f"Module '{stmt.module}' not found", stmt)
            return
        try:
            mod_src = module_path.read_text(encoding='utf-8')
            mod_program = Parser(split_token(mod_src)).parse()
        except (OSError, LexerError, ParseError) as e:
            self.warn(f"Failed to parse module '{stmt.module}': {e}", stmt)
            return

        from_names = dict((orig, alias or orig)
                          for orig, alias in stmt.names)
        if stmt.names:
            prefix = ''
        elif stmt.alias:
            prefix = stmt.alias + '_'
        else:
            prefix = stmt.module + '_'

        module_classes = {s.name for s in mod_program.body
                          if isinstance(s, ClassDefStmt)}

        for s in mod_program.body:
            if isinstance(s, DecoratorStmt) and s.func is not None:
                orig = s.func.name
                if stmt.names:
                    if orig not in from_names:
                        continue
                    new_name = from_names[orig]
                else:
                    new_name = prefix + orig
                s.func.name = new_name
                if s.func.is_generic:
                    self._register_generic(new_name, s.func)
                else:
                    self._register_signature(s.func)
            elif isinstance(s, FuncDefStmt):
                orig = s.name
                if stmt.names:
                    if orig not in from_names:
                        continue
                    new_name = from_names[orig]
                else:
                    new_name = prefix + orig
                s.name = new_name
                if s.is_generic:
                    self._register_generic(new_name, s)
                else:
                    self._register_signature(s)
            elif isinstance(s, ClassDefStmt):
                orig = s.name
                if stmt.names:
                    # 编译器会把模块里的类全部注入（未点名的保留原名），
                    # 检查器保持同样的可见性，便于解析继承链。
                    new_name = from_names.get(orig, orig)
                    bases = [from_names.get(b, b) for b in s.bases]
                else:
                    new_name = prefix + orig
                    bases = [prefix + b if b in module_classes else b
                             for b in s.bases]
                self._register_class_info(s, new_name, bases)

        # 模块里的泛型模板：名字同样按 import 规则扁平化
        for gname, gtempls in (getattr(mod_program, 'generic_templates', {})
                               or {}).items():
            if stmt.names:
                if gname not in from_names:
                    continue
                new_name = from_names[gname]
            else:
                new_name = prefix + gname
            for gtempl in (gtempls if isinstance(gtempls, list)
                           else [gtempls]):
                if stmt.names:
                    gtempl.type_whitelist = [from_names.get(t, t)
                                             for t in gtempl.type_whitelist]
                else:
                    gtempl.type_whitelist = [
                        prefix + t if t in module_classes else t
                        for t in gtempl.type_whitelist]
                gtempl.name = new_name
                self._register_generic(new_name, gtempl)

    def _collect_labels(self, stmts):
        for s in stmts:
            if isinstance(s, LabelStmt):
                self.labels.add(s.name)
            elif isinstance(s, CompoundStmt):
                self._collect_labels(s.stmts)
            elif isinstance(s, IfStmt):
                self._collect_labels(s.body)
                for _, eb in s.elifs:
                    self._collect_labels(eb)
                self._collect_labels(s.else_body)
            elif isinstance(s, (ForStmt, WhileStmt, WithStmt)):
                self._collect_labels(s.body)
            elif isinstance(s, MatchStmt):
                for c in s.cases:
                    self._collect_labels(c.body)
            elif isinstance(s, TryStmt):
                self._collect_labels(s.body)
                for ec in s.excepts:
                    self._collect_labels(ec['body'])
                if s.else_body:
                    self._collect_labels(s.else_body)
                if s.finally_body:
                    self._collect_labels(s.finally_body)

    # ---------- 块 ----------

    def _check_block(self, stmts):
        """检查一个块：using 作用域限于本块（label 是函数级/顶层级）。"""
        self.using_frames.append(set())
        try:
            for s in stmts:
                self.check_statement(s)
        finally:
            self.using_frames.pop()

    def _check_function_block(self, stmts):
        """函数体：label 作用域限于本函数，不能跨函数。"""
        old_labels = self.labels
        self.labels = set()
        self._collect_labels(stmts)
        try:
            self._check_block(stmts)
        finally:
            self.labels = old_labels

    # ---------- 语句检查 ----------

    def check_statement(self, stmt):
        vis = getattr(stmt, 'visibility', None)
        if vis and not self.in_class:
            # 顶层的 public/private 只用于标记 DLL 导出函数
            if self.in_function > 0 or not isinstance(stmt, FuncDefStmt) \
                    or len(self.scope_stack) > 1:
                raise CheckError(
                    "public/private is only valid inside a class or on a top-level DLL export",
                    line=getattr(stmt, 'line', 0),
                    col=getattr(stmt, 'col', 0))

        if isinstance(stmt, (StructDefStmt, DllImportStmt)):
            if self.in_function > 0 or len(self.scope_stack) > 1:
                raise CheckError(
                    "struct / dll_import can only be declared at top level",
                    line=stmt.line, col=stmt.col)
            return

        if isinstance(stmt, CompoundStmt):
            for s in stmt.stmts:
                self.check_statement(s)

        elif isinstance(stmt, ExprStmt):
            self.check_expr(stmt.expr)

        elif isinstance(stmt, DefineStmt):
            self.check_define(stmt)

        elif isinstance(stmt, UnpackAssignStmt):
            self.check_unpack_assign(stmt)

        elif isinstance(stmt, FuncDefStmt):
            self.check_function_def(stmt)

        elif isinstance(stmt, DecoratorStmt):
            self.check_decorator(stmt)

        elif isinstance(stmt, ClassDefStmt):
            self.check_class_def(stmt)

        elif isinstance(stmt, IfStmt):
            self.check_expr(stmt.condition)
            self._check_block(stmt.body)
            for ec, eb in stmt.elifs:
                self.check_expr(ec)
                self._check_block(eb)
            self._check_block(stmt.else_body)

        elif isinstance(stmt, ForStmt):
            self.check_for(stmt)

        elif isinstance(stmt, WhileStmt):
            self.check_expr(stmt.condition)
            self.push_scope()
            self.loop_depth += 1
            self._check_block(stmt.body)
            self.loop_depth -= 1
            self.pop_scope()

        elif isinstance(stmt, ReturnStmt):
            if self.in_function == 0:
                raise CheckError(
                    "'return' must be used inside a function",
                    line=stmt.line, col=stmt.col)
            if stmt.value is not None and isinstance(stmt.value, Literal) \
                    and stmt.value.value is NULL:
                raise CheckError(
                    "null cannot be returned (use none)",
                    line=stmt.line, col=stmt.col)
            if stmt.value is not None and self.generator_stack \
                    and self.generator_stack[-1]:
                raise CheckError(
                    "return in a generator cannot have a value (a bare return ends the generator)",
                    line=stmt.line, col=stmt.col)
            if stmt.value is not None and isinstance(stmt.value, Literal) \
                    and stmt.value.value is UNKNOWN:
                raise CheckError(
                    "unknown cannot be returned", line=stmt.line, col=stmt.col)
            value_type = self.check_expr(stmt.value) if stmt.value else 'none'
            if self.current_return_type and value_type:
                if not self.compatible(self.current_return_type, value_type):
                    raise CheckError(
                        f"Return type error: expected {self.current_return_type}, "
                        f"got {value_type}",
                        line=stmt.line, col=stmt.col)

        elif isinstance(stmt, BreakStmt):
            if self.loop_depth == 0 and self.match_depth == 0:
                raise CheckError(
                    "'break' must be used inside a loop or match",
                    line=stmt.line, col=stmt.col)

        elif isinstance(stmt, ContinueStmt):
            if self.loop_depth == 0:
                raise CheckError(
                    "'continue' can only be used inside a loop (match is not a loop)",
                    line=stmt.line, col=stmt.col)

        elif isinstance(stmt, GotoStmt):
            if stmt.label not in self.labels:
                raise CheckError(
                    f"goto target label does not exist: '{stmt.label}'",
                    line=stmt.line, col=stmt.col)

        elif isinstance(stmt, LabelStmt):
            pass

        elif isinstance(stmt, TryStmt):
            self.push_scope()
            self._check_block(stmt.body)
            self.pop_scope()
            for ec in stmt.excepts:
                self.push_scope()
                if ec['name']:
                    self.declare(ec['name'], 'any', node=stmt)
                self._check_block(ec['body'])
                self.pop_scope()
            if stmt.else_body is not None:
                self._check_block(stmt.else_body)
            if stmt.finally_body is not None:
                self._check_block(stmt.finally_body)

        elif isinstance(stmt, RaiseStmt):
            self.check_expr(stmt.exception)

        elif isinstance(stmt, MatchStmt):
            self.check_match(stmt)

        elif isinstance(stmt, WithStmt):
            self.check_with(stmt)

        elif isinstance(stmt, UsingStmt):
            self.check_using(stmt)

        elif isinstance(stmt, ImportStmt):
            pass

    # ---------- 定义检查 ----------

    def check_define(self, stmt):
        # FALLTHROUGH：编译期开关，不是普通变量
        if stmt.name == 'FALLTHROUGH':
            if not stmt.is_const:
                raise CheckError(
                    "FALLTHROUGH must be declared with define const",
                    line=stmt.line, col=stmt.col)
            if stmt.value is not None:
                raise CheckError(
                    "FALLTHROUGH cannot be used as a value",
                    line=stmt.line, col=stmt.col)
            if self.lookup('FALLTHROUGH') is not None:
                raise CheckError(
                    "Duplicate declaration of FALLTHROUGH",
                    line=stmt.line, col=stmt.col)
            self.declare('FALLTHROUGH', 'const', annotated=True,
                         is_const=True, node=stmt)
            return

        # ref 已移除：语言层不再提供别名，改用深拷贝 / buffer
        if stmt.is_ref:
            raise CheckError(
                "ref has been removed (ECL 0.1.0 new memory model); assign directly or use buffer",
                line=stmt.line, col=stmt.col)

        # x <- null / x <- unknown 是错误
        if stmt.value is not None and isinstance(stmt.value, Literal):
            if stmt.value.value is NULL:
                raise CheckError(
                    "null cannot be used as an rvalue (use none)",
                    line=stmt.line, col=stmt.col)
            if stmt.value.value is UNKNOWN:
                raise CheckError(
                    "unknown cannot be used as an rvalue", line=stmt.line, col=stmt.col)

        # define any x 只声明，赋值为 null
        if stmt.value is None:
            declared_type = stmt.type_name or 'null'
            self.declare(stmt.name, declared_type,
                         annotated=bool(stmt.type_name),
                         is_const=stmt.is_const, node=stmt)
            return

        value_type = self.check_expr(stmt.value)

        if stmt.type_name:
            base = stmt.type_name.split('[')[0].strip().split()[0]
            if value_type and not self.compatible(base, value_type):
                raise CheckError(
                    f"TypeError: variable '{stmt.name}' is annotated as {stmt.type_name}, "
                    f"but the assigned expression has type {value_type}",
                    line=stmt.line, col=stmt.col)
            self.declare(stmt.name, stmt.type_name, annotated=True,
                         is_const=stmt.is_const, node=stmt)
        else:
            self.declare(stmt.name, value_type, annotated=False,
                         is_const=stmt.is_const, node=stmt)

    def check_unpack_assign(self, stmt):
        vt = self.check_expr(stmt.value)
        if vt not in ('list', 'tuple', 'unknown', None):
            self.warn(
                f"The right side of unpacking assignment is {vt}; a TypeError will be raised at runtime", stmt)
        elem_type = None
        if vt == 'list':
            elem_type = 'any'
        for t in stmt.targets:
            if t.name in ('global', 'last'):
                raise CheckError(
                    f"Cannot assign to reserved keyword '{t.name}'",
                    line=stmt.line, col=stmt.col)
            if self.lookup(t.name) is not None:
                # 已存在则视为重新赋值
                info = self.lookup(t.name)
                if info['is_const']:
                    raise CheckError(
                        f"Cannot reassign constant '{t.name}'",
                        line=stmt.line, col=stmt.col)
                if info['annotated'] and elem_type and not self.compatible(
                        info['type'], elem_type):
                    pass
                continue
            self.declare(t.name, 'list' if t.is_star else elem_type,
                         annotated=False, node=stmt)

    # ---------- 函数 / 方法检查 ----------

    def _register_signature(self, stmt):
        is_gen = contains_yield(stmt.body)
        sig = {
            'param_types': [p.get('type') for p in stmt.params],
            'param_names': [p['name'] for p in stmt.params],
            'defaults_count': sum(
                1 for p in stmt.params if p.get('default') is not None),
            'param_defaults': [p.get('default') is not None
                               for p in stmt.params],
            # 生成器函数调用返回生成器实例（而不是函数体返回值）
            'return_type': 'generator' if is_gen else stmt.return_type,
            'is_generator': is_gen,
            'varargs_type': getattr(stmt, 'varargs_type', None),
            'kwargs_type': getattr(stmt, 'kwargs_type', None),
            'varargs_index': getattr(stmt, 'varargs_index', None),
            'has_varargs': bool(stmt.varargs),
            'has_kwargs': bool(stmt.kwargs),
        }
        sigs = self.function_signatures.setdefault(stmt.name, [])
        key = (tuple(sig['param_types']), sig['varargs_type'])
        for i, old in enumerate(sigs):
            if (tuple(old['param_types']), old['varargs_type']) == key:
                sigs[i] = sig
                return
        sigs.append(sig)

    def _register_generic(self, name, templ):
        """登记并校验一个泛型模板（不生成普通函数签名）。

        泛型模板不是普通函数：调用方必须在编译期按实参类型选出 T 的具体类型，
        所以这里只做「声明合法」和「不与已有名字冲突」的检查。
        """
        line, col = templ.line, templ.col
        if not templ.is_generic:
            raise CheckError(f"'{name}' is not a generic template", line=line, col=col)
        if name in BUILTIN_NAMES:
            raise CheckError(
                f"Generic template '{name}' conflicts with a built-in name", line=line, col=col)
        if name in self.dll_functions:
            raise CheckError(
                f"Generic template '{name}' has the same name as a dll_import function",
                line=line, col=col)
        if name in self.known_classes or name in self.known_structs:
            raise CheckError(
                f"Generic template '{name}' has the same name as a class/struct", line=line, col=col)
        if templ.varargs or templ.kwargs:
            raise CheckError(
                f"Generic function '{name}' does not support *args / **kwargs",
                line=line, col=col)
        for t in templ.type_whitelist:
            if t == templ.type_param:
                raise CheckError(
                    f"Generic whitelist cannot reference the placeholder '{t}'", line=line, col=col)
            if t not in BUILTIN_TYPES and t not in self.known_classes \
                    and t not in self.known_structs:
                raise CheckError(
                    f"Generic function '{name}' whitelist references undefined type '{t}'",
                    line=line, col=col)
        if templ.visibility == 'public':
            for concrete in templ.type_whitelist:
                for p in templ.params:
                    ptype = concrete if p.get('type') == templ.type_param \
                        else p.get('type')
                    if ptype not in C_ABI_TYPES:
                        raise CheckError(
                            f"Exported generic function '{name}' specialization "
                            f"'{concrete}' parameter '{p['name']}' must have a "
                            f"C ABI type", line=line, col=col)
                rtype = concrete if templ.return_type == templ.type_param \
                    else templ.return_type
                if rtype not in C_ABI_TYPES:
                    raise CheckError(
                        f"Exported generic function '{name}' specialization "
                        f"'{concrete}' must have a C ABI return type",
                        line=line, col=col)
        # 同名泛型模板可以共存：按白名单/重载决议
        self.generic_templates.setdefault(name, []).append(templ)

    def _check_generic_candidate(self, expr, templ, arg_types, kwarg_types):
        """检查单个泛型模板能否接受本次调用，返回特化后的返回类型。"""
        tparam = templ.type_param
        line, col = expr.line, expr.col
        if any(isinstance(a, Starred) for a in expr.args):
            raise CheckError(
                f"Generic function '{templ.name}' does not support * / ** unpacking",
                line=line, col=col)
        params = templ.params
        pnames = [p['name'] for p in params]
        if len(arg_types) > len(params):
            raise CheckError(
                f"Too many arguments in call to generic function '{templ.name}': at most {len(params)}, "
                f"but got {len(arg_types)}", line=line, col=col)

        supplied = {}
        for i, at in enumerate(arg_types):
            supplied[i] = at
        for key, at in kwarg_types.items():
            if key not in pnames:
                raise CheckError(
                    f"Unknown keyword argument in call to generic function '{templ.name}': '{key}'",
                    line=line, col=col)
            idx = pnames.index(key)
            if idx in supplied:
                raise CheckError(
                    f"Argument '{key}' given more than once in call to generic function '{templ.name}'",
                    line=line, col=col)
            supplied[idx] = at

        for i, p in enumerate(params):
            if i not in supplied and p.get('default') is None:
                raise CheckError(
                    f"Missing argument '{p['name']}' in call to generic function '{templ.name}'",
                    line=line, col=col)

        # 类型推不出来的实参（None / unknown）先放行：
        # 真正的报错由 compiler 在特化时给出（它能看到更多类型信息）。
        deferred = False
        concrete = None
        for i, at in supplied.items():
            ptype = params[i].get('type')
            if ptype == tparam:
                if at in (None, 'unknown') or (self.type_param
                                               and at == self.type_param):
                    deferred = True
                    continue
                concrete = self._merge_generic_type(templ, concrete, at, i)
            elif ptype and at and not self.compatible(ptype, at):
                self.warn(
                    f"Call to generic function '{templ.name}', argument {i + 1}: expected "
                    f"{ptype}, got {at}", expr)

        if concrete is None:
            if deferred:
                return 'unknown'
            raise CheckError(
                f"Cannot infer a concrete type for {tparam} in generic function '{templ.name}': "
                f"at least one argument of type {tparam} is required", line=line, col=col)
        if concrete not in templ.type_whitelist:
            raise CheckError(
                f"Generic function '{templ.name}' does not support type '{concrete}'"
                f" ({tparam} allows: {', '.join(templ.type_whitelist)})",
                line=line, col=col)
        return concrete if templ.return_type == tparam else templ.return_type

    def _check_generic_overload_call(self, expr, fname, templates,
                                     arg_types, kwarg_types):
        line, col = expr.line, expr.col
        if any(isinstance(a, Starred) for a in expr.args):
            raise CheckError(
                f"Generic function '{fname}' does not support * / ** unpacking",
                line=line, col=col)
        matches = []
        errors = []
        for templ in templates:
            try:
                ret = self._check_generic_candidate(
                    expr, templ, arg_types, kwarg_types)
            except CheckError as e:
                errors.append(e)
                continue
            matches.append((templ, ret))
        if len(matches) > 1:
            desc = " and ".join(
                f"{t.type_param}[{', '.join(t.type_whitelist)}]"
                for t, _ in matches)
            types_text = ", ".join(str(t) for t in arg_types)
            raise CheckError(
                f"Overload resolution is ambiguous for generic function '{fname}': "
                f"argument types ({types_text}) match generic candidates {desc}",
                line=line, col=col)
        if not matches:
            if errors:
                raise errors[0]
            raise CheckError(
                f"No matching generic template for '{fname}'",
                line=line, col=col)
        return matches[0][1]

    def _merge_generic_type(self, templ, current, actual, index):
        """把一个实参类型并进 T 的具体类型；不接受 any / 不同类型混用。"""
        line = getattr(templ, 'line', 0)
        col = getattr(templ, 'col', 0)
        if actual in (None, 'any', 'unknown'):
            raise CheckError(
                f"TypeError: generic function '{templ.name}' does not accept "
                f"the type '{actual or 'unknown'}'; use a concrete type",
                line=line, col=col)
        if current is None:
            return actual
        if current == actual:
            return actual
        if current in ('int', 'float') and actual in ('int', 'float'):
            return 'float'
        raise CheckError(
            f"Type mismatch for parameter {index + 1} of generic function '{templ.name}': "
            f"{current} vs {actual} (the same {templ.type_param} must be the same concrete type)",
            line=line, col=col)

    def _check_generic_body(self, templ, is_method=False, base_names=()):
        """检查泛型模板的函数体（占位符 T 当通配符）。"""
        if contains_yield(templ.body):
            raise CheckError(
                f"Generic function '{templ.name}' does not support yield (generators) yet",
                line=templ.line, col=templ.col)
        old_tparam = self.type_param
        self.type_param = templ.type_param
        self.generator_stack.append(False)
        try:
            for p in templ.params:
                if p.get('default') is not None:
                    self.check_expr(p['default'])
            self.push_scope()
            if is_method:
                self.declare('self', 'any', node=templ)
                for base in base_names:
                    if self.lookup(base) is None:
                        self.declare(base, 'any', node=templ)
            for p in templ.params:
                self.declare(p['name'], p.get('type'),
                             annotated=bool(p.get('type')), node=templ)
            old_return = self.current_return_type
            self.current_return_type = templ.return_type
            self.in_function += 1
            old_class_body = self.class_body_depth
            if is_method:
                self.class_body_depth = 0
            try:
                self._check_function_block(templ.body)
            finally:
                if is_method:
                    self.class_body_depth = old_class_body
                self.in_function -= 1
                self.current_return_type = old_return
                self.pop_scope()
        finally:
            self.type_param = old_tparam
            self.generator_stack.pop()

    def check_function_def(self, stmt):
        if stmt.is_generic:
            # 顶层泛型模板不进 body（Parser 已单独收进 generic_templates），
            # 走到这里说明写在了函数/类/分支里面。
            raise CheckError(
                "Generic functions can only be defined at top level",
                line=stmt.line, col=stmt.col)
        self._register_signature(stmt)
        is_gen = contains_yield(stmt.body)
        if is_gen and stmt.return_type not in (None, 'generator'):
            raise CheckError(
                f"Generator function '{stmt.name}' has return type generator and "
                f"cannot be explicitly annotated as '{stmt.return_type}'",
                line=stmt.line, col=stmt.col)
        # 默认值在定义处求值（在函数作用域之外），先单独检查一遍
        for p in stmt.params:
            if p.get('default') is not None:
                self.check_expr(p['default'])

        self.push_scope()
        for p in stmt.params:
            self.declare(p['name'], p.get('type'),
                         annotated=bool(p.get('type')), node=stmt)
        if stmt.varargs:
            self.declare(stmt.varargs, 'list', annotated=True, node=stmt)
        if stmt.kwargs:
            self.declare(stmt.kwargs, 'dict', annotated=True, node=stmt)

        old_return = self.current_return_type
        # 生成器里 return 无值，不参与返回值类型检查。
        self.current_return_type = None if is_gen else stmt.return_type
        self.in_function += 1
        self.generator_stack.append(is_gen)
        old_class_body = self.class_body_depth
        self.class_body_depth = 0
        try:
            self._check_function_block(stmt.body)
        finally:
            self.class_body_depth = old_class_body
            self.generator_stack.pop()
            self.in_function -= 1
            self.current_return_type = old_return
            self.pop_scope()

    def check_decorator(self, stmt):
        """@something def f(): ... end 脱糖后的检查：函数体 + something(f)。"""
        if stmt.func is None:
            raise CheckError(
                "Malformed decorator statement",
                line=stmt.line, col=stmt.col)
        target_expr = Variable(stmt.target, line=stmt.line, col=stmt.col)
        if stmt.name:
            target_expr = Attribute(target_expr, stmt.name,
                                    line=stmt.line, col=stmt.col)
        if stmt.func.is_generic:
            # 泛型模板没有单一运行时函数值；函数体已在模板预检查里查过
            self.check_expr(target_expr)
            return
        self.check_function_def(stmt.func)
        func_expr = Variable(stmt.func.name, line=stmt.line, col=stmt.col)
        self.check_expr(Call(target_expr, [func_expr], [],
                             line=stmt.line, col=stmt.col))

    def _register_class_info(self, stmt, class_name, bases=()):
        """登记类名、直接方法名与基类（供 @@ 的 __exec__ 检查使用）。"""
        self.known_classes.add(class_name)
        self.class_methods[class_name] = {
            s.name for s in stmt.body if isinstance(s, FuncDefStmt)}
        self.class_bases[class_name] = list(bases)

    def _class_has_method(self, class_name, method, seen=None):
        if seen is None:
            seen = set()
        if class_name in seen:
            return False
        seen.add(class_name)
        if method in self.class_methods.get(class_name, ()):
            return True
        for base in self.class_bases.get(class_name, ()):
            if self._class_has_method(base, method, seen):
                return True
        return False

    def check_class_def(self, stmt):
        self._register_class_info(stmt, stmt.name, stmt.bases)
        for base in stmt.bases:
            if self.lookup(base) is None and base not in BUILTIN_NAMES \
                    and base not in self.known_classes:
                self.warn(f"Base class '{base}' is undefined", stmt)
        self.in_class += 1
        self.push_scope()
        self.class_body_depth += 1
        try:
            for s in stmt.body:
                if isinstance(s, FuncDefStmt):
                    self.check_method_def(s, stmt.bases)
                else:
                    self.check_statement(s)
        finally:
            self.class_body_depth -= 1
            self.pop_scope()
            self.in_class -= 1

    def check_method_def(self, method_stmt, base_names=()):
        if method_stmt.is_generic:
            if method_stmt.varargs or method_stmt.kwargs:
                raise CheckError(
                    f"Generic method '{method_stmt.name}' does not support *args / **kwargs",
                    line=method_stmt.line, col=method_stmt.col)
            for t in method_stmt.type_whitelist:
                if t == method_stmt.type_param:
                    raise CheckError(
                        f"Generic whitelist cannot reference the placeholder '{t}'",
                        line=method_stmt.line, col=method_stmt.col)
                if t not in BUILTIN_TYPES and t not in self.known_classes \
                        and t not in self.known_structs:
                    raise CheckError(
                        f"Generic method '{method_stmt.name}' whitelist references undefined type '{t}'",
                        line=method_stmt.line, col=method_stmt.col)
            self._check_generic_body(method_stmt, is_method=True,
                                     base_names=base_names)
            return
        self._register_signature(method_stmt)
        is_gen = contains_yield(method_stmt.body)
        if is_gen and method_stmt.return_type not in (None, 'generator'):
            raise CheckError(
                f"Generator function '{method_stmt.name}' has return type generator and "
                f"cannot be explicitly annotated as '{method_stmt.return_type}'",
                line=method_stmt.line, col=method_stmt.col)
        # 默认值在类定义处求值（此时 self 还不存在），单独检查
        for p in method_stmt.params:
            if p.get('default') is not None:
                self.check_expr(p['default'])
        self.push_scope()
        self.declare('self', 'any', node=method_stmt)
        # 类体方法里可以直接引用基类名（using b / b.xx()）
        for base in base_names:
            if self.lookup(base) is None:
                self.declare(base, 'any', node=method_stmt)
        for p in method_stmt.params:
            if p['name'] == 'self':
                continue
            self.declare(p['name'], p.get('type'),
                         annotated=bool(p.get('type')), node=method_stmt)
        if method_stmt.varargs:
            self.declare(method_stmt.varargs, 'list', annotated=True,
                         node=method_stmt)
        if method_stmt.kwargs:
            self.declare(method_stmt.kwargs, 'dict', annotated=True,
                         node=method_stmt)

        old_return = self.current_return_type
        self.current_return_type = None if is_gen else method_stmt.return_type
        self.in_function += 1
        self.generator_stack.append(is_gen)
        old_class_body = self.class_body_depth
        self.class_body_depth = 0
        try:
            self._check_function_block(method_stmt.body)
        finally:
            self.class_body_depth = old_class_body
            self.generator_stack.pop()
            self.in_function -= 1
            self.current_return_type = old_return
            self.pop_scope()

    # ---------- 循环检查 ----------

    def check_for(self, stmt):
        if stmt.count is not None:
            self.check_expr(stmt.count)
        elif stmt.range_expr is not None:
            self.check_expr(stmt.range_expr.start)
            self.check_expr(stmt.range_expr.end)
            if stmt.range_expr.step:
                self.check_expr(stmt.range_expr.step)
        else:
            it = self.check_expr(stmt.iterable)
            it_base = it.split('[')[0].strip().split()[0] if it else None
            # 自定义类可能实现 __iter__，生成器是 Iterable
            iterable_ok = (
                it_base in ('list', 'tuple', 'str', 'dict', 'range',
                            'unknown', None, 'any', 'buffer', 'generator')
                or it_base in self.known_classes)
            if not iterable_ok:
                self.warn(f"The object iterated by for has type {it} and may not be iterable", stmt)

        self.push_scope()
        if stmt.variable:
            self.declare(stmt.variable, 'any', node=stmt)
        self.loop_depth += 1
        self._check_block(stmt.body)
        self.loop_depth -= 1
        self.pop_scope()

    # ---------- match ----------

    def check_match(self, stmt):
        if not isinstance(stmt.value, (Variable, Attribute, Subscript)):
            # 文档要求变量/简单左值（case 体内通过该变量引用匹配值）。
            # 这里放宽为任意表达式：只影响“体内能否引用匹配值”，不影响匹配本身。
            self.warn(
                "The match expression is not a variable or simple lvalue; the case body cannot "
                "refer to the matched value through the variable", stmt)
        self.check_expr(stmt.value)

        seen_wildcard = False
        self.match_depth += 1
        try:
            for idx, case in enumerate(stmt.cases):
                pattern = case.pattern
                if isinstance(pattern, MatchWildcard):
                    if seen_wildcard:
                        raise CheckError(
                            "'_' can appear only once in a match",
                            line=case.line, col=case.col)
                    seen_wildcard = True
                    if idx != len(stmt.cases) - 1:
                        self.warn(
                            "Cases after '_' are unreachable", pattern)
                elif isinstance(pattern, MatchType):
                    name = pattern.type_name
                    if name not in MATCH_TYPE_NAMES \
                            and name not in self.known_classes \
                            and name not in BUILTIN_TYPES:
                        self.warn(f"match type pattern references unknown type '{name}'",
                                  pattern)
                elif isinstance(pattern, MatchMulti):
                    for v in pattern.values:
                        if isinstance(v, (list, dict, tuple)):
                            raise CheckError(
                                "Multi-value patterns may only contain literals",
                                line=case.line, col=case.col)
                if case.guard is not None:
                    self.check_expr(case.guard)
                self.push_scope()
                self._check_block(case.body)
                self.pop_scope()
        finally:
            self.match_depth -= 1

    # ---------- with ----------
    def check_with(self, stmt):
        for expr, name in stmt.items:
            et = self.check_expr(expr)
            if et in SCALAR_TYPES - {'unknown'}:
                self.warn(
                    f"The with object has type {et}; a TypeError may be raised at runtime",
                    stmt)
            if name:
                self.declare(name, 'any', node=stmt)   # 外层作用域

        self.push_scope()
        try:
            self._check_block(stmt.body)
        finally:
            self.pop_scope()

    # ---------- using ----------

    def check_using(self, stmt):
        et = self.check_expr(stmt.expr)
        if et in SCALAR_TYPES - {'unknown'}:
            self.warn(
                f"The using object has type {et}; a TypeError may be raised at runtime", stmt)
        desc = _expr_desc(stmt.expr)
        if self.using_frames:
            frame = self.using_frames[-1]
            if desc in frame:
                self.warn(f"Duplicate using of the same object '{desc}' in the same block", stmt)
            frame.add(desc)

    # ---------- 表达式检查 ----------

    def check_expr(self, expr):
        if expr is None:
            return 'none'

        if isinstance(expr, IsCheck):
            # x is Type / x is not Type：和 match case <类型> 同一套类型名
            self.check_expr(expr.value)
            name = expr.type_name
            if name != self.type_param and name not in MATCH_TYPE_NAMES \
                    and name not in BUILTIN_TYPES \
                    and name not in BUILTIN_NAMES \
                    and name not in self.known_classes \
                    and name not in self.known_structs:
                self.warn(f"is references unknown type '{name}'", expr)
            return 'bool'

        if isinstance(expr, CodeLiteral):
            try:
                tokens = split_token(expr.source)
                Parser(tokens).parse()
            except (LexerError, ParseError) as e:
                raise CheckError(
                    f"Syntax error in code string: {e}",
                    line=expr.line, col=expr.col)
            return 'code'

        if isinstance(expr, YieldExpr):
            if self.in_function == 0 or self.class_body_depth > 0:
                raise CheckError(
                    "yield can only be used inside a function body (not in a class body or at top level)",
                    line=expr.line, col=expr.col)
            if expr.value is not None:
                self.check_expr(expr.value)
            return 'none'

        if isinstance(expr, ExternalExec):
            return self.check_external_exec(expr)

        if isinstance(expr, Literal):
            return self._infer(expr.value)

        if isinstance(expr, Variable):
            if expr.name == 'FALLTHROUGH':
                raise CheckError(
                    "FALLTHROUGH cannot be used as a value",
                    line=expr.line, col=expr.col)
            info = self.lookup(expr.name)
            if info is not None:
                return info['type']
            if expr.name in self.dll_functions:
                return 'function'
            if expr.name in self.function_signatures:
                return 'function'
            if expr.name in BUILTIN_NAMES:
                return 'function'
            if expr.name in self.known_classes:
                return 'class'
            if expr.name in self.known_structs:
                return expr.name
            if expr.name in ('global', 'last'):
                return 'any'
            if any(self.using_frames):
                # using 引入的成员在编译期不可知，交给运行时
                return 'any'
            self.warn(
                f"Use of undefined variable '{expr.name}' (value is unknown)", expr)
            return 'unknown'

        if isinstance(expr, Binary):
            lt = self.check_expr(expr.left)
            rt = self.check_expr(expr.right)
            if expr.op in ('==', '=', '!=', '<', '>', '<=', '>=',
                           'and', 'or'):
                return 'bool'
            if expr.op in ('+', '-', '*', '/', '//', '%', '**'):
                if lt in NUMERIC_TYPES and rt in NUMERIC_TYPES:
                    if 'double' in (lt, rt):
                        return 'double'
                    if 'float' in (lt, rt):
                        return 'float'
                    if 'i64' in (lt, rt):
                        return 'i64'
                    if 'i32' in (lt, rt):
                        return 'i32'
                    if 'bi' in (lt, rt):
                        return 'bi'
                    return 'int'
                if expr.op == '+' and lt == 'str' and rt == 'str':
                    return 'str'
                if lt == 'list' and rt == 'list' and expr.op == '+':
                    return 'list'
                return 'unknown'
            if expr.op in ('|', '&', '^', '<<', '>>'):
                if lt in NUMERIC_TYPES and rt in NUMERIC_TYPES:
                    if 'i64' in (lt, rt):
                        return 'i64'
                    if 'i32' in (lt, rt):
                        return 'i32'
                    if 'bi' in (lt, rt):
                        return 'bi'
                    return 'int'
                return 'unknown'
            return 'unknown'

        if isinstance(expr, Unary):
            if expr.op in ('!', 'not'):
                self.check_expr(expr.right)
                return 'bool'
            return self.check_expr(expr.right)

        if isinstance(expr, Assign):
            vt = self.check_expr(expr.value)
            if isinstance(expr.value, Literal) and expr.value.value is NULL:
                raise CheckError(
                    "null cannot be used as an rvalue (use none)",
                    line=expr.line, col=expr.col)
            if isinstance(expr.value, Literal) and expr.value.value is UNKNOWN:
                raise CheckError(
                    "unknown cannot be used as an rvalue",
                    line=expr.line, col=expr.col)
            if isinstance(expr.name, Variable):
                name = expr.name.name
                if name == 'FALLTHROUGH':
                    raise CheckError(
                        "FALLTHROUGH cannot be used as a value",
                        line=expr.line, col=expr.col)
                if name in ('global', 'last'):
                    raise CheckError(
                        f"Cannot assign to reserved keyword '{name}'",
                        line=expr.line, col=expr.col)
                info = self.lookup(name)
                if info is None:
                    # 自动推断类型：a <- 7
                    self.declare(name, vt, annotated=False, node=expr)
                else:
                    if info['is_const']:
                        raise CheckError(
                            f"Cannot reassign constant '{name}'",
                            line=expr.line, col=expr.col)
                    if info['annotated'] and vt and not self.compatible(
                            info['type'], vt):
                        raise CheckError(
                            f"TypeError: variable '{name}' is annotated as {info['type']}, "
                            f"but the assigned expression has type {vt}",
                            line=expr.line, col=expr.col)
                    if not info['annotated']:
                        info['type'] = vt
            elif isinstance(expr.name, Attribute):
                self.check_expr(expr.name.obj)
            elif isinstance(expr.name, Subscript):
                self.check_expr(expr.name.obj)
                self.check_expr(expr.name.index)
            return vt

        if isinstance(expr, Call):
            return self._check_call(expr)

        if isinstance(expr, AddressOf):
            self.check_expr(expr.right)
            return 'ptr'

        if isinstance(expr, Attribute):
            obj_type = self.check_expr(expr.obj)
            if obj_type in self.known_structs:
                for f in self.known_structs[obj_type]:
                    if f.name == expr.attr:
                        return f.type_name
                raise CheckError(
                    f"Struct '{obj_type}' has no field '{expr.attr}'",
                    line=expr.line, col=expr.col)
            return None

        if isinstance(expr, IfExpr):
            self.check_expr(expr.condition)
            t1 = self.check_expr(expr.then_expr)
            t2 = self.check_expr(expr.else_expr)
            return t1 if t1 == t2 else (t1 or t2)

        if isinstance(expr, ListExpr):
            for e in expr.elements:
                if isinstance(e, Starred):
                    st = self.check_expr(e.value)
                    if e.double:
                        raise CheckError(
                            "** cannot appear in a list (use *expr)",
                            line=e.line, col=e.col)
                    if st not in ('list', 'tuple', 'unknown', None):
                        raise CheckError(
                            f"list unpacking requires list/tuple, got {st}",
                            line=e.line, col=e.col)
                else:
                    self.check_expr(e)
            return 'list'

        if isinstance(expr, TupleExpr):
            for e in expr.elements:
                if isinstance(e, Starred):
                    st = self.check_expr(e.value)
                    if e.double:
                        raise CheckError(
                            "** cannot appear in a tuple", line=e.line, col=e.col)
                    if st not in ('list', 'tuple', 'unknown', None):
                        raise CheckError(
                            f"tuple unpacking requires list/tuple, got {st}",
                            line=e.line, col=e.col)
                else:
                    self.check_expr(e)
            return 'tuple'

        if isinstance(expr, DictExpr):
            for k, v in expr.items:
                if isinstance(k, Starred):
                    st = self.check_expr(k.value)
                    if st not in ('dict', 'unknown', None):
                        raise CheckError(
                            f"dict unpacking requires dict, got {st}",
                            line=k.line, col=k.col)
                else:
                    self.check_expr(k)
                    self.check_expr(v)
            return 'dict'

        if isinstance(expr, RangeExpr):
            self.check_expr(expr.start)
            self.check_expr(expr.end)
            if expr.step:
                self.check_expr(expr.step)
            return 'list'

        if isinstance(expr, Subscript):
            self.check_expr(expr.obj)
            self.check_expr(expr.index)
            return None

        if isinstance(expr, Starred):
            self.check_expr(expr.value)
            return self.check_expr(expr.value)

        if isinstance(expr, Swap):
            li = self.lookup(expr.left)
            ri = self.lookup(expr.right)
            if li is None:
                raise CheckError(
                    f"Swap operation: variable '{expr.left}' is not declared",
                    line=expr.line, col=expr.col)
            if ri is None:
                raise CheckError(
                    f"Swap operation: variable '{expr.right}' is not declared",
                    line=expr.line, col=expr.col)
            if li['is_const'] or ri['is_const']:
                raise CheckError(
                    "Cannot swap constants", line=expr.line, col=expr.col)
            return None

        return None

    def check_external_exec(self, expr):
        """@@flat_class(code)：校验目标类存在，且实现了 __exec__ 或 __asm__。"""
        name = expr.class_name
        if name not in self.known_classes:
            raise CheckError(
                f"@@ target class '{name}' does not exist (import the corresponding module first)",
                line=expr.line, col=expr.col)
        # __asm__：编译期内联（AOT 后端生成原生函数）；__exec__：旧语义。
        if not self._class_has_method(name, '__asm__') \
                and not self._class_has_method(name, '__exec__'):
            raise CheckError(
                f"@@ target class '{name}' does not implement __exec__ (nor __asm__)",
                line=expr.line, col=expr.col)
        for a in expr.args:
            if isinstance(a, Starred):
                t = self.check_expr(a.value)
                if a.double:
                    if t not in ('dict', 'unknown', None):
                        raise CheckError(
                            f"** unpacking requires dict, got {t}",
                            line=a.line, col=a.col)
                else:
                    if t not in ('list', 'tuple', 'unknown', None):
                        raise CheckError(
                            f"* unpacking requires list/tuple, got {t}",
                            line=a.line, col=a.col)
            else:
                self.check_expr(a)
        for _, v in expr.kwargs:
            self.check_expr(v)
        return 'any'

    def _concrete_sig_strict_match(self, sig, arg_types, kwarg_types,
                                   spread_pos, spread_kw):
        """具体重载是否精确匹配实参类型（用于“具体优先于泛型”）。"""
        if spread_pos or spread_kw:
            return False
        ptypes = sig['param_types']
        pnames = sig['param_names']
        defaults = sig.get('param_defaults') or [False] * len(pnames)
        has_varargs = bool(sig.get('has_varargs'))
        varidx = sig.get('varargs_index')
        if has_varargs and varidx is None:
            varidx = len(pnames)
        supplied = {}
        for i, at in enumerate(arg_types):
            if has_varargs and varidx is not None and i >= varidx:
                vt = sig.get('varargs_type')
                if vt not in (None, 'any') and at != vt:
                    return False
                continue
            if i >= len(pnames):
                return False
            supplied[pnames[i]] = at
        for key, at in kwarg_types.items():
            if key in supplied:
                return False
            if key in pnames:
                supplied[key] = at
            elif sig.get('has_kwargs'):
                kt = sig.get('kwargs_type')
                if kt not in (None, 'any') and at != kt:
                    return False
            else:
                return False
        for i, pname in enumerate(pnames):
            if pname in supplied:
                expected = ptypes[i]
                actual = supplied[pname]
                if expected not in (None, 'any'):
                    if actual in (None, 'unknown', 'any') or actual != expected:
                        return False
            elif not defaults[i]:
                return False
        return True

    def _check_call(self, expr):
        # 实参类型
        spread_pos = False
        spread_kw = False
        pos_arg_types = []
        kwarg_types = {}
        for a in expr.args:
            if isinstance(a, Starred):
                t = self.check_expr(a.value)
                if a.double:
                    spread_kw = True
                    if t not in ('dict', 'unknown', None):
                        raise CheckError(
                            f"** unpacking requires dict, got {t}",
                            line=a.line, col=a.col)
                else:
                    spread_pos = True
                    if t not in ('list', 'tuple', 'unknown', None):
                        raise CheckError(
                            f"* unpacking requires list/tuple, got {t}",
                            line=a.line, col=a.col)
            else:
                pos_arg_types.append(self.check_expr(a))
        for key, v in expr.kwargs:
            kwarg_types[key] = self.check_expr(v)

        if not isinstance(expr.func, Variable):
            self.check_expr(expr.func)
            return None

        fname = expr.func.name
        if fname in self.known_structs:
            if expr.args or expr.kwargs:
                raise CheckError(
                    f"Struct '{fname}' constructor does not accept arguments",
                    line=expr.line, col=expr.col)
            return fname
        if fname == 'sizeof' and len(expr.args) == 1 \
                and isinstance(expr.args[0], Variable) \
                and expr.args[0].name in self.known_structs:
            return 'int'
        if fname in BUILTIN_NAMES:
            # 少量内置函数的简单类型检查
            if fname in ('pow',) and len(expr.args) != 2:
                raise CheckError(
                    "pow(base, exp) requires 2 arguments",
                    line=expr.line, col=expr.col)
            if fname == 'new_buffer' and len(expr.args) != 1:
                raise CheckError(
                    "new_buffer(size) requires 1 argument",
                    line=expr.line, col=expr.col)
            if fname == 'str_from_ptr' and len(expr.args) not in (1, 2):
                raise CheckError(
                    "str_from_ptr(ptr, len = -1) requires 1 or 2 arguments",
                    line=expr.line, col=expr.col)
            if fname == 'sizeof' and len(expr.args) != 1:
                raise CheckError(
                    "sizeof(x) requires 1 argument",
                    line=expr.line, col=expr.col)
            return None

        gtemplates = self.generic_templates.get(fname)
        if gtemplates:
            csigs = self.function_signatures.get(fname)
            concrete_priority = bool(csigs) and any(
                self._concrete_sig_strict_match(
                    sig, pos_arg_types, kwarg_types,
                    spread_pos, spread_kw)
                for sig in csigs)
            if not concrete_priority:
                return self._check_generic_overload_call(
                    expr, fname, gtemplates, pos_arg_types, kwarg_types)

        dll_decl = self.dll_functions.get(fname)
        if dll_decl is not None:
            if expr.kwargs:
                raise CheckError(
                    f"dll_import function '{fname}' does not support keyword arguments",
                    line=expr.line, col=expr.col)
            if spread_pos or spread_kw:
                raise CheckError(
                    f"dll_import function '{fname}' does not support * / ** unpacking",
                    line=expr.line, col=expr.col)
            if len(expr.args) != len(dll_decl.params):
                raise CheckError(
                    f"dll_import function '{fname}' expects "
                    f"{len(dll_decl.params)} arguments, "
                    f"but got {len(expr.args)}",
                    line=expr.line, col=expr.col)
            for i, (arg, p) in enumerate(zip(expr.args, dll_decl.params)):
                actual = self.check_expr(arg)
                expected = p.get('type')
                if expected in self.known_structs:
                    if actual not in ('dict', 'unknown', None):
                        raise CheckError(
                            f"dll_import function '{fname}' parameter '{p['name']}' "
                            f"requires a struct dict ({expected})",
                            line=expr.line, col=expr.col)
                elif expected not in ('cstr', 'ptr') and actual:
                    # dll_import 的 str/wstr 参数在运行时会从 VAL_STR（UTF-8）
                    # 转成 UTF-16，所以 str/cstr 实参传给 wstr 是安全的。
                    if (expected in ('str', 'wstr')
                            and actual in ('str', 'cstr')):
                        continue
                    if not self.compatible(expected, actual):
                        self.warn(
                            f"dll_import function '{fname}' parameter '{p['name']}': "
                            f"expected {expected}, got {actual}", expr)
            return dll_decl.return_type

        sigs = self.function_signatures.get(fname)
        if sigs is None:
            self.check_expr(expr.func)
            return None

        pos_supplied = sum(1 for a in expr.args
                           if not (isinstance(a, Starred) and a.double))
        kw_supplied = len(expr.kwargs)
        kw_names = {k for k, _ in expr.kwargs}
        supplied = pos_supplied + kw_supplied

        def positional_types(sig):
            if sig.get('has_varargs'):
                idx = sig.get('varargs_index')
                if idx is None:
                    idx = len(sig['param_types'])
                return (sig['param_types'][:idx]
                        + [sig.get('varargs_type') or 'any'])
            return list(sig['param_types'])

        def arity(sig):
            if sig.get('has_varargs'):
                idx = sig.get('varargs_index')
                if idx is None:
                    idx = len(sig['param_types'])
                defaults = sig.get('param_defaults') or []
                required = sum(1 for d in defaults[:idx] if not d)
                return required, None
            defaults = sig.get('param_defaults') or []
            required = sum(1 for d in defaults if not d)
            return required, len(sig['param_types'])

        def can_call(sig):
            if spread_pos or spread_kw:
                return True
            pnames = sig['param_names']
            ptypes = sig['param_types']
            defaults = sig.get('param_defaults') or []
            varidx = sig.get('varargs_index')
            if sig.get('has_varargs'):
                # 多余位置参数会被 *args 收集，不设上限
                maxpos = 1 << 30
            else:
                maxpos = len(ptypes)
            if pos_supplied > maxpos:
                return False
            if not sig.get('has_kwargs'):
                for name in kw_names:
                    if name not in pnames:
                        return False
            # 每个必填参数都必须由位置参数或关键字参数提供
            for i, name in enumerate(pnames):
                if sig.get('has_varargs') and varidx is not None \
                        and i >= varidx:
                    # *args 之后的参数是关键字参数，不能被位置参数填充
                    if name in kw_names:
                        continue
                    if i < len(defaults) and defaults[i]:
                        continue
                    return False
                if i < pos_supplied:
                    continue
                if name in kw_names:
                    continue
                if i < len(defaults) and defaults[i]:
                    continue
                return False
            return True

        candidates = [sig for sig in sigs if can_call(sig)]
        if not candidates:
            sig = sigs[0]
            required, maximum = arity(sig)
            max_text = '∞' if maximum is None else str(maximum)
            raise CheckError(
                f"Call to '{fname}' has a mismatched argument count: expected {required}..{max_text}"
                f", but got {supplied}",
                line=expr.line, col=expr.col)

        sig = candidates[0]
        pnames = sig['param_names']
        # 重载：优先挑参数类型都兼容的签名
        arg_types = []
        for a in expr.args:
            if isinstance(a, Starred):
                if a.double:
                    continue
                arg_types.append('any')
            else:
                arg_types.append(self.check_expr(a))
        kwarg_types = {}
        for key, val_node in expr.kwargs:
            kwarg_types[key] = self.check_expr(val_node)

        def matches(candidate):
            ptypes_c = positional_types(candidate)
            if not candidate.get('has_varargs') \
                    and not spread_pos \
                    and len(arg_types) > len(ptypes_c):
                return False
            for i, at in enumerate(arg_types):
                if i < len(ptypes_c) and ptypes_c[i] \
                        and not self.compatible(ptypes_c[i], at):
                    return False
            if not candidate.get('has_kwargs'):
                for key, vt in kwarg_types.items():
                    if key not in candidate['param_names']:
                        return False
                    idx = candidate['param_names'].index(key)
                    if idx < len(ptypes_c) and ptypes_c[idx] \
                            and not self.compatible(ptypes_c[idx], vt):
                        return False
            return True

        for candidate in candidates:
            if matches(candidate):
                sig = candidate
                break
        else:
            if arg_types:
                self.warn(
                    f"Call to '{fname}' has no fully matching overload; "
                    f"checking against the first signature", expr)
            sig = candidates[0]

        ptypes = sig['param_types']
        pnames = sig['param_names']
        pos_types = positional_types(sig)
        for i, a in enumerate(expr.args):
            if isinstance(a, Starred):
                continue
            if i < len(pos_types) and pos_types[i]:
                at = arg_types[i]
                if not self.compatible(pos_types[i], at):
                    self.warn(
                        f"Call to '{fname}', argument {i+1}: expected "
                        f"{pos_types[i]}, got {at}", expr)
        if not sig.get('has_kwargs'):
            for key, val_node in expr.kwargs:
                if key not in pnames:
                    raise CheckError(
                        f"Unknown keyword argument in call to '{fname}': '{key}'",
                        line=expr.line, col=expr.col)
                idx = pnames.index(key)
                if ptypes[idx]:
                    vt = kwarg_types.get(key, self.check_expr(val_node))
                    if not self.compatible(ptypes[idx], vt):
                        self.warn(
                            f"Call to '{fname}', keyword argument '{key}': expected "
                            f"{ptypes[idx]}, got {vt}", expr)
        return sig['return_type']

    @staticmethod
    def _infer(value):
        if isinstance(value, bool):
            return 'bool'
        if isinstance(value, I32):
            return 'i32'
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
        if isinstance(value, list):
            return 'list'
        if isinstance(value, dict):
            return 'dict'
        if isinstance(value, tuple):
            return 'tuple'
        if value is None:
            return 'none'
        if value is NULL:
            return 'null'
        if value is UNKNOWN:
            return 'unknown'
        return None


def _expr_desc(expr):
    """给 using 表达式一个稳定的文本描述，用于重复 using 警告。"""
    if isinstance(expr, Variable):
        return expr.name
    if isinstance(expr, Attribute):
        return f"{_expr_desc(expr.obj)}.{expr.attr}"
    if isinstance(expr, Call):
        return f"{_expr_desc(expr.func)}(...)"
    return type(expr).__name__
