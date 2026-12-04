"""
Copyright (c) 2019 ETH Zurich
This Source Code Form is subject to the terms of the Mozilla Public
License, v. 2.0. If a copy of the MPL was not distributed with this
file, You can obtain one at http://mozilla.org/MPL/2.0/.
"""

import ast
from collections import OrderedDict
from typing import List, Set, Tuple

from nagini_translation.lib.constants import (
    ARBITRARY_BOOL_FUNC,
    ASSERTING_FUNC,
    ASSUMING_FUNC,
    CHECK_DEFINED_FUNC,
    ERROR_NAME,
    FUNCTION_DOMAIN_NAME,
    GET_ARG_FUNC,
    GET_METHOD_FUNC,
    GET_OLD_FUNC,
    GLOBAL_VAR_FIELD,
    IS_DEFINED_FUNC,
    JOINABLE_FUNC,
    MAY_SET_PRED,
    METHOD_ID_DOMAIN,
    NAME_DOMAIN,
    PRIMITIVE_INT_TYPE,
    PRIMITIVES,
    PRIMITIVE_PREFIX,
    RESULT_NAME,
    THREAD_DOMAIN,
    THREAD_POST_PRED,
    THREAD_START_PRED,
    TYPE_TYPE,
    EQUALITY_STATE_PRED,
    STATELESS_FUNC,
)
from nagini_translation.lib.jvmaccess import getobject
from nagini_translation.lib.program_nodes import (
    MethodType,
    PythonClass,
    PythonField,
    PythonMethod,
    PythonModule,
    PythonNode,
    PythonVar,
    TypeVar,
)
from nagini_translation.lib.typedefs import (
    Domain,
    DomainAxiom,
    DomainFunc,
    DomainType,
    Expr,
    Field,
    Function,
    Info,
    Method,
    Position,
    Predicate,
    Program,
    Stmt,
    Var,
    VarDecl,
)
from nagini_translation.lib.util import (
    InvalidProgramException,
    isNameConstant,
    isStr
)
from nagini_translation.sif.lib.viper_ast_extended import ViperASTExtended
from nagini_translation.translators.abstract import Context
from nagini_translation.translators.common import CommonTranslator


