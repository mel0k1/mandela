# The Mandela Language Specification — v2.0.0

Status: frozen core, v2.0.0. The compiler is self-hosted — `src/main.mnd`
compiles itself, with `bootstrap/mandela.py` as the python-hosted first
stage and `bootstrap/codegen.py` behind the direct machine-code backend.
The core syntax and semantics recorded here are frozen as of 2.0.0
(see COMPAT.md); changes after 2.0 are additive: new stdlib modules,
new built-ins, tooling.

Mandela is a statically typed, indentation-based language: a compact syntax on
the surface, strict static checking underneath, and native machine code at the
end of the build.

## 1. Lexical structure

### 1.1 Source files

Source files are UTF-8 text with the `.mnd` extension. Statements are separated
by newlines; blocks are defined by indentation (4 spaces per level is
conventional, any consistent width is accepted). Tabs count as 4 columns.
Blank lines and comment-only lines carry no indentation significance.
A `\r\n` sequence is treated as a newline: the carriage return is stripped
before the line is tokenized, so files edited with Windows line endings
compile exactly like files with bare `\n`.

### 1.2 Comments

A comment starts with `#` and extends to the end of the line. There are no
block comments and no docstrings.

### 1.3 Identifiers and keywords

Identifiers match `[A-Za-z_][A-Za-z0-9_]*`. The reserved words are:

```text
def  return  if  elif  else  while  for  in  let  mut  struct
true  false  nil  and  or  not  break  continue  unsafe
import  from  as  match  case  enum  defer  union  const  macro
```

### 1.4 Operators and punctuation

```text
+  -  *  /  %  =  ==  !=  <  <=  >  >=  ->  (  )  [  ]  {  }  ,  :  .  ;  ..  &
@  !
```

`@` introduces a declaration attribute; `!` marks a macro call.

### 1.5 Literals

- Integer: `[0-9]+`, signed 64-bit. A literal above 2^63−1 wraps in two's
  complement, so `9223372036854775808` denotes `int64` min; the interpreter
  and native builds agree on this.
- Floating point: `[0-9]+.[0-9]+` with an optional exponent
  `([eE][+-]?[0-9]+)?`, IEEE 754 binary64. `2.` and `.5` are not floats —
  the dot requires digits on both sides. There are no hexadecimal or
  underscore forms. A float literal may carry the width suffix `f32`
  (`2.5f32`, `1.5e-10f32`); the suffix must end the token, so `2.5f32x`
  reads as a float followed by an identifier. Without the suffix a float
  literal is `f64`.
- String: `"..."` with escapes `\n \t \r \0 \" \\`. Strings do not span lines.
- Booleans: `true`, `false`. Unit: `nil`.

## 2. Types

| Type | Description |
| --- | --- |
| `int` | Signed 64-bit integer. Division `/` and remainder `%` truncate toward zero. Overflow wraps in two's complement. |
| `i8` `i16` `i32` `i64` | Fixed-width signed integers with the same truncating division and two's-complement wrap-around at their width. |
| `f64` | IEEE 754 double-precision float; see §12. |
| `u8` `u16` `u32` `u64` | Fixed-width unsigned integers; arithmetic wraps modulo 2^width, `u64` keeps the full unsigned range. |
| `str` | Immutable string. Indexing yields a one-character string. In native builds strings are byte sequences, so string offsets and lengths are reliable for ASCII input in v0.5. |
| `bool` | `true` or `false`. Conditions must be `bool`; there is no truthiness coercion. |
| `nil` | The unit-ish value `nil`, returned by functions without `->`; the empty value of `ptr[T]` (§9) and struct types (§5). |
| `list[T]` | Growable array of `T`. Empty literals require an annotation: `let a: list[int] = []`. |
| `[T; N]` | Fixed-length array of `N` elements of `T`; see §2.1. |
| `[T]` | Slice: a length-carrying view over an array or another slice; see §2.2. |
| `&T` / `&mut T` | Borrowed reference to a struct, array, slice, list or dict, read-only or mutable; see §2.3. |
| `own[T]` | Owned heap buffer with deterministic release through `own_free`; see §9.4. |
| `f32` | IEEE 754 binary32 float; every operation rounds once at single precision; see §12. |
| `dict[K, V]` | Insertion-ordered map from `K` keys to `V` values; see §7. |
| `ptr[T]` | Raw pointer to `T` slots; see §9. `nil` is the null pointer. |
| `Arena` | A memory region; pointers are allocated from it and released together; see §9. |
| `struct` | Nominal record type defined in source; see §5. |

There is no implicit conversion between any two types. In particular an
integer never becomes a float on its own: `let x: f64 = 2` is `E0308` — write
`2.0`, or convert explicitly with `f64(2)`. A bare numeric literal is the
one chameleon: in a slot of fixed width or `f32` it adopts the slot's type
when the value fits. The other exception is §2.2: an array coerces to its
slice type where a slice is expected.

### 2.1 Fixed-length arrays

`[T; N]` is a sequence of exactly `N` values of one type `T`; `N` is a
positive integer constant written in the type itself (`[int; 3]`,
`[u8; 16]`, `[[f64; 2]; 2]` for nested arrays). A literal filling an
array slot must carry exactly `N` elements of `T`, and the checker
rejects the program otherwise: a wrong count is `E0308`, a wrong
element type is `E0308`, and a length that is not a positive integer
constant makes the whole type invalid (`E0435`).

```text
let a: [int; 3] = [1, 2, 3]     # three ints
a[1] = 20                       # bounds-checked store
print(a[1])                     # 20
print(len(a))                   # 3
let g: [[int; 2]; 2] = [[1, 0], [0, 1]]
print(g[1][0])                  # 0
for v in a:                     # elements in order
    print(v)
```

- `len(a)` returns `N`; `for` iterates the elements in order; `==` and
  `!=` compare two arrays of the same type element by element, so two
  arrays holding equal elements are equal.
- Arrays share the list semantics: an assignment or an argument copies
  the handle, not the slots, so mutations through one name are visible
  through every alias, and spawn/join pass an array by reference like
  any collection.
- Arrays are checked, not unsafe: every access reports
  `index out of bounds: the len is N but the index is I` and traps.
- Arrays refuse to grow: `push`, `pop`, `map`, `filter` and `sort`
  expect a `list` and reject `[T; N]` (`E0308`); the length never
  changes after the literal.
- Arrays sit in every typed slot: variables, parameters, return types,
  struct fields (a generic field like `data: [T; 4]` substitutes like
  any other type), list elements and dict values. An array literal
  inside another composite literal has no slot type to adopt, so a
  nested literal takes its type from an annotated binding.
- `nil` never substitutes for an array, and arrays do not cross the
  FFI boundary.

### 2.2 Slices

A slice is a view with a length over an array or another slice. The type
is `[T]` — bracket-led like an array, but without the length. A slice has
no literal: the only way to make one is range indexing,

```text
let a: [int;6] = [10, 20, 30, 40, 50, 60]
let s = a[1..4]        # a view of 20, 30, 40
let t = s[1..2]        # a view of 30, watching the same slots
```

- Both bounds are `int`; the creation checks `0 <= lo <= hi <= len` and
  panics otherwise: `slice start 2 is greater than end 1` or
  `slice bounds: the len is 3 but the range is 1..5`.
- The slice carries its own length: `len(s)` counts the window, indexing
  checks against the window (`index out of bounds: the len is 2 but the
  index is 2`), `for` walks the window's elements.
- A slice borrows the base slots: writing `s[0] = 21` changes the array,
  and a write to the array shows through every slice of it. Assignment
  copies the view, not the slots.
- `==` compares element by element; slices of different lengths are not
  equal, the comparison is not an error.
- An array coerces to `[T]` implicitly where a slice is expected: in an
  argument (`def f(w: [f64])` called with `[f64;4]`), a return type and
  an annotation. The view keeps the whole length. The reverse needs an
  explicit step — a slice never becomes an array.
- Lists do not slice: they grow, and a view over reallocating storage
  would dangle. `push`, `pop`, `map`, `filter` and `sort` reject slices
  like arrays.
- Slices sit in struct fields, list elements and dict values, and
  spawn/join pass them by reference like any collection.

### 2.3 References and borrowing

A function may take a borrowed reference instead of a value: `&T` reads
without writing, `&mut T` reads and writes. `T` must be a type the
runtime already passes as a shared handle — a struct, an array, a slice,
a list or a dict — so borrowing allocates nothing and copies nothing:

```text
def bump(a: &mut Acc, by: int):
    a.total = a.total + by

def peek(a: &Acc) -> int:
    return a.total

def fill(buf: &mut [int;4]):
    buf[0] = 1

bump(a, 5)             # the argument names a place, no `&` at the call
peek(a)
fill(arr)
```

- The argument must name a place rooted in a variable: a bare name, a
  field chain or an index chain (`a`, `a.b`, `a.b[i]`). A literal, a
  call result or any other temporary is `E0597`.
- A `&mut` argument needs a mutable root: borrowing an immutable
  binding is `E0596`.
- One call may hold two immutable borrows of the same root, but never
  two mutable ones and never a mutable one next to an immutable one:
  both are `E0499`. Roots compare by the variable name, so `f(a.b, a.c)`
  counts as one root and is rejected even though the fields are
  disjoint.
- Inside the callee, a `&T` parameter is read-only: an assignment to its
  fields or elements, and a call of a `mut self` method on it, is
  `E0595`. Rebinding the parameter name itself stays a local change.
- `&int` and other scalar borrows are rejected (`E0598`): scalars have
  no handle to share. References do not nest (`&&T` is `E0598`).
- References live only in parameter types. A `&T` in a `let` annotation,
  a return type, a struct field, an element type or an `extern`
  declaration is `E0624`, and a function with reference parameters
  cannot cross a spawn boundary (`E0625`).
- At runtime a reference is the same handle the callee would have
  received anyway; the borrow rules are compile-time discipline, not a
  runtime mechanism.

## 3. Declarations

```text
let x = 10                     # immutable, type inferred
let mut x = 10                 # mutable
let x: int = 10                # explicit annotation
let a: list[int] = []          # empty list needs an annotation
let d: dict[str, int] = {}     # empty dict needs an annotation
```

Every variable must be declared with `let` before assignment. Re-declaring a
name with a new `let` shadows it. Assignment to a name declared without `mut`
is an error (`E0384`). Loop variables and parameters are immutable.

### 3.1 `const` bindings

```text
const SIZE = 10                 # immutable compile-time constant
const NAME: str = "n" + str(7)  # annotation checked against the folded value
const W = 2 < 3 and not false   # arithmetic, comparisons, logic all fold
```

- A `const` initializer must fold to an `int`, `bool` or `str` value at
  compile time (`E0633` otherwise). The fold runs a small interpreter over
  the initializer: literals, arithmetic (`+`, `-`, `*`, `/`, `%` with
  truncating division), comparisons, `and`/`or`/`not`, string
  concatenation, and the pure built-ins `len`, `ord`, `chr`, `abs`, `str`.
- Division or remainder by zero in a constant expression is `E0636`; an
  evaluation that exceeds the step or recursion budget is `E0637`.
- A constant is usable wherever the name is visible: in expressions, in
  array lengths (`let buf: [int; SIZE]`) and as a const type argument.
  Imported constants carry their folded value across `from` imports.
- Assignment to a constant is `E0384` (it is never mutable).

### 3.2 Macros

```text
macro sq(x) = x * x
macro greet(name) = "hello, " + name + "!"
macro hyp(a, b) = sq!(a) + sq!(b)

let n = sq!(6)          # 36
const FOLDED = sq!(3)   # folds to 9 at compile time
```

- A macro is a top-level declaration: `macro name(p1, p2) = <expression>`.
  The body is a single expression without `fn` lambdas (`E0645` otherwise)
  and may reference its parameters, top-level names (functions, constants,
  enums, modules) and built-ins.
- A call is `name!(args)`. Expansion rewrites the call node into a clone of
  the body with parameter references replaced by the argument expressions,
  before the checker runs, so the expansion is type checked like ordinary
  code and costs nothing at runtime.
- Hygiene: identifiers of the body resolve at the definition site. A local
  of the caller with the same name as a top-level name used by the body
  does not capture the expansion; the expanded references stay global.
- Arguments are substituted as expressions: an argument used twice in the
  body is evaluated twice, so an argument with side effects should be
  bound to a `let` by the caller first.
- Macros are module-local: `name!` resolves only against the macros of the
  current module (`E0646` otherwise) and cannot cross `import`. A name may
  denote either a macro or a function, not both (`E0644`, `E0428`).
- Arity is exact (`E0061`). An expansion chain longer than 64 nested
  expansions is rejected as a suspected recursive macro (`E0649`).

### 3.3 Attributes on declarations

```text
@packed
struct P:
    a: u8
    b: u32

@inline
def fast(a: int, b: int) -> int:
    return a + b

@noinline
@deprecated
def old_path() -> int:
    return 1

struct Vec:
    x: int
    y: int

    @inline
    def len2(self) -> int:
        return self.x * self.x + self.y * self.y
```

- One attribute per line, directly above the declaration. The known
  attributes are `packed`, `align`, `inline`, `noinline`, `deprecated`;
  anything else is a parse error.
- `packed` and `align(N)` apply to structs only (see section 5).
- `inline` and `noinline` apply to functions and methods and carry into
  the emitted C (`static inline`, `__attribute__((noinline))`); combining
  them on one declaration is `E0650`.
- `deprecated` applies to functions and methods; every call site produces
  a `warning: use of deprecated function` diagnostic that rides the usual
  warning machinery (module cache replays it).
- Attributes on any other declaration kind are a parse error.

## 4. Functions

```text
def add(a: int, b: int) -> int:
    return a + b
```

- Parameter annotations are mandatory. The return annotation is optional.
- A function with no `->` returns `nil` and may only use bare `return`.
- Functions are hoisted: they may be called before their definition and may
  recurse. Redefining a name is `E0428`.
- Top-level `let` declarations are globals; functions may read and (if declared
  `mut`) assign them.

### 4.1 Generic functions

```text
def swap[T](a: T, b: T) -> list[T]:
    return [b, a]

let r: list[int] = swap[int](1, 2)
```

- Type parameters are declared in square brackets after the function name and
  shadow any existing type of the same name inside the body.
- Type arguments are explicit at every call site: `swap[int](1, 2)`. Calling a
  generic function with the wrong count, or supplying a type argument that is
  not a type, is `E0107`; `E0412` for a non-type argument.
- Inference exception (v4.3): a call with no type arguments at all no longer
  fails outright. The checker walks the arguments and, for every formal
  parameter whose type is a bare non-const type parameter (`x: T`), binds `T`
  to the whole argument type. The binding is exact and top-level only: a
  parameter `list[T]` does not infer from a `list[int]` argument, and
  `nil`, placeholder types (`list[_]`, `ptr[_]`, ...) and invalid types bind
  nothing. If every type parameter is bound, the call proceeds exactly as if
  the arguments had been written explicitly; if some parameter stays
  unbound, the call is `E0107` as before. Conflicting candidates are also
  `E0107` - e.g. two parameters `T` with the first argument an `int` and the
  second a `str` report "cannot infer type arguments: `T` is bound to both
  `int` and `str`" instead of silently taking the first binding. Const type
  parameters are never inferred.
- The checker substitutes the type arguments into the signature at the call
  site: every parameter and the return type are re-checked under the
  substitution (`E0308` on mismatch). Substitution descends into
  function-typed signatures: a parameter declared `fn(T) -> T` under
  `apply[int]` reads `fn(int) -> int` at the call site, and nested
  `fn` signatures substitute recursively (v4.0).
- A `fn`-typed parameter is callable inside a generic body: the call is
  checked against the substituted signature (v4.0). Inside a generic
  body a type parameter unifies with any argument type — an integer
  literal passed against `T` fixes `T := int` for that expression
  (`E0308` still fires when two concrete types disagree).
- Polymorphic recursion is rejected: a generic function called inside
  its own body with type arguments different from its own formal
  parameters is `E0657` (a growing cycle in the flow-of-types has no
  finite set of instantiations). Plain self-recursion with the same
  type arguments stays legal. Mutual recursion between generic
  functions is checked the same way (v4.4): the checker builds the
  call graph among generic bodies, and a cycle in which the type
  arguments change along any edge - directly, or through a mapping
  such as `F[T] -> G[T] -> F[list[T]]` - is `E0657` naming the cycle
  path (`F -> G -> F`). A cycle whose edges only relabel the formal
  parameters - `F[T] -> G[T] -> F[S]`, or a swapped two-parameter
  `F[A, B] -> G[B, A] -> F[D, C]` - keeps a finite set of
  instantiations and stays legal.
