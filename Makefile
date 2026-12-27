PYTHON ?= python3
PREFIX ?= /usr/local
BINDIR ?= $(PREFIX)/bin

.PHONY: all test check install uninstall clean

all: check

test:
	$(PYTHON) -m unittest -v

check: test
	$(PYTHON) -m py_compile main.py test_main.py

install:
	install -d "$(DESTDIR)$(BINDIR)"
	install -m 0755 main.py "$(DESTDIR)$(BINDIR)/sys_info_lnx"

uninstall:
	rm -f "$(DESTDIR)$(BINDIR)/sys_info_lnx"

clean:
	rm -rf __pycache__
