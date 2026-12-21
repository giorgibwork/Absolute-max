/*
 * omega-post-tool: Native C PostToolUse accelerator for OMEGA APEX / AntiGem.
 *
 * - For clean, error-free local read-only tools (read_file, view_file, list_dir,
 *   ask_question, manage_task, manage_subagents, send_message): returns "{}" in
 *   <5ms and detaches python3 -S post_tool_audit.py in the background to complete
 *   the flock-safe SHA-256 audit chain + GrepMem append with zero audit loss.
 * - For ALL mutating, shell, web, error-bearing, or unknown tools: executes
 *   python3 -S post_tool_audit.py synchronously so SPIDES taint, code_edited,
 *   and tests_passed state are guaranteed on disk before the next hook runs.
 */
#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <signal.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#define MAX_FAST_BUF 262144
#ifndef OMEGA_HOME_DEFAULT
#define OMEGA_HOME_DEFAULT "/data/user/0/ai.antidev/files/home"
#endif

static const char *omega_home(void) {
    const char *h = getenv("HOME");
    if (h && h[0]) return h;
    static char derived[512];
    char exe_buf[512];
    ssize_t n = readlink("/proc/self/exe", exe_buf, sizeof(exe_buf) - 1);
    if (n > 0) {
        exe_buf[n] = '\0';
        const char *mark = strstr(exe_buf, "/files/home/");
        if (mark) {
            size_t pref = (size_t)(mark - exe_buf);
            if (pref + (sizeof("/files/home")) <= sizeof(derived)) {
                memcpy(derived, exe_buf, pref);
                memcpy(derived + pref, "/files/home", sizeof("/files/home"));
                return derived;
            }
        }
    }
    return OMEGA_HOME_DEFAULT;
}

static const char *audit_script(void) {
    const char *env = getenv("OMEGA_AUDIT_SCRIPT");
    if (env && env[0]) return env;
    const char *h = omega_home();
    static char path[1024];
    snprintf(path, sizeof(path), "%.900s/projects/Absolute-max/adapters/antigem/post_tool_audit.py", h);
    return path;
}

#define HOOK_DELEGATED_ENV "OMEGA_NATIVE_HOOK_DELEGATED"
#define HOOK_PAYLOAD_ENV "OMEGA_HOOK_PAYLOAD"

static const char *ASYNC_READONLY_TOOLS[] = {
    "read_file",
    "view_file",
    "get_file",
    "list_dir",
    "ask_question",
    "manage_task",
    "manage_subagents",
    "send_message",
    NULL
};

