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
TextMate-грамматика здесь покрывает тот же язык, но без разбора дерева —
для редактирования этого достаточно; для точных запросов и инкрементального
парсинга используйте tree-sitter.
