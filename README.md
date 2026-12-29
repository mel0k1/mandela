<div align="center">

<img src="assets/mandela.jpg" width="180" alt="Mandela">

# Mandela

**Простой синтаксис · Строгая типизация · Нативный код**

[English](README_EN.md) | Русский

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![CI](https://github.com/mel0k1/mandela/actions/workflows/ci.yml/badge.svg)](https://github.com/mel0k1/mandela/actions/workflows/ci.yml)
[![Stage](https://img.shields.io/badge/stage-v4.3%20closures-blue.svg)]()
[![Tests](https://img.shields.io/badge/tests-769%20passing-brightgreen.svg)](tests/run_tests.sh)

</div>

Mandela - язык общего назначения с синтаксисом на отступах. Строгая
статическая типизация с выводом типов, неизменяемость по умолчанию,
диагностики компилятора с номерами и каретками. `mandela build` собирает
программу в нативный исполняемый файл.

```mandela
def fib(n: int) -> int:
    if n < 2:
        return n
    return fib(n - 1) + fib(n - 2)

for i in range(0, 11):
    print("fib(" + str(i) + ") = " + str(fib(i)))
```

## Быстрый старт

```bash
git clone https://github.com/mel0k1/mandela.git
cd mandela
./bin/mandela run examples/hello.mnd      # интерпретатор, мгновенный старт
./bin/mandela build examples/hello.mnd    # нативный бинарник
make bootstrap                            # самосборка компилятора
```

## Язык

- Типы: `int` (wrap-переполнение), фиксированные ширины `i8..u64`
  с суффиксами, `f64`/`f32` по IEEE 754, `bool`, юникод-строки,
  списки и словари с порядком вставки, массивы `[T; N]`, срезы `[T]`,
  ссылки `&T`/`&mut T` с borrow-проверкой
- `Result[T, E]` и `?`; паники - только для контрактов, с кодом 101
  и одинаковым поведением интерпретатора и бинаря
- `let` неизменяем по умолчанию, мутация требует `let mut` и `mut self`
- Структуры с методами, `union`, `@packed`/`@align`, `sizeof`/`alignof`
- `match` с проверкой исчерпываемости, гварды `case pat if cond`,
  enum с payload-вариантами
- Дженерики с константными параметрами: `struct Mat[T, N: int]`
- Макросы над AST (`macro sq(x) = x * x`), атрибуты
  `@inline`/`@noinline`/`@deprecated`
- Замыкания с захватом по значению и `capture &mut x` с эскейп-анализом
- Память без сборщика мусора: арены, `ptr[T]` с проверкой границ,
  `own[T]` с ловлей use-after-free, `stack_alloc`, `defer`, `unsafe`
- Потоки: `spawn`/`join`, `Mutex`, `Atomic`, `tasks` (scope, race,
  таймаут, отмена); `@derive(show, default)` генерирует методы из
  объявления; FFI: `extern`, `bytes`
- Система: время, окружение, процессы с пайпами, сокеты, сигналы,
  shm, poll

```mandela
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
    a.move_by(10, 20)
    print(a.dot(Point { x: 3, y: 4 }))
```

Метод, изменяющий `self`, объявляется `mut self`; вызов такого метода
на неизменяемой переменной - ошибка компиляции (`E0596`).

Словари упорядочены по вставке, методы: `keys`, `values`, `has`,
`remove`; строки: `upper`, `lower`, `trim`, `split`, `contains`,
`replace`, `find`, `substr`, `repeat`, `chars`.

## Диагностики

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
```

Все ошибки за один проход, каждая с номером, файлом, строкой и кареткой.
Полный список кодов в [спецификации](spec/SPEC.md).

## Сборка и CLI

```bash
./bin/mandela run file.mnd [args...]     # кэш делает повтор мгновенным
./bin/mandela build file.mnd -o program  # проверка → нативный бинарник
./bin/mandela build file.mnd --emit c    # дамп промежуточного кода
./bin/mandela build file.mnd --static    # без разделяемых библиотек
./bin/mandela build file.mnd --minsize   # -Os, без символов
./bin/mandela build file.mnd --freestanding --target aarch64-linux
./bin/mandela check file.mnd             # строгая проверка
./bin/mandela check dir                  # проверка каталога в один прогон
./bin/mandela deps file.mnd              # граф импортов (--edges)
./bin/mandela fmt -w file.mnd            # форматтер (--check для CI)
./bin/mandela test .                     # тест-раннер: --list, --filter, --last
./bin/mandela doc stdlib                 # Markdown-справка из ##-док
./bin/mandela map stdlib                 # компактный план каталога (--docs)
./bin/mandela lsp                        # LSP: диагностики, hover, definition, completion
./bin/mandela lint src                   # импорты, имена, capabilities (--deny строгий)
./bin/mandela pkg init                   # пакеты: Mandela.toml, lockfile, vendoring
./bin/mandela workspace test             # pkg/test/fmt/check по всем членам монорепо
```

## Стандартная библиотека

На чистом Mandela, оба движка байт-в-байт:

- `collections` - Set, Stack, Queue, кучи, стабильные сортировки
- `strings` - join, pad, strip, проверяемый `parse_int`/`parse_f64`
- `json`, `csv`, `encoding` (base64/hex), `toml` (манифесты и конфиги)
- `path` - join, split, abs/rel поверх строк, без обращений к диску
- `iter` - map/filter/reduce как свободные функции
- `chan` - MPMC-каналы поверх Mutex и Atomic, закрытие будит читателей
- `tasks` - структурная конкуренция: scope, race, таймаут, отмена
- `proptest` - генерация входов по seed и автосужение контрпримера
- `random`, `mathx`, `timefmt`, `argparse`, `log`, `assert`

Справка по всем модулям: `mandela doc stdlib`.

## Пакетный индекс

Локальный реестр для `pkg add NAME` без git-URL. Формат - файл `index.toml`:

```toml
[package."jsonkit"]
version = "1.2.0"
url = "https://github.com/u/jsonkit"

[package."strkit"]
version = "0.3.0"
url = "../pkgs/strkit"

[[package."gitpkg"]]
version = "2.1.0"
url = "/repos/gitpkg"
ref = "v2.1.0"
```

`url` - git-URL (`://` или `git@`), путь к локальному git-репозиторию
(каталог с `.git`) или каталог пакета; относительные пути считаются от
самого `index.toml`; `ref` закрепляет тег/ветку. Несколько версий одного
имени перечисляются как массив таблиц `[[package."имя"]]`.

Расположение индекса: переменная окружения `MANDELA_INDEX` (путь к
`index.toml`), иначе `[index] source = "..."` в ближайшем `Mandela.toml`
(путь относительно манифеста). `pkg add имя` берёт старшую перечисленную
версию, `pkg add имя@1.2.0` - версию под ограничение (`--version RANGE`
тоже работает). Зависимость записывается в манифест с `index = true` и
попадает в `mandela.lock` с тем же маркером, дальше - обычный vendoring
и сборка против `vendor/`. Ошибка разрешения называет все проверенные
места. Публикация на стороне сервера в `pkg` не входит.

## Архитектура

В дереве нет ни одной рукописной строки нативного кода. Компилятор
написан на самом Mandela (`src/*.mnd`): лексер, парсер, чекер,
кодогенератор.

```text
          ваш код .mnd
               │
               ▼
   ┌───────────────────────────┐
   │  src/*.mnd                │  ← компилятор Mandela: фронтенд
   └────────────┬──────────────┘
                │  error[E0308] с кареткой
                ▼
┌─────────────┐ ┌────────────────┐ ┌─────────────────────────┐
│bootstrap/   │ │ src/codegen.mnd│ │ bootstrap/mandela.py    │
│mandela.py   │ │ AST → C → cc   │ │ стадия 0 сборки         │
└─────────────┘ └────────────────┘ └─────────────────────────┘
```

Стадия 0 - питон-хостинг `bootstrap/mandela.py`: он компилирует
`src/main.mnd` в C, `cc` собирает первый нативный компилятор, дальше
компилятор пересобирает себя сам, и код второй ступени обязан совпасть
с первой байт-в-байт. `make reference` сверяет питон-хостинг с
нативной сборкой. Позитивные тесты гоняются дважды: интерпретатором
и нативно, вывод обязан совпасть.

Бэкенд понижает AST до самодостаточного промежуточного кода, из
которого `cc` собирает машинный код с `-O2`; есть и прямой эмиттер
ELF (x86-64/ARM64) без внешнего тулчейна. `run` и `build` кэшируют
бинари по sha256 исходников и тулчейна. `export def` даёт функции
C-сигнатуры, `--emit lib` строит разделяемую библиотеку для
`dlopen` из C и python. Паники печатают стек вызовов Mandela, карта
функций лежит в ELF-секции `.mndmap`, `--debug` собирает с `-O0 -g`.

## Roadmap

План с аудитом состояния и критериями приёмки - [ROADMAP.md](ROADMAP.md).
Ядро заморожено с 2.0 (совместимость - [COMPAT.md](COMPAT.md),
миграция - [MIGRATION.md](MIGRATION.md), доверенная база -
[TRUST.md](TRUST.md)); дальше - только надстройки.

| Версия | План |
| --- | --- |
| v2.5 | stdlib: `toml`, `path`, `iter`, `chan`, `proptest`; раннер: `--list`, фильтр, `--last` - готово |
| v3.0 | `tasks` (scope, race, таймаут, отмена), `@derive`, инкрементальный чекер и `check dir`, цель Windows - готово; wasm32 отложен |
| v3.1 | `mandela map` (план модуля и каталога, `--docs`), `list[int]` в прямом бэкенде - готово |
| v3.2 | `Mandela.workspace` (общий lockfile, vendor на корень), `mandela workspace test/fmt/check`, `mandela lint` (импорты, имена, caps в манифесте) - готово |
| v3.3 | wasm32-wasi своим эмиттером (`mc_wasm.py`, без WASI-тулчейна), раннер и CI-лега - готово |
| v3.5 | Дифференциальный генератор программ: лега с абсолютным оракулом (semantic reification) - готово |
| v3.6 | Типизированные мутации: невалидный мутант ловится предсказанным E-кодом, валидный - байт-паритетом - готово |
| v3.7 | TRUST.md: доверенная база и границы; стабильность валидности в COMPAT.md - готово |
| v3.8 | Долги бэкендов: печать f64 на wasm32, dict[int] в прямом бэкенде - готово |
| v3.9 | Оптимизации замыканий перед C-бэкендом (плоские замыкания, FCC) - готово |
| v4.0 | Ядро: мономорфизация, снятие §30 (fn-параметры и методы сквозь дженерики) - готово |
| v4.2 | Функции как значения и generic-вызовы в машинном бэкенде - готово |
| v4.3 | tree-sitter-грамматика в editors/, локальный пакетный индекс для `pkg add` - готово |
| и дальше | Кандидаты: замыкания в машинном бэкенде, JSON-derive |

## Разработка

```bash
make test        # 787 лег: позитивные (два движка), негативные, паники,
                 # модули, тулчейн, цели, паритет движков, самосборка
make reference   # питон-хостинг обязан выдать тот же C, что и нативный компилятор
make bench       # замеры: самосборка, компиляция эталона, оба движка
make release     # архив в dist/ с MANIFEST.sha256
```

```text
src/*.mnd            компилятор Mandela (lexer, parser, checker, codegen,
                     cruntime, fmt, lsp, docgen)
bootstrap/mandela.py эталонный интерпретатор и стадия 0 сборки
bootstrap/native.py  прямой бэкенд машинного кода (x86-64/ARM64/wasm32-wasi)
stdlib/              стандартная библиотека на Mandela
spec/SPEC.md         спецификация языка
tests/               поз/нег/паники, модули, тулчейн
examples/            примеры, включая ASCII-мандельброт
```

## Лицензия

[MIT](LICENSE) © mel0k1