static bool extract_tool_name(const char *buf, char *out, size_t out_sz) {
    const char *base = strstr(buf, "\"toolCall\"");
    const char *search_start = base ? base : buf;
    const char *keys[] = {"\"name\"", "\"tool_name\"", "\"toolName\"", "\"tool\"", NULL};
    for (int k = 0; keys[k]; k++) {
        const char *p = strstr(search_start, keys[k]);
        if (!p && search_start != buf) p = strstr(buf, keys[k]);
        if (!p) continue;
        p += strlen(keys[k]);
        while (*p && (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r')) p++;
        if (*p != ':') continue;
        p++;
        while (*p && (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r')) p++;
        if (*p != '"') continue;
        p++;
        size_t i = 0;
        while (*p && *p != '"' && *p != '\\' && i + 1 < out_sz) {
            out[i++] = *p++;
        }
        if (*p == '"' && i > 0) {
            out[i] = '\0';
            return true;
        }
    }
    return false;
}

static bool is_async_readonly_tool(const char *tool) {
    for (int i = 0; ASYNC_READONLY_TOOLS[i]; i++) {
        if (strcmp(tool, ASYNC_READONLY_TOOLS[i]) == 0) return true;
    }
    return false;
}

/* Clean non-code markdown/text doc writes never flip code_edited/tests_passed,
   so running post-audit detached saves sync hook time with zero audit loss. */
static bool is_async_doc_write(const char *tool, const char *buf) {
    if (strcmp(tool, "write_file") != 0 && strcmp(tool, "edit_file") != 0) return false;
    const char *base = strstr(buf, "\"args\"");
    const char *start = base ? base : buf;
    if (strstr(start, "\"TargetFile\"") || strstr(start, "\"AbsolutePath\"")) return false;
    const char *p = strstr(start, "\"Path\"");
    if (!p) p = strstr(start, "\"file_path\"");
    if (!p) return false;
    p = strchr(p, ':');
    if (!p) return false;
    p++;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    if (*p != '"') return false;
    p++;
    const char *end = strchr(p, '"');
    if (!end || end <= p || (size_t)(end - p) > 512) return false;
    size_t plen = (size_t)(end - p);
    bool is_doc = (plen > 3 && strncmp(end - 3, ".md", 3) == 0) ||
                  (plen > 4 && strncmp(end - 4, ".txt", 4) == 0);
    return is_doc;
}

/* Returns true if payload has a non-empty "error" field */
static bool has_error_field(const char *buf) {
    const char *p = strstr(buf, "\"error\"");
    if (!p) return false;
    p += 7;
    while (*p && (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r')) p++;
    if (*p != ':') return false;
    p++;
    while (*p && (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r')) p++;
    if (strncmp(p, "null", 4) == 0 || strncmp(p, "false", 5) == 0 || strncmp(p, "\"\"", 2) == 0) {
        return false;
    }
    return true;
}

static void write_all(int fd, const char *buf, size_t len) {
    size_t off = 0;
    while (off < len) {
        ssize_t w = write(fd, buf + off, len - off);
        if (w <= 0) {
            if (errno == EINTR) continue;
            break;
        }
        off += (size_t)w;
    }
}

static int run_sync(const char *buf, size_t len) {
    int pipefd[2];
    if (pipe(pipefd) != 0) {
        puts("{}");
        return 0;
    }
    pid_t pid = fork();
    if (pid < 0) {
        close(pipefd[0]);
        close(pipefd[1]);
        puts("{}");
        return 0;
    }
    if (pid == 0) {
        close(pipefd[1]);
        if (dup2(pipefd[0], STDIN_FILENO) < 0) _exit(126);
        close(pipefd[0]);
        setenv(HOOK_DELEGATED_ENV, "1", 1);
        const char *home = omega_home();
        if (home && !getenv("OMEGA_HOME")) {
            char fast_bin[512];
            snprintf(fast_bin, sizeof(fast_bin), "%s/.local/bin/omega-fast", home);
            if (access(fast_bin, X_OK) == 0) {
                char *fargv[] = {fast_bin, "hook", "post_tool", NULL};
                execv(fast_bin, fargv);
            }
        }
        char *argv[] = {"python3", "-S", (char *)audit_script(), NULL};
        execvp("python3", argv);
        _exit(127);
    }
    close(pipefd[0]);
    write_all(pipefd[1], buf, len);
    char extra[4096];
    ssize_t r;
    while ((r = read(STDIN_FILENO, extra, sizeof(extra))) > 0) {
        write_all(pipefd[1], extra, (size_t)r);
    }
    close(pipefd[1]);
    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
    return 0;
}

static int run_detached(const char *buf, size_t len) {
    /* Return {} immediately to AntiGem before backgrounding audit */
    puts("{}");
    fflush(stdout);

    int pipefd[2];
    if (pipe(pipefd) != 0) return 0;

    pid_t pid = fork();
    if (pid < 0) {
        close(pipefd[0]);
        close(pipefd[1]);
        return 0;
    }
    if (pid == 0) {
        /* First child: double-fork so parent reaps immediately and grandchild is detached */
        close(pipefd[1]);
        pid_t gp = fork();
        if (gp == 0) {
            setsid();
            if (dup2(pipefd[0], STDIN_FILENO) < 0) _exit(126);
            close(pipefd[0]);
            int devnull = open("/dev/null", O_WRONLY);
            if (devnull >= 0) {
                dup2(devnull, STDOUT_FILENO);
                dup2(devnull, STDERR_FILENO);
                close(devnull);
            }
            setenv(HOOK_DELEGATED_ENV, "1", 1);
            const char *home = omega_home();
            if (home && !getenv("OMEGA_HOME")) {
                char fast_bin[512];
                snprintf(fast_bin, sizeof(fast_bin), "%s/.local/bin/omega-fast", home);
                if (access(fast_bin, X_OK) == 0) {
                    char *fargv[] = {fast_bin, "hook", "post_tool", NULL};
                    execv(fast_bin, fargv);
                }
            }
            char *argv[] = {"python3", "-S", (char *)audit_script(), NULL};
            execvp("python3", argv);
            _exit(127);
        }
        close(pipefd[0]);
        _exit(0);
    }

    /* Parent: write payload into pipe, close, reap first child (instant) */
    close(pipefd[0]);
    write_all(pipefd[1], buf, len);
    close(pipefd[1]);
    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
    return 0;
}

int main(void) {
    signal(SIGPIPE, SIG_IGN);
    char *buf = malloc(MAX_FAST_BUF + 2);
    if (!buf) {
        puts("{}");
        return 0;
    }

    const char *env_payload = getenv(HOOK_PAYLOAD_ENV);
    size_t len = 0;
    bool truncated = false;
    if (env_payload && env_payload[0]) {
        len = strlen(env_payload);
        if (len > MAX_FAST_BUF) { len = MAX_FAST_BUF; truncated = true; }
        memcpy(buf, env_payload, len);
    } else while (len < MAX_FAST_BUF) {
        ssize_t r = read(STDIN_FILENO, buf + len, MAX_FAST_BUF - len);
        if (r < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (r == 0) break;
        len += (size_t)r;
    }
    if (len == MAX_FAST_BUF) truncated = true;
    if (len > MAX_FAST_BUF) len = MAX_FAST_BUF;
    buf[len] = '\0';

    if (len == 0) {
        puts("{}");
        free(buf);
        return 0;
    }

    char tool[64];
    if (!truncated && len <= 60000 &&
        extract_tool_name(buf, tool, sizeof(tool)) &&
        (is_async_readonly_tool(tool) || is_async_doc_write(tool, buf)) &&
        !has_error_field(buf)) {
        int rc = run_detached(buf, len);
        free(buf);
        return rc;
    }

    int rc = run_sync(buf, len);
    free(buf);
    return rc;
}
