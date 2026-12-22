; Objective-C tags (the language pack ships none).
; One pattern per blank-line-separated block: a block this grammar rejects is dropped alone.
; Same @name node captured twice: the widest definition wins, ties go to the later pattern.

(class_interface . (identifier) @name) @definition.class

(class_implementation . (identifier) @name) @definition.class

(protocol_declaration . (identifier) @name) @definition.interface

; Methods are named by the first selector part; the signature keeps the full selector.
(method_declaration (method_type) . (identifier) @name) @definition.method

(method_declaration . (identifier) @name) @definition.method

(method_definition (method_type) . (identifier) @name) @definition.method

(method_definition . (identifier) @name) @definition.method

(function_definition
  declarator: [
    (function_declarator declarator: (identifier) @name)
    (pointer_declarator declarator: (function_declarator declarator: (identifier) @name))
  ]) @definition.function

(declaration
  declarator: [
    (function_declarator declarator: (identifier) @name)
    (pointer_declarator declarator: (function_declarator declarator: (identifier) @name))
  ]) @definition.function

(struct_specifier name: (type_identifier) @name body: (_)) @definition.class

(enum_specifier name: (type_identifier) @name body: (_)) @definition.type

(type_definition
  declarator: [
    (type_identifier) @name
    (pointer_declarator declarator: (type_identifier) @name)
    (function_declarator declarator: (parenthesized_declarator [(pointer_declarator declarator: (type_identifier) @name) (block_pointer_declarator declarator: (type_identifier) @name)]))
  ]) @definition.type

(preproc_def name: (identifier) @name value: (_)) @definition.macro

(preproc_function_def name: (identifier) @name) @definition.macro

(message_expression receiver: (_) . method: (identifier) @name) @reference.call

(call_expression function: (identifier) @name) @reference.call

(class_interface superclass: (identifier) @name) @reference.implementation