- Inside the body a value of type parameter type supports only operations
  valid for every type: assignment, `==` / `!=` against the same parameter
  (v4.4: or against a literal), passing it to another parameter of the same
  type, and returning it. Since v4.4 the arithmetic and ordering operators
  `+ - * / % < > <= >=` also apply when both operands are the same bare
  type parameter, or one operand is the parameter and the other a literal
  (`acc = acc + x` accumulates over `T`). The operator is not resolved at
  the call site: the body is compiled once against dynamic values, and at
  instantiation time the concrete type must support the operator. Since
  v4.5 the checker records every operator applied to a bare type parameter
  while checking the generic body and validates the recorded set against
  the concrete type at every instantiation, so an unsupported substitution
  is a compile-time error at the call site (`E0369`: "type `str` does not
  support operator `+` (used in the body of `sum[T]`)") instead of a
  mid-run panic. The capability table mirrors the concrete-typed operator
  rules: `int`, `f32`, `f64` and the fixed-width integers support the
  arithmetic and ordering set, while `str`, `bool`, `list[T]` and
  `dict[K,V]` support `==` / `!=` only (concatenating or ordering a type
  parameter bound to `str` is rejected; build strings concretely).
  Instantiations
  with types outside the table (pointers, generic structs, placeholders
  such as `list[_]`) skip the validation and keep the dynamic behavior.
  The native backend applies the same table while monomorphizing and
  rejects the build with the same message. Literal shapes are still
  unchecked: mixing an `int` literal with a `T` bound to `f64` fails the
  same way a concrete-typed program does, so keep literal shapes in sync
  with the instantiation. Indexing, methods and unary operators on a type
  parameter stay rejected.
- The runtime is dynamically typed: one body serves every substitution. Type
  parameters are a checker-time contract only.
- Generic functions are imported like ordinary ones; each importing module
  states its own type arguments at the call.

### 4.2 Function values and closures

```text
def apply(f: fn(int, int) -> int, x: int, y: int) -> int:
    return f(x, y)

let g = add
print(apply(g, 2, 3))

let adder = fn(x: int) -> int: return x + 10
```

- A function used without a call is a value: `let g = add`. Its type is
  `fn(T1, ..., Tn) -> R`; a function declared with no `->` has return type
  `nil`, written `fn(...) -> nil`.
- Function types are annotations: parameters of type `fn(...)` receive
  functions, and functions may return functions.
- A lambda is an anonymous function expression: `fn(x: int) -> int: body`,
  with the same two block forms as `def`. Parameter annotations are
  mandatory. A lambda with no parameters must declare `-> R`, otherwise the
  sequence would be read as a call.
- Any expression of function type may be called: a name (`g(1, 2)`), an
  index (`fns[0](10)`), a call result (`make_adder(5)(1)`).
- Calling a value that is not a function is `E0618`; comparing functions
  with `==` or `!=` is `E0369`; a wrong argument count or type is `E0061` /
  `E0308`.
- Built-ins cannot be used as values: `let f = print` is `E0425`. Methods
  are not first-class: `b.get` outside a call is an error.
- A lambda captures the local variables it reads from enclosing scopes by
  value, at the moment of creation. Later changes to the originals are not
  visible through the closure. Assigning to a captured variable inside the
  lambda is `E0384`; assigning to a field of a captured receiver is `E0384`
  too. A lambda that must mutate the original instead borrows it with an
  explicit `capture &mut x` clause; the borrow rules live in §34.
- Global variables are read live, not captured. Top-level functions are
  called directly and are not captured.
- A function value that is called with the wrong number of arguments panics
  at run time (the compiler rejects it first in checked programs).

### 4.6 `const` functions

```text
const def fact(n: int) -> int:
    let mut r = 1
    let mut i = 2
    while i <= n:
        r = r * i
        i = i + 1
    return r
```

- A `const def` is a normal function that can also run at compile time: a
  call whose arguments all fold is evaluated by the checker and the folded
  value participates in constant contexts (const initializers, array
  lengths, const type arguments, width slots).
- The body is restricted to `let`/`let mut`, `if`/`elif`/`else`, `while`,
  `break`, `continue`, assignments to plain local names, `return` with a
  value, and plain expressions (`E0640` names the offending statement).
  Only calls to other `const` functions and the pure built-ins are allowed
  (`E0641`).
- Parameters may be `int`, `bool`, `str` or a fixed-width integer, the
  result the same (`E0642`); a `const` function cannot be generic.
- Constant overflow in a width slot is a compile error: `let a: i8 =
  120 + 120` reports `E0635` (`constant value `240` does not fit in
  `i8``) instead of wrapping at runtime. Runtime arithmetic keeps its
  wrapping semantics; only expressions the checker can fold are checked.

## 5. Structs

A struct is a nominal record type with named fields and methods:

```text
struct Point:
    x: int
    y: int

    def dot(self, other: Point) -> int:
        return self.x * other.x + self.y * other.y

    def move_by(mut self, dx: int, dy: int):
        self.x = self.x + dx
        self.y = self.y + dy
```

- Structs are declared only at top level. Redefining a name is `E0428`.
- Fields are `name: Type` lines; a duplicate field is `E0124`.
- Values are built with a literal: `Point { x: 1, y: 2 }`. All fields must be
  given exactly once: missing is `E0063`, unknown is `E0560`, repeated is
  `E0062`, wrong value type is `E0308`.
- Struct types compose with lists and dicts: `list[Point]`,
  `dict[str, Point]`.
- Type parameters may include const parameters: `struct Mat[T, N: int]`.
  A const parameter is declared `name: int` (`E0638` for any other
  annotation) and stands for a compile-time integer. Instantiation passes
  it positionally: `Mat[int, 3]{...}`, `Mat[int, SIZE]`, and a call to a
  generic function as `dot[FOUR](a, b)` (`E0107` on arity, `E0639` when
  the argument is not an `int` constant, `E0635` when it does not fit in
  `int`).
- The substituted value rewrites every use inside the declaration: a field
  `data: [T; N]` in `Mat[int, 3]` is `[int; 3]`. Inside the body of a
  generic declaration the parameter stays symbolic and may size array
  annotations and type arguments. A const parameter is a type-level name:
  using it as a runtime value is `E0643` — read the length with `len()`.
- A lone integer literal before `(` stays an index into a container of
  function values (`fns[0](10)` calls through the index); const arguments
  therefore need a name or a second argument (`dot[4, 4]`), or the array
  literal form on structs (`Mat[3]{...}` is fine because no indexing can
  precede a literal).
- `==` / `!=` compare two values of the same struct field-by-field.
- Field access is `value.field` (`E0609` if there is no such field).
- Field assignment `value.field = e` requires the binding to be `let mut`,
  otherwise `E0384`.

A struct-typed destination accepts `nil`: a field, a variable, a parameter
or a return value whose type is a struct may hold `nil`, and `value == nil` /
`value != nil` compare a struct value with the empty one. Reading a field or
calling a method on `nil` traps at runtime. Lists and dicts never hold `nil`.

### 5.1 Methods

A `def` inside a struct body is a method. Its first parameter must be `self`
(`E0424` otherwise); `self` has the struct's type.

- Methods are called as `value.method(args)`; the checker reports `E0599` if
  no method with that name exists on the struct (or on the type, for
  non-struct receivers).
- A method that mutates `self` declares `mut self`. Inside it, assigning to
  `self.field` is allowed.
- Calling a `mut self` method on an immutable binding is `E0596`; a non-`mut`
  method cannot assign to `self.field` (`E0384`).
- Methods may call other methods through `self`; they may also call ordinary
  functions. Ordinary functions cannot be called as methods and vice versa.

### 5.2 Generic structs

```text
struct Box[T]:
    val: T
    next: Box[T]

    def get(self) -> T:
        return self.val

let b = Box[int]{val: 1, next: nil}
print(b.get())
```

- Type parameters follow the struct name; a duplicate parameter name is
  `E0403`. Fields, method signatures and method bodies may use the parameters,
  including recursively (`next: Box[T]`).
- Every use names the instantiation: `Box[int]{...}` in literals, `Box[int]`
  in annotations. A bare `Box` where a type is expected is `E0107`; a wrong
  argument count is `E0107` too.
- `Box[int]` and `Box[str]` are different types: mixing them in a comparison
  or an assignment is `E0308`.
- Field and method checks substitute the type arguments of the receiver at
  the use site: `b.get()` on `Box[int]` returns `int`, `Box[int]{val: "x"}`
  is `E0308`.
- Inside a method, `self` has the instantiated type written with the
  parameters themselves (`Box[T]`), so fields and methods of `self` check
  against the struct's own parameters. To build the receiver's type in a
  method, write the parameters explicitly: `Box[T]{val: v, next: nil}`.
- Struct-typed destinations accept `nil` under an instantiation just as for
  plain structs (`b.next == nil`).

### 5.3 Enums and pattern matching

```text
enum Color:
    red
    green

enum Shape:
    circle(r: f64)
    square(a: f64)
    point

match s:
    case Shape.circle(r):
        print(r * 2.0)
    case Shape.square(a):
        print(a)
    case Shape.point:
        print(0.0)
    case _:
        print("?")
```

- An `enum` is a nominal type with an ordered list of variants; `enum` is
  allowed only at the top level of a module. A variant carries zero or more
  named payloads: `circle(r: f64)` or bare `point`.
- A variant is built qualified by the enum name: a payload-less variant is a
  value (`Color.red`), a payload variant is a constructor call
  (`Shape.circle(1.5)`). Constructors are always qualified: bare `Shape` is
  not a value (`E0609`), and `circle` alone is not a constructor.
- The enum name is a type in annotations, including function types and list
  or dict elements (`list[Color]`, `fn(Shape) -> f64`).
- Enum values are compared with `==` / `!=` by variant and payloads;
  values of different enum types are never equal. Printing shows the
  qualified variant: `Color.red`, `Shape.circle(1.5)`.
- `match` is a statement. The subject is evaluated once; arms are tried in
  order, the first matching arm runs, the rest are skipped. Patterns:
  - literals: `5`, `-3`, `1.5`, `"a"`, `true`, `nil`;
  - variants: `Color.red`, `Shape.circle(r)`, with sub-patterns for the
    payloads in order, including nested variants (`Wrap.some(Color.red, n)`);
  - a binding: `case n:` introduces an immutable variable of the subject
    type (assigning to it is `E0384`);
  - the wildcard: `case _:`.
- A `match` must be exhaustive (`E0004`): an enum subject needs every
  variant covered or a catch-all (`_` or a binding); any other subject
  needs a catch-all. A value no arm matched panics at run time
  ("match: no arm matched the value") — reachable only through unchecked
  programs.
- Variant pattern errors: unknown variant `E0433`, wrong sub-pattern count
  `E0061`, pattern of a wrong type `E0308`. Duplicate variant names in an
  enum are `E0428`.
- Enums and `match` are supported by `mandela build`; the direct machine
  code backend rejects them with a clear error.
- Enum declarations may be imported with `from`: `from shapes import
  Shape`; module-qualified `m.Shape.red` is not supported (import the enum
  first).

## 6. Modules and packages

Every `.mnd` source file is a module. A module's top-level `def`, `struct` and
`let` declarations are private to it; other modules see only what they import.

```text
import parser                  # binds `parser`
import util.helper             # binds `util`; use util.helper.f(...)
import util.helper as h        # binds `h` = module util.helper
from parser import parse       # binds `parse` into this module
from util.nums import double as d2
```

`import` is allowed only at the top level of a module; inside a function it is
a syntax error. Modules are executed at import time: their top-level `let`
initializers and statements run once, on first import, and the resulting
values are shared by every later importer.

Resolution. A dotted path `a.b.c` maps to file `a/b/c.mnd` or to package
`a/b/c/` (a directory with `__init__.mnd`). Intermediate components are
directories; a directory without `__init__.mnd` is a namespace package and
contributes no declarations. The search order for every import is: the
directory of the importing file, then the directory of the entry program.
The first base directory under which the leaf resolves wins; all components
resolve under that same base.

Names. `import a.b` binds the top package `a`; the submodule
is reached as `a.b`. An alias (`as`) binds the imported module itself.
`from a.b import name` binds `name` directly; functions keep their signatures,
`let` values are imported read-only, and structs are imported by name — a
struct literal `Point{...}` requires the struct to be imported this way, since
qualified type names (`a.b.Point`) are not supported. Importing under
an alias binds the alias: `from geom import Point as P` allows `P{...}`.

Modules are namespaces, not values: a module name cannot be assigned, passed
or called (`E0609`, `E0618`). Struct names must be unique across all modules
of a program; two modules defining the same struct name is `E0428`.

Diagnostics:

| Code | Meaning |
| --- | --- |
| E0252 | The name is defined multiple times (import collides with an existing binding) |
| E0432 | Cannot find module / circular import |
| E0433 | Could not find `name` in module |

An import that is never used produces a warning (`unused import`), which does
not fail the build. Prefixing the binding with `_` suppresses it.

## 7. Dictionaries

`dict[K, V]` is an insertion-ordered map. `K` is `str` or `int`; `V` is any
type.

```text
let mut stock: dict[str, int] = {"apples": 3, "bananas": 5}
let by_id: dict[int, str] = {1: "one", 2: "two"}
```

- A literal is `{ key: value, ... }`; trailing commas are allowed. All keys
  must have one type and all values must have one type (`E0308` otherwise).
  A key type other than `str`/`int` is rejected (`E0308`).
- An empty literal needs an annotation: `let d: dict[str, int] = {}`
  (`E0282` otherwise).
- Reading is `d[k]` (`E0308` if the key type is wrong); a missing key panics:
  `panic: no key `x` in dict`.
- Writing is `d[k] = v`; a missing key is inserted at the end. Dict contents
  are mutable in place regardless of the binding's `mut`.
- A repeated key in a literal keeps the last value.
- `for k in d` iterates the keys in insertion order.
- `len(d)` returns the number of live entries.
- `==` / `!=` compare two dicts of the same type by contents.
- Dicts nest freely: `dict[str, list[int]]`, `dict[int, dict[str, int]]`.

### 6.1 Dictionary methods

| Method | Signature | Notes |
| --- | --- | --- |
| `d.keys()` | -> list[K] | Snapshot of the keys in insertion order. |
| `d.values()` | -> list[V] | Snapshot of the values. |
| `d.has(k)` | K -> bool | `true` when the key is present. |
| `d.remove(k)` | K -> bool | Removes and returns `true` on success; requires `let mut` (`E0596`). |

## 8. Methods on built-in types

String values have built-in methods:

| Method | Signature | Notes |
| --- | --- | --- |
| `s.upper()` / `s.lower()` | -> str | ASCII case folding. |
| `s.trim()` | -> str | Strips whitespace on both ends. |
| `s.split(sep)` | str -> list[str] | Empty separator panics. |
| `s.contains(sub)` | str -> bool | |
| `s.starts_with(p)` / `s.ends_with(p)` | str -> bool | |
| `s.replace(old, new)` | str, str -> str | Empty `old` panics. |
| `s.find(sub)` | str -> int | First character index or `-1`. |
| `s.substr(start, len)` | int, int -> str | Character offsets, clamped. |
| `s.repeat(n)` | int -> str | `n <= 0` yields an empty string. |
| `s.chars()` | -> list[str] | One-character strings per code point. |

Wrong argument types are `E0308`, wrong arity is `E0061`. The standalone
`split(s, sep)` and `substr(s, start, len)` built-ins remain and behave
identically.

### 8.1 Unicode strings

Strings are byte sequences holding UTF-8, and all character addressing is in
Unicode code points, both in the interpreter and in the native runtime:

```text
let s = "привет"
print(len(s))          # 6 characters, not 12 bytes
print(s[0])            # п
print(substr(s, 3, 3)) # вет
print(s.find("ив"))    # 2
for c in s:            # iterates code points: п р и в е т
    print(c)
print(s.chars()[2])    # и
```

- `len`, indexing, `substr`, `find` and `chars` count and address code
  points; `for c in s` yields one-character strings per code point. An out
  of range index panics with the character count.
- `chr` encodes a code point to UTF-8 and `ord` decodes the first code
  point; `"🌍"[0]` is the full emoji, `len("🌍")` is 1.
- Concatenation, `==`, `<`, `split`, `replace`, `contains`, `starts_with`
  and `ends_with` work on bytes, which for valid UTF-8 matches code point
  semantics: byte order equals code point order, and a byte pattern cannot
  match inside a multi-byte character.
- `upper`, `lower` and `trim` fold and strip ASCII only; case mapping of
  non-ASCII text is not part of v1.0.
- The direct machine-code backend keeps byte semantics and rejects
  `map`/`filter`/`sort`; `mandela build` is the supported native path.

### 8.2 map, filter and sort

```text
let ns = [5, 3, 8]
print(map(ns, fn(x: int) -> int: return x * 2))       # [10, 6, 16]
print(filter(ns, fn(x: int) -> bool: return x > 3))   # [5, 8]
print(sort(ns))                                        # [3, 5, 8]
```

- `map(lst, f)` returns a new list of `f` applied to each element; the
  result element type is the return type of `f`.
- `filter(lst, pred)` returns a new list of the elements for which `pred`
  returns `true`; the predicate must have return type `bool`.
- `sort(lst)` returns a new list ordered ascending; elements must be
  `int`, `f64` or `str` (`E0308` otherwise). The order is stable, ties keep
  their original order; strings compare by code point.
- The function argument is any `fn` value: a lambda, a closure capturing
  locals by value, or a named function reference. Wrong element types,
  arities or return types are `E0308`.
- All three work on any list, including empty lists and lists of enums or
  structs (for `map`/`filter`).

## 9. Pointers, arenas, allocators, unions and `unsafe`

Mandela has no garbage collector. Bulk memory is managed explicitly:
region-based arenas own most allocations, `own[T]` (§9.4) releases single
buffers deterministically, and `stack_alloc` (§9.5) carves buffers out of
the C stack. Through v1.32 every access was checked and the language had
no undefined behaviour; from v1.33 `unsafe` means unchecked bounds (§9.3),
so an out-of-bounds access inside an `unsafe` block is undefined
behaviour on native builds. Null and freed-arena traps stay
deterministic.

### 9.1 Allocation

| Function | Signature | Notes |
| --- | --- | --- |
| `alloc(n, fill)` | int, T -> ptr[T] | `n` slots from the process-wide arena, each initialized with a copy of `fill`. The element type is inferred from `fill`. |
| `arena_new()` | -> Arena | Creates a fresh arena. |
| `arena_alloc(a, n, fill)` | Arena, int, T -> ptr[T] | Like `alloc`, but the slots live in `a`. |
| `arena_free(a)` | Arena -> int | [unsafe] Releases every allocation made in `a` and returns the number of slot bytes it had accounted (`16` per slot). |
| `own_new(n, fill)` | int, T -> own[T] | `n` malloc-backed slots, each a copy of `fill`; released only by `own_free`; see §9.4. |
| `own_free(o)` | own[T] -> nil | Releases the slots immediately; a later use or a second release traps; see §9.4. |
| `stack_alloc(n, fill)` | int, T -> ptr[T] | `n` slots carved from the C stack of the current frame; must not escape the function; see §9.5. |
| `alloc_new(a)` | Arena -> Allocator | Binds a user allocator to the arena `a`; see §9.6. |
| `alloc_alloc(al, n, fill)` | Allocator, int, T -> ptr[T] | Like `alloc`, but the slots are carved from the arena behind `al`; see §9.6. |
| `alloc_total(al)` | Allocator -> int | Slot bytes the underlying arena has accounted so far; see §9.6. |
| `alloc_reset(al)` | Allocator -> int | [unsafe] Releases the arena's chunks and returns the bytes released since the previous reset; see §9.6. |
| `alloc_free(al)` | Allocator -> int | [unsafe] Frees the underlying arena and returns its total; see §9.6. |
| `union_active(u)` | union -> str | The name of the active member of a union value; see §9.7. |
| `ptr_len(p)` | ptr[T] -> int | Number of slots of the underlying allocation. |
| `is_null(p)` | ptr[T] -> bool | `true` for the null pointer. |

`nil` is the null pointer: it converts to any `ptr[T]` and compares equal to
itself. A negative length panics; `alloc(4, nil)` needs the target type to be
known (`E0282` otherwise).

### 9.2 Operations

```text
let p: ptr[int] = alloc(4, 0)   # four zero slots
p[2] = 41                       # store (unsafe)
print(p[2] + 1)                 # load (unsafe)
let q = p + 2                   # view two slots forward; `q[0]` is `p[2]`
let r = q - 1                   # views share the allocation
```

- Indexing a pointer reads/writes the slot at `view.offset + index`; the
  bounds check reports the absolute slot: for a 2-slot pointer,
  `p[3]` panics with `index out of bounds: the len is 2 but the index is 3`.
- `p + i` and `p - i` shift the view by `i` slots without checking bounds;
  only dereferencing checks. Views are values: they compare equal when they
  share the allocation and the offset (`p == p + 0`).
- `print` formats a pointer as `<ptr>` and an arena as `<arena>`; addresses
  are never shown, so output is reproducible.
- Pointers nest (`ptr[ptr[int]]`) and compose with lists, dicts and structs
  (`list[ptr[Node]]`, a `next: ptr[Node]` field for linked structures).

### 9.3 `unsafe`

Operations that read or write memory manually must sit inside an `unsafe`
block:

```text
unsafe:
    p[0] = 1
    print(p[0])
    print(arena_free(a))
```

An unsafe operation outside the block is `E0133`: indexing a pointer (read or
write) and calling `arena_free` require `unsafe`. Creating pointers, pointer
arithmetic, `ptr_len` and `is_null` are safe. `unsafe` is a normal block: it
introduces a scope and may nest.

`unsafe` means manual memory management (v1.33): inside an `unsafe` block
a pointer index `p[i]` runs without the bounds branch — the generator
emits the raw form and an access past the allocation is undefined
behaviour on native builds. The reference interpreter keeps a diagnostic
trap in its place instead of reading garbage, so the two engines agree
on every program that stays in bounds. Null and freed-arena traps are
not part of the removed checks: they stay deterministic everywhere,
because they guard the allocation machinery itself, not the user's index
math.

| Panic | Cause |
| --- | --- |
| `panic: null pointer access` | Indexing or measuring `nil`. |
| `panic: index out of bounds: the len is L but the index is I` | Checked slot access outside the allocation; `ptr` only reaches the checked form outside `unsafe`, which is `E0133`, so lists, arrays, slices and owned buffers are the checked cases. |
| `panic: use after arena_free` | Access through a pointer whose arena was freed. |
| `panic: double free of an arena` | `arena_free` on the same arena twice. |
| `panic: use of a freed arena` | `arena_alloc` or `alloc_alloc` after `arena_free` / `alloc_free`. |
| `panic: use of a pointer from a reset arena` | Access through a pointer created before `alloc_reset` (§9.6). |
| `panic: ptr length must not be negative` | Negative `alloc`/`arena_alloc` length. |

### 9.4 Owned buffers

An owned buffer is a heap allocation with a single, explicit release
point:

```text
let o = own_new(3, 0)      # three slots, each a copy of the fill value
defer own_free(o)          # released on every exit path (§10)
o[0] = 5                   # checked access, no unsafe block needed
print(len(o))              # 3
for v in o:                # iterates the slots
    print(v)
```

- `o[i]` bounds-checks against the buffer length and reports
  `index out of bounds: the len is N but the index is I`; `==` compares
  two `own[T]` element by element; `print` formats it like a list.
- `own_free(o)` releases the slots at once. Every later access through
  any name panics with `use after free of an owned buffer`, and a second
  `own_free` panics with `double free of an owned buffer`. Assignment
  copies the handle, so the freed state is visible through every alias.
- An owned buffer cannot cross a spawn boundary: the checker rejects a
  spawn of a function with an `own[T]` parameter (`E0625`), and the
  runtime backstop panics if one is smuggled through a container.
- `own_free` on anything but an owned buffer is `E0308`; `own_new` with a
  negative length panics.

### 9.5 Stack buffers

`stack_alloc(n, fill)` allocates `n` slots on the C stack of the current
frame and returns a `ptr[T]` view over them:

```text
let buf = stack_alloc(n, 0)
unsafe:
    buf[i] = x * x         # unchecked inside unsafe, no bounds branch
```

- The buffer lives as long as the function: the checker rejects every
  path that would let the view escape — returning it, spawning with it,
  storing it into a list, dict, struct field or another container, and
  capturing it in a closure are all `E0628`. An alias inside the same
  function is fine: the new binding carries the stack kind too.
- A negative length panics (`stack buffer length must not be negative`).
- Combined with unchecked indexing (§9.3) a stack buffer gives C-speed
  access on hot paths without touching the heap.

### 9.6 User allocators over arenas (v1.34)

An allocator is a first-class handle bound to one arena. Functions take an
`Allocator` parameter and allocate into whatever storage the caller chose,
the classic arena-passing pattern without a global:

```text
def fill(al: Allocator, n: int) -> ptr[int]:
    let p = alloc_alloc(al, n, 0)
    unsafe:
        for i in range(n):
            p[i] = i * i
    return p

def main():
    let a = arena_new()
    let al = alloc_new(a)
    let p = fill(al, 4)
    unsafe:
        print(alloc_reset(al))   # 64: bytes released, arena stays usable
    let q = fill(al, 2)          # fresh chunks behind the same allocator
    unsafe:
        print(alloc_free(al))    # 96: total bytes the arena accounted
```

| Function | Notes |
| --- | --- |
| `alloc_new(a)` | Safe. Panics if `a` was already freed. |
| `alloc_alloc(al, n, fill)` | Safe. A negative length panics; the element type comes from `fill` (`E0282` when ambiguous). |
| `alloc_total(al)` | Safe. The arena's running total of slot bytes. |
| `alloc_reset(al)` | [unsafe] Frees every chunk of the underlying arena and returns the bytes released since the arena was created or last reset. The arena object stays alive: the next `alloc_alloc` starts fresh chunks. A pointer created before the reset traps on its next use with `use of a pointer from a reset arena`: the arena carries a generation counter and every view remembers the one it was born into. |
| `alloc_free(al)` | [unsafe] Same as `arena_free` on the underlying arena: releases the chunks, returns the total, and every later use of the allocator or of any pointer into the arena traps. |

An allocator is a handle like `Arena`: assignment copies the handle, and it
cannot cross a spawn boundary (`an allocator cannot cross a spawn boundary`).

### 9.7 Union types (v1.34)

A union holds exactly one member of its declaration at a time:

```text
union Cell:
    as_int: int
    as_f64: f64
    as_byte: u8

def main():
    let mut c = Cell { as_int: 42 }   # exactly one field, or E0630
    print(c)                          # Cell { as_int: 42 }
    c.as_f64 = 3.5                    # writing a member switches the active one
    print(c.as_f64)                   # 3.5
    print(union_active(c))            # as_f64
```

- The literal sets exactly one field; zero fields or two fields are `E0630`,
  an unknown field is `E0560`, and the value must match the declared member
  type (`E0308`). Unions take no type parameters and no methods.
- Reading an inactive member panics:
  `reading inactive field 'as_f64' of union 'Cell'`. Reading an unknown
  member of a union type is rejected statically (`E0609`).
- `union_active(u)` returns the active member's name as a `str`; anything
  but a union is `E0308`.
- `==` is `true` only when both sides have the same active member and equal
  values; different active members are simply not equal, not a panic.
- Assignment copies the handle: all names see the same union object, and
  spawn passes a union by reference like a struct (§19).
- `print` formats a union as `Name { field: value }` over the active member.
- The declared layout of a union is the C one: size is the largest member,
  alignment is the largest member alignment, and every member sits at
  offset 0 (§9.8).

### 9.8 Memory layout (v1.34)

`sizeof(T)`, `alignof(T)` and `offset_of(T, "field")` compute the C-model
layout of a type at compile time. The rules are the C rules:

- A scalar keeps its width: `i8`/`u8`/`bool` are one byte, `i16`/`u16` are
  two, `i32`/`u32`/`f32` are four, `int`/`i64`/`u64`/`f64` are eight.
- Every value that is not a struct or a union is an eight-byte handle:
  `str`, `bytes`, `ptr[T]`, `own[T]`, slices, lists, dicts, enums
  (`Result[...]` included), `Arena`, `Allocator`, `Mutex`, `Atomic`,
  thread handles and function values. A struct or a union lays out by
  value: a field of struct type takes the nested struct's whole size.
- A fixed-length array `[T; N]` is `N` times the element size with the
  element's alignment.
- Default struct layout is the C one: each field starts at the next
  multiple of its alignment, the struct's alignment is the largest field
  alignment, and the total size is padded up to it.
- `@packed` removes the padding: fields sit back to back in declaration
  order and the struct's alignment drops to one.
- `@align(N)` raises the struct's alignment to at least `N` (a power of two
  from 1 to 128, `E0629` otherwise) and pads the size up to it. `@packed`
  and `@align` cannot combine (`E0629`).
