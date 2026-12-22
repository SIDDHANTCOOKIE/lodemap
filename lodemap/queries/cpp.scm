; Supplementary C++ tags, appended to the stock tags query.
; One pattern per blank-line-separated block: a block this grammar rejects is dropped alone.
; Same @name node captured twice: the widest definition wins, ties go to the later pattern.
; A qualified_identifier @name (Class::method) is resolved to its last part; the scope qualifies it.

(function_definition
  declarator: [
    (function_declarator declarator: [(identifier) (operator_name)] @name)
    (pointer_declarator declarator: (function_declarator declarator: [(identifier) (operator_name)] @name))
    (pointer_declarator declarator: (pointer_declarator declarator: (function_declarator declarator: [(identifier) (operator_name)] @name)))
    (reference_declarator (function_declarator declarator: [(identifier) (operator_name)] @name))
  ]) @definition.function

(function_definition
  declarator: [
    (function_declarator declarator: [(field_identifier) (destructor_name) (qualified_identifier)] @name)
    (pointer_declarator declarator: (function_declarator declarator: [(field_identifier) (qualified_identifier)] @name))
    (pointer_declarator declarator: (pointer_declarator declarator: (function_declarator declarator: [(field_identifier) (qualified_identifier)] @name)))
    (reference_declarator (function_declarator declarator: [(field_identifier) (qualified_identifier)] @name))
  ]) @definition.method

; Prototypes. qualified_identifier also covers `RAC_API ret_t f(...)`, which the grammar
; misreads as `ret_t f`.
(declaration
  declarator: [
    (function_declarator declarator: [(identifier) (operator_name) (qualified_identifier)] @name)
    (pointer_declarator declarator: (function_declarator declarator: [(identifier) (operator_name) (qualified_identifier)] @name))
    (pointer_declarator declarator: (pointer_declarator declarator: (function_declarator declarator: [(identifier) (operator_name) (qualified_identifier)] @name)))
    (reference_declarator (function_declarator declarator: [(identifier) (operator_name) (qualified_identifier)] @name))
  ]) @definition.function

; Methods declared in class bodies.
(field_declaration
  declarator: [
    (function_declarator declarator: [(field_identifier) (operator_name) (destructor_name)] @name)
    (pointer_declarator declarator: (function_declarator declarator: [(field_identifier) (operator_name)] @name))
    (pointer_declarator declarator: (pointer_declarator declarator: (function_declarator declarator: [(field_identifier) (operator_name)] @name)))
    (reference_declarator (function_declarator declarator: [(field_identifier) (operator_name)] @name))
  ]) @definition.method

; Constructors, destructors and operators in class bodies.
(field_declaration_list
  [
    (declaration declarator: (function_declarator declarator: [(identifier) (destructor_name) (operator_name)] @name))
    (function_definition declarator: (function_declarator declarator: [(identifier) (destructor_name) (operator_name)] @name))
    (declaration declarator: (reference_declarator (function_declarator declarator: (operator_name) @name)))
    (function_definition declarator: (reference_declarator (function_declarator declarator: (operator_name) @name)))
  ] @definition.method)

(struct_specifier name: (type_identifier) @name body: (_)) @definition.class

(union_specifier name: (type_identifier) @name body: (_)) @definition.class

(enum_specifier name: (type_identifier) @name body: (_)) @definition.type

(namespace_definition name: [(namespace_identifier) (nested_namespace_specifier)] @name) @definition.module

(type_definition
  declarator: [
    (type_identifier) @name
    (pointer_declarator declarator: (type_identifier) @name)
    (function_declarator declarator: (parenthesized_declarator (pointer_declarator declarator: (type_identifier) @name)))
  ]) @definition.type

(alias_declaration name: (type_identifier) @name) @definition.type

; Valueless #defines are include guards / feature flags: skipped.
(preproc_def name: (identifier) @name value: (_)) @definition.macro

(preproc_function_def name: (identifier) @name) @definition.macro

(call_expression function: (qualified_identifier name: (identifier) @name)) @reference.call
