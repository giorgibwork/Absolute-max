CC ?= clang
CFLAGS ?= -O3 -Wall -Wextra -Werror -fstack-protector-strong -D_FORTIFY_SOURCE=2 -fno-strict-aliasing -DOMEGA_HOME_DEFAULT=\"$(HOME)\"
BIN_DIR := $(HOME)/.local/bin

.PHONY: all install clean

all: omega-statusline omega-fast omega-pre-tool omega-post-tool omega-pre-invoke omega-stop-verify omega_preflight_wall

omega-statusline: omega_statusline.c
	$(CC) $(CFLAGS) -o $@ $<

omega-fast: omega_fast.c
	$(CC) $(CFLAGS) -o $@ $<

omega-pre-tool: omega_pre_tool.c
	$(CC) $(CFLAGS) -o $@ $<

omega-post-tool: omega_post_tool.c
	$(CC) $(CFLAGS) -o $@ $<

omega-pre-invoke: omega_pre_invoke.c
	$(CC) $(CFLAGS) -o $@ $< -lm

omega-stop-verify: omega_stop_verify.c
	$(CC) $(CFLAGS) -o $@ $<

omega_preflight_wall: omega_preflight_wall.c
	$(CC) $(CFLAGS) -o $@ $<

HOOKS_DIR := $(HOME)/tools/hooks

install: all
	mkdir -p $(BIN_DIR) $(HOOKS_DIR)
	install -m 755 omega-statusline $(BIN_DIR)/omega-statusline
	install -m 755 omega-fast $(BIN_DIR)/omega-fast
	install -m 755 omega-pre-tool $(BIN_DIR)/omega-pre-tool
	install -m 755 omega-post-tool $(BIN_DIR)/omega-post-tool
	install -m 755 omega-pre-invoke $(BIN_DIR)/omega-pre-invoke
	install -m 755 omega-stop-verify $(BIN_DIR)/omega-stop-verify
	install -m 755 omega-statusline $(HOOKS_DIR)/omega-statusline
	install -m 755 omega-fast $(HOOKS_DIR)/omega-fast
	install -m 755 omega-pre-tool $(HOOKS_DIR)/omega-pre-tool
	install -m 755 omega-post-tool $(HOOKS_DIR)/omega-post-tool
	install -m 755 omega-pre-invoke $(HOOKS_DIR)/omega-pre-invoke
	install -m 755 omega-stop-verify $(HOOKS_DIR)/omega-stop-verify
	REPO_DIR="$$(cd .. && pwd)"; \
	PY_BIN="$$REPO_DIR/.venv/bin/python3"; \
	if [ ! -x "$$PY_BIN" ]; then PY_BIN="$$(command -v python3 || echo /usr/bin/python3)"; fi; \
	printf '#!%s\nimport os, sys\nrepo = os.environ.get("OMEGA_REPO") or %s\nif repo not in sys.path:\n    sys.path.insert(0, repo)\nfrom omega_core.cli import main\nmain()\n' "$$PY_BIN" "\"$$REPO_DIR\"" > $(BIN_DIR)/omega-py
	chmod 755 $(BIN_DIR)/omega-py
	./omega-fast --help >/dev/null 2>&1 && ln -sf omega-fast $(BIN_DIR)/omega || ln -sf omega-py $(BIN_DIR)/omega

clean:
	rm -f omega-statusline omega-fast omega-pre-tool omega-post-tool omega-pre-invoke omega-stop-verify omega_preflight_wall