- A union's size is its largest member, its alignment the largest member
  alignment, and every member sits at offset 0.
- `offset_of` reports the byte offset of one field; on a union it is
  always 0, and an unknown field is `E0609`.
- A generic struct has no layout (`E0632`): the checker refuses
  `sizeof(Box[int])` while `Box[T]` is parameterized. A struct that
  contains itself by value has no finite layout (`E0631`).

```text
struct Offs:        # u8, u32, u16
    a: u8
    b: u32
    c: u16

@packed
struct Tight:       # the same fields, no padding
    a: u8
    b: u32
    c: u16

def main():
    print(sizeof(Offs))          # 12 (padded up to alignment 4)
    print(offset_of(Offs, "b"))  # 4
    print(sizeof(Tight))         # 7
    print(offset_of(Tight, "b")) # 1
```

The numbers are the ones the C compiler would give the same declaration, so
binary file formats and wire protocols are written against them without
guesswork. The layout is a declared ABI: the runtime value model keeps
handles, but `sizeof`/`alignof`/`offset_of` answer with the C-model numbers
identically on both engines.

## 10. Statements

```text
if cond:
    ...
elif cond:
    ...
else:
    ...

while cond:
    ...

for x in range(0, 10):   # int values
for c in "abc":          # one-character strings
for item in list_value:  # elements
for v in array_value:    # elements of `[T; N]`
for k in dict_value:     # keys in insertion order
```

- `range(a)`, `range(a, b)`, `range(a, b, step)` is allowed only as the `for`
  iterable (`E0308` elsewhere). A zero `step` panics at runtime.
- `break` / `continue` are valid only inside loops (`E0268` / `E0267`).
- `return` at top level is `E0572`.
- `defer expr` records a call expression (`E0308` otherwise) and runs it
  when the function exits: at every `return`, at the end of the body and
  at the early exit through `?`. The expression evaluates at exit time —
  it sees the final values of the locals — and the recorded calls run in
  reverse order. A panic skips defers entirely. `defer` outside a
  function is `E0626`; a deferred expression referencing a block-scoped
  variable is `E0627`, because only function-scope names are alive at
  the exit points. Typical use: `defer own_free(buf)` next to the
  allocation (§9.4).
- Single-line suites are allowed: `if x == 1: print("one")`.

## 11. Expressions

Precedence, from lowest to highest:

| Level | Operators | Associativity |
| --- | --- | --- |
| 1 | `or` | left |
| 2 | `and` | left |
| 3 | `not` | prefix |
| 4 | `== != < <= > >=` | left |
| 5 | `+ -` | left |
| 6 | `* / %` | left |
| 7 | unary `-` | prefix |
| 8 | call `f(x)`, method `v.m(x)` | postfix |
| 9 | index `a[i]`, field `v.f` | postfix |

Semantics:

- `+` adds integers or floats, or concatenates strings; mixing is `E0369`.
- `ptr[T] + int` and `ptr[T] - int` shift the view by that many slots (§9);
  any other pointer arithmetic combination is `E0369`.
- On floats `/` and `%` never panic: see §12. On integers they truncate
  toward zero and panic on a zero divisor.
- `==`/`!=` require the same type on both sides (`E0308`); lists, dicts and
  structs are compared by contents.
- Ordering comparisons require two ints, two floats (mixed int/float is
  promoted and allowed), or two strings (`E0369`).
- Evaluation is symmetric: both `and` and `or` are short-circuiting — the
  right operand is skipped when the left already decides the result
  (`false` for `and`, `true` for `or`, in `if` heads and `while` heads
  alike). Verified on both engines with an effectful right operand.
  Code that relies on `b` of `a or b` running for its effects is wrong;
  use explicit `if` statements instead.
- Indexing out of bounds panics at runtime:
  `panic: index out of bounds: the len is 3 but the index is 5`.
- Strings are immutable: `s[0] = "x"` is `E0594`.
- List literals `[1, 2, 3]` must have one element type (`E0308`).
- Trailing commas are allowed in call arguments, list literals, dict literals
  and struct literals.

## 12. Floating point

`f64` is an IEEE 754 binary64 double. Literals always contain a fractional
part (`2.0`, `0.5`) and may carry an exponent (`1.5e-3`, `6.02e23`); unary
`-` applies to floats as to integers.

`f32` is the binary32 single-precision float (v1.32). A literal takes the
suffix `f32` (`2.5f32`); a bare float literal in an `f32` slot adopts the
width, and the decimal digits round to `f32` once, straight from the text.
Arithmetic between two `f32` values stays `f32`: both engines compute on
the exact `f32` operands and round the exact result to single precision,
so `0.1f32 + 0.2f32` is `0.30000001192092896` on every host. `f32` and
`f64` never mix: a bare float literal next to an `f32` operand adopts
`f32`, anything else needs an explicit conversion. `f32(x)` converts from
`int` and `f64` (round to nearest), `f64(f)` widens exactly, `int(f)`
truncates toward zero, `abs` and unary `-` keep the width. Comparisons
and `==` work on two `f32`; an `f32` above the range becomes `inf`.

### 11.1 Arithmetic

`+ - * / %` take two `f64` and return `f64`. Floating arithmetic follows IEEE
754 and never panics:

```text
1.0 / 0.0      # inf
-1.0 / 0.0     # -inf
0.0 / 0.0      # nan
1.0 % 0.0      # nan; otherwise % follows the native fmod: 7.5 % 2.0 == 1.5
```

`nan` compares false with everything, including itself. Overflow produces
`±inf` instead of an error.

### 11.2 Mixing with int

