const PREC = {
  OR: 1,
  AND: 2,
  NOT: 3,
  COMPARE: 4,
  SUM: 5,
  PRODUCT: 6,
  UNARY: 7,
};

module.exports = grammar({
  name: 'mandela',

  externals: $ => [
    $._newline,
    $._indent,
    $._dedent,
    $.comment,
  ],

  extras: $ => [
    $.comment,
    /[\s\uFEFF\u2060\u200B\u200E\u200F]|\r?\n/,
  ],

  conflicts: $ => [
    [$.lvalue, $._primary_expression],
    [$.lvalue, $._primary_expression, $.struct_literal],
    [$._primary_expression, $.struct_literal],
    [$.primitive_type, $.nil],
    [$.type_argument, $._primary_expression],
    [$.generic_type, $._primary_expression, $.struct_literal],
    [$.type, $._primary_expression],
    [$._simple_statements, $._open_statements],
    [$._open_statements],
    [$.expression, $.field_expression],
    [$.expression, $.try_expression],
    [$.type, $.generic_type],
    [$.import_from_statement],
    [$.fn_word, $._primary_expression],
    [$.type, $.fn_word],
    [$.expression, $.index_expression],
    [$._dotted_name],
  ],

  supertypes: $ => [
    $._simple_statement,
    $._compound_statement,
    $.expression,
    $._primary_expression,
    $._pattern,
  ],

  inline: $ => [
    $._suite,
    $._record_suite,
    $._match_block,
  ],

  word: $ => $.identifier,

  reserved: {
    global: _ => [
      'def', 'return', 'if', 'elif', 'else', 'while', 'for', 'in', 'let', 'mut',
      'struct', 'true', 'false', 'nil', 'and', 'or', 'not', 'break', 'continue',
      'unsafe', 'import', 'from', 'as', 'match', 'case', 'enum', 'defer',
      'union', 'const', 'macro', 'capture', 'extern', 'export',
    ],
  },

  rules: {
    module: $ => repeat($._statement),

    _statement: $ => choice(
      $._simple_statements,
      $._compound_statement,
    ),

    _simple_statements: $ => seq(
      sep1($._simple_statement, ';'),
      optional(';'),
      $._newline,
    ),

    _simple_statement: $ => choice(
      $.let_declaration,
      $.const_declaration,
      $.macro_definition,
      $.import_statement,
      $.import_from_statement,
      $.return_statement,
      $.break_statement,
      $.continue_statement,
      $.defer_statement,
      $.extern_function_definition,
      $.assignment,
      $.expression_statement,
    ),

    _compound_statement: $ => choice(
      $.if_statement,
      $.while_statement,
      $.for_statement,
      $.match_statement,
      $.function_definition,
      $.struct_definition,
      $.enum_definition,
      $.union_definition,
      $.unsafe_statement,
      $.decorated_definition,
    ),

    _suite: $ => choice(
      alias($._simple_statements, $.block),
      seq($._indent, $.block),
      alias($._newline, $.block),
    ),

    block: $ => seq(repeat($._statement), $._dedent),

    let_declaration: $ => seq(
      'let',
      optional('mut'),
      field('name', $.identifier),
      optional(field('type', seq(':', $.type))),
      '=',
      field('value', $.expression),
    ),

    const_declaration: $ => seq(
      'const',
      field('name', $.identifier),
      optional(field('type', seq(':', $.type))),
      '=',
      field('value', $.expression),
    ),

    macro_definition: $ => seq(
      'macro',
      field('name', $.identifier),
      '(',
      commaSep($.identifier),
      ')',
      '=',
      field('value', $.expression),
    ),

    import_statement: $ => seq(
      'import',
      field('module', $._dotted_name),
      optional(seq('as', field('alias', $.identifier))),
    ),

    import_from_statement: $ => seq(
      'from',
      field('module', $._dotted_name),
      'import',
      seq($.from_import_item, repeat(seq(',', $.from_import_item))),
    ),

    from_import_item: $ => seq(
      field('name', $.identifier),
      optional(seq('as', field('alias', $.identifier))),
    ),

    _dotted_name: $ => sep1($.identifier, '.'),

    return_statement: $ => prec.right(seq('return', optional($.expression))),

    break_statement: $ => 'break',

    continue_statement: $ => 'continue',

    defer_statement: $ => seq('defer', $.expression),

    assignment: $ => seq(
      field('left', $.lvalue),
      '=',
      field('right', $.expression),
    ),

    lvalue: $ => seq(
      $.identifier,
      repeat(choice(
        seq('.', $.identifier),
        seq('[', $.expression, ']'),
      )),
    ),

    expression_statement: $ => $.expression,

    extern_function_definition: $ => seq(
      'extern',
      'def',
      field('name', $.identifier),
      optional($.type_parameters),
      field('parameters', $.parameters),
      '->',
      field('return_type', $.type),
    ),

    function_definition: $ => seq(
      optional(field('modifier', choice('export', 'const'))),
      'def',
      field('name', $.identifier),
      optional($.type_parameters),
      field('parameters', $.parameters),
      optional(field('return_type', seq('->', $.type))),
      ':',
      field('body', $._suite),
    ),

    parameters: $ => seq('(', commaSep($.parameter), ')'),

    parameter: $ => choice(
      seq(optional('mut'), field('name', $.identifier), ':', field('type', $.type)),
      seq(optional('mut'), 'self'),
    ),

    struct_definition: $ => seq(
      'struct',
      field('name', $.identifier),
      optional($.type_parameters),
      ':',
      $._record_suite,
    ),

    enum_definition: $ => seq(
      'enum',
      field('name', $.identifier),
      ':',
      $._record_suite,
    ),

    union_definition: $ => seq(
      'union',
      field('name', $.identifier),
      ':',
      $._record_suite,
    ),

    _record_suite: $ => choice(
      alias($._record_statements, $.block),
      seq($._indent, alias($._record_block, $.block)),
      alias($._newline, $.block),
    ),

    _record_block: $ => seq(repeat($._record_statement), $._dedent),

    _record_statement: $ => choice(
      $._record_statements,
      $.function_definition,
      $.decorated_definition,
    ),

    _record_statements: $ => seq(
      sep1($._record_simple_member, ';'),
      optional(';'),
      $._newline,
    ),

    _record_simple_member: $ => choice(
      $.field_declaration,
      $.enum_variant,
    ),

    field_declaration: $ => seq(
      field('name', $.identifier),
      ':',
      field('type', $.type),
    ),

    enum_variant: $ => seq(
      field('name', $.identifier),
      optional(seq(
        '(',
        commaSep(seq(field('name', $.identifier), ':', field('type', $.type))),
        ')',
      )),
    ),

    if_statement: $ => seq(
      'if',
      field('condition', $.expression),
      ':',
      field('consequence', $._suite),
      repeat($.elif_clause),
      optional(field('alternative', $.else_clause)),
    ),

    elif_clause: $ => seq(
      'elif',
      field('condition', $.expression),
      ':',
      field('consequence', $._suite),
    ),

    else_clause: $ => seq('else', ':', field('body', $._suite)),

    while_statement: $ => seq(
      'while',
      field('condition', $.expression),
      ':',
      field('body', $._suite),
    ),

    for_statement: $ => seq(
      'for',
      field('left', choice($.identifier, $.pair_pattern)),
      'in',
      field('right', $.expression),
      ':',
      field('body', $._suite),
    ),

    pair_pattern: $ => seq(
      '(',
      field('key', $.identifier),
      ',',
      field('value', $.identifier),
      ')',
    ),

    match_statement: $ => seq(
      'match',
      field('subject', $.expression),
      ':',
      $._match_block,
    ),

    _match_block: $ => choice(
      seq($._indent, repeat1($.case_clause), $._dedent),
      alias($._newline, $.block),
    ),

    case_clause: $ => seq(
      'case',
      field('pattern', $._pattern),
      optional(field('guard', $.guard)),
      ':',
      field('consequence', $._suite),
    ),

    guard: $ => seq('if', field('condition', $.expression)),

    unsafe_statement: $ => seq('unsafe', ':', field('body', $._suite)),

    decorated_definition: $ => seq(
      repeat1($.attribute),
      field('definition', choice($.function_definition, $.struct_definition)),
    ),

    attribute: $ => seq(
      '@',
      field('name', $.identifier),
      optional(field('arguments', $.attribute_arguments)),
      $._newline,
    ),

    attribute_arguments: $ => seq('(', commaSep1($.expression), ')'),

    type_parameters: $ => seq(
      '[',
      commaSep1($.type_parameter),
      ']',
    ),

    type_parameter: $ => seq(
      field('name', $.identifier),
      optional(seq(':', field('width', 'int'))),
    ),

    type_arguments: $ => seq('[', commaSep1($.type_argument), ']'),

    type_argument: $ => choice($.type, $.integer),

    type: $ => choice(
      $.primitive_type,
      $.generic_type,
      $.array_type,
      $.slice_type,
      $.ref_type,
      $.fn_type,
      $.identifier,
    ),

    primitive_type: $ => choice(
      'int', 'i8', 'i16', 'i32', 'i64',
      'u8', 'u16', 'u32', 'u64',
      'f32', 'f64', 'str', 'bool', 'nil', 'bytes',
      'Arena', 'Allocator', 'Mutex', 'Atomic',
    ),

    generic_type: $ => seq(
      field('name', $.identifier),
      $.type_arguments,
    ),

    array_type: $ => seq(
      '[',
      field('element', $.type),
      ';',
      field('length', choice($.integer, $.identifier)),
      ']',
    ),

    slice_type: $ => seq('[', field('element', $.type), ']'),

    ref_type: $ => seq('&', optional('mut'), field('inner', $.type)),

    fn_type: $ => seq(
      $.fn_word,
      '(',
      commaSep($.type),
      ')',
      '->',
      field('return_type', $.type),
    ),

    fn_word: $ => alias($.identifier, $.fn),

    expression: $ => choice(
      $.binary_expression,
      $.not_operator,
      $.unary_operator,
      $._primary_expression,
    ),

    binary_expression: $ => choice(
      prec.left(PREC.OR, seq(field('left', $.expression), field('operator', 'or'), field('right', $.expression))),
      prec.left(PREC.AND, seq(field('left', $.expression), field('operator', 'and'), field('right', $.expression))),
      prec.left(PREC.COMPARE, seq(field('left', $.expression), field('operator', choice('==', '!=', '<', '<=', '>', '>=')), field('right', $.expression))),
      prec.left(PREC.SUM, seq(field('left', $.expression), field('operator', choice('+', '-')), field('right', $.expression))),
      prec.left(PREC.PRODUCT, seq(field('left', $.expression), field('operator', choice('*', '/', '%')), field('right', $.expression))),
    ),

    not_operator: $ => prec(PREC.NOT, seq('not', field('operand', $.expression))),

    unary_operator: $ => prec(PREC.UNARY, seq('-', field('operand', $._primary_expression))),

    _primary_expression: $ => choice(
      $.call,
      $.index_expression,
      $.field_expression,
      $.try_expression,
      $.identifier,
      $.integer,
      $.float,
      $.string,
      $.boolean,
      $.nil,
      $.list,
      $.dict,
      $.struct_literal,
      $.lambda,
      $.macro_call,
      $.parenthesized_expression,
    ),

    call: $ => prec(1, seq(
      field('function', $._primary_expression),
      field('arguments', $.arguments),
    )),

    arguments: $ => seq('(', commaSep(choice($.expression, $.array_type, $.slice_type)), ')'),

    index_expression: $ => seq(
      $._primary_expression,
      '[',
      field('index', choice(commaSep1($.expression), $.slice_range, $.array_type, $.slice_type)),
      ']',
    ),

    slice_range: $ => seq(
      field('start', $.expression),
      '..',
      field('end', $.expression),
    ),

    field_expression: $ => seq(
      $._primary_expression,
      '.',
      field('field', $.identifier),
    ),

    try_expression: $ => seq($._primary_expression, '?'),

    list: $ => seq('[', commaSep($.expression), ']'),

    dict: $ => seq('{', commaSep(seq($.expression, ':', $.expression)), '}'),

    struct_literal: $ => seq(
      field('name', $.identifier),
      optional($.type_arguments),
      '{',
      commaSep(seq(field('field', $.identifier), ':', field('value', $.expression))),
      '}',
    ),

    lambda: $ => seq(
      $.fn_word,
      '(',
      commaSep($.parameter),
      ')',
      optional(seq('->', field('return_type', $.type))),
      optional($.capture_clause),
      ':',
      field('body', choice($._suite, $._lambda_open_suite)),
    ),

    _lambda_open_suite: $ => alias($._open_statements, $.block),

    _open_statements: $ => seq(
      sep1($._simple_statement, ';'),
      optional(';'),
    ),

    capture_clause: $ => seq(
      'capture',
      commaSep1(seq('&', 'mut', field('name', $.identifier))),
    ),

    macro_call: $ => seq(
      field('name', $.identifier),
      '!',
      $.arguments,
    ),

    parenthesized_expression: $ => seq('(', $.expression, ')'),

    _pattern: $ => choice(
      $.variant_pattern,
      $.constructor_pattern,
      $.literal_pattern,
      $.pattern_binding,
      $.wildcard_pattern,
    ),

    literal_pattern: $ => choice(
      $.integer,
      $.float,
      $.string,
      $.boolean,
      $.nil,
      seq('-', choice($.integer, $.float)),
    ),

    pattern_binding: $ => $.identifier,

    wildcard_pattern: $ => '_',

    variant_pattern: $ => seq(
      field('enum', $.identifier),
      '.',
      field('variant', $.identifier),
      optional(seq('(', commaSep($._pattern), ')')),
    ),

    constructor_pattern: $ => seq(
      field('constructor', $.identifier),
      '(',
      commaSep($._pattern),
      ')',
    ),

    integer: $ => token(/[0-9]+(i(8|16|32|64)|u(8|16|32|64))?/),

    float: $ => token(/[0-9]+\.[0-9]+([eE][+-]?[0-9]+)?(f32)?/),

    string: $ => token(seq('"', repeat(choice(/[^"\\\r\n]/, /\\./)), '"')),

    boolean: $ => choice('true', 'false'),

    nil: $ => 'nil',

    identifier: $ => /[A-Za-z_][A-Za-z0-9_]*/,
  },
});

function commaSep(rule) {
  return optional(commaSep1(rule));
}

function commaSep1(rule) {
  return seq(rule, repeat(seq(',', rule)), optional(','));
}

function sep1(rule, sep) {
  return seq(rule, repeat(seq(sep, rule)));
}