class ProgramTranslator(CommonTranslator):
    def __init__(self, config: 'TranslatorConfig', jvm: 'JVM', source_file: str,
                 type_info: 'TypeInfo', viper_ast: 'ViperAST') -> None:
        super().__init__(config, jvm, source_file, type_info, viper_ast)

    def translate_field(self, field: PythonField,
                        ctx: Context) -> 'silver.ast.Field':
        return self.viper.Field(field.sil_name,
                                self.translate_type(field.type, ctx),
                                self.to_position(field.node, ctx),
                                self.no_info(ctx))

    def _translate_fields(self, cls: PythonClass, all_names,
                          ctx: Context) -> Tuple[List['silver.ast.Field'],
                                                 List['silver.ast.Function'],
                                                 List['silver.ast.Method']]:
        """
        Translates fields and properties to Viper. Normal fields get translated to
        Viper fields, properties to functions and property setters to methods.
        """
        fields = []
        functions = []
        methods = []
        # Translate actual fields first, since they have no dependencies
        for field in cls.fields.values():
            if isinstance(field, PythonField) and field.inherited is None:
                sil_field = self.translate_field(field, ctx)
                field.sil_field = sil_field
                fields.append(sil_field)
        # Translate properties
        for field in cls.fields.values():
            if isinstance(field, PythonMethod):
                # This is a property
                if cls.module is not cls.module.global_module:
                    all_names.append(field.sil_name)
                if field.overrides:
                    raise InvalidProgramException(field.node, 'invalid.override')
                getter = self.translate_function(field, ctx)
                functions.append(getter)
                if field.setter:
                    setter = self.translate_method(field.setter, ctx)
                    if cls.module is not cls.module.global_module:
                        all_names.append(field.setter.sil_name)
                    methods.append(setter)

        return fields, functions, methods

    def create_static_field_function(self, root: PythonVar,
                                     classes: List[PythonClass],
                                     ctx: Context) -> 'silver.ast.Function':
        """
        Creates a function which represents a static field. The function takes
        a parameter which represents the class on which it is called, and has
        postconditions defining its return value based on this parameter.

        'root' must be the version of the field in the class that is highest in
        the inheritance hierarchy. 'classes' must be a list of classes that
        inherit or redefine it.
        """
        current_module = ctx.module
        type = self.translate_type(root.type, ctx)
        position = self.to_position(root.node, ctx)
        info = self.no_info(ctx)
        posts = []
        result = self.viper.Result(type, position, info)
        type_type = self.type_factory.type_type()
        type_decl = self.viper.LocalVarDecl('receiver', type_type, position,
                                            info)
        type_ref = self.viper.LocalVar('receiver', type_type, position, info)
        if root.type.name not in PRIMITIVES:
            posts.append(self.type_check(result, root.type, position, ctx))
        # Iterate through all classes that 'inherit' or redefine this field
        for cls in classes:
            # Get their version (might be redefined or inherited).
            field = cls.get_static_field(root.name)
            ctx.current_class = field.cls
            ctx.module = field.cls.module
            # Compute the field value
            if cls.enum:
                stmt, value = self.translate_expr(field.value, ctx, self.viper.Int)
                value = self.viper.FuncApp(cls.name + '__box__', [value], position, info, self.viper.Ref)
            else:
                stmt, value = self.translate_expr(field.value, ctx)
            if stmt:
                raise InvalidProgramException('purity.violated', field.node)
            field_position = self.to_position(field.node, ctx)
            # Create a postcondition of the form
            # receiver == cls ==> result == value
            has_value = self.viper.EqCmp(result, value, field_position, info)
            type_literal = self.type_factory.translate_type_literal(
                field.cls, field_position, ctx)
            exact_type = self.viper.EqCmp(type_ref, type_literal, position,
                                          info)
            posts.append(self.viper.Implies(exact_type, has_value,
                                            field_position, info))
        ctx.module = current_module
        # Create a single function that represents all
        return self.viper.Function(root.sil_name, [type_decl], type, [], posts,
                                   None, position, info)

    def create_global_var_function(self, var: PythonVar,
                                   ctx: Context) -> 'silver.ast.Function':
        """
        Creates a Viper function representing the given global variable.
        """
        type = self.translate_type(var.type, ctx)
        position = self.to_position(var.node, ctx)
        posts = []
        result = self.viper.Result(type, position, self.no_info(ctx))
        if var.is_final:
            if var.type.name not in PRIMITIVES:
                posts.append(self.type_check(result, var.type, position, ctx))
            if hasattr(var, 'value'):
                body = None
                try:
                    stmt, value = self.translate_expr(var.value, ctx)
                    if not stmt:
                        if not self.viper.is_heap_dependent(value):
                            body = value
                            posts.append(self.viper.EqCmp(result, value, position,
                                                          self.no_info(ctx)))
                except AttributeError as e:
                    # The translation (probably) tried to access ctx.current_function
                    pass
            else:
                body = None
        else:
            body = None
        posts.append(self.viper.DecreasesWildcard(None, position, self.no_info(ctx)))
        return self.viper.Function(var.sil_name, [], type, [], posts, body,
                                   self.to_position(var.node, ctx),
                                   self.no_info(ctx))

    def _create_inherit_check_postamble(self, stmts: List[Stmt], end_lbl: 'silver.ast.Label',
                                        ctx: Context) -> None:
        goto_end = self.viper.Goto(end_lbl.name(), self.no_position(ctx),
                                   self.no_info(ctx))
        stmts.append(goto_end)
        stmts += self.add_handlers_for_inlines(ctx)

        stmts.append(end_lbl)

    def create_inherit_check(self, method: PythonMethod, cls: PythonClass,
                             ctx: Context) -> (str, 'silver.ast.Callable'):
        """
        Creates a Viper function/method with the contract of the overridden
        function which calls the overriding function, to check behavioural
        subtyping.
        """
        old_function = ctx.current_function
        ctx.current_function = method
        pos = self.viper.to_position(cls.node, ctx.position, py_node=method)
        ctx.position.append(('inheritance', pos))
        self.info = self.viper.SimpleInfo(['behavioural.subtyping'])

        args = []
        params = []

        for arg_name, arg in method.args.items():
            args.append(arg)
            params.append(arg.decl)

        self.bind_type_vars(method, ctx)

        results = []
        locals_before = set(method.locals.values())
        if method.type:
            results.append(method.result.decl)

        error_var = PythonVar(ERROR_NAME, None,
                              ctx.module.global_module.classes['Exception'])
        error_var.process(ERROR_NAME, self.translator)
        optional_error_var = error_var if method.declared_exceptions else None

        if method.declared_exceptions:
            results.append(error_var.decl)

        mname = ctx.module.get_fresh_name(cls.name + '_' + method.name +
                                          '_inherit_check')
        pres, posts = self.extract_contract(method, ERROR_NAME,
                                            False, ctx)
        if method.method_type == MethodType.normal:
            not_null = self.viper.NeCmp(next(iter(method.args.values())).ref(),
                                        self.viper.NullLit(self.no_position(ctx),
                                                           self.no_info(ctx)),
                                        self.no_position(ctx), self.no_info(ctx))
            new_type = self.type_factory.type_check(
                next(iter(method.args.values())).ref(), cls, pos, ctx,
                concrete=True)
            pres = [not_null, new_type] + pres

        stmts, end_lbl = self.inline_method(method, args, method.result,
                                            optional_error_var, ctx)

        self._create_inherit_check_postamble(stmts, end_lbl, ctx)

        locals_after = set(method.locals.values())
        locals_diff = locals_after.symmetric_difference(locals_before)
        locals = [var.decl for var in locals_diff]
        result = self.create_method_node(
            ctx, mname, params, results, pres, posts, locals, stmts,
            self.no_position(ctx), self.no_info(ctx),
            method=method, overriding_check=True)

        ctx.current_function = old_function

        ctx.position.pop()
        self.info = None
        return mname, result

    def create_override_check(self, method: PythonMethod,
                              ctx: Context) -> (str, 'silver.ast.Callable'):
        """
        Creates a Viper function/method with the contract of the overridden
        function which calls the overriding function, to check behavioural
        subtyping.
        """
        assert not method.pure
        old_function = ctx.current_function
        ctx.current_function = method.overrides
        pos = self.viper.to_position(method.node, ctx.position, py_node=method)
        ctx.position.append(('override', pos))
        self.info = self.viper.SimpleInfo(['behavioural.subtyping'])
        self._check_override_validity(method, ctx)

        params = []
        args = []

        for arg in method.overrides.args:
            params.append(method.overrides.args[arg].decl)
            args.append(method.overrides.args[arg].ref())

        if method.overrides.var_arg:
            params.append(method.overrides.var_arg.decl)
            args.append(method.overrides.var_arg.ref())
        if method.overrides.kw_arg:
            params.append(method.overrides.kw_arg.decl)
            args.append(method.overrides.kw_arg.ref())

        self.bind_type_vars(method.overrides, ctx)

        mname = ctx.module.get_fresh_name(method.sil_name + '_override_check')
        pres, posts = self.extract_contract(method.overrides, '_err',
                                            False, ctx)
        self_arg = None
        has_subtype = None
        if method.cls and method.method_type == MethodType.normal:
            self_arg = method.overrides.args[next(iter(method.overrides.args))]
            not_null = self.viper.NeCmp(next(iter(method.overrides.args.values())).ref(),
                                        self.viper.NullLit(
                                            self.no_position(ctx),
                                            self.no_info(ctx)),
                                        self.no_position(ctx),
                                        self.no_info(ctx))
            pres = [not_null] + pres
            has_subtype = self.var_type_check(self_arg.sil_name, method.cls,
                                              pos,
                                              ctx, inhale_exhale=False)
        elif method.method_type == MethodType.class_method:
            cls_arg = next(iter(method.overrides.args.values())).ref()
            type_type = ctx.module.global_module.classes[TYPE_TYPE]
            has_type_type = self.type_factory.type_check(cls_arg, type_type,
                                                         pos, ctx)
            type_has_type = self.type_factory.subtype_check(self.to_pytype(cls_arg, ctx), method.cls,
                                                            pos, ctx)
            has_subtype = self.viper.And(has_type_type, type_has_type, pos, self.no_info(ctx))
        if method.name == '__init__':
            fields = method.cls.all_fields
            pres.extend([self.get_may_set_predicate(self_arg.ref(), f, ctx)
                         for f in fields])

        called_name = method.sil_name
        ctx.position.pop()
        results, targets, body = self._create_override_check_body_impure(
            method, has_subtype, called_name, args, ctx)
        result = self.create_method_node(
            ctx, mname, params, results, pres, posts, [], body,
            self.no_position(ctx), self.no_info(ctx),
            method=method.overrides, overriding_check=True)

        ctx.current_function = old_function
        self.info = None
        return mname, result

    def create_pure_override_check(self, method: PythonMethod, sil_progs: Program,
                                   ctx: Context) -> 'silver.ast.Function':
        """
        Creates a Viper function with the contract of the overridden pure function
        whose body calls the overriding function, to check behavioural subtyping.
        If the overridden function is a builtin function, its contract is taken
        from the resources (together with the state preconditions of its extended
        version).
        """
        overridden = method.overrides
        if len(method.args) != len(overridden.args):
            raise InvalidProgramException(method.node, 'invalid.override')
        old_function = ctx.current_function
        old_class = ctx.current_class
        old_module = ctx.module
        pos = self.viper.to_position(method.node, ctx.position, py_node=method)
        ctx.position.append(('override', pos))
        self.info = self.viper.SimpleInfo(['behavioural.subtyping'])
        try:
            info = self.no_info(ctx)
            if overridden.interface:
                base = sil_progs.findFunction(overridden.sil_name)
                formal_args = self.viper.to_list(base.formalArgs())
                args = [arg.localVar() for arg in formal_args]
                pres = self.viper.to_list(base.pres())
                self.config.method_translator._add_state_pres(pres, args, pos, ctx)
                # Report violations of the builtin postconditions at the override.
                posts = [self.viper.And(self.viper.TrueLit(pos, info), post, pos, info)
                         for post in self.viper.to_list(base.posts())]
                result_type = base.typ()
            else:
                # Check that arg names match and default args are equal
                default_checks = []
                for (name1, arg1), (name2, arg2) in zip(method.args.items(),
                                                        overridden.args.items()):
                    if name1 != name2:
                        raise InvalidProgramException(arg1.node, 'invalid.override')
                    if arg1.default or arg2.default:
                        if not (arg1.default and arg2.default):
                            raise InvalidProgramException(arg1.node, 'invalid.override')
                        error_string = ('"default value matches overridden method '
                                        'for argument {0}"').format(name1)
                        check_pos = self.to_position(arg1.node, ctx, error_string)
                        default_checks.append(self.viper.EqCmp(arg1.default_expr, arg2.default_expr,
                                                               check_pos, info))
                ctx.current_class = overridden.cls
                ctx.module = overridden.module
                old_contract_only = overridden.contract_only
                overridden.contract_only = True
                try:
                    translated = self.translate_function(overridden, ctx)
                finally:
                    overridden.contract_only = old_contract_only
                formal_args = self.viper.to_list(translated.formalArgs())
                args = [arg.localVar() for arg in formal_args]
                pres = self.viper.to_list(translated.pres())
                posts = self.viper.to_list(translated.posts()) + default_checks
                result_type = translated.typ()
            self_var = args[0]
            has_subtype = self.type_check(self_var, method.cls, pos, ctx, inhale_exhale=False)
            pres = [has_subtype] + pres
            if overridden.interface:
                # (The translated contract of user-defined functions already contains this.)
                pres = [self.viper.NeCmp(self_var, self.viper.NullLit(pos, info), pos, info)] + pres
            overridden_node = overridden.node if overridden.node else method.node
            # Errors are reported at the override, via the overridden function (as for
            # impure methods); the override itself need not appear among the vias.
            outer_positions = ctx.position
            ctx.position = [('overridden method',
                             self.viper.to_position(overridden_node, [], py_node=method))]
            try:
                call = self.viper.FuncApp(method.sil_name, args, self.to_position(method.node, ctx),
                                          info, self.translate_type(method.type, ctx))
            finally:
                ctx.position = outer_positions
            body = self.config.method_translator._convert_to(call, result_type, ctx)
            name = ctx.module.get_fresh_name(method.sil_name + '_override_check')
            return self.viper.Function(name, formal_args, result_type, pres, posts, body, pos, info)
        finally:
            ctx.position.pop()
            self.info = None
            ctx.current_function = old_function
            ctx.current_class = old_class
            ctx.module = old_module

    def _create_override_check_body_impure(self, method: PythonMethod,
            has_subtype: Expr, calledname: str,
            args: List[Expr], ctx: Context) -> Tuple[List['ast.LocalVarDecl'],
                                                     List['ast.LocalVar'],
                                                     List[Stmt]]:
        results = []
        targets = []
        if method.type:
            type = self.translate_type(method.type, ctx)
            result_var_decl = self.viper.LocalVarDecl(RESULT_NAME, type,
                self.to_position(method.node, ctx), self.no_info(ctx))
            result_var_ref = self.viper.LocalVar(RESULT_NAME, type,
                self.to_position(method.node, ctx), self.no_info(ctx))
            results.append(result_var_decl)
            targets.append(result_var_ref)
        error_var_decl = self.viper.LocalVarDecl(ERROR_NAME, self.viper.Ref,
                                                 self.no_position(ctx),
                                                 self.no_info(ctx))
        error_var_ref = self.viper.LocalVar(ERROR_NAME, self.viper.Ref,
                                            self.no_position(ctx),
                                            self.no_info(ctx))
        if method.overrides.declared_exceptions:
            results.append(error_var_decl)
        if method.declared_exceptions:
            targets.append(error_var_ref)

        # Check that arg names match and default args are equal
        default_checks = []
        for (name1, arg1), (name2, arg2) in zip(method.args.items(),
                                                method.overrides.args.items()):
            error_string = ('"default value matches overridden method '
                            'for argument {0}"').format(name1)
            assert_pos = self.to_position(arg1.node, ctx, error_string)
            if name1 != name2:
                raise InvalidProgramException(arg1.node, 'invalid.override')
            if arg1.default or arg2.default:
                if not (arg1.default and arg2.default):
                    raise InvalidProgramException(arg1.node, 'invalid.override')
                val1 = arg1.default_expr
                val2 = arg2.default_expr
                eq = self.viper.EqCmp(val1, val2, assert_pos,
                                      self.no_info(ctx))
                assertion = self.viper.Assert(eq, assert_pos,
                                              self.no_info(ctx))
                default_checks.append(assertion)
        ctx.position.append(('overridden method',
                             self.viper.to_position(method.overrides.node,
                                                    ctx.position, py_node=method)))
        call = self.create_method_call_node(
            ctx, calledname, args, targets,
            self.to_position(method.node, ctx), self.no_info(ctx),
            target_method=method)
        ctx.position.pop()
        if has_subtype:
            subtype_assume = self.viper.Inhale(has_subtype,
                                               self.no_position(ctx),
                                               self.no_info(ctx))
            body = default_checks + [subtype_assume] + call
        else:
            body = default_checks + call
        return results, targets, body

    def _check_override_validity(self, method: PythonMethod,
                                 ctx: Context) -> None:
        """
        Checks if the given method overrides its equivalent in a superclass
        in a valid way, otherwise raises an InvalidProgramException.
        """
        if len(method.args) != len(method.overrides.args):
            raise InvalidProgramException(method.node, 'invalid.override')
        for exc_class in method.declared_exceptions:
            allowed = False
            for superexc in method.overrides.declared_exceptions:
                if exc_class.issubtype(superexc):
                    allowed = True
                    break
            if not allowed:
                raise InvalidProgramException(method.node, 'invalid.override')
                # TODO check if exceptional postconditions imply super postconds
        if method.pure:
            if not method.overrides.pure:
                raise InvalidProgramException(method.node, 'invalid.override')
        else:
            if method.overrides.pure:
                raise InvalidProgramException(method.node, 'invalid.override')

    def translate_default_args(self, method: PythonMethod,
                               ctx: Context) -> None:
        definition_deps = method.definition_deps
        if method.cls:
            definition_deps = method.cls.definition_deps
        for arg in method.args.values():
            if (arg.node and arg.node.annotation and
                    not (isStr(arg.node.annotation) or isNameConstant(arg.node.annotation))):
                type = self.get_target(arg.node.annotation, ctx)
                if type and not type.python_class.interface and not type.contains_type_var():
                    definition_deps.add((arg.node.annotation, type.python_class,
                                         method.module))
            if arg.default and not arg.default_factory:
                stmt, expr = self.translate_expr(arg.default, ctx)
                if not stmt and expr:
                    arg.default_expr = expr
        if (method.node and method.node.returns and
                not (isStr(method.node.returns) or isNameConstant(method.node.returns))):
            type = self.get_target(method.node.returns, ctx)
            if type and not type.python_class.interface and not type.contains_type_var():
                definition_deps.add((method.node.returns, type.python_class,
                                     method.module))


    def _create_predefined_fields(self,
                                  ctx: Context) -> List[Field]:
        """
        Creates and returns fields needed for encoding various language
        features, e.g. collections, measures and iterators.
        """
        fields = []
        fields.append(self.viper.Field(GLOBAL_VAR_FIELD, self.viper.Ref,
                                       self.no_position(ctx),
                                       self.no_info(ctx)))
        fields.append(self.viper.Field('__container', self.viper.Ref,
                                       self.no_position(ctx),
                                       self.no_info(ctx)))
        fields.append(self.viper.Field('__iter_index', self.viper.Int,
                                       self.no_position(ctx),
                                       self.no_info(ctx)))
        fields.append(self.viper.Field('__previous', self.viper.SeqType(self.viper.Ref),
                                       self.no_position(ctx),
                                       self.no_info(ctx)))
        fields.append(self.viper.Field('list_acc',
                                       self.viper.SeqType(self.viper.Ref),
                                       self.no_position(ctx),
                                       self.no_info(ctx)))
        fields.append(self.viper.Field('set_acc',
                                       self.viper.SetType(self.viper.Ref),
                                       self.no_position(ctx),
                                       self.no_info(ctx)))
        fields.append(self.viper.Field('dict_acc',
                                       self.viper.MapType(self.viper.Ref, self.viper.Ref),
                                       self.no_position(ctx),
                                       self.no_info(ctx)))
        fields.append(self.viper.Field('bytearray_acc',
                                       self.viper.SeqType(self.viper.Int),
                                       self.no_position(ctx),
                                       self.no_info(ctx)))
        fields.append(self.viper.Field('Measure$acc',
                                       self.viper.SeqType(self.viper.Ref),
                                       self.no_position(ctx),
                                       self.no_info(ctx)))
        return fields

    def _convert_silver_elements(
            self, sil_progs: Program, include_names_domain: bool,
            ctx: Context) -> Tuple[List[Domain],
                                   List[Predicate],
                                   List[Function],
                                   List[Method]]:
        """
        Extracts domains, functions, predicates and methods from the given list
        of Silver programs, applies the necessary conversions (e.g. related to
        obligations) to them, and returns them in separate lists.
        """
        domains = []
        functions = []
        predicates = []
        methods = []

        for method in self.viper.to_list(sil_progs.methods()):
            body = self.viper.from_option(method.body())
            converted_method = self.create_method_node(
                ctx=ctx,
                name=method.name(),
                args=self.viper.to_list(method.formalArgs()),
                returns=self.viper.to_list(method.formalReturns()),
                pres=self.viper.to_list(method.pres()),
                posts=self.viper.to_list(method.posts()),
                locals=[],
                body=body,
                position=method.pos(),
                info=method.info(),
            )
            methods.append(converted_method)

        excluded_domains = ('PyType', NAME_DOMAIN) if not include_names_domain else ('PyType',)
        domains += [
            domain for domain in self.viper.to_list(sil_progs.domains())
            if domain.name() not in excluded_domains]

        functions += [
            function
            for function in self.viper.to_list(sil_progs.functions())]
        # The placeholder for the state predicate family is replaced by the
        # translated family.
        predicates += [pred for pred in self.viper.to_list(sil_progs.predicates())
                       if pred.name() != EQUALITY_STATE_PRED]

        return domains, predicates, functions, methods

    def track_dependencies(self, selected_names: List[str], selected: Set[str],
                           node: PythonNode, ctx: Context, name: str = None) -> None:
        """
        Checks if the given element is among those selected to be verified, and
        adds its Silver name to the list of selected Silver names later used when
        computing which parts of the program to give to Viper.
        """
        actual_name = node.sil_name if name is None else name
        if selected_names is None:
            return
        if (node.name in selected or
                (hasattr(node, 'cls') and node.cls and
                 (node.cls.name + '.' + node.name in selected or node.cls.name in selected))):
            selected_names.append(actual_name)

    def create_stateless_function(self, resource_func: Function,
                                  user_classes: List[PythonClass],
                                  ctx: Context) -> Function:
        """
        Creates the global stateless function, which dispatches on the dynamic type
        of its argument: For an instance of a user class that (directly or by
        inheritance) defines stateless, it is the result of that definition;
        otherwise, it is the definition for builtin types from the resources.
        Since stateless does not depend on the heap, this definition can be given
        globally, so that the verifier always knows the most precise definition
        for the available type information, unlike for other overridden functions.
        Classes are ordered such that subclasses come before their superclasses,
        so the first matching case is the most specific definition.
        """
        pos = self.no_position(ctx)
        info = self.no_info(ctx)
        arg_decl = self.viper.to_list(resource_func.formalArgs())[0]
        arg = arg_decl.localVar()
        body = self.viper.from_option(resource_func.body())

        def depth(cls: PythonClass) -> int:
            result = 0
            while cls.superclass:
                cls = cls.superclass
                result += 1
            return result

        defining = [cls for cls in user_classes if STATELESS_FUNC in cls.functions]
        # Deepest classes are checked first, i.e., end up outermost.
        for cls in sorted(defining, key=depth):
            func = cls.functions[STATELESS_FUNC]
            guard = self.viper.And(
                self.viper.NeCmp(arg, self.viper.NullLit(pos, info), pos, info),
                self.type_factory.type_check(arg, cls, pos, ctx), pos, info)
            func_type = self.translate_type(func.type, ctx)
            call = self.viper.FuncApp(func.sil_name, [arg], pos, info, func_type)
            # Compare to True instead of unboxing, since the definition may be
            # (mutually) recursive with this function, and unboxing would then need
            # the postcondition of the definition.
            true_box = self.viper.FuncApp('__prim__bool___box__',
                                          [self.viper.TrueLit(pos, info)], pos, info,
                                          self.viper.Ref)
            call = self.viper.EqCmp(call, true_box, pos, info)
            body = self.viper.CondExp(guard, call, body, pos, info)
        return self.viper.Function(STATELESS_FUNC, [arg_decl], self.viper.Bool,
                                   self.viper.to_list(resource_func.pres()),
                                   self.viper.to_list(resource_func.posts()), body,
                                   resource_func.pos(), resource_func.info())

    def create_functions_domain(self, constants: List, ctx: Context):
        return self.viper.Domain(FUNCTION_DOMAIN_NAME, constants, [], [],
                                 self.no_position(ctx), self.no_info(ctx))

    def translate_function_constant(self, func: PythonMethod, ctx: Context):
        func_type = self.viper.function_domain_type()
        return self.viper.DomainFunc(func.func_constant, [], func_type, True,
                                     self.to_position(func.node, ctx), self.no_info(ctx),
                                     FUNCTION_DOMAIN_NAME)

    def create_joinable_function(self, ctx: Context) -> Function:
        thread_arg_decl = self.viper.LocalVarDecl('t', self.viper.Ref,
                                                  self.no_position(ctx),
                                                  self.no_info(ctx))
        return self.viper.Function(JOINABLE_FUNC, [thread_arg_decl], self.viper.Bool,
                                   [], [], None, self.no_position(ctx), self.no_info(ctx))

    def create_thread_predicates(self, ctx: Context) -> Function:
        thread_arg_decl = self.viper.LocalVarDecl('t', self.viper.Ref,
                                                  self.no_position(ctx),
                                                  self.no_info(ctx))
        post_pred =  self.viper.Predicate(THREAD_POST_PRED, [thread_arg_decl], None,
                                          self.no_position(ctx), self.no_info(ctx))
        start_pred = self.viper.Predicate(THREAD_START_PRED, [thread_arg_decl], None,
                                          self.no_position(ctx), self.no_info(ctx))
        return [start_pred, post_pred]

    def create_method_id_domain(self, constants: List['silver.ast.DomainFunc'],
                                ctx: Context) -> 'silver.ast.Domain':
        return self.viper.Domain(METHOD_ID_DOMAIN, constants, [], [],
                                 self.no_position(ctx), self.no_info(ctx))

    def translate_method_id_to_constant(self, method, ctx) -> 'silver.ast.DomainFunc':
        func_type = self.viper.DomainType(METHOD_ID_DOMAIN, {}, [])
        return self.viper.DomainFunc(method.threading_id,[],func_type, True,
                                     self.to_position(method.node,ctx), self.no_info(ctx),
                                     METHOD_ID_DOMAIN)

    def create_thread_domain(self, ctx: Context) -> 'silver.ast.Domain':
        pos, info = self.no_position(ctx), self.no_info(ctx)
        method_id_type = self.viper.DomainType(METHOD_ID_DOMAIN, {}, [])
        thread_param = self.viper.LocalVarDecl('t', self.viper.Ref, pos, info)
        index_param = self.viper.LocalVarDecl('i', self.viper.Int, pos, info)
        get_method = self.viper.DomainFunc(GET_METHOD_FUNC, [thread_param],
                                           method_id_type, False, pos, info,
                                           THREAD_DOMAIN)
        get_arg = self.viper.DomainFunc(GET_ARG_FUNC, [thread_param, index_param],
                                        self.viper.Ref, False, pos, info, THREAD_DOMAIN)
        get_old = self.viper.DomainFunc(GET_OLD_FUNC, [thread_param, index_param],
                                       self.viper.Ref, False, pos, info, THREAD_DOMAIN)
        domain = self.viper.Domain(THREAD_DOMAIN, [get_method, get_arg, get_old], [], [],
                                   pos, info)
        if isinstance(self.viper, ViperASTExtended):
            getobject(self.jvm.java, self.viper.ast_extensions, 'SIFExtendedTransformer').addDomainFuncToDuplicate(
                self.viper.to_seq([get_method, get_arg, get_old]))
        return domain

    def create_definedness_functions(self, ctx: Context) -> List['silver.ast.Function']:
        pos = self.no_position(ctx)
        info = self.no_info(ctx)
        id_param_decl = self.viper.LocalVarDecl('id', self.viper.Int, pos, info)
        id_param = self.viper.LocalVar('id', self.viper.Int, pos, info)
        func_terminates = self.viper.DecreasesWildcard(None, pos, self.no_info(ctx))
        is_defined_func = self.viper.Function(IS_DEFINED_FUNC, [id_param_decl],
                                              self.viper.Bool, [], [func_terminates],
                                              None, pos, info)
        var_param_decl = self.viper.LocalVarDecl('val', self.viper.Ref, pos, info)
        var_param = self.viper.LocalVar('val', self.viper.Ref, pos, info)
        is_defined_pre = self.viper.FuncApp(IS_DEFINED_FUNC, [id_param], pos, info,
                                            self.viper.Bool, [id_param_decl])
        check_defined_func = self.viper.Function(CHECK_DEFINED_FUNC,
                                                 [var_param_decl, id_param_decl],
                                                 self.viper.Ref, [is_defined_pre],
                                                 [func_terminates],
                                                 var_param, pos, info)
        return [is_defined_func, check_defined_func]

    def create_asserting_function(self, ctx: Context) -> List['silver.ast.Function']:
        pos = self.no_position(ctx)
        info = self.no_info(ctx)
        var_param_decl = self.viper.LocalVarDecl('val', self.viper.Ref, pos, info)
        var_param = self.viper.LocalVar('val', self.viper.Ref, pos, info)
        assertion_param_decl = self.viper.LocalVarDecl('ass', self.viper.Bool, pos, info)
        assertion_param = self.viper.LocalVar('ass', self.viper.Bool, pos, info)
        asserting_terminates = self.viper.DecreasesWildcard(None, pos, self.no_info(ctx))
        asserting_func = self.viper.Function(ASSERTING_FUNC,
                                             [var_param_decl, assertion_param_decl],
                                             self.viper.Ref, [assertion_param],
                                             [asserting_terminates],
                                             var_param, pos, info)
        return [asserting_func]

    def create_assuming_function(self, ctx: Context) -> List['silver.ast.Function']:
        pos = self.no_position(ctx)
        info = self.no_info(ctx)
        r_param_decl = self.viper.LocalVarDecl('r', self.viper.Ref, pos, info)
        r_param = self.viper.LocalVar('r', self.viper.Ref, pos, info)
        fact_param_decl = self.viper.LocalVarDecl('fact', self.viper.Bool, pos, info)
        fact_param = self.viper.LocalVar('fact', self.viper.Bool, pos, info)
        result_var = self.viper.Result(self.viper.Ref, pos, info)
        post_eq = self.viper.EqCmp(result_var, r_param, pos, info)
        assuming_terminates = self.viper.DecreasesWildcard(None, pos, self.no_info(ctx))
        assuming_func = self.viper.Function(ASSUMING_FUNC,
                                            [r_param_decl, fact_param_decl],
                                            self.viper.Ref, [],
                                            [fact_param, post_eq, assuming_terminates],
                                            None, pos, info)
        return [assuming_func]

    def create_arbitrary_bool_func(self, ctx: Context) -> 'silver.ast.Function':
        pos = self.no_position(ctx)
        info = self.no_info(ctx)
        i_param_decl = self.viper.LocalVarDecl('i', self.viper.Int, pos, info)
        r_param_decl = self.viper.LocalVarDecl('r', self.viper.Ref, pos, info)
        return self.viper.Function(ARBITRARY_BOOL_FUNC, [i_param_decl, r_param_decl],
                                   self.viper.Bool, [], [], None, pos, info)

    def create_may_set_predicate(self, ctx: Context) -> 'silver.ast.Predicate':
        pos = self.no_position(ctx)
        info = self.no_info(ctx)
        receiver_param_decl = self.viper.LocalVarDecl('rec', self.viper.Ref, pos, info)
        id_param_decl = self.viper.LocalVarDecl('id', self.viper.Int, pos, info)
        may_set_pred = self.viper.Predicate(MAY_SET_PRED,
                                            [receiver_param_decl, id_param_decl], None,
                                            pos, info)
        return may_set_pred

    def _get_adt_cons_params_decl(self, cons: PythonClass, adt_name: str,
                                  adt_type: DomainType, pos: Position,
                                 info: Info, ctx: Context) -> List[VarDecl]:
        """
        Returns the parameters of the ADT constructor as a list of variable
        declarations.
        """
        arguments = []
        for i, arg_type in enumerate(cons.fields.values()):
            if arg_type.type.name == adt_name:
                argument_type = adt_type
            else:
                argument_type = self.translate_type(arg_type.type, ctx)
            argument = self.viper.LocalVarDecl('_arg' + str(i), argument_type, pos, info)
            arguments.append(argument)
        return arguments

    def _get_adt_cons_params_use(self, cons: PythonClass, adt_name: str,
                                 adt_type: DomainType, pos: Position,
                                 info: Info, ctx: Context) -> List[Var]:
        """
        Returns the parameters of the ADT constructor as a list of variables.
        """
        arguments = []
        for i, arg_type in enumerate(cons.fields.values()):
            if arg_type.type.name == adt_name:
                argument_type = adt_type
            else:
                argument_type = self.translate_type(arg_type.type, ctx)
            argument = self.viper.LocalVar('_arg' + str(i), argument_type, pos, info)
            arguments.append(argument)
        return arguments

    def _conjoin(self, eqs: List[Expr], pos: Position, info: Info) -> Expr:
        """
        Conjoin all expressions in the list.
        """
        return eqs[0] if len(eqs) == 1 else self.viper.And(eqs[0],
               self._conjoin(eqs[1:], pos, info), pos, info)

    def _disjoin(self, eqs: List[Expr], pos: Position, info: Info) -> Expr:
        """
        Disjoin all expressions in the list.
        """
        return eqs[0] if len(eqs) == 1 else self.viper.Or(eqs[0],
               self._disjoin(eqs[1:], pos, info), pos, info)

    def _create_adt_func_constructors(self, adt: PythonClass, adt_type: DomainType,
                                      pos: Position, info: Info,
                                      ctx: Context) -> List[DomainFunc]:
        """
        Create domain functions representing constructors of the ADT.
        """
        assert adt.all_subclasses[0] == adt
        for cons in adt.all_subclasses[1:]:
            arguments = self._get_adt_cons_params_decl(cons, adt.name, adt_type, pos,
                                                       info, ctx)
            yield self.viper.DomainFunc(adt.fresh(adt.adt_prefix + cons.name),
                                        arguments, adt_type, False, pos, info,
                                        adt.adt_domain_name)
    
    def _create_adt_func_deconstructors(self, adt: PythonClass, adt_type: DomainType,
                                        pos: Position, info: Info,
                                        ctx: Context) -> List[DomainFunc]:
        """
        Create domain functions representing deconstructors of the ADT.
        """
        adt_obj_decl = self.viper.LocalVarDecl('obj', adt_type, pos, info)
        for cons in adt.all_subclasses[1:]:
            for arg_name, arg_type in cons.fields.items():
                if arg_type.type.name == adt.name:
                    function_type = adt_type
                else:
                    function_type = self.translate_type(arg_type.type, ctx)
                yield self.viper.DomainFunc(adt.fresh(adt.adt_prefix + cons.name
                                            + '_' + arg_name), [adt_obj_decl],
                                            function_type, False, pos, info,
                                            adt.adt_domain_name)

    def _create_adt_func_constructor_types(self, adt: PythonClass, adt_type: DomainType,
                                           pos: Position, info: Info) -> List[DomainFunc]:
        """
        Create domain function representing the constructor types of the ADT.
        """
        # Given the ADT, return the constructor used to create it
        adt_obj_decl = self.viper.LocalVarDecl('obj', adt_type, pos, info)
        yield self.viper.DomainFunc(adt.fresh(adt.adt_prefix + 'cons_type'),
                                    [adt_obj_decl], self.viper.Int, False,
                                    pos, info, adt.adt_domain_name)

        # Create a constant for each constructor
        for cons in adt.all_subclasses[1:]:
            yield self.viper.DomainFunc(adt.fresh(adt.adt_prefix + cons.name +
                                        '_type'), [], self.viper.Int, True, pos,
                                        info, adt.adt_domain_name)

        # Create a boolean function for each type
        for cons in adt.all_subclasses[1:]:
            yield self.viper.DomainFunc(adt.fresh(adt.adt_prefix + 'is_' +
                                        cons.name), [adt_obj_decl],
                                        self.viper.Bool, False, pos, info,
                                        adt.adt_domain_name)


    def _create_adt_equality_axioms(self, adt: PythonClass,
                                    adt_type: DomainType, pos: Position,
                                    info: Info, ctx: Context) -> List[DomainAxiom]:
        for cons in adt.all_subclasses[1:]:
            args = self._get_adt_cons_params_use(cons, adt.name, adt_type, pos, info, ctx)
            args_decl = self._get_adt_cons_params_decl(cons, adt.name, adt_type, pos,
                                                       info, ctx)
            args_2 = [self.viper.LocalVar('__' + v.name(), v.typ(), pos, info) for v in args]
            args_decl_2 = [self.viper.LocalVarDecl('__' + v.name(), v.typ(), pos, info) for
                           v in args_decl]
            if len(args) > 0:
                cons_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix +
                                                               cons.name), args, adt_type,
                                                     pos, info, adt.adt_domain_name)
                cons_call_2 = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix +
                                                                 cons.name), args_2, adt_type,
                                                       pos, info, adt.adt_domain_name)
                cons_equal = self.viper.EqCmp(cons_call, cons_call_2, pos, info)
                args_equal = [self.viper.EqCmp(first, second, pos, info)
                              for (first, second) in zip(args, args_2)]
                args_equal = self._conjoin(args_equal, pos, info)
                both_equal = self.viper.EqCmp(cons_equal, args_equal, pos, info)
                trigger = self.viper.Trigger([cons_call, cons_call_2], pos, info)
                quant = self.viper.Forall(args_decl + args_decl_2, [trigger], both_equal,
                                          pos, info)
                yield self.viper.DomainAxiom(adt.fresh(adt.adt_prefix +
                                                       'equals_' + cons.name),
                                             quant, pos, info, adt.adt_domain_name)


    def _create_adt_axiom_deconstructors_over_constructors(self, adt: PythonClass,
                                      adt_type: DomainType, pos: Position,
                                      info: Info, ctx: Context) -> List[DomainAxiom]:
        """
        Create domain axiom representing the distribution of deconstructors over
        constructors.
        """
        for cons in adt.all_subclasses[1:]:
            args = self._get_adt_cons_params_use(cons, adt.name, adt_type, pos, info, ctx)
            args_decl = self._get_adt_cons_params_decl(cons, adt.name, adt_type, pos,
                                                       info, ctx)
            if len(args) > 0:
                cons_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix +
                                                     cons.name), args, adt_type,
                                                     pos, info, adt.adt_domain_name)
                foralls = []
                for (arg_name, _), arg in zip(cons.fields.items(), args):
                    decons_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix +
                                                           cons.name + '_' + arg_name),
                                                           [cons_call], arg.typ(), pos,
                                                           info, adt.adt_domain_name)
                    eq = self.viper.EqCmp(decons_call, arg, pos, info)
                    trigger = self.viper.Trigger([decons_call], pos, info)
                    forall = self.viper.Forall(args_decl, [trigger], eq, pos, info)
                    foralls.append(forall)
                body = self._conjoin(foralls, pos, info)
                yield self.viper.DomainAxiom(adt.fresh(adt.adt_prefix +
                                             'decons_over_cons_' + cons.name),
                                             body, pos, info, adt.adt_domain_name)

    def _create_adt_axiom_deconstructor_types(self, adt: PythonClass,
                                              adt_type: DomainType, pos: Position,
                                              info: Info, ctx) -> List[DomainAxiom]:
        for cons in adt.all_subclasses[1:]:
            arg_decl = self.viper.LocalVarDecl('_adt', adt_type, pos, info)
            arg_val = self.viper.LocalVar('_adt', adt_type, pos, info)
            foralls = []
            for arg_name, arg_field in cons.fields.items():
                if (isinstance(arg_field.type, PythonClass) and
                        (arg_field.type.name in PRIMITIVES or arg_field.type is adt)):
                    continue
                arg_type = self.translate_type(arg_field.type, ctx)
                decons_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix +
                                                                 cons.name + '_' + arg_name),
                                                       [arg_val], arg_type, pos,
                                                       info, adt.adt_domain_name)
                trigger = self.viper.Trigger([decons_call], pos, info)
                check = self.type_check(decons_call, arg_field.type, pos, ctx, False)
                forall = self.viper.Forall([arg_decl], [trigger], check, pos, info)
                foralls.append(forall)
            if not foralls:
                continue
            body = self._conjoin(foralls, pos, info)
            yield self.viper.DomainAxiom(adt.fresh(adt.adt_prefix +
                                                   'decons_types_' + cons.name),
                                         body, pos, info, adt.adt_domain_name)


    def _create_adt_axiom_constructors_over_deconstructors(self, adt: PythonClass,
                                      adt_type: DomainType, pos: Position,
                                      info: Info, ctx: Context) -> List[DomainAxiom]:
        """
        Create domain axiom representing the distribution of constructors over
        deconstructors.
        """
        adt_obj_use = self.viper.LocalVar('obj', adt_type, pos, info)
        adt_obj_decl = self.viper.LocalVarDecl('obj', adt_type, pos, info)
        for cons in adt.all_subclasses[1:]:
            if len(cons.fields.items()) > 0:
                args = self._get_adt_cons_params_use(cons, adt.name, adt_type, pos, info,
                                                     ctx)
                triggers, decons_calls = [], []
                is_cons_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix
                                                        + 'is_' + cons.name),
                                                        [adt_obj_use],
                                                        self.viper.Bool,
                                                        pos, info,
                                                        adt.adt_domain_name)
                for (arg_name, _), arg in zip(cons.fields.items(), args):
                    decons_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix
                                                           + cons.name + '_' + arg_name),
                                                           [adt_obj_use], arg.typ(), pos,
                                                           info, adt.adt_domain_name)
                    decons_calls.append(decons_call)
                    triggers.append(self.viper.Trigger([decons_call], pos, info))
                cons_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix + cons.name),
                                                     decons_calls, adt_type, pos, info,
                                                     adt.adt_domain_name)
                eq = self.viper.EqCmp(adt_obj_use, cons_call, pos, info)
                body = self.viper.Implies(is_cons_call, eq, pos, info)
                adt_obj_decl = self.viper.LocalVarDecl('obj', adt_type, pos, info)
                trigger = self.viper.Trigger([is_cons_call], pos, info)
                forall = self.viper.Forall([adt_obj_decl], [trigger], body, pos, info)
                yield self.viper.DomainAxiom(adt.fresh(adt.adt_prefix + 'cons_'
                                             + cons.name + '_over_decons'), forall,
                                             pos, info, adt.adt_domain_name)

    def _create_adt_axiom_associate_cons_type_with_const(self, adt: PythonClass,
                                      adt_type: DomainType, pos: Position,
                                      info: Info, ctx: Context) -> List[DomainAxiom]:
        """
        Create domain axiom associating each construtor type with a
        respective constant.
        """
        adt_obj_use = self.viper.LocalVar('obj', adt_type, pos, info)
        for cons in adt.all_subclasses[1:]:
            args = self._get_adt_cons_params_use(cons, adt.name, adt_type, pos, info, ctx)
            cons_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix +
                                                 cons.name), args, adt_type, pos,
                                                 info, adt.adt_domain_name)
            cons_type_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix +
                                                      'cons_type'), [cons_call],
                                                      self.viper.Int, pos, info,
                                                      adt.adt_domain_name)
            cons_const_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix
                                                       + cons.name + '_type'), [],
                                                       self.viper.Int, pos, info,
                                                       adt.adt_domain_name)
            eq = self.viper.EqCmp(cons_type_call, cons_const_call, pos, info)
            if len(cons.fields.items()) == 0:
                forall = eq
            else:
                args_decl = self._get_adt_cons_params_decl(cons, adt.name, adt_type, pos,
                                                           info, ctx)
                trigger = self.viper.Trigger([cons_call], pos, info)
                forall = self.viper.Forall(args_decl, [trigger], eq, pos, info)
            yield self.viper.DomainAxiom(adt.fresh(adt.adt_prefix +
                                         'associate_cons_type_function_with_' +
                                         cons.name + '_constant'), forall, pos,
                                         info, adt.adt_domain_name)

    def _create_adt_axiom_constrain_cons_type_with_const(self, adt: PythonClass,
                                                         adt_type: DomainType,
                                                         pos: Position,
                                                         info: Info
                                                         ) -> List[DomainAxiom]:
        """
        Create domain axiom constraining each construtor type to a
        respective constant.
        """
        adt_obj_use = self.viper.LocalVar('obj', adt_type, pos, info)
        adt_obj_decl = self.viper.LocalVarDecl('obj', adt_type, pos, info)
        eqs = []
        for cons in adt.all_subclasses[1:]:
            cons_type_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix
                                                      + 'cons_type'), [adt_obj_use],
                                                        self.viper.Int, pos, info,
                                                        adt.adt_domain_name)
            cons_const_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix +
                                                       cons.name + '_type'), [],
                                                        self.viper.Int, pos, info,
                                                        adt.adt_domain_name)
            eqs.append(self.viper.EqCmp(cons_type_call, cons_const_call, pos, info))
        body = self._disjoin(eqs, pos, info)
        trigger = self.viper.Trigger([cons_type_call], pos, info)
        forall = self.viper.Forall([adt_obj_decl], [trigger], body, pos, info)
        yield self.viper.DomainAxiom(adt.fresh(adt.adt_prefix +
                                     'constrain_cons_type_function_cons_constants'),
                                     forall, pos, info, adt.adt_domain_name)

    def _create_adt_axiom_associate_cons_type_with_bool(self, adt: PythonClass,
                                                        adt_type: DomainType,
                                                        pos: Position,
                                                        info: Info
                                                        ) -> List[DomainAxiom]:
        """
        Create domain axiom associating each construtor type to a
        boolean function that returns true when the ADT was created
        by the constructor the boolean function refers to.
        """
        adt_obj_use = self.viper.LocalVar('obj', adt_type, pos, info)
        adt_obj_decl = self.viper.LocalVarDecl('obj', adt_type, pos, info)
        for cons in adt.all_subclasses[1:]:
            cons_type_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix +
                                                      'cons_type'), [adt_obj_use],
                                                      self.viper.Int, pos, info,
                                                      adt.adt_domain_name)
            cons_const_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix +
                                                       cons.name + '_type'), [],
                                                       self.viper.Int, pos, info,
                                                       adt.adt_domain_name)
            type_id_eq = self.viper.EqCmp(cons_type_call, cons_const_call, pos, info)
            is_cons_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix + 'is_'
                                                    + cons.name), [adt_obj_use],
                                                    self.viper.Bool, pos, info,
                                                    adt.adt_domain_name)
            eqv = self.viper.EqCmp(type_id_eq, is_cons_call, pos, info)
            trigger = self.viper.Trigger([cons_type_call], pos, info)
            forall = self.viper.Forall([adt_obj_decl], [trigger], eqv, pos, info)
            yield self.viper.DomainAxiom(adt.fresh(adt.adt_prefix +
                                         'associate_cons_type_function_with_is_'
                                         + cons.name + '_bool_function'), forall,
                                         pos, info, adt.adt_domain_name)

    def _create_adt_axiom_cons_are_subclasses(self, adt: PythonClass,
                                              adt_type: DomainType, pos: Position,
                                              info: Info, ctx: Context
                                              ) -> List[DomainAxiom]:
        """
        Create domain axiom enforcing the fact that each constructor is a subclass
        of the class defining the ADT type. This axiom applies to PyType domain
        specifically.
        """
        ref_var_use = self.viper.LocalVar('ref', self.viper.Ref, pos, info)
        typeof_expr = self.type_factory.typeof(ref_var_use, ctx)
        func_call_expr = self.viper.DomainFuncApp(adt.sil_name, [],
                                                  self.type_factory.type_type(),
                                                  pos, info,
                                                  self.type_factory.type_domain)
        issubtype_expr = self.type_factory._issubtype(typeof_expr, func_call_expr,
                                                      ctx)
        eqs = []
        for cons in adt.all_subclasses[1:]:
            cons_call = self.viper.DomainFuncApp(cons.sil_name, [],
                                                 self.type_factory.type_type(),
                                                 pos, info,
                                                 self.type_factory.type_domain)
            eq = self.viper.EqCmp(typeof_expr, cons_call, pos, info)
            eqs.append(eq)
        or_expr = self._disjoin(eqs, pos, info)
        impl = self.viper.Implies(issubtype_expr, or_expr, pos, info)
        ref_var_decl = self.viper.LocalVarDecl('ref', self.viper.Ref, pos, info)
        trigger = self.viper.Trigger([issubtype_expr], pos, info)
        forall = self.viper.Forall([ref_var_decl], [trigger], impl, pos, info)
        yield self.viper.DomainAxiom(adt.fresh(adt.adt_prefix +
                                     'type_of_constructors'), forall, pos, info,
                                     adt.adt_domain_name)

    def _create_adt_func_box_and_unbox(self, adt: PythonClass, adt_type: DomainType,
                                       pos: Position, info: Info, ctx: Context
                                       ) -> List[Function]:
        """
        Create functions representing boxing and unboxing of the ADT to
        and from Ref, respectively.
        """
        ## Create box function
        adt_obj_use = self.viper.LocalVar('obj', adt_type, pos, info)
        adt_obj_decl = self.viper.LocalVarDecl('obj', adt_type, pos, info)
        adt_other_use = self.viper.LocalVar('___other', adt_type, pos, info)
        adt_other_decl = self.viper.LocalVarDecl('___other', adt_type, pos, info)
        postconds = []
        result = self.viper.Result(self.viper.Ref, pos, info)
        postconds.append(self.type_factory.type_check(result, adt, pos, ctx))
        unbox_func = self.viper.FuncApp(adt.fresh('unbox_' + adt.adt_domain_name),
                                        [result], pos, info, adt_type)
        postconds.append(self.viper.EqCmp(unbox_func, adt_obj_use, pos, info))
        box_func_name = adt.fresh('box_' + adt.adt_domain_name)
        terminates_wildcard = self.viper.DecreasesWildcard(None, pos, info)
        for cons in adt.all_subclasses[1:]:
            is_cons_call = self.viper.DomainFuncApp(adt.fresh(adt.adt_prefix + 'is_'
                                                    + cons.name), [adt_obj_use],
                                                    self.viper.Bool, pos, info,
                                                    adt.adt_domain_name)
            typeof_call = self.type_factory.typeof(result, ctx)
            const_call = self.viper.DomainFuncApp(cons.sil_name, [],
                         self.type_factory.type_type(), pos, info,
                         self.type_factory.type_domain)
            typeof_eq = self.viper.EqCmp(typeof_call, const_call, pos, info)
            postconds.append(self.viper.EqCmp(is_cons_call, typeof_eq, pos, info))
            other_object = self.viper.FuncApp(box_func_name, [adt_other_use], pos, info,
                                              self.viper.Ref, [adt_other_decl])
            other_is_result = self.viper.EqCmp(self.viper.Result(self.viper.Ref, pos, info),
                                               other_object, pos, info)
            args_equal = self.viper.EqCmp(adt_obj_use, adt_other_use, pos, info)
            both_equal = self.viper.EqCmp(args_equal, other_is_result, pos, info)
            trigger = self.viper.Trigger([other_object], pos, info)
            quant = self.viper.Forall([adt_other_decl], [trigger], both_equal, pos, info)
            postconds.append(quant)
        yield self.viper.Function(box_func_name,
                                  [adt_obj_decl], self.viper.Ref, [terminates_wildcard], postconds,
                                  None, pos, info)

        ## Create unbox function
        preconds = [terminates_wildcard]
        postconds = []
        adt_ref_use = self.viper.LocalVar('ref', self.viper.Ref, pos, info)
        preconds.append(self.type_factory.type_check(adt_ref_use, adt, pos, ctx))
        result = self.viper.Result(adt_type, pos, info)
        box_func = self.viper.FuncApp(adt.fresh('box_' + adt.adt_domain_name),
                                      [result], pos, info, self.viper.Ref)
        postconds.append(self.viper.EqCmp(box_func, adt_ref_use, pos, info))
        adt_ref_decl = self.viper.LocalVarDecl('ref', self.viper.Ref, pos, info)
        yield self.viper.Function(adt.fresh('unbox_' + adt.adt_domain_name),
                                  [adt_ref_decl], adt_type, preconds, postconds,
                                  None, pos, info)

    def create_adts_domains_and_functions(self, adts: List[PythonClass],
                                          ctx: Context) -> List['silver.ast.domain']:
        """
        Translate Algebraic Data Types defined in Python, with classes (sum)
        and a NamedTuple (product), to a domain in Viper. Further documentation
        on ADT syntax can be found in ADT.py.
        """

        info = self.no_info(ctx)
        domains = []
        functions = []

        for adt in adts:
            assert adt.is_adt and adt.is_defining_adt

            # ADTs should have constructors
            if not len(adt.all_subclasses) > 1:
                raise InvalidProgramException(adt.node, 'malformed.adt',
                    'malformed algebraic datatype: ADT has no constructors, ' +
                    'which should be defined as subclasses of the ADT class')

            # Create a domain type for each ADT and its constructors and
            # deconstructors
            adt_type = self.viper.DomainType(adt.adt_domain_name, {}, [])

            # All positions refer to ADT definition
            pos = self.to_position(adt, ctx)

            # Create domain functions
            domain_funcs = []

            ## Create constructors
            domain_funcs.extend(self._create_adt_func_constructors(adt,
                                adt_type, pos, info, ctx))

            ## Create deconstructors
            domain_funcs.extend(self._create_adt_func_deconstructors(adt,
                                adt_type, pos, info, ctx))
            
            ## Constructor types
            domain_funcs.extend(self._create_adt_func_constructor_types(adt,
                                adt_type, pos, info))

            # Create domain axioms
            axioms = []

            axioms.extend(self._create_adt_equality_axioms(adt, adt_type, pos, info, ctx))

            ## Destructors over constructors
            axioms.extend(self._create_adt_axiom_deconstructors_over_constructors(
                          adt, adt_type, pos, info, ctx))

            axioms.extend(self._create_adt_axiom_deconstructor_types(
                adt, adt_type, pos, info, ctx))

            ## Constructors over destructors
            axioms.extend(self._create_adt_axiom_constructors_over_deconstructors(
                          adt, adt_type, pos, info, ctx))

            ## Associate constructor type function with constructor constant
            axioms.extend(self._create_adt_axiom_associate_cons_type_with_const(
                          adt, adt_type, pos, info, ctx))

            ## Constrain constructor type function to constructor constants
            axioms.extend(self._create_adt_axiom_constrain_cons_type_with_const(
                          adt, adt_type, pos, info))

            ## Associate constructor type function with constructor boolean function
            axioms.extend(self._create_adt_axiom_associate_cons_type_with_bool(
                          adt, adt_type, pos, info))

            ## Express the fact that constructors can only be subclasses of the
            ## ADT (abstract class)
            axioms.extend(self._create_adt_axiom_cons_are_subclasses(
                          adt, adt_type, pos, info, ctx))

            # Create domain
            domains.append(self.viper.Domain(adt.adt_domain_name, domain_funcs,
                           axioms, [], pos, info))

            # Create ADT boxing and unboxing functions
            functions.extend(self._create_adt_func_box_and_unbox(adt, adt_type,
                             pos, info, ctx))

        return domains, functions

    def _register_enum_int_function(self, enum: PythonClass, ctx: Context, suffix: str) -> PythonMethod:
        """Register __int__ as an interface function on the enum class."""
        int_func = enum.node_factory.create_python_method(
            suffix, None, enum, enum, True, False, enum.node_factory,
            interface=True, interface_dict={'args': [enum.name], 'type': PRIMITIVE_INT_TYPE})
        arg = enum.node_factory.create_python_var('self', None, enum)
        int_func.add_arg('self', arg)
        int_func.type = ctx.module.global_module.classes[PRIMITIVE_INT_TYPE]
        sil_name = enum.get_fresh_name(enum.name + suffix)
        int_func.process(sil_name, self.translator)
        enum.functions[suffix] = int_func
        return int_func

    def _create_enum_func_box_and_unbox(self, enum: PythonClass, ctx: Context) -> list[Function]:
        """Create __box__ and __int__ functions for IntEnum. Other enum types currently not supported."""

        pos = self.to_position(enum, ctx)
        info = self.no_info(ctx)
        terminates_wildcard = self.viper.DecreasesWildcard(None, pos, info)

        box_func_suffix = '__box__'
        box_func_name = enum.sil_name + box_func_suffix
        unbox_func_suffix = '__int__'
        int_func = self._register_enum_int_function(enum, ctx, unbox_func_suffix)
        unbox_func_name = int_func.sil_name

        # Create box function (Int -> Ref)
        int_val_use = self.viper.LocalVar('value', self.viper.Int, pos, info)
        int_val_decl = self.viper.LocalVarDecl('value', self.viper.Int, pos, info)
        result = self.viper.Result(self.viper.Ref, pos, info)
        preconds = [terminates_wildcard]
        
        # Add precondition for allowed values
        enum_value_precond = self.viper.FalseLit(pos, info)
        for field_name in enum.static_fields:
            field = enum.get_static_field(field_name)
            if field and field.value:
                _, enum_value_expr = self.translate_expr(field.value, ctx, self.viper.Int)
                value_check = self.viper.EqCmp(int_val_use, enum_value_expr, pos, info)                
                enum_value_precond = self.viper.Or(enum_value_precond, value_check, pos, info)
        preconds.append(enum_value_precond)            
        
        postconds = []        
        postconds.append(self.type_factory.type_check(result, enum, pos, ctx, True))
        
        unbox_func = self.viper.FuncApp(unbox_func_name, [result], pos, info, self.viper.Int)
        postconds.append(self.viper.EqCmp(unbox_func, int_val_use, pos, info))
        int_unbox_func = self.viper.FuncApp('int___unbox__', [result], pos, info, self.viper.Int)
        postconds.append(self.viper.EqCmp(int_unbox_func, int_val_use, pos, info))
        
        yield self.viper.Function(box_func_name,
                                [int_val_decl], self.viper.Ref, preconds, postconds,
                                None, pos, info)

        # Create unbox function (Ref -> Int)
        ref_use = self.viper.LocalVar('box', self.viper.Ref, pos, info)
        ref_decl = self.viper.LocalVarDecl('box', self.viper.Ref, pos, info)
        result = self.viper.Result(self.viper.Int, pos, info)
        preconds = [terminates_wildcard]
        postconds = []
        
        preconds.append(self.type_factory.type_check(ref_use, enum, pos, ctx, True))
        
        # Add postcondition constraining the result to valid enum values
        enum_value_postcond = self.viper.FalseLit(pos, info)
        for field_name in enum.static_fields:
            field = enum.get_static_field(field_name)
            if field and field.value:
                _, enum_value_expr = self.translate_expr(field.value, ctx, self.viper.Int)
                value_check = self.viper.EqCmp(result, enum_value_expr, pos, info)
                enum_value_postcond = self.viper.Or(enum_value_postcond, value_check, pos, info)
        postconds.append(enum_value_postcond)

        
        yield self.viper.Function(unbox_func_name,
                                [ref_decl], self.viper.Int, preconds, postconds,
                                None, pos, info)


    def translate_program(self, modules: List[PythonModule], sil_progs: Program,
                          ctx: Context, selected: Set[str] = None,
                          ignore_global: bool = False) -> Program:
        """
        Translates the PythonModules created by the analyzer to a Viper program.
        """
        fields = self._create_predefined_fields(ctx)
        domains = []
        predicates = []
        functions = []
        methods = []

        # Predefined obligation stuff
        obl_predicates, obl_fields = self.get_obligation_preamble(ctx)
        predicates.extend(obl_predicates)
        predicates.extend(self.create_thread_predicates(ctx))
        functions.append(self.create_joinable_function(ctx))
        fields.extend(obl_fields)

        functions.extend(self.create_definedness_functions(ctx))
        functions.extend(self.create_asserting_function(ctx))
        functions.extend(self.create_assuming_function(ctx))
        functions.append(self.create_arbitrary_bool_func(ctx))
        predicates.append(self.create_may_set_predicate(ctx))

        type_funcs = self.type_factory.get_default_functions(ctx)
        type_axioms = self.type_factory.get_default_axioms(ctx)

        predicate_families = OrderedDict()
        static_fields = OrderedDict()
        func_constants = []

        threading_ids_constants = []
        # Silver names of the set of nodes which have been selected by the user
        # to be verified (if any).
        selected_names = []

        # List of classes that define algebraic data types
        adt_list = []

        all_names = []

        # First iteration over all modules: translate global variables, static
        # fields, and default arguments.
        for module in modules:
            ctx.module = module
            containers = [module]
            for class_name, cls in module.all_classes.items():
                if class_name in PRIMITIVES:
                    # Skip primitives or entries for type variables.
                    continue
                if cls.is_adt:
                    # Prevents fields from being generated
                    continue
                if module is not module.global_module:
                    all_names.append(cls.sil_name)
                containers.append(cls)
                f_fields, f_funcs, f_methods = self._translate_fields(cls, all_names, ctx)
                fields += f_fields
                methods += f_methods
                functions += f_funcs
                ctx.current_class = cls
                for field_name in cls.all_static_fields:
                    field = cls.get_static_field(field_name)
                    current_field = field
                    while current_field.overrides:
                        current_field = current_field.overrides
                    static_fields.setdefault(current_field, []).append(cls)
                if cls.enum:
                    enum_functions = list(self._create_enum_func_box_and_unbox(cls, ctx))
                    functions.extend(enum_functions)
                    if module is not module.global_module:
                        for function in enum_functions:
                            all_names.append(function.name())

            ctx.current_class = None
            # Translate default args
            for container in containers:
                if isinstance(container, PythonClass):
                    ctx.current_class = container
                for function in container.functions.values():
                    if module is not module.global_module:
                        all_names.append(function.sil_name)
                    self.translate_default_args(function, ctx)
                for method in container.methods.values():
                    if module is not module.global_module:
                        all_names.append(method.sil_name)
                    self.translate_default_args(method, ctx)
                for pred in container.predicates.values():
                    if module is not module.global_module:
                        all_names.append(pred.sil_name)
                    self.translate_default_args(pred, ctx)
                ctx.current_class = None

        for root, classes in static_fields.items():
            functions.append(self.create_static_field_function(root, classes,
                                                               ctx))

        # Second iteration over all modules: Translate everything else.
        for module in modules:
            ctx.module = module

            for function in module.functions.values():
                if function.interface:
                    continue
                self.track_dependencies(selected_names, selected, function, ctx)
                functions.append(self.translate_function(function, ctx))
                func_constants.append(self.translate_function_constant(function, ctx))
            for method in module.methods.values():
                id_constant = self.translate_method_id_to_constant(method, ctx)
                threading_ids_constants.append(id_constant)
                if method.interface or method.inline:
                    continue
                self.track_dependencies(selected_names, selected, method, ctx)
                methods.append(self.translate_method(method, ctx))
            for pred in module.predicates.values():
                predicates.append(self.translate_predicate(pred, ctx))
                self.track_dependencies(selected_names, selected, pred, ctx)
            for class_name, cls in module.all_classes.items():
                if class_name in PRIMITIVES:
                    # Skip primitives and type variable entries.
                    continue
                if cls.is_adt and cls.is_defining_adt:
                    adt_list.append(cls)
                old_class = ctx.current_class
                ctx.current_class = cls
                funcs, axioms = self.type_factory.create_type(cls, ctx)
                type_funcs.extend(funcs)
                if axioms:
                    type_axioms.extend(axioms)
                for func_name in cls.functions:
                    func = cls.functions[func_name]
                    if func.interface:
                        if func.extended_name:
                            # Extended version of a builtin __eq__ or __hash__ function.
                            functions.append(self.translate_extended_builtin_function(
                                func, sil_progs, ctx))
                        continue
                    self.track_dependencies(selected_names, selected, func, ctx)
                    functions.append(self.translate_function(func, ctx))
                    func_constants.append(self.translate_function_constant(func, ctx))
                    if func.overrides and func.extended_name:
                        # An override that is connected to the overridden function via
                        # its extended version; check behavioural subtyping.
                        extended = self.translate_extended_function(func, ctx)
                        functions.append(extended)
                        check = self.create_pure_override_check(func, sil_progs, ctx)
                        functions.append(check)
                        for name in (extended.name(), check.name()):
                            all_names.append(name)
                            self.track_dependencies(selected_names, selected, func, ctx, name)
                    elif func_name == STATELESS_FUNC:
                        # Definitions of stateless are part of the global stateless
                        # function (see create_stateless_function).
                        pass
                    elif func.overrides and not ((func_name in ('__str__', '__bool__') and
                                                  func.overrides.cls.name == 'object') or
                                                 (func_name in ('__getitem__',) and func.overrides.cls.name == 'dict')):
                        # We allow overriding certain builtin functions without
                        # connecting them, since the basic versions are already minimal.
                        raise InvalidProgramException(func.node,
                                                      'invalid.override')
                for method_name in cls.methods:
                    method = cls.methods[method_name]
                    threading_ids_constants.append(
                        self.translate_method_id_to_constant(method, ctx))
                    if method.interface or method.inline:
                        continue
                    self.track_dependencies(selected_names, selected, method, ctx)
                    methods.append(self.translate_method(method, ctx))
                    if ((method_name != '__init__' or
                             (cls.superclass and
                              cls.superclass.python_class.has_classmethod)) and
                            method.overrides):
                        override_check_name, check_method = self.create_override_check(method, ctx)
                        methods.append(check_method)
                        all_names.append(override_check_name)
                        self.track_dependencies(selected_names, selected, method, ctx, override_check_name)
                for method_name in cls.static_methods:
                    method = cls.static_methods[method_name]
                    if module is not module.global_module:
                        all_names.append(method.sil_name)
                    threading_ids_constants.append(
                        self.translate_method_id_to_constant(method, ctx))
                    self.track_dependencies(selected_names, selected, method, ctx)
                    methods.append(self.translate_method(method, ctx))
                    if method.overrides:
                        override_check_name, check_method = self.create_override_check(method, ctx)
                        methods.append(check_method)
                        all_names.append(override_check_name)
                        self.track_dependencies(selected_names, selected, method, ctx, override_check_name)
                for method_name in cls.all_methods:
                    method = cls.get_method(method_name)
                    if (method.cls and method.cls != cls and
                            method_name != '__init__' and
                            method.method_type == MethodType.normal and
                            not method.interface and
                            not method.contract_only):
                        # Inherited
                        inherit_check_name, check_method = self.create_inherit_check(method, cls,
                                                                 ctx)
                        methods.append(check_method)
                        all_names.append(inherit_check_name)
                        self.track_dependencies(selected_names, selected, method, ctx, inherit_check_name)
                for pred_name in cls.predicates:
                    pred = cls.predicates[pred_name]
                    cpred = pred
                    while cpred.overrides:
                        cpred = cpred.overrides
                    if cpred in predicate_families:
                        predicate_families[cpred].append(pred)
                    else:
                        predicate_families[cpred] = [pred]
                ctx.current_class = old_class

        if not ignore_global:
            main_py_method, main_method = self.translate_main_method(modules, ctx)
            methods.append(main_method)
            self.track_dependencies(selected_names, selected, main_py_method, ctx)

        # Translate global variables.
        for module in modules:
            ctx.module = module
            for var in module.global_vars.values():
                if not var.module is module:
                    continue
                self.track_dependencies(selected_names, selected, var, ctx)
                # TODO: Check for every references function:
                # - if it doesnt exist yet it has no precondition so its okay
                # - if its precondition contains predicates or perms
                functions.append(
                    self.create_global_var_function(var, ctx))

        # IO operations are translated last because we need to know which functions are
        # used with Eval.
        for module in modules:
            for operation in module.io_operations.values():
                if module is not module.global_module:
                    all_names.append(operation.sil_name)
                self.track_dependencies(selected_names, selected, operation, ctx)
                predicate, getters, checkers, names = self.translate_io_operation(
                    operation,
                    ctx)
                predicates.append(predicate)
                functions.extend(getters)
                methods.extend(checkers)
                for name in names:
                    all_names.append(name)
                    self.track_dependencies(selected_names, selected, operation, ctx, name)

        # Classes that are not builtin; used for the state predicate family.
        user_classes = [cls for module in modules for cls in module.classes.values()
                        if isinstance(cls, PythonClass) and not cls.interface and
                        not cls.name.startswith(PRIMITIVE_PREFIX)]
        family_predicate_names = set()
        for root in predicate_families:
            self.track_dependencies(selected_names, selected, root, ctx)
            preds, pred_self_framing_checks = self.translate_predicate_family(
                root, predicate_families[root], ctx, sil_progs, user_classes)
            for pred in preds:
                pred_name = pred.name()
                family_predicate_names.add(pred_name)
                all_names.append(pred_name)
                self.track_dependencies(selected_names, selected, root, ctx, pred_name)
            for check_method in pred_self_framing_checks:
                method_name = check_method.name()
                all_names.append(method_name)
                self.track_dependencies(selected_names, selected, root, ctx, method_name)
            predicates.extend(preds)
            methods.extend(pred_self_framing_checks)


        if not selected:
            selected_names = all_names
            selected_names.extend(['main'])

        all_used_names = set(selected_names)

        if ctx.sif:
            # Hack: The Chopper does not know about dependencies introduced by Low AST nodes with domain function
            # references, so we add all of them here to be safe.
            all_used_names.update(self.viper.lowval_functions)

        ctx.current_function = None

        domains.append(self.type_factory.create_type_domain(type_funcs,
                                                            type_axioms, ctx))

        if ctx.are_function_constants_used:
            domains.append(self.create_functions_domain(func_constants, ctx))
        if ctx.are_threading_constants_used:
            domains.append(self.create_method_id_domain(threading_ids_constants, ctx))
            domains.append(self.create_thread_domain(ctx))
        adts_domains, adts_functions = self.create_adts_domains_and_functions(adt_list,
                                                                              ctx)
        domains.extend(adts_domains)
        functions.extend(adts_functions)

        converted_sil_progs = self._convert_silver_elements(sil_progs, not ignore_global, ctx)
        s_domains, s_predicates, s_functions, s_methods = converted_sil_progs
        s_functions = [self.create_stateless_function(f, user_classes, ctx)
                       if f.name() == STATELESS_FUNC else f for f in s_functions]
        domains += s_domains
        predicates += s_predicates
        functions += s_functions
        methods += s_methods

        prog = self.viper.Program(domains, fields, functions, predicates,
                                  methods, self.no_position(ctx),
                                  self.no_info(ctx))
        # Predicate families consist of implications from the receiver's type to
        # the body for that type; turn those into conditional permissions to avoid
        # branching on the receiver's type when unfolding them.
        prog = self.viper.conditionalize_predicate_permissions(prog, family_predicate_names)

        chopped_prog = self.viper.chopper.chop(prog, self.viper.to_set(all_used_names))

        if chopped_prog.isEmpty():
            print('Nothing was selected to be verified.')
            prog = self.viper.Program([], [], [], [], [], self.no_position(ctx),
                                       self.no_info(ctx))
        else:
            prog = chopped_prog.get()

        return prog