The fixed-width integers `i8`/`i16`/`i32`/`i64` and `u8`/`u16`/`u32`/`u64`
are distinct types, each wrapping at its own width after every arithmetic
operation, unary minus and `abs()`. A literal carries an optional width
suffix (`42i8`, `65535u16`, `18446744073709551615u64`); a bare literal in a
slot of fixed width adopts that width when the value fits, otherwise the
program is rejected at compile time. Values of different widths never mix:
`x + y` needs both operands of one width, and crossing widths is done only
through the explicit conversions `i8(x)`, `i16(x)`, `i32(x)`, `i64(x)`,
`u8(x)`, `u16(x)`, `u32(x)`, `u64(x)`, which truncate floats through the
`int()` rules and wrap the integer payload into the target range. `u64`
keeps the full unsigned range, so `u64(9223372036854775807) + 1u64` is
`9223372036854775808`; unary minus is rejected on unsigned widths. A width
suffix does not extend across a unary minus: `-128i8` is out of range for
the literal `128i8` itself, while the bare form `-128` fits an `i8` slot.

`int` and `f64` are distinct types; every combination must be explicit:

```text
let x = 2.5
let n = 4
print(x + n)     # error[E0369]: cannot apply operator `+` to types `f64` and `int`
print(x + f64(n))# ok: 6.5
print(x * 2.0)   # ok: 5.0
```

- `f64(x)` converts `int` or `str` to `f64`. The string form accepts
  `[+-]?digits[.digits][e±exp]` and panics otherwise
  (`invalid float literal`).
- `int(x)` converts `f64` by truncating toward zero; `nan` and out-of-range
  values panic.
- Comparisons and `==` require both sides to be `f64` (`E0308`/`E0369`),
  except that `nan == nan` is simply `false`.

### 11.3 Formatting

`print` and `str` use the shortest decimal string that round-trips back to
the same double, always showing a fractional part or an exponent:

```text
2.0      0.1      0.30000000000000004      1e+16
1000000000000000.0     2.5e-07     5e-324     inf     nan
```

Fixed notation holds for magnitudes below `1e16`, scientific notation from
`1e16` up and below `1e-4`. Negative zero prints as `-0.0`.

## 13. Built-ins

| Function | Signature | Notes |
| --- | --- | --- |
| `print(x)` | any -> nil | One argument, newline-terminated, to stdout. |
| `eprint(x)` | any -> nil | One argument, newline-terminated, to stderr. |
| `len(x)` | str/list[T]/dict[K, V]/[T; N]/[T]/own[T] -> int | |
| `str(x)` | any -> str | Debug formatting. |
| `int(x)` | str/int/f64 -> int | Strict parse; panics on invalid digits. `f64` truncates toward zero. |
| `f64(x)` | str/int/f64/f32 -> f64 | Conversion or strict parse; see §12. |
| `f32(x)` | int/f64/f32 -> f32 | Conversion; rounds to nearest single-precision value; see §12. |
| `own_new(n, fill)` | int, T -> own[T] | Owned buffer; see §9.4. |
| `own_free(o)` | own[T] -> nil | Deterministic release; see §9.4. |
| `stack_alloc(n, fill)` | int, T -> ptr[T] | Stack buffer, must not escape; see §9.5. |
| `chr(i)` | int -> str | Panics outside Unicode scalar range. |
| `ord(s)` | str -> int | Requires a one-character string. |
| `push(l, v)` | list[T], T -> list[T] | Appends in place. |
| `pop(l)` | list[T] -> T | Panics on an empty list. |
| `split(s, sep)` | str, str -> list[str] | |
| `substr(s, start, len)` | str, int, int -> str | Offsets are clamped. |
| `read_file(p)` | str -> str | Fatal error if unreadable. |
| `write_file(p, s)` | str, str -> nil | Fatal error if unwritable. |
| `file_exists(p)` | str -> bool | `true` when `p` is an existing regular file. |
| `dir_exists(p)` | str -> bool | `true` when `p` is an existing directory. |
| `args()` | -> list[str] | Arguments after `--`; program arguments in a native binary. |
| `fatal(msg)` | str -> never | Prints `msg` to stderr, exit code 1. |
| `exit(code)` | int -> never | Terminates with `code`. |
| `abs(x)` | int -> int, f64 -> f64, f32 -> f32 | Absolute value. |
| `min(a, b)` / `max(a, b)` | two numbers of one type (int, a fixed-width integer, f64 or f32) -> same | Both arguments are always evaluated. Two integer constants fold at check time. If either argument is NaN, the result is the second argument (the `a <= b` / `a >= b` branch order). Mixing numeric types is `E0308`. |
| `Ok(v)` | T -> Result[T, E] | Success constructor; see §14. |
| `Err(e)` | E -> Result[T, E] | Failure constructor; see §14. |
| `map(l, f)` | list[T], fn(T) -> U -> list[U] | New list of transformed elements. |
| `filter(l, p)` | list[T], fn(T) -> bool -> list[T] | New list of matching elements. |
| `sort(l)` | list[int/f64/str] -> same | Stable ascending order, new list. |
| `sqrt(x)` | f64 -> f64 | `sqrt` of a negative is `nan`. |
| `floor(x)` / `ceil(x)` | f64 -> f64 | |
| `round(x)` | f64 -> f64 | Half away from zero. |
| `pow(a, b)` | f64, f64 -> f64 | Native `pow`. |
| `range(...)` | int -> iterable | Only in `for`. |
| `alloc(n, fill)` | int, T -> ptr[T] | See §9. |
| `arena_new()` | -> Arena | See §9. |
| `arena_alloc(a, n, fill)` | Arena, int, T -> ptr[T] | See §9. |
| `arena_free(a)` | Arena -> int | [unsafe] See §8. |
| `ptr_len(p)` | ptr[T] -> int | See §9. |
| `is_null(p)` | ptr[T] -> bool | See §9. |

`print` / `str` format values as:

```text
42
2.5
1e+16
"quoted\n"
[1, 2, 3]
[1.5, 2.0]
{"a": 1, "b": 2}
Point { x: 1, y: 2 }
<ptr>
<arena>
```

## 14. Error handling: `Result` and `?`

User code that can fail returns the built-in generic enum
`Result[T, E]`: `Ok(value)` on success, `Err(error)` on failure. `T` and
`E` are inferred from context; a bare `Ok(3)` in an annotated context
becomes `Result[int, _]` and unifies with whatever the context expects.

```text
def parse_port(s: str) -> Result[int, str]:
    if len(s) == 4:
        return Ok(8080)
    return Err("bad port: " + s)

def first_open_port(ports: list[str]) -> Result[int, str]:
    for p in ports:
        let v = parse_port(p)?    # early-returns Err from this function
        return Ok(v)
    return Err("none open")

match first_open_port(["x", "8080"]):
    case Ok(port):
        print("port " + str(port))
    case Err(e):
        print("err " + e)
```

- `expr?` requires `expr` to be a `Result[T, E]` and the enclosing
  function to return `Result[_, E]`; the result of `?` is `T`. If the
  operand is `Err(e)`, `e` is returned from the enclosing function
  immediately, so `?` composes into propagation chains.
- `?` works in plain functions, methods, lambdas and closures; inside a
  lambda it returns from the lambda itself, not the outer function.
- `Ok` and `Err` are constructors: `Ok(x)` takes one payload, `Err(e)`
  takes one payload. They cannot be redeclared, and neither can the name
  `Result`.
- `match` handles `Result` like any enum, with bare (`case Ok(v)`) or
  dotted (`case Result.Err(e)`) patterns; exhaustiveness checks cover both
  variants. Values print as `Result.Ok(5)` and `Result.Err("x")` and
  compare with `==`.
- Panics are unchanged: out-of-bounds indexes, failed `int()` parses,
  arity violations and the like abort the process (§15). `Result` is for
  recoverable, user-level failures; panics stay for contract violations.

## 15. Panics

Runtime contract violations abort the process with exit code `101` and a
message on stderr:

```text
panic: index out of bounds: the len is 3 but the index is 5
panic: attempt to divide by zero
panic: invalid digit found in string
panic: invalid float literal
panic: cannot parse float from empty string
panic: cannot convert `nan` to `int`
panic: no key `x` in dict
panic: method `bump` takes 1 argument(s) but 2 were given
```

## 16. The strict compiler

`mandela check` performs full static checking and reports every error in one
pass — error code, file, line, column and a caret under the offending token —
then exits with code 1 if any error was found. Warnings (unused variables,
functions that never return) do not fail the build.

| Code | Meaning |
| --- | --- |
| E0061 | Wrong number of arguments |
| E0107 | Wrong number of type arguments (missing with no inference possible, extra, conflicting inference, or a bare generic type) |
| E0062 | Struct field specified more than once in a literal |
| E0063 | Missing field(s) in a struct initializer |
| E0124 | Struct field declared more than once |
| E0133 | Unsafe operation (pointer indexing, `arena_free`) outside an `unsafe` block |
| E0252 | The name `x` is defined multiple times (import binding collision) |
| E0267 | `continue` outside of a loop |
| E0268 | `break` outside of a loop |
| E0277 | Type is not an iterator / not indexable |
| E0282 | Type annotations needed (empty list or dict literal, ambiguous `alloc` fill) |
| E0308 | Mismatched types |
| E0369 | Operator not applicable to these types |
| E0384 | Assignment to immutable variable (including `v.f` and `self.f`) |
| E0403 | Type parameter name used twice in one declaration |
| E0412 | Unknown type name |
| E0424 | `self` parameter misplaced (missing in a method, or in a plain function) |
| E0425 | Cannot find value or function in this scope |
| E0432 | Cannot find module / circular import |
| E0433 | Could not find `name` in module |
| E0428 | Name defined multiple times |
| E0560 | Struct has no field named (in a literal) |
| E0572 | `return` outside of a function |
| E0592 | Duplicate method definition |
| E0594 | Assignment to a string index |
| E0596 | Mutating method called on an immutable binding |
| E0599 | No method named found for type/struct |
| E0609 | No field named on type |
| E0618 | Call of a non-function value |
| E0655 | `@derive` on a generic struct |
| E0656 | `@derive default` cannot build a field (arena, allocator, thread, function) |
| E0657 | Polymorphic recursion: a generic call whose type arguments differ from the enclosing ones, directly or around a mutual recursion cycle |
| E0658 | `@derive json` cannot serialize a field (bytes, function, thread, arena, allocator, array, slice, non-`str`/`int` dict keys, nested struct without `json`) |

Syntax errors carry no code:

