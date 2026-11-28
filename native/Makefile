CC ?= clang
CFLAGS ?= -O3 -Wall -Wextra -Werror -fstack-protector-strong -D_FORTIFY_SOURCE=2 -fno-strict-aliasing
BIN_DIR := $(HOME)/.local/bin

.PHONY: all install clean

all: omega-statusline omega-fast

omega-statusline: omega_statusline.c
	$(CC) $(CFLAGS) -o $@ $<

omega-fast: omega_fast.c
	$(CC) $(CFLAGS) -o $@ $<

install: all
	mkdir -p $(BIN_DIR)
	install -m 755 omega-statusline $(BIN_DIR)/omega-statusline
	install -m 755 omega-fast $(BIN_DIR)/omega-fast
	ln -sf $(BIN_DIR)/omega-fast $(BIN_DIR)/omega

clean:
	rm -f omega-statusline omega-fast
