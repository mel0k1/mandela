VERSION ?= 1.12.0
PREFIX ?= $(HOME)/.local

.PHONY: all bootstrap test install uninstall release version clean

all: bootstrap

# Two-stage self-build. Stage 1: the bootstrap interpreter hosts the compiler
# while its own code generator emits the C for a first native binary.
# Stage 2: that binary rebuilds the compiler with no Python in the pipeline;
# the emitted C must be byte-identical to stage 1 (fixed point).
bootstrap:
	@mkdir -p build
	@echo "stage 1: bootstrap hosting builds the compiler (python runs, mandela codegen emits)"
	@python3 bootstrap/mandela.py src/main.mnd -- build src/main.mnd > build/mandela-stage1.c
	@$(CC) -O2 -o build/mandela-stage1 build/mandela-stage1.c -lm
	@echo "stage 2: the compiler builds itself, no python in the pipeline"
	@./build/mandela-stage1 build src/main.mnd > build/mandela-stage2.c
	@cmp -s build/mandela-stage1.c build/mandela-stage2.c || { \
	    echo "self-build diverged: stage 2 C differs from stage 1"; exit 1; }
	@$(CC) -O2 -o build/mandela-bin build/mandela-stage2.c -lm
	@./build/mandela-bin check src/main.mnd
	@echo "self-built compiler: build/mandela-bin ($$(./bin/mandela version)), python-free fixed point"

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
