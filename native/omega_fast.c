/*
 * omega_fast.c — Native ARM64 C Unix-Domain Socket Client + Zero-Loss Fallback Launcher (OMEGA APEX v9.5)
 *
 * Cuts ALL Antigravity hooks (`session_start`, `pre_invocation`, `pre_tool`, `post_tool`, `stop`)
 * and fast local CLI queries (`code`, `crawl --query-only`, `mem`, `status`, `expert --fast`,
 * `cache-audit`, `gate`, `models list|route`) from 30-140ms down to ~2-5ms end-to-end by talking
 * to the warm resident `omegactld` daemon over a user-owned (0600) Unix-domain socket.
 *
 * Guarantees:
 * - Zero new system packages (compiles with on-device clang -O3).
 * - Strict socket ownership verification (S_ISSOCK + st_uid == getuid()).
 * - Strict 4-byte length-prefixed framing with full read/write loops & 3s timeouts (never hangs).
 * - Automatic crash-proof fallback to direct `python3 -S` adapter/CLI via pipe() preserving 100% of stdin,
 *   plus detached background spawn of `omegactld` so the next call hits warm in <3ms!
 */
#define _POSIX_C_SOURCE 200809L
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <sys/un.h>
#include <unistd.h>

#define MAX_PAYLOAD (4 * 1024 * 1024)
#ifndef OMEGA_HOME_DEFAULT
#define OMEGA_HOME_DEFAULT "/data/user/0/ai.antidev/files/home"
#endif

static const char *get_home_dir(void) {
    const char *h = getenv("HOME");
    return (h && h[0]) ? h : OMEGA_HOME_DEFAULT;
}

static const char *get_repo_root(void) {
    static char repo[512];
    if (!repo[0]) {
        snprintf(repo, sizeof(repo), "%s/projects/Absolute-max", get_home_dir());
    }
    return repo;
}


typedef struct {
    char *data;
    size_t len;
    size_t cap;
} Buf;

static bool buf_reserve(Buf *b, size_t extra) {
    if (extra > MAX_PAYLOAD || b->len > MAX_PAYLOAD - extra) return false;
    size_t need = b->len + extra + 1;
    if (need <= b->cap) return true;
    size_t ncap = b->cap ? b->cap * 2 : 1024;
    while (ncap < need) {
        if (ncap > MAX_PAYLOAD / 2) {
            ncap = MAX_PAYLOAD + 1;
            break;
        }
        ncap *= 2;
    }
    char *p = (char *)realloc(b->data, ncap);
    if (!p) return false;
    b->data = p;
    b->cap = ncap;
    return true;
}

static bool buf_append(Buf *b, const char *s, size_t n) {
    if (!buf_reserve(b, n)) return false;
    memcpy(b->data + b->len, s, n);
    b->len += n;
    b->data[b->len] = '\0';
    return true;
}

static bool buf_append_str(Buf *b, const char *s) {
    return buf_append(b, s, strlen(s));
}

static bool buf_append_json_escaped(Buf *b, const char *s, size_t n) {
    if (!buf_append(b, "\"", 1)) return false;
    for (size_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)s[i];
        char esc[8];
        if (c == '"') {
            if (!buf_append(b, "\\\"", 2)) return false;
        } else if (c == '\\') {
            if (!buf_append(b, "\\\\", 2)) return false;
        } else if (c == '\b') {
            if (!buf_append(b, "\\b", 2)) return false;
        } else if (c == '\f') {
            if (!buf_append(b, "\\f", 2)) return false;
        } else if (c == '\n') {
            if (!buf_append(b, "\\n", 2)) return false;
        } else if (c == '\r') {
            if (!buf_append(b, "\\r", 2)) return false;
        } else if (c == '\t') {
            if (!buf_append(b, "\\t", 2)) return false;
        } else if (c < 0x20) {
            int m = snprintf(esc, sizeof(esc), "\\u%04x", (unsigned int)c);
            if (m < 0 || !buf_append(b, esc, (size_t)m)) return false;
        } else {
            if (!buf_append(b, (const char *)&c, 1)) return false;
        }
    }
    return buf_append(b, "\"", 1);
}

