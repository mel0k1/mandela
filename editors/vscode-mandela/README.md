# vscode-mandela

Минимальное расширение VS Code для языка Mandela (`.mnd`): подсветка синтаксиса,
автозакрытие скобок и строк, комментирование `##`, сворачивание по маркерам
`## region` / `## endregion`.

Расширение самодостаточное: используется рукописная TextMate-грамматика
(`syntaxes/mandela.tmLanguage.json`), нативные модули и tree-sitter node
bindings не нужны.

## Что подсвечивается

- ключевые слова из лексера компилятора (`src/lexer.mnd`): `def let mut const
  macro return if elif else while for in match case defer unsafe import from
  as capture break continue struct enum union and or not extern export`,
  контекстные `fn` и `self`;
- встроенные типы: `int f64 f32 bool str bytes list dict ptr own Result Arena
  Allocator Mutex Atomic i8..u64`;
- имена в объявлениях `def/extern/export/macro` и `struct/enum/union`;
- строки с экранированием, числа (int и f64, включая суффикс `f32`),
  атрибуты `@derive(...)`, константы `true false nil`;
- комментарии `##` и док-комментарии `##!`.

## Установка из исходников

```bash
cd editors/vscode-mandela
npx vsce package          # соберёт vscode-mandela-4.4.0.vsix
code --install-extension vscode-mandela-4.4.0.vsix
```

Либо для разработки: скопировать каталог в `~/.vscode/extensions/` и
перезапустить VS Code.

## Проверка JSON

```bash
python3 -m json.tool package.json > /dev/null
python3 -m json.tool language-configuration.json > /dev/null
python3 -m json.tool syntaxes/mandela.tmLanguage.json > /dev/null
```

## Tree-sitter вариант

Полная грамматика tree-sitter с внешним сканером отступов живёт в
`editors/tree-sitter-mandela` (подсветка через `queries/highlights.scm`).
Расширение остаётся TextMate-only сознательно: у VS Code нет встроенного
хоста tree-sitter, поэтому tree-sitter-powered расширение обязано тянуть
node-модули (`web-tree-sitter` или нативные биндинги) в комплекте с vsix,
что ломает самодостаточность. TextMate-грамматика покрывает тот же язык,
но без разбора дерева — для редактирования этого достаточно; для точных
запросов и инкрементального парсинга используйте tree-sitter (nvim — см.
`editors/nvim/README.md`, helix и другие редакторы читают
`editors/tree-sitter-mandela/tree-sitter.json` напрямую).

## Сборка нативного парсера

Готовый парсер для подсветки на tree-sitter собирается из
`editors/tree-sitter-mandela` одной из трёх команд (все три проверены,
парсер имеет ABI 15 и совместим с nvim 0.10+):

```bash
cd editors/tree-sitter-mandela

npx tree-sitter-cli generate              # перегенерация (выход идентичен src/parser.c)
cc -O2 -shared -I src -o mandela.so src/parser.c src/scanner.c
npx tree-sitter-cli build -o mandela.so   # то же самое через CLI
npx tree-sitter-cli build --wasm -o mandela.wasm   # wasm-модуль (CLI сам скачает тулчейн)
```

- `mandela.so` кладётся в каталог `parser/` редактора
  (`~/.local/share/nvim/site/parser/mandela.so` для nvim);
- `mandela.wasm` нужен средам, подгружающим парсеры через `web-tree-sitter`
  (в том числе самописному VS Code-расширению, если когда-нибудь появится
  node-модульный вариант);
- после установки `.so` проверьте корпус: `npx tree-sitter-cli test`
  (19 тестов), подсветку: `npx tree-sitter-cli highlight ../../examples/fib.mnd`.
