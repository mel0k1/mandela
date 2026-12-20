# module doclib

Sample library used by the doc-generator test leg: exercises
module docs, function docs, a constant, a struct with a field and
a method doc, and an enum.

## Types

### `struct Named`

A named point.

Fields:

- `label: str`
  The label shown to users.
- `at: int`

Methods:

- `show() -> str`
  Label with coordinates.


### `enum Mode`

Connection modes.

Variants:

- direct
- pool(limit: int)

## Constants

### `LIMIT: int`

Maximum attempts before giving up.

## Functions

### `greet(name: str) -> str`

Warm greeting.

### `twice(n: int) -> int`

Internal helper, still documented.