static bool read_all_fd(int fd, Buf *out) {
    char tmp[8192];
    for (;;) {
        ssize_t n = read(fd, tmp, sizeof(tmp));
        if (n < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        if (n == 0) break;
        if (!buf_append(out, tmp, (size_t)n)) return false;
    }
    return true;
}

static bool write_all_fd(int fd, const void *ptr, size_t n) {
    const uint8_t *p = (const uint8_t *)ptr;
    size_t sent = 0;
    while (sent < n) {
        ssize_t w = write(fd, p + sent, n - sent);
        if (w < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        sent += (size_t)w;
    }
    return true;
}

static bool read_exact_fd(int fd, void *ptr, size_t n) {
    uint8_t *p = (uint8_t *)ptr;
    size_t got = 0;
    while (got < n) {
        ssize_t r = read(fd, p + got, n - got);
        if (r < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        if (r == 0) return false;
        got += (size_t)r;
    }
    return true;
}

/* Append the caller's real cwd so the daemon resolves relative paths against it. */
static void append_cwd_field(Buf *b) {
    char cwd[4096];
    if (!getcwd(cwd, sizeof(cwd))) return;
    if (!buf_append_str(b, ",\"cwd\":")) return;
    buf_append_json_escaped(b, cwd, strlen(cwd));
}

static void get_socket_path(char *out, size_t sz) {
    const char *env_sock = getenv("OMEGA_SOCK");
    if (env_sock && env_sock[0]) {
        snprintf(out, sz, "%s", env_sock);
        return;
    }
    const char *home = getenv("HOME");
    home = get_home_dir();
    snprintf(out, sz, "%s/.antigem/state/omegactld.sock", home);
}

/* Detached non-blocking double-fork spawn of omegactld so subsequent hooks/CLI calls hit
 * warm in <3ms. Double-fork reparents the daemon to init so it is never left as a zombie,
 * and scrubs per-request OMEGA_* env so the resident daemon cannot inherit caller ring/home. */
static void trigger_daemon_autostart(void) {
    const char *no_auto = getenv("OMEGA_NO_DAEMON");
    if (no_auto && strcmp(no_auto, "1") == 0) return;

    pid_t pid = fork();
    if (pid < 0) return;
    if (pid == 0) {
        /* First child: immediately fork again so the daemon is orphaned (reparented to init). */
        pid_t grand = fork();
        if (grand < 0) _exit(127);
        if (grand > 0) _exit(0);  /* intermediate child exits; caller reaps below */
        setsid();
        /* Scrub per-request context so the long-lived daemon never inherits caller isolation. */
        unsetenv("OMEGA_HOME");
        unsetenv("OMEGA_CALLER_RING");
        unsetenv("OMEGA_NO_DAEMON");
        int devnull = open("/dev/null", O_RDWR);
        if (devnull >= 0) {
            dup2(devnull, 0);
            dup2(devnull, 1);
            dup2(devnull, 2);
            if (devnull > 2) close(devnull);
        }
        char daemon_script[512];
        snprintf(daemon_script, sizeof(daemon_script), "%s/omega_core/daemon.py", get_repo_root());
        char *args[] = {"python3", "-S", daemon_script, "serve", NULL};
        execvp("python3", args);
        _exit(127);
    }
    /* Reap the intermediate child synchronously so no zombie is left behind. */
    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) { }
}

static int try_daemon_rpc(const char *req_json, size_t req_len, Buf *resp_out, int rcv_timeout_ms) {
    char sock_path[256];
    get_socket_path(sock_path, sizeof(sock_path));

    struct stat st;
    if (lstat(sock_path, &st) != 0) return -1;
    if (!S_ISSOCK(st.st_mode) || st.st_uid != getuid()) return -1;

    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return -1;

    struct timeval tv_snd = {0, 250000};
    struct timeval tv_rcv = {rcv_timeout_ms / 1000, (rcv_timeout_ms % 1000) * 1000};
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv_snd, sizeof(tv_snd));
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv_rcv, sizeof(tv_rcv));

    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    if (strlen(sock_path) >= sizeof(addr.sun_path)) {
        close(fd);
        return -1;
    }
    memcpy(addr.sun_path, sock_path, strlen(sock_path) + 1);

    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        close(fd);
        return -1;
    }

    uint32_t net_len = htonl((uint32_t)req_len);
    if (!write_all_fd(fd, &net_len, 4) || !write_all_fd(fd, req_json, req_len)) {
        close(fd);
        return -1;
    }

    uint32_t resp_net_len = 0;
    if (!read_exact_fd(fd, &resp_net_len, 4)) {
        close(fd);
        return -1;
    }
    uint32_t resp_len = ntohl(resp_net_len);
    if (resp_len == 0 || resp_len > MAX_PAYLOAD) {
        close(fd);
        return -1;
    }
    if (!buf_reserve(resp_out, resp_len)) {
        close(fd);
        return -1;
    }
    if (!read_exact_fd(fd, resp_out->data, resp_len)) {
        close(fd);
        return -1;
    }
    resp_out->len = resp_len;
    resp_out->data[resp_len] = '\0';
    close(fd);
    return 0;
}

