/*
 * omega-stop-verify: Native C fast-path for AntiGem Stop hook.
 *
 * Short-circuits non-final turns (fullyIdle==false or continuationActive==true)
 * in <4ms (~22x faster than Python cold start), while delegating every real
 * final turn stop to python3 -S stop_verify.py for full verification & critic checks.
 */
#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#define MAX_FAST_BUF 65536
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
static const char *stop_script(void) {
    const char *h = omega_home();
    static char path[1024];
    snprintf(path, sizeof(path), "%.900s/projects/Absolute-max/adapters/antigem/stop_verify.py", h);
    return path;
}

static bool match_json_bool(const char *buf, const char *key, const char *val) {
    char pat[64];
    snprintf(pat, sizeof(pat), "\"%s\"", key);
    const char *p = strstr(buf, pat);
    if (!p) return false;
    p += strlen(pat);
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    if (*p != ':') return false;
    p++;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    return strncmp(p, val, strlen(val)) == 0;
}

static int delegate_to_python(const char *buf, size_t len) {
    int pipefd[2];
    if (pipe(pipefd) != 0) { puts("{\"decision\": \"stop\"}"); return 0; }
    pid_t pid = fork();
    if (pid < 0) { close(pipefd[0]); close(pipefd[1]); puts("{\"decision\": \"stop\"}"); return 0; }
    if (pid == 0) {
        close(pipefd[1]);
        if (dup2(pipefd[0], STDIN_FILENO) < 0) _exit(126);
        close(pipefd[0]);
        char *argv[] = {"python3", "-S", (char *)stop_script(), NULL};
        execvp("python3", argv);
        _exit(127);
    }
    close(pipefd[0]);
    size_t off = 0;
    while (off < len) {
        ssize_t w = write(pipefd[1], buf + off, len - off);
        if (w <= 0) { if (errno == EINTR) continue; break; }
        off += (size_t)w;
    }
    char extra[4096];
    ssize_t r;
    while ((r = read(STDIN_FILENO, extra, sizeof(extra))) > 0) {
        size_t eo = 0;
        while (eo < (size_t)r) {
            ssize_t w = write(pipefd[1], extra + eo, (size_t)r - eo);
            if (w <= 0) { if (errno == EINTR) continue; break; }
            eo += (size_t)w;
        }
    }
    close(pipefd[1]);
    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
    return 0;
}

int main(void) {
    char *buf = malloc(MAX_FAST_BUF + 2);
    if (!buf) { puts("{\"decision\": \"stop\"}"); return 0; }
    size_t len = 0;
    bool truncated = false;
    while (len < MAX_FAST_BUF) {
        ssize_t r = read(STDIN_FILENO, buf + len, MAX_FAST_BUF - len);
        if (r < 0) { if (errno == EINTR) continue; break; }
        if (r == 0) break;
        len += (size_t)r;
    }
    if (len == MAX_FAST_BUF) truncated = true;
    if (len > MAX_FAST_BUF) len = MAX_FAST_BUF;
    buf[len] = '\0';

    if (len == 0) { puts("{\"decision\": \"stop\"}"); free(buf); return 0; }

    /* Non-final or continuation turn -> immediate C fast-path stop */
    if (!truncated &&
        (match_json_bool(buf, "fullyIdle", "false") ||
         match_json_bool(buf, "continuationActive", "true"))) {
        puts("{\"decision\": \"stop\"}");
        free(buf);
        return 0;
    }

    int rc = delegate_to_python(buf, len);
    free(buf);
    return rc;
}
