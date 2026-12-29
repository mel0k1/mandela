# Neovim: подсветка Mandela через nvim-treesitter

Грамматика живёт в `editors/tree-sitter-mandela` — `grammar.js`, готовый
парсер (`src/parser.c`), внешний сканер отступов (`src/scanner.c`) и запросы
подсветки (`queries/highlights.scm`). Этот каталог содержит только инструкцию
по подключению к nvim-treesitter; отдельного кода для nvim не нужно.

## Установка парсера

Вариант 1 — как локальный парсер (nvim 0.10+, nvim-treesitter `main`):

```lua
local parser_config = require("nvim-treesitter.parsers").get_parser_configs()
parser_config.mandela = {
  install_info = {
    url = "~/path/to/mandela/editors/tree-sitter-mandela",
    files = { "src/parser.c", "src/scanner.c" },
    branch = "main",
  },
  filetype = "mnd",
}

vim.treesitter.language.register("mandela", "mnd")
```

затем `:TSInstall mandela`.

Вариант 2 — без установки парсера: собрать его tree-sitter CLI и подсунуть
nvim готовый `.so`:

```bash
cd editors/tree-sitter-mandela
npx tree-sitter generate
cc -O2 -shared -I src -o mandela.so src/parser.c src/scanner.c
mkdir -p ~/.local/share/nvim/site/parser
cp mandela.so ~/.local/share/nvim/site/parser/mandela.so
```

`tree-sitter.json` уже объявляет `file-types: ["mnd"]`, `scope: source.mnd`
и `highlights: queries/highlights.scm`, поэтому `vim.treesitter.start()` и
подсветка подхватываются автоматически; если нет — добавьте autocmd:

```lua
vim.api.nvim_create_autocmd("FileType", {
  pattern = "mnd",
  callback = function(args)
    vim.treesitter.start(args.buf, "mandela")
  end,
})
```

## Что даёт queries/highlights.scm

Ключевые слова (включая контекстные `fn`/`self`), встроенные типы
(`int f64 f32 list dict ptr own Result i8..u64`), строки, числа, атрибуты
`@derive`, имена функций и типов, док-комментарии `##` / `##!` — тот же
набор сущностей, что и в TextMate-грамматике `editors/vscode-mandela`.

Проверка грамматики и корпуса:

```bash
npx tree-sitter generate
npx tree-sitter test
npx tree-sitter highlight ../../examples/fib.mnd
```