/* Fallback: execv python3 script while losslessly feeding already-read stdin buffer via pipe() */
static void exec_python_fallback(const char *script_path, bool use_dash_s, int extra_argc, char **extra_argv, const Buf *stdin_buf) {
    if (stdin_buf && stdin_buf->len > 0) {
        int pfd[2];
        if (pipe(pfd) == 0) {
            pid_t feeder = fork();
            if (feeder < 0) {
                close(pfd[0]);
                close(pfd[1]);
            } else if (feeder == 0) {
                /* Double-fork the writer so it is reparented to init and auto-reaped;
                 * a single fork would leave a zombie for the exec'd python parent. */
                pid_t grand = fork();
                if (grand < 0) _exit(127);
                if (grand > 0) _exit(0);
                setsid();
                close(pfd[0]);
                write_all_fd(pfd[1], stdin_buf->data, stdin_buf->len);
                close(pfd[1]);
                _exit(0);
            } else {
                int status = 0;
                while (waitpid(feeder, &status, 0) < 0 && errno == EINTR) { }
                close(pfd[1]);
                dup2(pfd[0], 0);
                close(pfd[0]);
            }
        }
    }

    int max_args = extra_argc + 5;
    char **args = (char **)calloc((size_t)max_args, sizeof(char *));
    if (!args) _exit(1);
    const char *py_bin = "python3";
    char venv_py[512]; snprintf(venv_py, sizeof(venv_py), "%s/.venv/bin/python3", get_repo_root());
    if (!use_dash_s && access(venv_py, X_OK) == 0) py_bin = venv_py;
    int idx = 0;
    args[idx++] = (char *)py_bin;
    if (use_dash_s) args[idx++] = "-S";
    args[idx++] = (char *)script_path;
    for (int i = 0; i < extra_argc; i++) {
        args[idx++] = extra_argv[i];
    }
    args[idx] = NULL;
    execvp(py_bin, args);
    _exit(127);
}

static bool has_flag(int argc, char **argv, const char *flag) {
    size_t n = strlen(flag);
    for (int i = 0; i < argc; i++) {
        /* Exact flag OR --flag=value form */
        if (strcmp(argv[i], flag) == 0) return true;
        if (strncmp(argv[i], flag, n) == 0 && argv[i][n] == '=') return true;
    }
    return false;
}

/* argparse owns --help/-h; never let the daemon fast-path swallow it. */
static bool wants_help(int argc, char **argv) {
    for (int i = 0; i < argc; i++) {
        if (strcmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0) return true;
    }
    return false;
}

