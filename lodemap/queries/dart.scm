; Supplementary Dart definitions (the stock tags query only tags classes, methods and functions).

(type_alias (type_identifier) @name) @definition.type

(extension_declaration . (identifier) @name) @definition.class

(mixin_declaration (identifier) @name) @definition.class

(enum_declaration (identifier) @name) @definition.enum

(declaration (constructor_signature . (identifier) @name)) @definition.method

(method_signature (factory_constructor_signature . (identifier) @name)) @definition.method

(declaration (initialized_identifier_list (initialized_identifier (identifier) @name))) @definition.field

(declaration (static_final_declaration_list (static_final_declaration (identifier) @name))) @definition.field

(program (static_final_declaration_list (static_final_declaration (identifier) @name)) @definition.variable)
