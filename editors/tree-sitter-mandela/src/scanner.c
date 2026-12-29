#include "tree_sitter/parser.h"

#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>

enum TokenType {
    NEWLINE,
    INDENT,
    DEDENT,
    COMMENT,
};

typedef struct {
    uint16_t *items;
    size_t size;
    size_t cap;
} IndentStack;

static void stack_init(IndentStack *s) {
    s->items = NULL;
    s->size = 0;
    s->cap = 0;
}

static bool stack_push(IndentStack *s, uint16_t v) {
    if (s->size == s->cap) {
        size_t n = s->cap ? s->cap * 2 : 16;
        uint16_t *p = (uint16_t *)realloc(s->items, n * sizeof(uint16_t));
        if (p == NULL) {
            return false;
        }
        s->items = p;
        s->cap = n;
    }
    s->items[s->size++] = v;
    return true;
}

static void stack_pop(IndentStack *s) {
    if (s->size > 0) {
        s->size--;
    }
}

static uint16_t stack_back(const IndentStack *s) {
    return s->items[s->size - 1];
}

static void stack_free(IndentStack *s) {
    free(s->items);
    s->items = NULL;
    s->size = 0;
    s->cap = 0;
}

void *tree_sitter_mandela_external_scanner_create(void) {
    IndentStack *s = (IndentStack *)calloc(1, sizeof(IndentStack));
    if (s == NULL) {
        return NULL;
    }
    stack_init(s);
    stack_push(s, 0);
    return s;
}

void tree_sitter_mandela_external_scanner_destroy(void *payload) {
    IndentStack *s = (IndentStack *)payload;
    if (s == NULL) {
        return;
    }
    stack_free(s);
    free(s);
}

void tree_sitter_mandela_external_scanner_reset(void *payload) {
    IndentStack *s = (IndentStack *)payload;
    s->size = 0;
    stack_push(s, 0);
}

unsigned tree_sitter_mandela_external_scanner_serialize(void *payload, char *buffer) {
    IndentStack *s = (IndentStack *)payload;
    unsigned size = 0;
    for (size_t i = 1; i < s->size && size + 1 < TREE_SITTER_SERIALIZATION_BUFFER_SIZE; i++) {
        buffer[size++] = (char)(s->items[i] & 0xFF);
        buffer[size++] = (char)((s->items[i] >> 8) & 0xFF);
    }
    return size;
}

void tree_sitter_mandela_external_scanner_deserialize(void *payload, const char *buffer, unsigned length) {
    IndentStack *s = (IndentStack *)payload;
    s->size = 0;
    stack_push(s, 0);
    for (unsigned i = 0; i + 1 < length; i += 2) {
        uint16_t v = (uint16_t)((unsigned char)buffer[i] | ((unsigned char)buffer[i + 1] << 8));
        stack_push(s, v);
    }
}

static void emit_comment(TSLexer *lexer) {
    while (lexer->lookahead && lexer->lookahead != '\n' && lexer->lookahead != '\r') {
        lexer->advance(lexer, false);
    }
    lexer->mark_end(lexer);
    lexer->result_symbol = COMMENT;
}

bool tree_sitter_mandela_external_scanner_scan(void *payload, TSLexer *lexer, const bool *valid_symbols) {
    IndentStack *s = (IndentStack *)payload;

    lexer->mark_end(lexer);

    if (lexer->lookahead == '#') {
        if (!valid_symbols[COMMENT]) {
            return false;
        }
        emit_comment(lexer);
        return true;
    }

    bool found_end_of_line = false;
    uint16_t indent_length = 0;
    for (;;) {
        if (lexer->lookahead == '\n') {
            found_end_of_line = true;
            indent_length = 0;
            lexer->advance(lexer, true);
        } else if (lexer->lookahead == ' ') {
            indent_length++;
            lexer->advance(lexer, true);
        } else if (lexer->lookahead == '\t') {
            indent_length += 4;
            lexer->advance(lexer, true);
        } else if (lexer->lookahead == '\r') {
            lexer->advance(lexer, true);
        } else if (lexer->lookahead == '#') {
            if (!valid_symbols[COMMENT]) {
                return false;
            }
            emit_comment(lexer);
            return true;
        } else if (lexer->eof(lexer)) {
            indent_length = 0;
            found_end_of_line = true;
            break;
        } else {
            break;
        }
    }

    if (found_end_of_line && s->size > 0) {
        uint16_t current = stack_back(s);
        if (valid_symbols[INDENT] && indent_length > current) {
            if (!stack_push(s, indent_length)) {
                return false;
            }
            lexer->result_symbol = INDENT;
            return true;
        }
        if (valid_symbols[DEDENT] && indent_length < current) {
            stack_pop(s);
            lexer->result_symbol = DEDENT;
            return true;
        }
        if (valid_symbols[NEWLINE]) {
            lexer->result_symbol = NEWLINE;
            return true;
        }
    }
    return false;
}
