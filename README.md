<div align="center">

<img src="assets/mandela.jpg" width="180" alt="Mandela">

# Mandela

**Простой синтаксис · Строгая типизация · Нативный код**

Компилятор Mandela написан на самой Mandela.

[English](README_EN.md) | Русский

[![License: GPL v3](https://img.shields.io/badge/license-GPL--3.0-blue.svg)](LICENSE)
[![Stage](https://img.shields.io/badge/stage-v0.7%20modules-orange.svg)]()
[![Tests](https://img.shields.io/badge/tests-120%20passing-brightgreen.svg)](tests/run_tests.sh)

</div>

Mandela - язык программирования общего назначения. Лаконичный синтаксис на
отступах: блоки без скобок и точек с запятой, программы читаются как псевдокод.
Строгая статическая типизация с выводом типов, неизменяемость по умолчанию.
Подробные диагностики компилятора ловят ошибки до запуска. А `mandela build`
собирает программу в нативный исполняемый файл - машинный код для вашей
платформы.

## Принципы

- **Упрощённый синтаксис.** Блоки по отступам, `def`, `for x in ...`,
  `print`, `len` - минимум церемоний, максимум читаемости.
- **Строгая типизация.** Тип каждой переменной известен до запуска. Неявных
  приведений нет; `let` неизменяем по умолчанию, мутация требует `let mut`.
- **Честные ошибки.** Каждая диагностика - с номером (`error[E0308]`), файлом,
  строкой и кареткой под проблемным токеном. Все ошибки за один проход.
- **Нативный результат.** Один файл `.mnd` превращается в машинный код: чекер
  проверяет типы, бэкенд готовит промежуточное представление, системный
  тулчейн собирает бинарь.

## Быстрый старт

```bash
git clone https://github.com/mel0k1/mandela.git
cd mandela
./bin/mandela run examples/hello.mnd      # мгновенный старт: интерпретатор
./bin/mandela build examples/hello.mnd    # или сразу нативный бинарник
./hello
```

Дополнительные зависимости не нужны: бутстрап-движок входит в поставку. Для
`build` дополнительно нужен системный компилятор (`cc`, `gcc`, `clang`).

## Пример

```mandela
# examples/fib.mnd
def fib(n: int) -> int:
    if n < 2:
        return n
    return fib(n - 1) + fib(n - 2)

for i in range(0, 11):
    print("fib(" + str(i) + ") = " + str(fib(i)))
```

```text
$ ./bin/mandela run examples/fib.mnd
fib(0) = 0
fib(1) = 1
...
fib(10) = 55
```

Даже ASCII-мандельброт пишется на целых числах - [examples/mandel.mnd](examples/mandel.mnd),
версия на числах с плавающей точкой - [examples/mandelbrot.mnd](examples/mandelbrot.mnd).

## Структуры и методы

```mandela
# examples/structs.mnd
struct Point:
    x: int
    y: int

    def dot(self, other: Point) -> int:
        return self.x * other.x + self.y * other.y

    def move_by(mut self, dx: int, dy: int):
        self.x = self.x + dx
        self.y = self.y + dy

def main():
    let mut a = Point { x: 1, y: 2 }
    let b = Point { x: 3, y: 4 }
    a.move_by(10, 20)      # ок: a объявлен let mut
    print(a.dot(b))
```

Метод, изменяющий `self`, объявляется `mut self`; вызов такого метода на
неизменяемой переменной - ошибка компиляции (`E0596`).

## Словари и строковые методы

```mandela
# examples/dicts.mnd
let mut freq: dict[str, int] = {}
for w in "to be or not to be".split(" "):
    if freq.has(w):
        freq[w] = freq[w] + 1
    else:
        freq[w] = 1
print(freq)                       # {"to": 2, "be": 2, "or": 1, "not": 1}

print("  Hello  ".trim().upper()) # HELLO
print("mandela".replace("a", "4"))# m4ndel4
```

Словари упорядочены по вставке, ключи - `str` или `int`. Методы словарей:
`keys`, `values`, `has`, `remove`. Строковые методы: `upper`, `lower`, `trim`,
`split`, `contains`, `starts_with`, `ends_with`, `replace`, `find`, `substr`,
`repeat`, `chars`.

## Числа с плавающей точкой

```mandela
# examples/floats.mnd
let radius = 2.5
let pi = 3.14159
print(pi * radius * radius)      # 19.6349375

def hypot(a: f64, b: f64) -> f64:
    return sqrt(a * a + b * b)

print(hypot(3.0, 4.0))           # 5.0
print(f64(7) / 2.0)              # 3.5 — явная конверсия int → f64
print(int(3.9))                  # 3   — усечение к нулю
print(1.0 / 0.0)                 # inf — по IEEE 754, без паники
```

Тип `f64` - IEEE 754 double. `int` и `f64` не смешиваются неявно
(`x + n` - `error[E0369]`), конверсии явные: `f64(x)` и `int(x)`. Деление на
ноль не паникует: `1.0/0.0 = inf`, `0.0/0.0 = nan`. Вывод - кратчайшее
десятичное представление с обратным преобразованием: `2.0`, `0.1`,
`0.30000000000000004`, `1e+16`. Математика: `abs`, `sqrt`, `floor`, `ceil`,
`round`, `pow`.

## Указатели и арены

Сборщика мусора нет: большие буферы выделяются явно из арен и освобождаются
целым регионом. Все операции с памятью проверяются в рантайме - неопределённого
поведения нет, ошибка всегда даёт честную панику:

```mandela
# examples/arenas.mnd
struct Vec:
    data: ptr[int]
    len: int
    cap: int

    def push(mut self, a: Arena, v: int):
        if self.len == self.cap:
            self.grow(a)              # удвоение в той же арене
        unsafe:
            self.data[self.len] = v
        self.len = self.len + 1

def main():
    let a = arena_new()
    let mut v = Vec { data: alloc(4, 0), len: 0, cap: 4 }
    for i in range(1, 21):
        v.push(a, i * i)
    unsafe:
        print(arena_free(a))          # 896: вся память региона разом
```

Чтение и запись через указатель, как и `arena_free`, разрешены только внутри
`unsafe`-блока (`E0133`). Выход за границы, обращение через `nil`, использование
после `arena_free` и повторное освобождение - детерминированные паники с кодом
выхода 101, в интерпретаторе и в нативном бинаре одинаково.

## Компилятор не пропустит

`./bin/mandela check` ловит ошибки до запуска и показывает каждую с номером,
местом и кареткой:

```text
error[E0384]: cannot assign to `n`, as it is not declared as mutable
  --> demo.mnd:5:1
  |
5 | n = "ten"
  | ^
error[E0308]: mismatched types: expected `int`, found `str`
  --> demo.mnd:5:1
  |
5 | n = "ten"
  | ^
error[E0061]: this function takes 2 arguments but 1 arguments were supplied
  --> demo.mnd:6:11
  |
6 | print(area(2))
  |           ^
```

Диагностики нумеруются кодами: `E0061`, `E0062`, `E0063`, `E0308`, `E0369`,
`E0384`, `E0412`, `E0425`, `E0428`, `E0596`, `E0599`, `E0609` и другими.
Полный список в [спецификации](spec/SPEC.md).

## Сборка в нативный код

```bash
./bin/mandela build program.mnd -o program   # проверка → нативный бинарник
./program
./bin/mandela build program.mnd --emit c     # дамп промежуточного представления
./bin/mandela build program.mnd --emit asm   # ассемблерный листинг
```

Конвейер: самохостящийся чекер проверяет типы, бэкенд понижает AST до
самодостаточного промежуточного представления - одного переносимого исходника,
в котором рантайм описан горсткой структур: тегированное значение, строка,
список, структура, словарь; структуры пользователя ложатся в таблицы
определений, методы - в обычные функции. Дальше системный компилятор собирает
машинный код с `-O2`. Тесты гарантируют, что интерпретатор и нативный бинарь
выводят одно и то же.

## Архитектура: компилятор на самом себе

Главная особенность Mandela - **самохостинг**. Фронтенд компилятора (лексер,
парсер, тайп-чекер) написан на самой Mandela:

```text
          ваш код .mnd
               │
               ▼
   ┌───────────────────────────┐
   │  src/*.mnd                │  ← компилятор Mandela,
   │  lexer · parser · checker │    написанный на Mandela
   └────────────┬──────────────┘
                │  error[E0308] с кареткой
                ▼
        проверка пройдена?
                │
      ┌─────────┴──────────┐
      ▼                    ▼
┌────────────────┐   ┌────────────────────────┐
│ bootstrap/     │   │ bootstrap/codegen.py   │
│ mandela.py     │   │ AST → IR → cc -O2      │
│ интерпретатор  │   │ нативный бинарь        │
└────────────────┘   └────────────────────────┘
 run: мгновенный      build: машинный код
 старт и отладка
```

`bootstrap/mandela.py` - временные «строительные леса»: минимальный
интерпретатор, существующий только чтобы запустить самохостящийся компилятор.
Он будет убран, когда Mandela начнёт генерировать машинный код сама
(см. roadmap).

## CLI

```bash
./bin/mandela run file.mnd [args...]    # проверить и выполнить (интерпретатор)
./bin/mandela build file.mnd [-o out]   # проверить и собрать нативный бинарь
./bin/mandela build file.mnd --emit c   # дамп промежуточного представления
./bin/mandela build file.mnd --emit asm # ассемблерный листинг
./bin/mandela check file.mnd            # только строгая проверка
./bin/mandela lex file.mnd              # дамп токенов (отладка)
./bin/mandela ast file.mnd              # дамп AST в s-выражениях (отладка)
```

## Возможности v0.7

- Модули и пакеты: `import`, `import ... as`, `from ... import ...`;
  модуль это файл `.mnd`, пакет это каталог с `__init__.mnd` или без него
  (namespace-пакет); изоляция пространств имён, исполнение модуля при первом
  импорте, детект циклов
- Статическая типизация с выводом типов: `let x = 5`, `let x = 2.5`,
  `list[int]`, `dict[str, int]`, `ptr[int]`, `ptr[Node]`
- Числа с плавающей точкой `f64` (IEEE 754): литералы `2.5`, `1.5e-3`,
  арифметика без паник (`inf`/`nan`), кратчайший round-trip вывод,
  математика `abs sqrt floor ceil round pow`, явные конверсии `f64()`/`int()`
- Прямой бэкенд машинного кода x86-64/ARM64 (v0.6): ELF собирается байт за
  байтом, без C и без внешнего ассемблера/линкера
- Неизменяемость по умолчанию: `let` против `let mut`, `mut self` для методов
- Целые 64-битные числа (усечённое деление, переполнение по модулю 2^64),
  строки, `bool`, `nil`, списки, словари с сохранением порядка вставки
- Строковые методы: `upper lower trim split contains starts_with ends_with
  replace find substr repeat chars`
- Методы словарей: `keys values has remove`
- Структуры с полями и методами, `self`, дисциплина `mut self`
- Память: арены (`arena_new`, `arena_alloc`, `arena_free`), указатели `ptr[T]`
  с fill-инициализацией, `unsafe`-блоки, детерминированные паники вместо UB
- `if/elif/else`, `while`, `for x in range(...)/список/строка/словарь`,
  `break`, `continue`
- Функции с обязательными аннотациями параметров, рекурсия, хоистинг функций
- Встроенные: `print eprint len str int f64 chr ord push pop split substr
  read_file write_file file_exists dir_exists args fatal exit range alloc
  arena_new arena_alloc arena_free ptr_len is_null abs sqrt floor ceil round
  pow`
- Кодогенерация: нативные бинари через системный тулчейн, `--emit c|asm|bin`
- Строгий тайп-чекер с диагностиками `E0xxx`, предупреждения о неиспользуемых
  переменных и импортах

## Roadmap

| Версия | Что сделано / планируется |
| --- | --- |
| v0.5 | Числа с плавающей точкой |
| v0.6 | Прямой бэкенд в машинный код (x86-64/ARM64) без промежуточного представления |
| v0.7 | Модули и пакеты: импорты, изоляция имён, компилятор сам переведён на модули |
| v0.8 | Модули в кодогенерации; самосборка: компилятор генерирует машинный код для самого себя |
| v0.9 | Дженерики: обобщённые функции и структуры с проверкой подстановок в точке вызова |
| v0.10 | Функции первого класса: значения-функции, замыкания, передача функций в параметры |
| v1.0 | Юникод-строки: посимвольные индексы и длина в нативном рантайме; коллекции: map, filter, sort |
| v1.1 | Обработка ошибок: `Result[T, E]` и `?` для пользовательского кода; паники остаются для контрактов |
| v1.2 | Релизный тулчейн: нативные бинарники компилятора для x86-64/ARM64, bootstrap удаляется из поставки |

## Разработка

```bash
make test        # 120 тестов: позитивные, негативные, паники, модули и паритет нативной сборки
```

Каждый позитивный тест прогоняется дважды: интерпретатором и в скомпилированном
виде - вывод обязан совпасть байт-в-байт. Тесты паник проверяют, что
интерпретатор и нативный бинарь роняют программу с одним и тем же сообщением
и кодом выхода 101.

Структура репозитория:

```text
bin/mandela          CLI
bootstrap/mandela.py бутстрап-движок (интерпретатор + загрузчик модулей)
bootstrap/codegen.py бэкенд кодогенерации
bootstrap/native.py  прямой бэкенд машинного кода (x86-64/ARM64)
src/*.mnd            компилятор, написанный на Mandela (модули: err lexer parser checker)
spec/SPEC.md         спецификация языка v0.7
examples/            примеры программ
tests/               тесты (позитивные, негативные, паники, модули, нативные)
```

## Лицензия

[GPL-3.0](LICENSE) © mel0k1