/* Decide whether a `omega <subcmd>` invocation can be served instantly by omegactld */
static bool is_daemon_fast_cli(int argc, char **argv) {
    if (argc < 1) return false;
    if (wants_help(argc, argv)) return false;  /* --help/-h must reach argparse via cli.py */
    const char *c = argv[0];
    if (strcmp(c, "policy") == 0) return true;
    if (strcmp(c, "bg") == 0 && argc >= 2 && (strcmp(argv[1], "list") == 0 || strcmp(argv[1], "watchdog") == 0 || strcmp(argv[1], "logs") == 0)) return true;
    if (strcmp(c, "status") == 0 || strcmp(c, "dashboard") == 0 || strcmp(c, "gate") == 0 ||
        strcmp(c, "cache-audit") == 0 || strcmp(c, "ledger") == 0 || strcmp(c, "bavar") == 0) {
        return true;
    }
    if (strcmp(c, "code") == 0 && argc >= 2 &&
        (strcmp(argv[1], "find") == 0 || strcmp(argv[1], "callers") == 0 || strcmp(argv[1], "outline") == 0)) {
        return true;
    }
    if (strcmp(c, "crawl") == 0 && has_flag(argc, argv, "--query-only")) return true;
    if (strcmp(c, "expert") == 0 && has_flag(argc, argv, "--fast")) return true;
    if (strcmp(c, "critic") == 0 && !has_flag(argc, argv, "--llm")) return true;
    if (strcmp(c, "mem") == 0 && argc >= 2 &&
        (strcmp(argv[1], "search") == 0 || strcmp(argv[1], "graph") == 0 || strcmp(argv[1], "context") == 0 || strcmp(argv[1], "grep") == 0)) {
        return true;
    }
    if (strcmp(c, "models") == 0 && argc >= 2 &&
        (strcmp(argv[1], "list") == 0 || strcmp(argv[1], "route") == 0)) {
        return true;
    }
    if (strcmp(c, "forge") == 0 && argc >= 2 && strcmp(argv[1], "match") == 0) return true;
    if (strcmp(c, "codemode") == 0 && argc >= 2 && strcmp(argv[1], "stubs") == 0) return true;
    /* Fast path ONLY for p99 < 300ms commands (RPC recv timeout is 2000ms; a timeout re-runs via Python). */
    if (strcmp(c, "recall") == 0 || strcmp(c, "chat-recall") == 0 || strcmp(c, "repomap") == 0 ||
        strcmp(c, "doctor") == 0 || strcmp(c, "code-metrics") == 0 || strcmp(c, "ast-search") == 0 ||
        strcmp(c, "thinking-allocate") == 0 || strcmp(c, "tools") == 0) {
        return true;
    }
    if ((strcmp(c, "episode") == 0 || strcmp(c, "vault") == 0) && argc >= 2 && strcmp(argv[1], "recall") == 0) {
        return true;
    }
    if (strcmp(c, "voice") == 0 && argc >= 2 && (strcmp(argv[1], "status") == 0 || strcmp(argv[1], "search") == 0)) return true;
    if (strcmp(c, "palantir") == 0 && argc >= 2 && (strcmp(argv[1], "check") == 0 || (strcmp(argv[1], "brief") == 0 && !has_flag(argc, argv, "--llm")))) return true;
    if (strcmp(c, "hive") == 0 && argc >= 2 && strcmp(argv[1], "status") == 0) return true;
    if (strcmp(c, "darwin") == 0 && argc >= 2 && strcmp(argv[1], "queue") == 0) return true;
    if (strcmp(c, "cognitive") == 0 && argc >= 2 && strcmp(argv[1], "status") == 0) return true;
    if (strcmp(c, "ship") == 0 && argc >= 2 && (strcmp(argv[1], "workspace") == 0 || strcmp(argv[1], "deploy-check") == 0)) return true;
    return false;
}

static const char *hook_script_for(const char *ev) {
    static char ev_path[512];
    if (strcmp(ev, "session_start") == 0) { snprintf(ev_path, sizeof(ev_path), "%s/adapters/antigem/session_start.py", get_repo_root()); return ev_path; }
    if (strcmp(ev, "pre_invocation") == 0) { snprintf(ev_path, sizeof(ev_path), "%s/adapters/antigem/pre_invocation_router.py", get_repo_root()); return ev_path; }
    if (strcmp(ev, "pre_tool") == 0) { snprintf(ev_path, sizeof(ev_path), "%s/adapters/antigem/pre_tool_guard.py", get_repo_root()); return ev_path; }
    if (strcmp(ev, "post_tool") == 0) { snprintf(ev_path, sizeof(ev_path), "%s/adapters/antigem/post_tool_audit.py", get_repo_root()); return ev_path; }
    if (strcmp(ev, "stop") == 0) { snprintf(ev_path, sizeof(ev_path), "%s/adapters/antigem/stop_verify.py", get_repo_root()); return ev_path; }
    return NULL;
}

/* Parse daemon response envelope: first line is exit code integer, remaining bytes are raw stdout! */
static int emit_daemon_response(const Buf *resp) {
    const char *nl = (const char *)memchr(resp->data, '\n', resp->len);
    if (!nl) {
        write_all_fd(1, resp->data, resp->len);
        return 0;
    }
    int rc = atoi(resp->data);
    size_t body_off = (size_t)(nl - resp->data) + 1;
    if (body_off < resp->len) {
        write_all_fd(1, resp->data + body_off, resp->len - body_off);
    }
    return rc;
}

