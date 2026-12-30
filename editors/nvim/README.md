# Neovim: подсветка Mandela через nvim-treesitter

Грамматика живёт в `editors/tree-sitter-mandela` — `grammar.js`, готовый
парсер (`src/parser.c`, ABI 15), внешний сканер отступов (`src/scanner.c`)
и запросы подсветки (`queries/highlights.scm`). Этот каталог содержит только
инструкцию по подключению к nvim-treesitter; отдельного кода для nvim не нужно.

## Требования

- nvim 0.10+ — сгенерированный `src/parser.c` имеет ABI 15, и ровно этот
  диапазон поддерживает nvim 0.10+; для более старых nvim перегенерируйте
  парсер с `npx tree-sitter-cli generate --abi 14`;
- для сборки парсера — `tree-sitter` CLI (`npx tree-sitter-cli ...`) либо
  любой C-компилятор (`cc`); вариант 1 собирает парсер сам nvim-treesitter.

## Определение типа файла

Neovim не распознаёт расширение `.mnd` из коробки — зарегистрируйте filetype
в конфиге (до включения подсветки):

```lua
vim.filetype.add({
  extension = { mnd = "mnd" },
})
```

## Установка парсера

Вариант 1 — как локальный парсер (nvim-treesitter, ветка `main`):

```lua
local parser_config = require("nvim-treesitter.parsers").get_parser_configs()
parser_config.mandela = {
  install_info = {
    url = vim.fn.expand("~/path/to/mandela/editors/tree-sitter-mandela"),
    files = { "src/parser.c", "src/scanner.c" },
    branch = "main",
  },
  filetype = "mnd",
}

vim.treesitter.language.register("mandela", "mnd")
```

путь в `url` должен быть абсолютным (git-клон локального каталога), после
чего `:TSInstall mandela`; статус установки — `:TSInstallInfo mandela`.

Вариант 2 — без установки через nvim-treesitter: собрать парсер CLI
(или `cc`) и подсунуть nvim готовый `.so`:

```bash
cd editors/tree-sitter-mandela
npx tree-sitter-cli generate
npx tree-sitter-cli build -o mandela.so   # либо эквивалентно:
cc -O2 -shared -I src -o mandela.so src/parser.c src/scanner.c
mkdir -p ~/.local/share/nvim/site/parser
cp mandela.so ~/.local/share/nvim/site/parser/mandela.so
```

Оба пути дают одинаковый `.so` (проверено; парсер ABI 15, совместим
с nvim 0.10+).

## Включение подсветки

`tree-sitter.json` уже объявляет `file-types: ["mnd"]`, `scope: source.mnd`
и `highlights: queries/highlights.scm`, поэтому подсветка подхватывается
автоматически; если нет — добавьте autocmd:

```lua
vim.api.nvim_create_autocmd("FileType", {
  pattern = "mnd",
  callback = function(args)
    vim.treesitter.start(args.buf, "mandela")
  end,
})
```

Проверка в nvim: `:checkhealth vim.treesitter` (парсер найден, ABI совпадает),
`:InspectTree` (дерево разбирается), `:Inspect` (узлы подсветки под именами
из `queries/highlights.scm`).

## Что даёт queries/highlights.scm

Ключевые слова (включая контекстные `fn`/`self`), встроенные типы
(`int f64 f32 list dict ptr own Result i8..u64`), строки, числа, атрибуты
`@derive`, имена функций и типов, док-комментарии `##` / `##!` — тот же
набор сущностей, что и в TextMate-грамматике `editors/vscode-mandela`.

Проверка грамматики и корпуса:

```bash
npx tree-sitter-cli generate
npx tree-sitter-cli test
npx tree-sitter-cli highlight ../../examples/fib.mnd
```
