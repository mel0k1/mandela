VERSION ?= 1.32.0
PREFIX ?= $(HOME)/.local

.PHONY: all bootstrap reference test install uninstall release version clean

all: bootstrap

# Three-stage self-build, python-free. Stage 0: the C seed in bootstrap/
# (a hand-written interpreter for the compiler-source subset of Mandela)
# runs the self-hosted compiler and emits its C. Stage 1: cc builds that
# C into the first native binary. Stage 2: the native compiler rebuilds
# itself with nothing but itself in the pipeline; the emitted C must be
# byte-identical to stage 0's (fixed point).
bootstrap:
	@mkdir -p build
	@echo "stage 0: the C seed compiles the compiler source (python-free)"
	@$(CC) -O2 -o build/stage0 bootstrap/stage0.c -lm
	@./build/stage0 src/main.mnd -- build src/main.mnd > build/mandela-stage1.c
	@echo "stage 1: cc builds the first native compiler"
	@$(CC) -O2 -o build/mandela-stage1 build/mandela-stage1.c -lm
	@echo "stage 2: the compiler builds itself, nothing but itself in the pipeline"
	@./build/mandela-stage1 build src/main.mnd > build/mandela-stage2.c
	@cmp -s build/mandela-stage1.c build/mandela-stage2.c || { \
	    echo "self-build diverged: stage 2 C differs from stage 0's"; exit 1; }
	@$(CC) -O2 -o build/mandela-bin build/mandela-stage2.c -lm
	@./build/mandela-bin check src/main.mnd
	@echo "self-built compiler: build/mandela-bin ($$(./bin/mandela version)), python-free fixed point"

# Reference leg: the Python bootstrap interpreter (bootstrap/mandela.py)
# runs the same compiler source; its C must match stage 0's byte for byte.
# Python is the reference engine since 1.28 — used by tests, never by the
# build itself.
reference: bootstrap
	@echo "reference: python runs the compiler, output must match stage 0"
	@python3 bootstrap/mandela.py src/main.mnd -- build src/main.mnd > build/mandela-python.c
	@cmp -s build/mandela-python.c build/mandela-stage1.c || { \
	    echo "reference diverged: python-hosted C differs from stage 0's"; exit 1; }
	@echo "reference check: python output is byte-identical to stage 0"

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