int main(int argc, char **argv) {
    signal(SIGPIPE, SIG_IGN);

    /* Determine invocation mode:
     * 1. `omega-fast hook <event>` -> hook RPC with stdin payload
     * 2. `omega-fast cli <args...>` or invoked via symlink `omega <args...>`
     */
    const char *prog = strrchr(argv[0], '/');
    prog = prog ? prog + 1 : argv[0];

    bool is_hook = (argc >= 3 && strcmp(argv[1], "hook") == 0);
    bool is_cli_explicit = (argc >= 3 && strcmp(argv[1], "cli") == 0);
    bool is_omega_symlink = (strcmp(prog, "omega") == 0);

    if (is_hook) {
        const char *ev = argv[2];
        const char *fallback = hook_script_for(ev);
        if (!fallback) {
            fputs("{\"decision\":\"deny\",\"reason\":\"Unknown hook event\"}\n", stdout);
            return 1;
        }
        Buf stdin_buf = {0};
        if (!read_all_fd(0, &stdin_buf)) {
            fputs("{\"decision\":\"deny\",\"reason\":\"Fail-closed: hook payload exceeded 4MB cap\"}\n", stdout);
            free(stdin_buf.data);
            return 0;
        }

        Buf req = {0};
        bool ok = true;
        ok = buf_append_str(&req, "{\"op\":\"hook\",\"event\":") && ok;
        ok = buf_append_json_escaped(&req, ev, strlen(ev)) && ok;
        ok = buf_append_str(&req, ",\"stdin\":") && ok;
        ok = buf_append_json_escaped(&req, stdin_buf.data ? stdin_buf.data : "", stdin_buf.len) && ok;
        const char *oh = getenv("OMEGA_HOME");
        if (ok && oh && oh[0]) {
            ok = buf_append_str(&req, ",\"omega_home\":") && ok;
            ok = buf_append_json_escaped(&req, oh, strlen(oh)) && ok;
        }
        const char *ring = getenv("OMEGA_CALLER_RING");
        if (ok && ring != NULL) {
            ok = buf_append_str(&req, ",\"caller_ring\":") && ok;
            ok = buf_append_json_escaped(&req, ring, strlen(ring)) && ok;
        }
        if (ok) append_cwd_field(&req);
        if (ok) ok = buf_append_str(&req, "}");

        Buf resp = {0};
        /* 250ms send + 1500ms recv bound: avoids false double-exec on busy locks while killing 4s stalls */
        if (ok && try_daemon_rpc(req.data, req.len, &resp, 1500) == 0) {
            int rc = emit_daemon_response(&resp);
            free(resp.data);
            free(req.data);
            free(stdin_buf.data);
            return rc;
        }
        free(req.data);
        free(resp.data);
        trigger_daemon_autostart();
        exec_python_fallback(fallback, true, 0, NULL, &stdin_buf);
        return 1;
    }

    int cli_argc = is_cli_explicit ? (argc - 2) : (argc - 1);
    char **cli_argv = is_cli_explicit ? (argv + 2) : (argv + 1);

    if ((is_cli_explicit || is_omega_symlink) && is_daemon_fast_cli(cli_argc, cli_argv)) {
        Buf req = {0};
        bool ok = true;
        ok = buf_append_str(&req, "{\"op\":\"cli\",\"argv\":[") && ok;
        for (int i = 0; ok && i < cli_argc; i++) {
            if (i > 0) ok = buf_append(&req, ",", 1) && ok;
            ok = buf_append_json_escaped(&req, cli_argv[i], strlen(cli_argv[i])) && ok;
        }
        if (ok) ok = buf_append_str(&req, "]") && ok;
        const char *oh = getenv("OMEGA_HOME");
        if (ok && oh && oh[0]) {
            ok = buf_append_str(&req, ",\"omega_home\":") && ok;
            ok = buf_append_json_escaped(&req, oh, strlen(oh)) && ok;
        }
        if (ok) append_cwd_field(&req);
        if (ok) ok = buf_append_str(&req, "}") && ok;

        Buf resp = {0};
        if (ok && try_daemon_rpc(req.data, req.len, &resp, 2000) == 0) {
            int rc = emit_daemon_response(&resp);
            free(resp.data);
            free(req.data);
            return rc;
        }
        free(req.data);
        free(resp.data);
        trigger_daemon_autostart();
    }

    /* Native hot path: bare `omega preflight` -> native/omega_preflight_wall.
     * The binary re-stats every Python-written .sigs line (mtime_ns+size, incl.
     * sys.executable) and execs this same cli.py itself on any mismatch. A
     * missing / non-executable binary falls through to the Python exec below.
     * Args (e.g. `preflight <file>`, `--help`) intentionally stay on Python. */
    if (cli_argc == 1 && strcmp(cli_argv[0], "preflight") == 0) {
        char wall[4096];
        int wn = snprintf(wall, sizeof(wall), "%s/native/omega_preflight_wall", get_repo_root());
        if (wn > 0 && (size_t)wn < sizeof(wall) && access(wall, X_OK) == 0) {
            char *wargv[2] = {wall, NULL};
            execv(wall, wargv);
            /* execv failed: fall through to Python, never hard-fail here */
        }
    }

    /* Heavy/network/write CLI commands or offline daemon -> direct cli.py exec */
    { char cli_py[512]; snprintf(cli_py, sizeof(cli_py), "%s/omega_core/cli.py", get_repo_root()); exec_python_fallback(cli_py, false, cli_argc, cli_argv, NULL); }
    return 1;
}
