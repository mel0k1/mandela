(comment) @comment
((comment) @comment.doc
  (#match? @comment.doc "^##"))

[
  "def" "extern" "export" "const" "macro"
  "return" "if" "elif" "else" "while" "for" "in"
  "let" "mut" "struct" "enum" "union" "match" "case"
  "defer" "unsafe" "capture"
  "import" "from" "as" "and" "or" "not"
] @keyword

(break_statement) @keyword
(continue_statement) @keyword

(fn) @keyword.function

[
  "true" "false" "nil"
] @constant.builtin

"self" @variable.builtin

(primitive_type) @type.builtin
(generic_type name: (identifier) @type.builtin)

(struct_definition name: (identifier) @type)
(enum_definition name: (identifier) @type)
(union_definition name: (identifier) @type)
(type (identifier) @type)
(variant_pattern enum: (identifier) @type)
(constructor_pattern constructor: (identifier) @constructor)

(function_definition name: (identifier) @function)
(extern_function_definition name: (identifier) @function)
(macro_definition name: (identifier) @function.macro)
(call function: (identifier) @function.call)
(call function: (field_expression field: (identifier) @method.call))
(macro_call name: (identifier) @function.macro)

(field_declaration name: (identifier) @property)
(field_expression field: (identifier) @property)
(struct_literal field: (identifier) @property)
(enum_variant name: (identifier) @constant)

(attribute name: (identifier) @attribute)
(attribute_arguments (identifier) @attribute)

(parameter name: (identifier) @variable.parameter)
(capture_clause name: (identifier) @variable.parameter)
(pattern_binding (identifier) @variable)
(let_declaration name: (identifier) @variable)
(const_declaration name: (identifier) @constant)
(assignment left: (lvalue (identifier) @variable))
(for_statement left: (identifier) @variable)
(for_statement left: (pair_pattern key: (identifier) @variable value: (identifier) @variable))

(wildcard_pattern) @comment

(integer) @number
(float) @number.float
(string) @string

[
  "->" "?" "!" "@" ".." "&"
] @operator