```text
error: expected `(`, found identifier `x`
  --> demo.mnd:1:9
  |
1 | def foo x
  |         ^
```

## 17. The toolchain and code generation

`mandela build program.mnd` produces a native executable:

1. **Check** — the compiler front-end (`src/`: `lexer.mnd`,
   `parser.mnd`, `checker.mnd`, wired together by `main.mnd` over the module
   system) validates the program. Import graphs are resolved by the checker;
   every imported module is checked once.
2. **Lower** — the AST is lowered to a single self-contained intermediate
   source file.
   Since v1.3 the default lowerer is the compiler's own code generator
   (`src/codegen.mnd`, running inside the self-built `mandela-bin`); its
   output must stay byte-identical to the reference lowerer
   (`bootstrap/codegen.py`), which remains the stage-1 bootstrap builder and
   the fallback engine under `MANDALA_BOOTSTRAP=1`. The runtime is a small
   set of structs: a tagged `MndValue`, `MndStr`, `MndList`, `MndStruct`
   and an open-addressed insertion-ordered `MndDict`. User structs become
   definition tables (field names + method table); methods become plain
   functions dispatched by name. The runtime template travels with the
   compiler in `src/cruntime.mnd` (regenerate with `scripts/gen_cruntime.py`
   after changing it).
3. **Assemble** — the system toolchain (`cc`, honoured via `$CC`) compiles
   the intermediate representation to native machine code with `-O2`.

`--emit c` writes the intermediate representation as `.c` source, `--emit asm`
writes the assembly listing, `--emit bin` (default) writes the executable.
`mandela run` (v1.3) checks the program, lowers and assembles it through the
self-hosted pipeline, and executes the resulting binary — no external
interpreter is involved. `MANDALA_BOOTSTRAP=1 run` restores the old behaviour: the bootstrap
interpreter executes the program directly. The test suite keeps the two
engines honest: every positive test runs on both, and the compiler's own
rebuild must reproduce its code byte for byte.

Since v1.4, `run` and `build` consult a build cache before touching the
pipeline. The key is a sha256 over: the entry path, the content hash of every
module the loader loads for the entry (`mandela deps <file>` prints the list
in loader order), the compiler binary hash and version, and the system
toolchain identity (`cc` path, size, mtime). A hit executes the cached
binary (`run`) or installs it into the output path (`build`); `--emit c` and
`--emit asm` are served from the cached source. The cache lives under
`$MANDELA_CACHE` (default `~/.cache/mandela/obj/<key>/{prog.c,prog,meta}`),
keeps at most `MANDELA_CACHE_MAX` entries (default 400) and is disabled by
`MANDELA_CACHE=off` or `MANDALA_BOOTSTRAP=1`. Every input — including the
compiler itself — participates in the key, so a stale artifact cannot be
served after any change to sources, compiler or toolchain. `MANDELA_DEBUG=1`
prints `cache: hit|miss key=...` to stderr.

Since v1.5 the strict check itself is incremental. The wrapper keys a
per-module marker by the module path, its content hash and the hashes of
every module loaded before it (loader post-order, a conservative superset
of the module's real inputs). Modules with a live marker are handed to the
checker in a skip file; the checker still parses them and collects their
declarations for dependents, but does not re-run the body checks, so the
verdict of the last passing check stands. Editing only the entry leaves
its imports cached; editing any module re-checks everything loaded after
it. Markers are written only for programs that passed, so a dirty module
is always re-checked and its error re-reported. Warnings of skipped
modules are not repeated. `MANDELA_DEBUG=1` prints the skip counter; with
`MANDELA_CACHE=off` (or on the bootstrap engine) every check is full.

Since v1.6 the check cache is keyed by the dependency graph instead of load
order. `mandela deps <file> --edges` prints one "parent dep" line per
resolved import; the wrapper closes the graph transitively and keys each
module's marker by the sha256 of the compiler binary, the module path, its
own content hash and the content hashes of its transitive dependencies
(sorted). Editing a module re-checks exactly its dependents; unrelated
modules stay cached. Markers store the module's warnings, and the checker
replays them for skipped modules, so repeated checks print the same
diagnostics. The checker also accepts `--report`, which prints a per-unit
"=== path ok|fail" section with warnings to stdout; the wrapper refreshes
markers from it per unit, so a module that passed keeps its marker even
when a sibling failed. Skip lines are "path|warnfile" pairs. Unit verdicts
are conservative when a dependency fails inside the unit's own check
window: such a unit is marked failed and re-checked later.

Since v1.7 a passing check also writes a manifest,
`$CACHE_DIR/check/manifests/<sha256 of entry path>`: the compiler binary
hash, the entry path and content hash, and one "mod path content_sha
marker_key" line per module in loader post-order. On the next check the
wrapper re-hashes the files and verifies marker existence; when everything
matches it replays the stored warnings in load order and skips the
compiler entirely (the debug line ends with "(manifest)"). Any change to
a file, the compiler binary or the cache falls back to the regular path,
which rewrites the manifest on success; a failing check writes none.

Since v1.8 the build cache keeps its own manifest,
`$CACHE_DIR/obj/manifests/<sha256 of entry path>`: the compiler binary
hash, the cc identity, the entry path and content hash, the stored obj key
and one "mod path content_sha" line per dependency in load order. A run or
build re-hashes the files first; when everything matches it reuses the
stored obj key and skips the compiler entirely, executing the cached
binary or copying the cached source (the debug hit line ends with
"(manifest)"). Any change falls back to the regular key computation, a
successful build rewrites the manifest through cache_store, and a valid
manifest with a missing obj entry rebuilds using the manifest's dep list
without re-spawning deps.

Since v1.9 the compiler can also emit a split form: `mandela build
f --split-dir DIR` writes prog.c (byte-identical to the single-TU output),
rt.h (the runtime type section, prototypes of every runtime and generated
function, extern declarations of the struct tables and cross-module
globals), rt.c (runtime definitions, mnd_g_args, the tables) and one
m_<module>.c per unit holding its globals, bodies and lambdas, plus
main() in the entry file. The wrapper compiles these units with a pool of
cc processes (MANDELA_JOBS, capped at 8) and links them; small programs
keep the single-TU cc path below MANDELA_SPLIT_MIN bytes (default 60000).
The wrapper owns the split directory; the plain build output is unchanged
byte for byte.

Since v1.10 `MndStr` carries a memoized char length and a monotonic
byte-offset hint. Strings are immutable, so `mnd_str_clen` computes the
length once and `mnd_str_coff` resumes from the last resolved
char-to-byte boundary; the hint is only advanced, never rolled back, so
the out-of-range panic path in `mnd_str_char` still reports the true
length. Both engines emit the same runtime text, so the generated code stays
identical between them while string-heavy pipelines (the lexer on
long literals, `len()` loops in the checker and the codegen) drop from
quadratic to linear scanning. The self-build profile before the change
was 98.5% time in `mnd_str_clen` and `mnd_str_coff`.

Since v1.11 string objects come from a private bump arena: the `MndStr`
header and the byte buffer are carved from one-MiB chunks
(`MndSArena`, 16-byte-aligned) instead of two malloc calls per string.
This matches the runtime's never-free discipline for strings; the
user-facing `arena` type keeps its own chunks and its explicit
`arena_free()`. A self-build drops from 10.14M malloc calls to 0.48M
and from 665 MiB to 599 MiB of peak RSS.

Since v1.12 the same bump arena serves every VM allocation: lists,
dicts, struct instances, fn pairs, buffers and AST nodes join the
string objects from v1.11, and the separate string-arena entry point is
gone; `mnd_alloc` itself is the arena. The only allocation that stays
on real malloc is a user-facing arena chunk, because `arena_free()`
releases it with `free()`. A self-build makes 612 malloc calls (475K in
v1.11, 10.14M in v1.10) and peaks at 595 MiB of RSS.

Since v1.13 the lexer builds tokens in bulk: a string literal is
scanned to its closing quote and cut out with one `substr`, literals
containing escapes are decoded from the segments between escape
sequences, and identifiers are cut with one `substr` after an end scan
instead of per-character concatenation; the keyword list became a
module constant. Escape validation stays in the scan, so `die_parse`
messages and positions are unchanged. An honest rdtsc profile (without
the -pg per-call overhead) showed the hint-based char-to-byte walks
from v1.10 are already amortized to a few milliseconds per check, so
this iteration targets allocation and concatenation traffic instead: a
self-build makes 3.54M string allocations (down from 3.89M) and 595K
concatenations (down from 683K), and check drops from 0.295s to 0.276s.

Since v1.14 the checker resolves function signatures through a lazily
rebuilt dict. The map invalidates at every mutation of the signature
list (declaration, import binding, module save and restore) and
rebuilds on the next lookup, so finding a function costs one hash
instead of a scan with a string comparison per entry; duplicate names
still fail with E0428 before reaching the list. Scope lookups, keyword
checks and builtin checks compare lengths before strings, and the
parser tests the token kind before the empty-value sentinel. Self-build
instrumentation shows 3.02M string comparisons (down from 3.85M) and
3.41M string allocations (down from 3.54M); the minimum check time on a
self-build drops from 0.276s to 0.263s.

Since v1.15 the runtime interns strings of up to two bytes in a
1024-slot hash table inside mnd_str_new: a string in the language is
immutable and never freed, so every evaluation of a short literal or a
single-character read returns a shared object instead of a fresh
allocation; the cached char length counts UTF-8 lead bytes, so
multi-byte characters keep correct lengths and indexing. The lexer
keeps keywords in length buckets inside a dict, inlines the character
classification into its scan loops, and reads the indent once per line;
the char-offset cache in the runtime also short-circuits end-of-string
lookups so tail substrings never poison it. String comparisons drop
from 3.02M to 2.59M and len calls from 1.56M to 0.667M on a self-build;
check falls from 0.263s to 0.180s and build from 1.216s to 1.122s.

Since v1.16 s.find_from(sub, start) searches for sub from the char
offset start and returns the absolute char index of the first match or
-1; a negative start is treated as zero, an empty sub yields start, and
a start beyond the string yields -1. The search is byte-level inside
the runtime, valid UTF-8 sequences self-synchronize so a match always
lands on a char boundary, and the char index comes from counting lead
bytes up to the hit. The lexer uses it to jump straight to the closing
quote of a string literal while counting preceding backslashes for
parity, and to jump between escapes while decoding; instrumented
lx_string time falls from 152ms to 86ms and check on a self-build falls
from 0.179s to 0.150s.

Since v1.17 the literal cache covers strings up to four bytes and
insertion stops once the table holds three quarters of its slots, so a
miss never pays a full probe sweep. String equality checks pointer
identity before comparing lengths and bytes; interned keys, which are
exactly the strings the cache canonicalizes, therefore compare in one
step. Instrumented mnd_str_new time falls from 85ms to 76ms and check
on a self-build falls from 0.151s to 0.142s.

Since v1.18 string literals longer than four bytes are interned by
content in the runtime: repeated evaluation of the same literal returns
one canonical MndStr, strings up to four bytes keep sharing the
litcache with substr slices so short literals and short slices stay
pointer-identical, and the lexer emits the keyword list element itself
as the value of a keyword token instead of a fresh slice. Both sides of
the token comparisons in the parser are therefore canonical, and string
equality collapses to pointer identity for keywords and operators
alike. Instrumented mnd_str_new calls fall from 2.93 million to 2.81
million and its time from 76ms to 66ms; total check wall time stays
flat.

Since v1.19 the main lexer scan dispatches by symbol class in frequency
order: brackets and punctuation are tested first, the second character
of a potential two-character operator is read directly from the line
and the substr slice is created only once the two-character operator is
confirmed, a lone exclamation mark is separated and reaches the same
unexpected character diagnostics, and the exponent tail of a float
literal uses an inline digit range test instead of a helper call.
Instrumented lx_line time falls from 235ms to 217ms and check on a
self-build falls from 0.138s to 0.131s.

Since v1.20 a string whose cached char count equals its byte length is
treated as pure ASCII: char indexes are byte offsets, so indexing
bounds-checks against the cached count and reads the byte directly,
returning the canonical one-byte instance from a 256-slot table whose
entries are created through mnd_str_new to match the litcache canonical.
substr copies the byte range without walking and marks its result
ASCII, the char-offset walk clamps out-of-range indexes exactly as the
old walk did, and the char-count walk inlines the range test for bytes
below 0x80. The emission phase, which indexes large accumulated ASCII
strings, got 4.8 times faster: building the compiler from its own
sources falls from 1.14s to 0.235s, instrumented mnd_str_coff time in
build mode falls from 1145ms to 0.1ms, and check on a self-build falls
from 0.135s to 0.129s.

Since v1.21 the char count is known when a string is created: mnd_str_new
counts chars eagerly so an interned literal is scanned once for its whole
life, ASCII-ness flows through concatenation, repeat and the byte-wise
upper and lower (two ASCII inputs yield a result with clen ready and no
walk), while non-ASCII results keep the lazy count so huge accumulated
strings are never recounted on every concatenation. Instrumented
mnd_str_clen time in build mode falls from 56ms to 6.6ms and building
the compiler from its own sources falls from 0.236s to 0.198s; check
stays flat.

Since v1.22 the escape decoder collects its segments into a list and
merges them pairwise instead of appending each segment to one growing
accumulator, so total copying is O(n log n) rather than quadratic in
the literal size; concatenation is associative, so the decoded value,
the escape replacements, the invalid-sequence diagnostics and the
panic on a dangling backslash are exactly as before. Instrumented
lx_string time falls from 81.3ms to 8.9ms, check on a self-build falls
from 0.131s to 0.066s, and building the compiler from its own sources
falls from 0.203s to 0.138s.

Since v1.23 every string literal occurrence in the generated program
gets its own file-scope slot: the emitted expression is a string value
wrapping `slot = slot ? slot : mnd_str_new(data, len)`, so the canonical
instance is created once per process instead of probing the intern table
on every evaluation. Slot definitions land after the runtime in the
single-file output and, in the split layout, as definitions in rt.c with
extern declarations in rt.h. Instrumented mnd_str_new calls in check
fall from 2.30 million to 58.5 thousand, check on a self-build falls
from 0.068s to 0.060s and building the compiler from its own sources
from 0.143s to 0.135s; the values themselves are unchanged.

## 18. FFI: `extern` declarations

An `extern` declaration names a native library function that the
generated program calls directly. The declaration has no body and a required return type:

```text
extern def strlen(s: str) -> int
extern def getenv(name: str) -> str
extern def isdigit(c: int) -> bool
extern def fmod(a: f64, b: f64) -> f64
```

FFI types are `int`, `f64`, `bool`, `str` and `bytes` for parameters,
plus `nil` and `ptr[T]` for the return type (`nil` is a void return; a
`ptr[T]` return is a raw address). Lists, dicts, structs, enums and
function values cannot cross the boundary (E0620).

`ptr[T]` crosses as an opaque native address since v1.29. Only
address-backed pointers travel: a `ptr[T]` returned by an extern
function wraps the raw address (NULL maps to `nil`, and `is_null`
reports it), and passing it to another extern passes the address back.
A `ptr` view produced by `alloc` or `arena_alloc` points at Mandela
values, not native memory, and panics when it reaches an extern parameter
(`only opaque pointers cross the FFI boundary`); `nil` passes as NULL.
Opaque pointers support identity comparison, `is_null` and pointer
arithmetic (`p + i` moves the address); indexing one is out of bounds
because an opaque pointer carries no slots.

An `extern` name
must not start with `mnd_` (E0621), collide with an existing definition
(E0428) or carry a body (E0619); an extern function is not a value and
can only be called (E0622).

The generator emits one prototype per declared name as an alias with an
`__asm__` label (`__asm__("strlen")`), so the declared signature is the
contract and never conflicts with the system headers. At the call site
the arguments convert by type: a `str` passes its NUL-terminated UTF-8
buffer (every Mandela string is stored NUL-terminated), `int` and `bool`
pass their raw words, `f64` its double, `bytes` a writable raw byte
pointer whose content is copied back after the call, and a `ptr[T]` its
stored address. A returned raw pointer is copied into a Mandela string,
with NULL mapping to `nil`; a returned `int` maps to `int`, and a
nonzero `int` result of a `bool` declaration maps to `true`; a returned
raw address wraps as an opaque `ptr[T]` with NULL mapping to `nil`. The
declared parameter and return types must be ABI-compatible with the
real signature in the library; `int` covers 64-bit and pointer-sized
results.

External functions live in libraries chosen at link time: `mandela
build x.mnd -o app -lm` and `mandela run x.mnd -lm` accept repeatable
`-l name` and `-L dir` flags that are appended to the system compiler
command and take part in the build cache key, so changing the flags
rebuilds. The direct machine-code backend does not support extern
functions yet; programs using them build through the system toolchain.

## 19. Concurrency: `spawn`, `join`, `Mutex` and `Atomic`

`spawn(f, args...)` starts a thread that calls the function value `f`
with its arguments and returns a handle typed `thread[R]`,
where `R` is the function's return type. `join(h)` waits for the
thread and returns its result; a
handle can be joined once, and a second `join` panics.

Since v1.29 values cross the boundary by reference. Strings are
immutable, so they share safely; `list`, `dict` and struct values are
shared objects and both threads see the same storage — mutations on
one side are visible on the other, and concurrent mutation of a shared
collection must be guarded with a `Mutex` (or made with `Atomic` on
single words). Only `ptr[T]` still copies its slots at the boundary,
and the two unshareable values keep their hard rejection: an `Arena`
and a `thread[R]` handle panic when they reach a spawn argument or
result, even nested inside a list, dict, struct or ptr. Each thread
bumps its own chunk chain and that chain is no longer released at
`join`, because shared objects live in it; unreferenced garbage stays
until process exit, like every other value in the memory model. A panic
inside a thread terminates the whole process, like any other panic.

```text
let h = spawn(sum_up, 100)
print(join(h))
```

`Mutex` and `Atomic` are shared objects. `mutex_new()` returns one;
`mutex_lock(m)` and `mutex_unlock(m)` wrap a critical section and
require an `unsafe` block. `atomic_new(n)`, `atomic_add(a, k)`,
`atomic_get(a)` and `atomic_set(a, k)` update one integer word without
a lock. Global variables are process-wide statics, so threads see the
same globals: an `int` global guarded by a mutex is the simplest
shared state, and an `Atomic` is the lock-free one.

Function pairs cross the boundary, and the captured environment of a
closure stays shared: threads must not mutate captured mutable values
(strings are immutable and safe). `ptr[T]` copies its slots; arenas
and thread handles cannot cross a spawn boundary at all. `nil` is
writable as a type (`def f() -> nil`, `list[thread[nil]]`). The direct
machine-code backend does not support the concurrency builtins yet.

## 20. The system library: time, environment, processes, files and bytes

Time comes as wall-clock and monotonic milliseconds: `now_millis()`
returns the current UNIX epoch time and `mono_millis()` a
never-going-back counter for measuring durations. The environment is
read and written with `env_get(name)` (an empty string for a variable
that is not set) and `env_set(name, value)`; the names deliberately
differ from the standard system symbols, so a program may still declare
`extern def getenv` and cross the FFI boundary itself.

Processes run as argument lists with no shell in the middle:
`exec(argv)` waits for the child and returns its exit status, and
`exec_capture(argv)` returns everything the child wrote to stdout as a
str, collected through a pipe. A failed exec ends the child with
status 127 and does not disturb the parent.

The filesystem side: `list_dir(path)` returns the directory entries
sorted, without `.` and `..`, and panics when the directory cannot be
opened; `file_size(path)` returns the size in bytes or `-1` when the
path does not exist; `rename_file(old, new)` and `remove_file(path)`
report success as a bool, and `remove_file` drops files and empty
directories alike.

`bytes` is a fresh value type: a raw, mutable, length-carrying byte
buffer for FFI and byte-level work. `bytes_new(n, fill)` fills a
buffer of `n` bytes with one value, `bytes_len`, `bytes_get` and
`bytes_set` work on single bytes with bounds checks, and
`str_to_bytes` / `bytes_to_str` convert UTF-8 text. Bytes compare and
hash by content, print as `bytes[65, 65, 66]`, and are deep-copied
across a spawn boundary. An extern parameter of type `bytes` crosses
the FFI boundary as a writable raw byte pointer pointing at the raw
data: the native side may fill it, the content lands back in the
caller's buffer, and the results are read with `bytes_get`. A `bytes`
return type is rejected (E0620), because a raw pointer carries no
length.

## 21. Tooling: fmt, test, lsp

`mandela fmt [-w] file...` formats source files on top of the same
token stream the compiler reads: four-space indentation, single spaces
around operators and after commas and colons, no space before
separators or after openers, calls and indexes hugged, at most one
blank line between definitions, and `#` comments kept verbatim on
their lines. Formatting twice changes nothing, and formatting never
changes what a program does: the suite reformats every positive test
and compares the program output before and after.

`mandela test [paths...]` walks the given files or directories and
runs every `test_*.mnd` and `*_test.mnd` it finds. Each file is one
test: the toolchain checks it and then runs it, and a non-zero exit, a
type error, a runtime panic or a failed assert, fails the test with
its output shown next to it. The summary line counts both sides and
the exit code is 1 when anything failed.

The assert module ships with the toolchain in `stdlib/assert.mnd`,
resolved through `MANDELA_STDLIB`: `assert.ok(cond, msg)`,
`assert.eq_int`, `assert.eq_str` and `assert.approx(a, b, eps)` fail
with a message that names the expected and the actual value, so the
failure line in the test output explains itself.

`mandela lsp` speaks a minimal Language Server Protocol over stdio:
initialize, didOpen and didChange with full-text sync, diagnostics
pushed after every change, shutdown and exit. Every diagnostic carries
the checker's code, message and position. A document with a syntax
error produces one pointed diagnostic instead of killing the server:
the check runs in a child process (`check <file> --json-errors`, the
error count first, then one tab-separated record per error), so the
server survives whatever the document contains.

In v0.8 the lowering backend compiles the whole import graph: each module is
lowered
once, its top-level names are placed under a module prefix (`err.die_parse`
becomes `mnd_fn_err__die_parse`), and module top-level statements run in an
init function in import order, the same order the interpreter uses. The
direct machine-code backend (`--backend native`) still compiles a single file
and rejects programs with imports with a clear error. Since v0.9 the
compiler's own sources under `src/` are written against this backend: they
pass the strict check and `mandela build src/main.mnd` compiles the compiler
itself into a native executable. The direct backend does not model type
parameters; programs that use generics route to `mandela build`, which
emits one body per declaration and one struct table per instantiation.
Functions as values, lambdas and closures also route to `mandela build`:
the direct backend reports them as unsupported rather than miscompiling.

Memory model in v0.5: runtime objects (strings, lists, dicts, structs) are
allocated from a process-wide arena and live for the duration of the process.
Bulk buffers are explicit: `alloc`/`arena_alloc` hand out pointer views over
arena slots, and `arena_free` releases a whole region at once. Individual
objects cannot be freed one by one; there is no garbage collector.
`bootstrap/mandela.py` (the bootstrap engine) hosts `run`; since v0.9 the
compiler itself passes the same strict check and is built by
`mandela build src/main.mnd`, shipping as a native binary with the v1.2
release toolchain.

### Installing and distributing the toolchain (v1.2)

The default engine behind `mandela check`, `lex`, `ast` and `version` is the
self-built native compiler:

- `make bootstrap` builds `build/mandela-bin` — the compiler built from its
  own source — and the wrapper uses it for all front-end commands. Checking
  the compiler's own source drops from ~13 s under the reference interpreter
  to ~0.2 s.
- `bin/mandela` resolves the engine in order: `$MANDALA_BIN`, then
  `build/mandela-bin` (or `mandela-bin` next to the wrapper), then — since
  v1.37 — a self-build through the python host when no binary exists yet, and
  only after that the reference interpreter. `MANDALA_BOOTSTRAP=1` forces the
  reference engine. Without a built binary every command transparently
  falls back, so a fresh clone works out of the box with cc and python3.
- `make install` runs `install.sh [PREFIX]` (default `~/.local`): the
  installer puts the toolchain into `$PREFIX/share/mandela`, symlinks
  `mandela` into `$PREFIX/bin`, and self-builds the compiler from `src/`
  when the package carries no prebuilt binary for this architecture —
  self-building is the default installation path; a prebuilt binary is only
  a shortcut. `make uninstall` removes both.
- `make release` produces `dist/mandela-v<VERSION>.tar.gz`: the toolchain
  tree (`src/`, `bootstrap/`, `spec/`, `tests/`, `bin/`, `Makefile`,
  `install.sh`) plus the prebuilt native compiler for the host architecture.
  The reference interpreter stays in the package as the second engine and
  the fallback (`MANDALA_BOOTSTRAP=1`); once `mandela-bin` exists nothing
  in the front-end touches it.

## 22. Bootstrap: full self-hosting, no hand-written native code (v1.37)

Since v1.37 the tree carries no hand-written native code. The v1.28
seed `bootstrap/stage0.c` is deleted, and stage 0 is the compiler
source itself: `bootstrap/mandela.py` hosts the compiler on python and
compiles `src/main.mnd` to C, `cc` builds the first native compiler
from that C, and that compiler compiles `src/main.mnd` again:

```bash
python3 bootstrap/mandela.py src/main.mnd -- build src/main.mnd > build/mandela-stage0.c
cc -O2 -o build/mandela-stage1 build/mandela-stage0.c -lm
./build/mandela-stage1 build src/main.mnd > build/mandela-stage2.c
cmp build/mandela-stage0.c build/mandela-stage2.c   # fixed point
cc -O2 -o build/mandela-bin build/mandela-stage2.c -lm
```

`make bootstrap` runs exactly these stages, and `make reference` adds
the agreement leg: the python host and the self-built native compiler
must emit byte-identical code. Two sources describe the whole
toolchain — `src/*.mnd`, the compiler written in Mandela, and
`bootstrap/mandela.py`, the reference host written in python — and no
hand-written C remains anywhere in the tree.

The python host is the full reference implementation, so stage 0 needs
no feature subset: modules and packages with the same search order and
circular import detection, structs with methods, enums and `match`
with the same arm semantics, lambdas with the same free-variable
capture analysis, insertion-ordered dicts, UTF-32 strings indexed by
code point, i64 wrap-around arithmetic, shortest round-trip float
formatting, and the full built-in set. Checker diagnostics go through
the compiler source itself; a host-level failure prints `panic: ...`
(exit 101), `error: ...` with the `--> file:line:col` pointer (exit 1),
or the `fatal`/`exit` message with its code, so a broken tree fails
loudly before any code is emitted.

The wrapper closes the loop on a fresh checkout: with no
`build/mandela-bin`, `bin/mandela` self-builds one through the python
host (host the compiler, emit its code, cc it) before falling back to
the reference interpreter. Building from a bare clone needs python3 and
cc once; after the first native compiler exists, no build or install
step needs python again. The reference stays in the tree — the second
engine of every positive test, the
`run` interpreter under `MANDALA_BOOTSTRAP=1`, and the agreement check
in `make reference`.

## 23. The optimizer: folding, inlining and dead code (v1.38)

Before code emission every module's AST runs through an optimizer pass
(`src/opt.mnd`, mirrored in `bootstrap/codegen.py`). The pass is
behavior preserving: a program prints the same whether the optimizer
fires or not, and the compiler builds itself through it — the fixed
point of `make bootstrap` proves the python-hosted and the native
optimizers agree on the compiler's own source byte for byte.

The pass has four parts:

- Purity analysis. Every function of a module is classified by a
  fixpoint: a function is pure when it touches no globals, calls only
  other pure functions of the same module and uses no indexing,
  methods, threads, FFI, `defer`, `match`, lambdas or `unsafe` blocks.
- Folding and inlining. A call to a pure, loop-free function whose
  parameters are all `int` or `bool` and whose arguments are all
  constant literals is evaluated at compile time and replaced by the
  resulting literal. Calls inside such bodies inline through the same
  evaluator, so a `nested()` body of `dbl(dbl(3))` becomes one
  literal. Integer arithmetic wraps at 64 bits exactly like the
  runtime; division by a constant zero stays unfolded so the runtime
  panic survives.
- Unreachable code elimination. Statements after `return`, `break` or
  `continue` in a block are dropped.
- Dead stores and unused locals. Assignments are versioned SSA-style;
  a store to a variable that is overwritten before any read, with a
  pure right-hand side, is dropped. A local binding that is never read
  or assigned again, with a pure initializer, is dropped. Stores inside
  loop bodies are kept.

The `build`, `run` and `--emit c` paths run the optimizer; `check`,
`lex`, `ast`, the LSP and the interpreter do not.

## 24. Targets and portability (v1.39)

`mandela build` grows three orthogonal knobs and one explicit mode:

- `--target triple` selects the output architecture from a triple,
  independent of the host. `x86_64-linux` and `aarch64-linux` are the
  canonical triples; `x86-64-linux`, `amd64-linux`, `arm64-linux` and the
  bare `x86_64`, `aarch64`, `x86-64`, `arm64` are accepted aliases. An
  unknown triple is a usage error. Cross-compilation needs no cross
  toolchain: the native backend emits the whole ELF itself, so
  `mandela build app.mnd --freestanding --target aarch64-linux` on an
  x86-64 host writes an `EM_AARCH64` executable that runs on any
  aarch64-linux machine.
- `--static` links the C backend with `-static`: the runtime, which is
  always compiled into the binary, is joined by a frozen copy of libc
  and libm. The result runs without any shared library on the target
  system. The flag is part of the build cache key.
- `--minsize` builds for size instead of speed: objects compile with
  `-Os -ffunction-sections -fdata-sections`, the link drops section
  garbage and the symbol table (`-s -Wl,--gc-sections`). A hello-world
  binary goes from about 93 KB to about 18 KB. The flag is part of the
  build cache key, so size and speed builds never share an entry.
- `--freestanding` routes the build to the direct machine-code backend
  (the same path as `--backend native`). The emitted ELF is position
  fixed, statically linked and libc-free: the runtime is machine code
  with direct syscalls, there is no dynamic loader section and no
  interpreter. It combines with `--target` for cross builds; rodata
  labels are 4-byte aligned so arm64 `adr` fixups stay in range.

The C path keeps `--emit c|asm|bin`; the freestanding path emits only
binaries. Both paths share the optimizer, the checker and the cache.

## 25. The exported ABI: `export def` and shared libraries (v1.40)

A top-level function declared with `export` becomes part of the
program's C ABI — a building block for libraries written in Mandela
and called from C, python's `ctypes`, or any language that can load a
shared object:

```
export def add(a: int, b: int) -> int:
    return a + b

export def greeting(name: str) -> str:
    return "hi, " + name + "!"
```

`mandela build lib.mnd --emit lib -o libdemo.so` compiles the program
through the single-file C path and links it with `cc -shared -fPIC`.
The emitted C carries one wrapper per exported function, marked
`__attribute__((visibility("default")))` and named exactly as in the
source, plus an `__attribute__((constructor))` that runs the module
initialization chain when the library is loaded — so exported calls
work on `dlopen` with no setup on the caller side. There is no
`main` in a library build. Exported functions are ordinary functions
everywhere else: they can call and be called from unexported code,
and a program with exports still builds and runs as a normal
executable.

The ABI types are `int` (as `int64_t`), `f64` (`double`), `bool`
(`int`, zero is false) and `str` (`const char *`, UTF-8). A `str`
parameter is copied into a runtime string on entry; a `str` result
returns the runtime's own UTF-8 buffer, valid until the library is
unloaded. A function with no return annotation exports `void`.
Anything else — lists, dicts, structs, pointers, generic type
parameters — is rejected by the checker with `E0653`/`E0652`; names
starting with `mnd_` belong to the runtime and are rejected with
`E0651`; two exported functions with the same name anywhere in the
program are rejected with `E0654`. `export` is only valid at the top
level of a module — not on methods, not inside function bodies.

The native backend keeps a freestanding executable as its only
product and refuses `--emit lib`; `--emit lib` also cannot combine
with `--split-dir`, because the wrappers must sit in the same
translation unit as the runtime they call. The reference backend
(`bootstrap/codegen.py`) emits the same wrappers and constructor, so
the python-hosted and self-hosted compilers build identical
libraries.

## 26. Debug information: traces, source maps and `--debug` (v1.41)

Every runtime panic now names Mandela code, not just the message.

- Call trace (C path). The runtime keeps a thread-local stack of
  frames — function name, source file, line. Generated functions push
  a frame on entry, refresh the line before each statement and pop it
  on every return path. `mnd_panic` prints the stack after the
  message, most recent frame first:

  ```
  panic: index out of bounds: the len is 3 but the index is 3
  stack (most recent first):
    at low (deep.mnd:3)
    at mid (deep.mnd:6)
    at main (deep.mnd:9)
  ```

  The interpreter produces the same lines from its own call stack, so
  `mandela run` (interpreter or C build) reports identical traces.
  Lambda bodies and builtin calls carry no frame of their own — a
  panic inside a lambda attributes to the calling frame. The stack is
  capped at 256 recorded frames; deeper frames print a truncation
  marker.
- Source map (native path). The freestanding backend records every
  Mandela function with its defining file, definition line and machine
  code range into a non-allocated `.mndmap` ELF section, plus a
  `<main>` record for the top-level statements. `readelf -S` shows the
  section; `python3 scripts/elfmap.py <binary>` dumps the records.
- `--debug`. `mandela build app.mnd --debug -o app` compiles through
  the single-file C path with `-O0 -g -fno-omit-frame-pointer` and
  keeps the generated C next to the binary as `app.c`, so gdb and
  addr2line can resolve the compiled program. Debug builds bypass the
  build cache. `gdb ./app` followed by `break mnd_panic` breaks on
  every runtime panic with the Mandela trace one `p mnd_trace_frames`
  call away; the native backend refuses `--debug` because freestanding
  ELF carries no C debug info.

## 27. Packages: manifest, lockfile, semver and vendoring (v1.42)

A project is a directory with a `Mandela.toml` manifest. The format is
a strict subset of TOML: `[section]` headers, `key = value` lines and
single-line inline tables — exactly what a manifest needs, nothing
more.

```
[package]
name = "demo"
version = "0.1.0"

[dependencies]
jsonkit = { git = "https://github.com/u/jsonkit", version = "^1.2" }
strkit = { path = "../strkit" }
```

The package tool lives behind `mandela pkg`:

- `pkg init [name]` writes a minimal manifest.
- `pkg add NAME --git URL [--version RANGE]` or
  `pkg add NAME --path DIR [--version RANGE]` validates the dependency
  first (a git source must carry a tag and a manifest version that
  satisfy the range), then writes the manifest, vendors the sources
  into `vendor/NAME/` and records the resolution in `mandela.lock`.
  An impossible range is rejected before the manifest changes.
- `pkg lock` re-resolves every dependency — recursively, reading each
  dependency's own manifest — and re-vendors. It is deterministic: the
  same inputs produce a byte-identical lockfile.
- `pkg verify` checks, offline, that the manifest has not drifted from
  the lock, that every package is vendored, and that the sha256 of the
  vendored content matches the lock; it also compares path dependencies
  against their source trees.

Versions follow semver. A range is `^1.2` (>=1.2.0, <2.0.0; for
0.x, ^0.2.3 stays below 0.3.0), `~1.2` (below 1.3.0), comparisons
`>=`, `<=`, `>`, `<`, an exact `1.2.3` (with or without `=`) and
comma-joined pairs; empty or `*` matches anything. A git dependency
resolves to the highest tag that satisfies the range; the lockfile
records the resolved version, the commit revision and the content
hash, so the same lock rebuilds the same tree without touching the
network.

Import resolution gained one base directory: after the importing
file's directory and the entry file's directory, every loader (the
compiler, the reference backend and the interpreter) also searches
`vendor/` next to the entry file, before the standard library. A
vendored package is therefore just a module tree — `import jsonkit`
finds `vendor/jsonkit/__init__.mnd`. Git clones are cached per source
and reference under `~/.cache/mandela/pkg` (or `MANDELA_PKG_CACHE`),
so repeated locks and builds do not re-fetch.

## 28. System library round two: sockets, signals, shared memory, poll (v1.43)

Twenty-four builtins complete the systems story of v1.35-v1.40. They
all exist in the compiled runtime and in the interpreter; the direct
machine-code backend reports them as unsupported, like the rest of the
syscall-backed builtins.

**Sockets.** `tcp_listen(port)` binds 127.0.0.1 (SO_REUSEADDR) and
returns a listening fd, `sock_port(fd)` reports the bound port (0 for
a UNIX socket), `tcp_connect(host, port)` walks getaddrinfo, and
`tcp_accept(fd)` returns a connection fd. `unix_listen(path)` and
`unix_connect(path)` speak AF_UNIX over the same accept/send/recv
calls. `sock_send(fd, bytes)` sends fully (MSG_NOSIGNAL, so a closed
peer raises no SIGPIPE), `sock_recv(fd, max)` returns up to max bytes
as bytes - empty bytes mean EOF. `fd_read`/`fd_write`/`fd_close` are
the plain read(2)/write(2)/close(2) layer for pipes and files.
All blocking calls retry on EINTR.

**Signals.** The model is polling, not interruption: `sig_watch(sig)`
installs a catcher for 1, 2, 10, 12, 15 (SIGHUP, SIGINT, SIGTERM,
SIGUSR1, SIGUSR2) that stores the number in a `volatile sig_atomic_t`,
`sig_last()` reads it, `raise_sig(sig)` and `pid_kill(pid, sig)` send,
`sig_default(sig)` restores the disposition. No handler code runs
inside the signal mask, so nothing in the language is async-signal
unsafe. In the interpreter the whole program lives in a worker thread
(for the large stack), so handler registration is dispatched to the
python main thread through a queue - the same polling semantics.

**Shared memory.** `shm_create(name, size)` opens
`/dev/shm/name` (POSIX shm_open), truncates it and returns an fd;
`shm_map(fd, size, writable)` maps it MAP_SHARED and returns a handle,
`shm_get_i64`/`shm_set_i64` move aligned 64-bit words by index,
`shm_unmap(handle)` unmaps, `shm_unlink(name)` removes the object.
The runtime keeps a handle-to-size registry, so bounds are checked on
every access and a read-only map refuses nothing that a write map
refuses - the kernel enforces protection. The interpreter maps the
same /dev/shm files, so both runtimes agree on object identity.

**Evented IO.** `pipe_pair()` returns `[rfd, wfd]`,
`poll_read(fd, timeout_ms)` and `poll_write(fd, timeout_ms)` answer
1/0 (ready/timeout), and `poll_many(read_fds, write_fds, timeout_ms)`
takes two lists and returns a mask per input fd in order: bit 0 read
ready, bit 1 write ready (POLLERR and POLLHUP count as ready, so a
closed peer never spins). A negative timeout blocks indefinitely;
the lists may be empty.

## 29. Documentation: doc comments and the reference generator (v1.44)

Documentation lives in the source and is plain text. A `##` line
directly above a declaration documents it; a `##!` line in the head
of a file documents the module itself. Both are ordinary `#`
comments to the lexer, so nothing in the parse tree changes, `fmt`
keeps them verbatim (comments already round-trip on `nl` tokens),
and no codegen depends on them. A doc block attaches to the nearest
declaration below it and never skips past real code: blank and plain
`#` comment lines are transparent, any other line stops the search.

`mandela doc <file.mnd|dir> [-o out.md]` turns that text into a
Markdown reference. For a file it emits `# module <name>`, the module
doc, then `## Types`, `## Constants`, `## Variables`, `## Functions`
and `## Macros` sections; structs list their fields (with field docs)
and methods, unions and enums list variants, functions carry the
exact signature `name[T](mut p: type) -> ret` as parsed from the
source. A directory documents every `*.mnd` module in it, separated
by `---`. The generator lives in `src/docgen.mnd` (text classification
plus the ordinary lexer/parser for signatures) and is exposed through
the compiler CLI next to `fmt`.

One parser fix came with it: comment lines between a `struct` /
`union` / `enum` header and its indented body used to be a parse
error; all three now skip blank and comment lines before the body,
matching `def` blocks, so a doc can sit right below a struct header.

The compiler's own small modules (lexer, errors, test runner) and
`stdlib/assert.mnd` are documented with the same `##`/`##!` scheme,
and `tests/doclib.mnd` plus its golden `tests/doclib.mnd.md` guard
the generator in the test suite (`doc` legs, one for stdout, one for
`-o`).

## 30. The standard library: collections and strings (v1.45)

The standard library is written in Mandela itself and ships as plain
modules next to the compiler: `assert` (v1.27), `collections` and
`strings` (v1.45). Imports resolve against the directory of the
importing file first, then the entry directory, `vendor/`, and
`MANDELA_STDLIB` last, so a local `collections.mnd` shadows the
library one — the stdlib is an ordinary fallback, not a privileged
namespace. Module files with top-level statements run that code at
import time; stdlib modules declare functions and structs only.

`collections` provides `Set[T]` over the insertion-ordered dict
(`set_new`, `set_from_list`, `set_add`, `set_remove`, `set_has`,
`set_size`, `set_to_list`, `set_union`, `set_intersection`,
`set_difference`, `set_subset`, `set_eq`), `Stack[T]` and `Queue[T]`
over the built-in list (the queue dequeues in amortized O(1) by
compacting consumed head slots once they exceed half of the
storage), typed binary heaps `HeapInt`/`HeapStr`/`HeapF64` driven by
an injected comparator (`heap_min_*`/`heap_max_*` constructors,
`heap_push_*`/`heap_pop_*`/`heap_peek_*`/`heap_size_*`), ascending
and descending comparators for all three element types, stable
comparison sorts (`sort_by_int`/`sort_by_str`/`sort_by_f64` over a
`fn(T, T) -> int` comparator), and list utilities (`sum_ints`,
`sum_f64s`, `contains_*`, `min_*`/`max_*` returning
`Result[T, str]` with `Err("empty list")`, `any_*`/`all_*` over a
predicate, `reversed[T]`).

`strings` provides `join_str`, `reverse` (Unicode-aware),
`pad_left`/`pad_right` (abort on an empty fill), `strip_prefix`/
`strip_suffix` (return the input unchanged when there is nothing to
strip), `is_digits`, checked parsing that never panics
(`parse_int`/`parse_f64` returning `Result`; the float parser
accepts optional sign and `digits` or `digits.digits`, no exponent),
`split_lines` (`\n`-separated, `\r` stripped, no empty line after a
trailing newline) and `word_count` (space, tab, CR and LF runs).

Two language facts shape the API and are recorded here on purpose.
First, structs are reference values, so the mutating helpers take
the structure as an ordinary parameter and update it in place; the
call-site `let mut` rule (E0596) applies to method calls, not to
free functions. Second, function-typed parameters are not yet
substituted inside generic code (generic functions with `fn(T)`
parameters are rejected by the checker, verified in 2.0), which is
why the collections API is functional and the heaps are concrete
per element type; lifting the restriction is a language item, not
a library one. Methods, by contrast, are visible through module
imports since the 2.0 audit — a method declared in an imported
module is callable on its struct type (verified on both engines).

Method dispatch also works through type parameters (v4.7): in a
generic body, a method call on a value whose static type is a bare
non-const type parameter (`x.upper()` where `x: T`) is accepted by
the checker for any method name — the instantiation is not known at
check time (one body per declaration), so the call is validated
dynamically. When the method name matches one of the thirteen `str`
methods, the call is checked against that signature (arity E0061,
argument types E0308) and returns the `str`-method result type;
any other name is accepted without static arity or argument checks
and its result falls back to `int`, so uses that need another
static type surface E0308 at the use site. Stated as a rule for the
fallback case: the result of a method call on a bare type parameter
is typed `int`; using it in a position expecting a different type
requires the caller to bind the method result to a concrete type at
the instantiation site or to use the value in a dynamically-typed
context (for example `str(...)`, whose parameter is `any`). This is
inherent to the design, and the reason is worth stating precisely:
typing the result statically would require emitting one body per
instantiation, with the receiver and every parameter at their
concrete types, so that the checker could resolve the method name
against a known receiver type at compile time. The C backend does
the opposite — it emits exactly one body per declaration, with the
receiver and every parameter carried as runtime-tagged `MndValue`
values, and dispatches method calls on bare type parameters
dynamically at runtime (`mnd_call_method`) — so the concrete result
type exists only at runtime, and check time, seeing one
declaration-wide body with no substitution, has nothing to type the
call against. The same holds for the interpreter's evaluator, which
runs the single body against runtime-tagged values as well. At
runtime the call
dispatches on the concrete receiver through the same method tables
as concrete receivers — `str`, `dict` and struct methods all
resolve, a struct's fn-typed field called through `T` reaches the
field value — and a receiver whose type has no such method panics
with the standard `no method ... on type ...` message (interpreter
and C runtime, verified parity; the machine backend still rejects
method calls outright, and monomorphization makes `T` concrete
there, so the case cannot arise). Explicit type arguments on such
a call are rejected with E0107 as before, and a `str`-named method
shadows a same-named struct method only at check time — the
runtime still dispatches to whatever the concrete receiver
provides.

Every positive test for the library runs on both engines with
byte-identical output, the panic contract of an empty queue matches
the standard index panic on both engines, and `mandela doc stdlib`
documents all three modules from their `##`/`##!` doc comments
(v1.44).

## 31. Text formats: JSON, base64/hex and CSV (v1.46)

Three more pure-Mandela stdlib modules, all following the same shape
as `collections` and `strings`: plain data structures, free
functions, `Result`-typed errors carrying character offsets, and
byte-identical behavior on both engines.

`json` models a document as the recursive enum `JsonVal` (`JNull`,
`JBool`, `JInt`, `JNum`, `JStr`, `JArr`, `JObj`) and builds it with
a strict recursive-descent parser over a `JParser{s, i, depth}`
cursor. `json_parse(s)` returns `Result[JsonVal, str]` where the
error names the character offset (`at 6: trailing data`); the
grammar is strict JSON: no leading zeros, no trailing commas, one
value per document, whitespace limited to space/tab/CR/LF, a
nesting cap of 128 reported as `nesting too deep`. Integers become
`JInt` only when they fit the 64-bit range — the bound is checked
lexicographically against `9223372036854775807`/`...808` so the
`int` built-in never sees an out-of-range literal (it would panic).
Fractional or exponent numbers become `JNum`: the mantissa goes
through `f64` and the exponent is applied by repeated `*10.0`
scaling, so a value that would overflow to infinity is
`number out of range` instead of a silent `inf`, and underflow
silently becomes `0.0`. String escapes cover the JSON set;
`\uXXXX` is decoded, a high surrogate must pair with a low one and
the two combine into one character, a lone surrogate is an error,
and raw C0 controls are rejected. `json_emit(v)` prints compact
JSON: dict insertion order keeps object keys in input order across
a parse → emit → parse round trip, and floats print through the
built-in `str`, whose output (including forms like `1e+20`) is
valid JSON.

`encoding` implements base64 (RFC 4648, standard alphabet) and hex
in both directions over byte lists typed `list[int]` with values
0..255 — `u8` arithmetic cannot produce or feed `int` operands, so
the §9 byte type is not usable for the shifting math and the
contract is documented instead of implied. `b64_encode` emits
padded output; `b64_decode` accepts optional padding, rejects data
after padding, `m % 4 == 1` lengths and non-alphabet characters
with the offset. `hex_encode` is lowercase; `hex_decode` accepts
either case and rejects odd lengths and foreign characters.

`csv` reads and writes RFC 4180-style records: quoted fields with
doubled-quote escaping, delimiters and line breaks inside quotes,
CRLF/LF/CR record separators on input, blank lines ignored (a
quoted empty field still counts as content), and a configurable
single-character delimiter (`csv_parse_sep`/`csv_emit`);
`csv_emit` ends every record with `\n` and quotes fields
containing the delimiter, a quote, CR or LF. An unterminated quote
or a quote inside an unquoted field is an `Err` with the offset.

Building these modules audited two language edges and the results
are pinned by tests. First, `substr(s, start, len)` takes an
offset and a COUNT (§8) — `is_digits` in `strings` had read it as
an end offset and panicked on scans of three or more characters;
it is fixed and `parse_int`/`parse_f64` regressions cover long
inputs. Second, `or` evaluates both operands (§11); the JSON
parser uses nested `if` guards instead. A third observation, not
fixed here: `from`-importing an enum and using it only in patterns
or annotations still warns `unused import` — checker bookkeeping,
candidate for v1.47.

## 32. LSP round two: hover, definition, completion (v1.47)

The server grows the read side of the protocol:
`textDocument/hover`, `textDocument/definition` and
`textDocument/completion`, implemented by `src/lspsym.mnd` on top of
the plain AST (lexer + parser) and the `##` doc extraction of the
doc generator. The checker is not involved, so the new queries can
never change diagnostics. hover returns the signature in backticks
plus the attached `##` doc as markdown. definition returns the
declaration site inside the workspace: locals resolve to their
`let`, bare names to top-level or `from`-imported declarations, and
`mod.member` access to the module's own file. completion offers
module members after an import alias, fields and methods after a
variable annotated with a struct type, and the built-in string
methods after a string; any other position completes nothing.
Resolution approximates nested shadowing by position (the last `let`
at or before the cursor wins); match bindings are not resolved.

The scratch document the diagnostics child process checks now sits
in the document's own directory, so local imports produce the same
diagnostics the real file gets; `/tmp` remains the fallback for
virtual URIs. The fixed two-file project in `tests/lsp_project/`
is exercised end-to-end by `tests/lsp_client.py`: hover on a
module, a const, a function, a field, a local and a string method;
definition from a constructor, an annotation, a local, module
members and a string method (which has no file and answers null);
completion for all three contexts and the null case.

## 33. Dictionary pairs and match guards (v1.48)

A `for` binding may name two variables: `for (k, v) in d` iterates a
dictionary in insertion order, binding `k` to the key and `v` to the
value of each entry. The iterable must be a dictionary — anything
else is E0277; the loop variables are immutable loopvars. `break`
and `continue` behave as in every loop. The interpreter, the
compiled runtimes and both C emitters agree on order and semantics;
the direct machine-code backend rejects pair iteration with a clear
error (it does not model dictionaries yet).

A match arm may carry a guard: `case pat if cond:`. The pattern
binds first, then `cond` is evaluated in the arm's binding scope
and must be `bool` (E0308 otherwise); a false guard falls through
to the next arm, and a subject with no arm whose pattern matched
and whose guard held panics with "no arm matched the value".
Exhaustiveness counts guards conservatively: a guarded arm never
covers its pattern, so a match whose arms all carry guards needs an
explicit `case _:` (E0004 lists the missing variants otherwise).
Match bindings are immutable inside the arm, as without a guard.

## 34. Mutable closure captures (v1.49)

A lambda may borrow locals of the enclosing function for mutation:
`fn(x: int) -> int capture &mut total:`. The `capture` clause follows
the return type and lists the captured roots, each `&mut name`; only
plain mutable variables and parameters of the current call frame
qualify — globals, stack buffers and immutable bindings are rejected
(E0598, E0628 and E0596 respectively, matching the `&mut T` rules of
§2.3), and capturing a root that a closure of the same function
already borrows is `E0499`. Inside the lambda a captured name reads
and writes the original variable directly: scalar rebinding, list and
dict rebinding and field writes are all visible to the caller the
moment the lambda runs. A closure without a `capture` clause captures
by value as before, and the two capture styles may coexist in one
program.

The borrow lives from the closure's creation to the last textual use
of the closure value in its function. Within that window the captured
roots are frozen: reading, writing or re-capturing them directly
outside the closure is `E0501`, and a nested lambda may neither
capture nor call a mutable closure (`E0500`). After the last use of
the closure the variables are ordinary locals again. A mutable
closure cannot leave its function: a `return` of it or of a value
containing it, storing it in a field, element or global, passing it
to a user-defined function, or spawning it is `E0500`. Two shapes are
always legal: a direct binding (`let f = fn ... capture &mut x:`)
followed by calls of `f`, and an immediate call. Built-ins that run
their callback before returning (`map`, `filter`, `sort`) may also
receive a mutable closure, since the call frame stays alive.

At run time the borrow is a pointer: the native emitter stores the
address of the local in the closure environment, the interpreter
stores a reference to the variable's slot, and the stack-lifetime
rule is what keeps both sound — escape analysis happens entirely in
the checker, and the compiled code adds no checks.

## 35. The first additive release: new built-ins, stdlib modules and `fmt --check` (v2.1.0)

The first release under the frozen core (`COMPAT.md`): no syntax or
semantics of §1–34 changed, everything below is additive.

### 35.1 `min` and `max`

`min(a, b)` and `max(a, b)` take two numbers of the same type — `int`, a
fixed-width integer, `f64` or `f32` — and return that type; the value keeps
its fixed-width tag. Both arguments are always evaluated (they are ordinary
calls, not short-circuiting forms). Two integer constants fold at check
time. Mixing numeric types is `E0308`; both engines implement the same
branch order, so an all-NaN pair produces the second argument on both.

### 35.2 stdlib: `random`, `mathx`, `timefmt`

Three new stdlib modules, written in Mandela over the existing built-ins
and verified on both engines with byte-identical output:

- `random` — deterministic pseudo-random numbers: the MINSTD Lehmer
  generator (`state = state * 48271 mod 2147483647`), `rng_new`,
  `rng_next`, `rng_range`, `rng_next_float`, `rng_choice`,
  `rng_shuffle`. The sequence depends only on the seed, so both engines
  and every platform produce the same numbers; it is not a cryptographic
  generator.
- `mathx` — `gcd`, `lcm`, `is_prime`, `sqrt_int` (exact floor root by
  binary search), `clamp`, and the aggregates `sum`, `mean`, `median`,
  `variance`, `stddev` over `list[int]`.
- `timefmt` — UTC civil calendar arithmetic over epoch seconds (Howard
  Hinnant's algorithms): `days_from_civil`, `civil_from_days`,
  `days_in_month`, `is_leap`, ISO-8601 formatting (`iso_from_epoch`,
  `iso_full_from_epoch`), checked parsing (`iso_to_epoch`, returning
  `Result[int, str]`) and `duration_hms`. No time-zone rules, no leap
  seconds.

Two checker facts confirmed and now documented: accessing fields of an
imported struct requires importing the struct itself with `from`
(`import m` + `c.field` is `E0609`), and a generic call through a module
needs explicit type arguments (`rng_shuffle[str](r, xs)`), as recorded
in §4.1.

### 35.3 `fmt --check`

`mandela fmt --check <file.mnd> ...` verifies that the files are already
in the canonical format without writing anything: formatted files pass
silently (exit 0), a file that `fmt` would change is reported as
`fmt: <file> is not formatted` and the command exits 1 — the
CI-friendly mode. The formatter's spacing rules were also fixed in this
release: a binary operator before a parenthesized operand keeps its
space (`lo + (hi - lo + 1) / 2`), and `-` after a closing bracket is
recognized as binary (`f64(x) - mu`), so `fmt` no longer rewrites such
lines into tighter, wrong-looking forms.

## 36. CLI argument parsing and leveled logging (v2.2.0)

The second additive release under the frozen core: two new stdlib
modules, no changes to the syntax or semantics of §1–35.

### 36.1 stdlib `argparse`

`argparse` turns a `list[str]` (typically `args()` output without the
program name) into an `Args` value: `args_parse(argv, value_flags)`
returns `Result[Args, str]`. Options named in `value_flags` consume a
following value (`-o out`, `--out out`) or an `=value` part
(`-o=out`, `--out=out`); other `-x`/`--xxx` tokens become switches;
`--` stops option parsing; everything after it, and bare `-`, is
positional. The last occurrence of an option wins. Errors: an option
that needs a value at end of input (`args: option ... needs a value`)
and unknown tokens (`args: unknown option ...`). The accessors are
`args_flag(a, name, default)`, `args_switch(a, name)`,
`args_positional(a, i)` and `args_positional_count(a)`. The module is
named `argparse` (not `args`) because an import binding may not
shadow the `args()` built-in — `import args` is `E0252`.

### 36.2 stdlib `log`

`log` is leveled logging to stderr: level constants `LOG_DEBUG`,
`LOG_INFO`, `LOG_WARN`, `LOG_ERROR`, `LOG_OFF` (an int order, 0..4);
a `Logger` holds a minimum level and an optional prefix;
`log_new`, `log_set_level`, `log_set_prefix`, and the emitters
`log_log` plus the `log_debug`/`log_info`/`log_warn`/`log_error`
wrappers. `log_line(level, msg)` is the pure formatter, producing
`[LEVEL] msg`; it panics on an unknown level. There are no
timestamps: two engines emit byte-identical stderr, which the test
legs rely on — log legs therefore use `eprint` output only, so the
merged stdout/stderr capture stays order-deterministic.

## 37. The third stdlib round: toml, path, iter, chan, proptest, and the test runner (v2.5.0)

The third additive release under the frozen core. Two checker defects
are corrected along the way; both made the checker reject valid
programs or warn about valid code, so no accepted program changes
meaning.

### 37.1 Checker defect fixes

First, type annotations of the form `fn(list[int]) -> bool` were
mangled in `ck_res_lengths`: the bracket of the parameter type was
read as a top-level generic bracket, the stored parameter type became
`fn(list[int])->in]`, and a function value of the correct type never
matched. Function types are now normalized bracket-aware, so passing
`fn` values with bracketed parameters between functions works, and a
positive leg covers it. Second, a type imported with `from X import T`
and used only inside type annotations (a plain generic struct, a
generic struct nested in `dict[str, T]`, or an enum) did not count as
a use, and the checker emitted a false `warning: unused import`;
annotations now count, and a positive leg pins the byte-exact output.

### 37.2 stdlib `toml`

`toml` reads the TOML subset a manifest needs: table headers `[a.b]`,
arrays of tables `[[x]]`, bare, quoted and dotted keys, basic strings
with `\b \t \n \f \r \" \\ \uXXXX` escapes, literal strings `'...'`,
integers with `_` separators, floats, booleans, multi-line arrays with
comments inside, and single-line inline tables. `toml_parse(s)`
returns `Result[dict[str, TomlVal], str]`; `TomlVal` is the recursive
enum `TStr/TInt/TNum/TBool/TArr/TTab`, duplicate keys keep the last
value, dates, hex integers and multi-line strings are outside the
subset and are reported as errors with a character offset. Lookups go
through `toml_get(d, "package.name")` plus the typed getters
`toml_get_str/int/float/bool/arr/table` and the value extractors
`toml_str/int/float/bool/arr/table`. The parser is a recursive-descent
cursor like the JSON one, with a depth cap of 64.

### 37.3 stdlib `path`

`path` is lexical path handling with no file system access, so every
function is deterministic and identical on both engines: `path_split`,
`path_join` (an absolute component restarts the path),
`path_norm` (`.` collapses, `..` pops, leading `..` on a relative
path and `..` at the root of an absolute path are kept), `path_base`,
`path_dir` (`.` for a bare file name, `/` for the root),
`path_dot`/`path_ext`/`path_stem` (a leading dot does not make an
extension), `path_is_abs`, `path_abs(p, base)` and
`path_rel(p, base)` computed on components. The separator is always
`/`.

### 37.4 stdlib `iter`

`iter` wraps the list builtins as free functions. `map`/`filter`/
`reduce`/`each` ship as `int`, `str` and `f64` flavors
(`iter_map_int`, `iter_reduce_str`, ...); since v4.0 function-typed
parameters substitute inside generic code, and the generic forms are
planned as a follow-up minor with the flavored names kept as wrappers.
`iter_take`,
`iter_drop`, `iter_chunks` and `iter_flat` are generic; counts
outside the length are clamped, `iter_chunks` panics on a size below
one.

### 37.5 stdlib `chan`

`chan` is an MPMC FIFO channel over `Mutex` and `Atomic`:
`chan_new[T](cap)` bounds the queue (0 is unbounded), `chan_send`
blocks while the queue is full and returns `false` after a close,
`chan_recv` returns values in FIFO order and `Err("closed")` once the
channel is closed and drained, `chan_try_send`/`chan_try_recv` never
block (`Err("empty")` while open), `chan_close` is idempotent and
returns whether this call did the closing, `chan_len` and
`chan_is_closed` observe the state. Mandela has no sleep, so blocking
is a polling loop that releases the lock between checks; the closed
flag is an `Atomic` read without the lock, which is what wakes the
readers. The consumed head compacts like the collections queue.

### 37.6 stdlib `proptest`

`proptest` is property-based testing over the MINSTD stream:
`prop_int`, `prop_list_int` and `prop_str` run `runs` generated
inputs against a predicate and, on the first failure, shrink the
counterexample - list elements are removed, magnitudes are halved
toward zero with the sign kept, then single steps are tried - and
return a `PropRes` with the property name, seed, run number and the
formatted minimal input. `prop_line` renders `ok <name>` or
`FAIL <name>: run N, seed S, input X`, `prop_all_ok` aggregates.
Everything is seeded integer math, so the same seed reproduces the
same inputs and the same report on both engines.

### 37.7 The test runner flags

`mandela test` learns `--list` (print the found files and the count
without running), `--filter SUB` (keep the paths containing SUB) and
`--last` (rerun the failures saved in the report). Every run writes
the failed paths to the report file - `.mandela_test_last` in the
working directory by default, overridable per run with `--report
FILE` or via `MANDALA_TEST_REPORT` - so a `--last` after a fix
converges and prints `no failed tests` once the report is empty.

## 38. Structured concurrency, the unit memo, `@derive` and the Windows target (v3.0.0)

The first major-version bump keeps the frozen core untouched: every
change here is a new stdlib module, new tooling, a new attribute or a
checker infrastructure upgrade. wasm32 stays a roadmap candidate, not
a shipped target.

### 38.1 stdlib `tasks`

`tasks` is structured concurrency over `spawn`/`join`, the `chan`
module and `Atomic`. `task_scope()` builds a scope that remembers
spawned handles and carries a cancel flag; `task_go(scope, f)` spawns
`fn() -> nil` tasks into it, `task_wait(scope)` joins them all and
returns the count, `task_cancel` raises the flag and
`task_cancelled` polls it. `task_race_int(fs)` runs every producer
and returns the first value that reaches the internal channel, then
cancels and joins the rest; `task_timeout_int(f, ms)` and
`task_timeout_str(f, ms)` bound one producer by wall time and return
`Err("timeout")` past the deadline. Since v4.0 the forms are generic:
`task_race[T](fs)` and `task_timeout[T](f, ms)` serve any producer
type (`fn`-typed parameters substitute inside generic code); the
flavored names remain as wrappers forwarding to the generic forms.
The racers send their results through an MPMC channel.
Every wait is a polling loop that releases the lock between checks -
Mandela has no sleep. Race and timeout outcomes depend on timing, so
test legs use one fast producer and slow producers that only spin or
answer after cancellation, keeping the outputs deterministic.

### 38.2 The unit memo and `mandela check dir`

The checker keeps an in-process unit memo: every imported module is
stored with its parsed-and-verified unit record (symbols, layouts,
diagnostics), and a later `check_program` call in the same process
reuses the record when the file on disk still matches the memoized
text and every transitive dependency is memoized and matches too -
content equality, checked transitively with a cycle guard. A changed
module invalidates itself and its dependents. `mandela check dir`
walks the directory tree, checks every `.mnd` file in one process,
prints one `=== path ok|fail` line per file plus a
`checked N files: M ok, K failed` summary, and exits 1 when any file
failed. Shared imports are parsed, checked and diagnosed once per
run, so a project check costs far less than per-file invocations;
cross-run reuse stays with the launcher's per-module skip cache
(v1.48), whose keys are module and dependency hashes. The launcher
routes directory targets straight to the compiler - the skip cache
is per-file. The Windows runtime panics are the only behavioral
differences between platforms; the memo itself is platform-neutral.

### 38.3 `@derive(show, default, json)`

Structs accept `@derive(show, default, json)`. `show` synthesizes a
`show(self: S) -> str` method producing `S{f: v, ...}`: string fields
print raw, numbers, bools, bytes, lists and dicts go through `str`,
and fields of struct types call their own derived `show` - a nested
struct without `show` is a compile error at the call site. `default`
synthesizes the free function `<S>_default() -> S` with the zero
value of every field: numbers zero, strings empty, bools false,
lists and dicts empty, pointers nil, bytes `bytes_new(0, 0)`, and
nested structs through their own `<T>_default`. `@derive` on a
generic struct is `E0655`; a field `default` cannot build (arena,
allocator, thread handle, function) is `E0656`. Derivation is
declaration-level: the checker synthesizes the method nodes before
collection, so derived methods are ordinary code for both engines;
the interpreter mirrors the same synthesis over its own AST before
execution, and both produce identical output. Derived methods are
not listed by `mandela doc`, which documents the written source.

`@derive(json)` (v4.3) additionally synthesizes `to_json(self: S) -> str`
producing compact JSON - `{"name": value, ...}` in field order, no
whitespace - plus, when any field carries JSON string content, the free
helper `<S>_json_escape(s: str) -> str`. Rendering rules: `str` fields are
quoted with the JSON escaping rules (`"` -> `\"`, `\` -> `\\`, the short
escapes `\b \t \n \f \r`, other C0 controls as lowercase `\u00xx`, every
other character passes through as UTF-8); `int`, `f64`, `f32`, bools and
fixed-width integers render through `str` (so `true`/`false`, `5.0`);
`ptr[T]` and `own[T]` fields render as `null`; `list[T]` fields render as
arrays and `dict[str, T]`/`dict[int, T]` fields as objects in key insertion
order (int keys are quoted like any other JSON string key); nested struct
fields call their own `to_json`, which requires them to derive `json` too -
a same-unit nested struct without `json` is `E0658`, an imported one fails
with `E0599` at the call site. A field the synthesizer cannot serialize
(`bytes`, function, thread handle, arena, allocator, array, slice,
non-`str`/`int` dict keys) is `E0658`. `@derive(json)` on a generic struct
is rejected by the same `E0655` check as the other traits. Float formatting
uses the same `str` path as `show`, so the C backend and the interpreter
emit byte-identical JSON.

### 38.4 The Windows target

The C backend compiles the runtime under mingw-w64 (`#ifdef _WIN32`):
TCP sockets go through winsock2 (`WSAStartup`, `SOCKET` handles,
`closesocket`, winsock `send`/`recv`/`getsockname`/`getaddrinfo`),
shared memory through named `CreateFileMappingA`/`MapViewOfFile`
(`shm_unlink` is a no-op, mappings disappear with the last handle),
processes through `CreateProcessA` with pipes for `exec_capture`, and
`env_set` through `_putenv`. Threads keep pthreads via winpthreads.
`unix_listen`/`unix_connect`, `sig_watch`/`sig_default`/`raise_sig`/
`pid_kill`, `poll_read`/`poll_write`/`poll_many` and `pipe_pair`
panic with a clear message on Windows. The CI matrix runs a Windows
leg: bootstrap under `x86_64-w64-mingw32-gcc`, `version` and `check`
under wine, then a built program compiled from the emitted C and run
under wine. wasm32 stays deferred: the direct backend emits machine
code, and a WASI toolchain would only serve the C backend, which the
roadmap tracks as a separate candidate.

## 39. The directory map and machine-code lists (v3.1.0)

### 39.1 `mandela map`

`mandela map <file.mnd|dir> [-o out.md] [--docs]` prints a compact
outline: one line per top-level declaration in source order. A struct
line carries its type parameters, indented field lines and indented
method signatures; a union line carries indented variants; an enum
carries variants with payload parentheses; `const` and `let` lines
carry the annotated type, `let mut` keeps the `mut`; `def` and
`extern` lines reuse the docgen signature form; macros carry their
parameter list. `--docs` appends one indented `>` line under each
documented declaration with the first line of its `##` block, and one
`>` line under the file header with the first line of the `##!` module
doc; declarations without docs and undocumented files stay silent.
Over a directory, files sort by name, `__init__.mnd` is skipped, and
the output starts with `# <dirname>` followed by `## <basename>`
sections; a single file starts with `# <basename>`. Two runs on the
same input are byte-identical. `map` never type-checks: it reads the
syntax tree only, so an outline works on files the checker rejects.

### 39.2 `list[int]` in the direct machine backend

The freestanding backend (`mandela build --backend native`, ELF with
direct syscalls, no libc and no C compiler) now lowers `list[int]`:
literals, `len`, index read and element assignment, `push`, `pop`,
`for` over a list, and lists as function parameters and return
values. A list value is one slot holding a pointer to a header
`{len, cap, items}` carved from the bump allocator; `push` doubles
the capacity starting at four and copies the old slots; `pop` returns
the last element and shrinks `len`. Evaluation order matches the C
backend: base, key, then value. `for` snapshots the length once and
fetches elements live from the header each iteration, so `push`
inside the loop appends beyond the snapshot without changing its
trip count, exactly like `mnd_iter_len` in the C runtime. Panics keep
the C-backend texts byte-for-byte: `index out of bounds: the len is N
but the index is I` (negative or past-the-end) and `pop from an empty
list`, exit code 101. The fix also resurrects `rt_panic_index`, whose
old code folded absolute addresses while gluing the message and had
never been reached by a test leg. Everything outside this subset
(dict, structs, match, for-pairs, imports, closures, fn values,
`Result`) is still rejected with the backend's clear "not supported"
message and stays on the C backend; the acceptance legs run the same
program through the interpreter and the freestanding build and
require identical output, plus an aarch64 cross build.

## 40. The workspace, lint and manifest capabilities (v3.2.0)

### 40.1 `Mandela.workspace` and the shared lockfile

A monorepo root carries `Mandela.workspace` with a `[workspace]`
table: `name` is informational and `members` is a list of globs
(`pkg/**`, `apps/*`) evaluated with recursive glob semantics from the
workspace root. A member is a matched directory holding a
`Mandela.toml` with a `[package] name`; the workspace root's own
manifest, when present, makes the root one more member. A pattern
that matches no package is an error, two members may not share a
package name, and a member sitting inside another member is an error;
members sort by package name and every listing is deterministic.

`mandela pkg lock` and `mandela pkg verify` detect a workspace above
the working directory and switch to the shared mode: one
`mandela.lock` at the root, one `vendor/` at the root. Each locked
entry records `member`, the comma-joined list of members that pull it
in; the same dependency used by two members resolves once, and two
members needing the same name from different sources fail the lock.
The lockfile `manifest` hash covers every member's `[dependencies]`
table, so `verify` flags any member manifest drift, checks each
member's dependencies against the entry list, verifies vendored
content by tree hash and keeps the path-dependency freshness rule per
member. `pkg add`, `init` and per-member manifests keep their
single-package behavior; adding a dependency inside a member then
relocks the whole workspace.

`mandela workspace <test|fmt|check> [args...]` runs the tool in every
member directory in name order: `mandela test` (plus the extra
arguments), `mandela fmt .` or `mandela check .`. A failing member
does not stop the others; the summary line counts members and
failures, and the exit code is 1 when any member failed. The runner
points child processes at the shared vendor directory through the
`MANDELA_VENDOR` environment variable, and all three engines (the
checker, the code generator and the bootstrap interpreter) search
that directory after the entry directory's own `vendor/`, next to
`MANDELA_STDLIB`. The same variable works for any single command, so
`mandela run` inside a member builds and executes against the
workspace vendor.

### 40.2 `mandela lint`

`mandela lint <file.mnd|dir> [--deny]` reports style and hygiene
warnings on top of the type checker; warnings never fail the run
unless `--deny` turns any of them into exit code 1, and files with
type errors still fail as usual with their errors printed. Over a
directory it walks every `.mnd` file recursively and prints one
`=== path ok|fail` line per file plus a
`linted N files: W warnings, F failed` summary, matching the `check
dir` layout.

Three rules, all on by default and each switchable from the `[lint]`
section of the nearest `Mandela.toml` above the linted file (`key =
false` turns a rule off): `unused-imports`, `naming` and `caps`.
Unused imports reuse the checker's own warnings: `set_lint_capture`
keeps the entry module's warnings in a list instead of printing them,
so `lint` reports `unused import \`x\`` with the same rendered spans
as the compiler. The naming rule walks top-level declarations:
`def`, `extern`, macros and `let`/`const` names must be lower snake
case or UPPER_SNAKE, `struct`, `union`, `enum` and enum variants must
be CamelCase, leading underscores are exempt, and struct methods are
held to the function rule. The manifest is looked up once per
directory per run.

### 40.3 Manifest capabilities

When the manifest declares `[package] caps = [".Fs", ".Net",
".Process"]`, lint checks every call of a builtin that touches
outside state: files (`read_file`, `write_file`, `list_dir`,
`file_size`, `rename_file`, `remove_file`, `file_exists`,
`dir_exists`, `fd_read`, `fd_write`, `fd_close`) need `.Fs`, network
(`tcp_*`, `unix_*`, `sock_*`, `poll_*`) need `.Net`, and processes
(`exec`, `exec_capture`, `spawn`, `pid_kill`, `pipe_pair`, signals,
shared memory) need `.Process`. A call outside the declared list
warns at the call site; a capability outside the known set warns at
the manifest (rendered against the manifest source). Without a
`caps` declaration the rule stays silent, matching the opt-in,
non-blocking design: the checker core never rejects a program over
capabilities.

## 41. The wasm32-wasi target (v3.3.0)

### 41.1 The emitter

`build --backend native --target wasm32-wasi` lowers through the same
machine-code IR as the ELF backends and renders it as a binary WebAssembly
module (`mc_wasm.py` beside `mc_elf.py`). The WASI toolchain is not
involved: the module imports exactly two preview1 functions,
`fd_write` and `proc_exit`; linear memory grows with `memory.grow`
instead of `mmap`; a single mutable i64 global holds the stack pointer;
read-only data, runtime state, globals and the stack are laid out in
one data segment, the heap following the grown pages. The module
exports `memory` and `_start`; a zero-argument wrapper seeds the
seventeen machine registers and calls the program entry.

### 41.2 Control flow and calls

IR labels become nested wasm blocks; a `br_table` over a state local
dispatches to the block of the target label, falling through from one
label to the next stays a sequential fallthrough into the neighbour
case, and a jump writes the state local and branches back to the
dispatch loop. Calls use the same seventeen-parameter ABI as the
machine backends (nine i64, eight f64). A function returns two i64
results; the pair carries `RET` first and `RET2` second, so the call
site pops `RET2` off the top before `RET` - the order mismatch here
was the composition bug that made `print(int)` and string
concatenation emit garbage while every runtime function worked in
isolation.

### 41.3 Runtime emulation

`write` builds a one-entry iovec in scratch memory and calls
`fd_write`; the returned errno is dropped and the number of written
bytes is read back from the `nwritten` pointer, matching the x64
syscall return. `exit` maps to `proc_exit` carrying the code, so a
panic keeps its 101 exit status under wasmtime. `mmap` rounds the
request up to pages and calls `memory.grow`, returning the previous
page count shifted into a byte address. Floating point uses native
f64 instructions; `fneg`/`fabs` go through reinterpret-broadcast
constants, `fround` is structural (truncation plus sign branches),
and `mulu128` multiplies through 32-bit halves.

### 41.4 Running modules

`scripts/wasm_run.py` executes a module under wasmtime with inherited
stdout and stderr; a WASI exit is translated back into the process
exit code. The test suite gains a wasm leg: every positive test that
the direct backend can lower is built to wasm and run through
wasmtime, and its output must match the expected file byte for byte
(13 green; 64 skipped on the same direct-backend gaps as x64 - dicts,
structs, match). Without the `wasmtime` package the leg skips
silently.
