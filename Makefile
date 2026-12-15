VERSION ?= 1.2.0
PREFIX ?= $(HOME)/.local

.PHONY: all bootstrap test install uninstall release version clean

all: bootstrap

# Self-build: the compiler builds itself from its own source through the
# C backend. The result is the default engine for check/lex/ast/version.
bootstrap:
	@mkdir -p build
	@./bin/mandela build src/main.mnd -o build/mandela-bin
	@./build/mandela-bin check src/main.mnd
	@echo "self-built compiler: build/mandela-bin ($$(./bin/mandela version))"

test:
	bash tests/run_tests.sh

# Install the toolchain into PREFIX (default ~/.local). If the package has
# no prebuilt compiler for this architecture, install.sh self-builds one.
install:
	@bash install.sh "$(PREFIX)"

uninstall:
	@rm -rf "$(PREFIX)/share/mandela" "$(PREFIX)/bin/mandela"
	@echo "Mandela removed from $(PREFIX)"

# Source release: toolchain tree + prebuilt x86-64 compiler. Run `make
# bootstrap` first so the release carries the self-built binary.
release: bootstrap
	@bash scripts/mkrelease.sh "$(VERSION)"

version:
	@./bin/mandela version

clean:
	@rm -rf build dist
