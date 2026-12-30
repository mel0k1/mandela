VERSION ?= 4.10.0
PREFIX ?= $(HOME)/.local
LDLIBS ?= -lm $(if $(findstring mingw,$(CC)),-Wl,-Bstatic,-lwinpthread,-Bdynamic)

.PHONY: all bootstrap reference test bench bench-baseline install uninstall release version clean

all: bootstrap

bootstrap:
	@mkdir -p build
	@echo "stage 0: the compiler source, hosted on python, compiles itself to C"
	@python3 bootstrap/mandela.py src/main.mnd -- build src/main.mnd > build/mandela-stage0.c
	@echo "stage 1: cc builds the first native compiler"
	@$(CC) -O2 -o build/mandela-stage1 build/mandela-stage0.c $(LDLIBS)
	@echo "stage 2: the compiler builds itself, nothing but itself in the pipeline"
	@./build/mandela-stage1 build src/main.mnd > build/mandela-stage2.c
	@cmp -s build/mandela-stage0.c build/mandela-stage2.c || { \
	    echo "self-build diverged: stage 2 C differs from stage 0's"; exit 1; }
	@$(CC) -O2 -o build/mandela-bin build/mandela-stage2.c $(LDLIBS)
	@./build/mandela-bin check src/main.mnd
	@echo "self-built compiler: build/mandela-bin ($$(./bin/mandela version)), no handwritten C in the pipeline"

reference: bootstrap
	@echo "reference: python hosts the compiler, output must match the native build"
	@python3 bootstrap/mandela.py src/main.mnd -- build src/main.mnd > build/mandela-python.c
	@cmp -s build/mandela-python.c build/mandela-stage2.c || { \
	    echo "reference diverged: python-hosted C differs from the native build"; exit 1; }
	@echo "reference check: python output is byte-identical to the native compiler's"

test:
	bash tests/run_tests.sh

bench:
	bash scripts/bench.sh

bench-baseline:
	bash scripts/bench.sh baseline

install:
	@bash install.sh "$(PREFIX)"

uninstall:
	@rm -rf "$(PREFIX)/share/mandela" "$(PREFIX)/bin/mandela"
	@echo "Mandela removed from $(PREFIX)"

release: bootstrap
	@bash scripts/mkrelease.sh "$(VERSION)"

version:
	@./bin/mandela version

clean:
	@rm -rf build dist
