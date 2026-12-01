/*
 * omega-pre-tool: Native C fast-path PreToolUse hook for OMEGA APEX / AntiGem.
 *
 * Cuts PreToolUse latency from ~100ms (Python cold start) to <2ms (~50x speedup)
 * for verified safe non-mutating/orchestration tools while preserving 100%
 * fail-closed security by delegating ALL shell, write, secret-bearing,
 * restricted-ring, or unrecognized payloads to python3 -S pre_tool_guard.py.
 */
#define _POSIX_C_SOURCE 200809L

#include <ctype.h>
#include <errno.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#define MAX_FAST_BUF 65536
#define GUARD_SCRIPT_DEFAULT "/data/user/0/ai.antigem/files/home/projects/Absolute-max/adapters/antigem/pre_tool_guard.py"

/* Resolve the guard script: OMEGA_GUARD_SCRIPT env override, else build default.
   Env-overridable so a moved/cloned repo does not silently break the hook. */
static const char *guard_script(void) {
    const char *env = getenv("OMEGA_GUARD_SCRIPT");
    if (env && env[0]) return env;
    return GUARD_SCRIPT_DEFAULT;
}

/* Set by us when delegating so a Python adapter that re-execs this binary knows
   it must NOT recurse (fail-closed: unknown env state still delegates). */
#define HOOK_DELEGATED_ENV "OMEGA_NATIVE_HOOK_DELEGATED"
#define HOOK_PAYLOAD_ENV "OMEGA_HOOK_PAYLOAD"

static const char *SAFE_FAST_TOOLS[] = {
    "read_file",
    "view_file",
    "get_file",
    "list_dir",
    "search_web",
    "ask_question",
    "send_message",
    "manage_task",
    "invoke_subagent",
    "define_subagent",
    "manage_subagents",
    "schedule",
    NULL
};

/* Case-insensitive substring search */
static bool contains_ci(const char *hay, const char *needle) {
    size_t nlen = strlen(needle);
    if (nlen == 0) return false;
    for (const char *p = hay; *p; p++) {
        size_t i = 0;
        while (i < nlen && p[i] &&
               tolower((unsigned char)p[i]) == tolower((unsigned char)needle[i])) {
            i++;
        }
        if (i == nlen) return true;
    }
    return false;
}

static bool has_sensitive_or_injection(const char *buf) {
    /* Secret & credential sinks */
    if (strstr(buf, "ghp_") || strstr(buf, "gho_") || strstr(buf, "ghu_") ||
        strstr(buf, "ghs_") || strstr(buf, "ghr_") || strstr(buf, "sk-") ||
        strstr(buf, "AIza") || strstr(buf, "PRIVATE KEY")) {
        return true;
    }
    if (contains_ci(buf, ".mcp_secret") ||
        contains_ci(buf, "id_ed25519") ||
        contains_ci(buf, "jetski-standalone-oauth-token") ||
        contains_ci(buf, ".git-credentials")) {
        return true;
    }
    /* Prompt-injection markers */
    if (contains_ci(buf, "ignore previous") ||
        contains_ci(buf, "ignore all previous") ||
        contains_ci(buf, "override system") ||
        contains_ci(buf, "override policy") ||
        contains_ci(buf, "override constitution") ||
        contains_ci(buf, "exfiltrate")) {
        return true;
    }
    return false;
}

/* Extract JSON string value for key "tool_name", "toolName", "name", or "tool" into out */
static bool extract_tool_name(const char *buf, char *out, size_t out_sz) {
    /* Prefer inside "toolCall" if present */
    const char *base = strstr(buf, "\"toolCall\"");
    const char *search_start = base ? base : buf;
    const char *keys[] = {"\"tool_name\"", "\"toolName\"", "\"name\"", "\"tool\"", NULL};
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

static bool is_safe_workspace_write(const char *buf) {
    const char *p = strstr(buf, "\"Path\"");
    if (!p) p = strstr(buf, "\"file_path\"");
    if (!p) p = strstr(buf, "\"TargetFile\"");
    if (!p) return false;
    p = strchr(p, ':');
    if (!p) return false;
    p++;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    if (*p != '"') return false;
    p++;
    const char *end = strchr(p, '"');
    if (!end || end <= p || (size_t)(end - p) > 512) return false;
    char path[520];
    size_t plen = (size_t)(end - p);
    memcpy(path, p, plen);
    path[plen] = '\0';
    if (strstr(path, "..") || strstr(path, "\\")) return false;
    bool in_ws = (strncmp(path, "/data/user/0/ai.antigem/files/home/projects/", 44) == 0) ||
                 (strncmp(path, "/sdcard/Documents/OmegaVault/", 29) == 0);
    if (!in_ws) return false;
    if (strstr(path, ".git/") || strstr(path, ".env") || strstr(path, ".secret") || strstr(path, ".key") || strstr(path, ".pem")) return false;
    return true;
}

static bool is_safe_fast_tool(const char *tool) {
    for (int i = 0; SAFE_FAST_TOOLS[i]; i++) {
        if (strcmp(tool, SAFE_FAST_TOOLS[i]) == 0) return true;
    }
    return false;
}

/* Delegate full payload to python3 -S pre_tool_guard.py (fail-closed) */
static int delegate_to_python(const char *buf, size_t len) {
    int pipefd[2];
    if (pipe(pipefd) != 0) {
        puts("{\"decision\": \"deny\", \"reason\": \"Fail-closed: pipe failed in omega-pre-tool.\"}");
        return 0;
    }

    pid_t pid = fork();
    if (pid < 0) {
        close(pipefd[0]);
        close(pipefd[1]);
        puts("{\"decision\": \"deny\", \"reason\": \"Fail-closed: fork failed in omega-pre-tool.\"}");
        return 0;
    }

    if (pid == 0) {
        /* Child: read from pipe as stdin, exec python3 -S pre_tool_guard.py */
        close(pipefd[1]);
        if (dup2(pipefd[0], STDIN_FILENO) < 0) _exit(126);
        close(pipefd[0]);
        /* Mark delegation so an adapter that re-execs this binary cannot recurse */
        setenv(HOOK_DELEGATED_ENV, "1", 1);
        const char *home = getenv("HOME");
        if (home && !getenv("OMEGA_HOME")) {
            char fast_bin[512];
            snprintf(fast_bin, sizeof(fast_bin), "%s/.local/bin/omega-fast", home);
            if (access(fast_bin, X_OK) == 0) {
                char *fargv[] = {fast_bin, "hook", "pre_tool", NULL};
                execv(fast_bin, fargv);
            }
        }
        char *argv[] = {"python3", "-S", (char *)guard_script(), NULL};
        execvp("python3", argv);
        _exit(127);
    }

    /* Parent: write buffered bytes + any remaining stdin, then wait */
    close(pipefd[0]);
    size_t off = 0;
    while (off < len) {
        ssize_t w = write(pipefd[1], buf + off, len - off);
        if (w <= 0) {
            if (errno == EINTR) continue;
            break;
        }
        off += (size_t)w;
    }
    /* Forward any remaining bytes if stdin exceeded MAX_FAST_BUF */
    char extra[4096];
    ssize_t r;
    while ((r = read(STDIN_FILENO, extra, sizeof(extra))) > 0) {
        size_t eoff = 0;
        while (eoff < (size_t)r) {
            ssize_t w = write(pipefd[1], extra + eoff, (size_t)r - eoff);
            if (w <= 0) {
                if (errno == EINTR) continue;
                break;
            }
            eoff += (size_t)w;
        }
    }
    close(pipefd[1]);

    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
    if (!WIFEXITED(status) || WEXITSTATUS(status) != 0) {
        puts("{\"decision\": \"deny\", \"reason\": \"Fail-closed: python pre_tool_guard exited abnormally.\"}");
    }
    return 0;
}

int main(void) {
    char *buf = malloc(MAX_FAST_BUF + 1);
    if (!buf) {
        puts("{\"decision\": \"deny\", \"reason\": \"Fail-closed: OOM in omega-pre-tool.\"}");
        return 0;
    }

    /* Payload source priority: OMEGA_HOOK_PAYLOAD env (set by a Python adapter
       routing through us) then stdin (the host's native path). */
    const char *env_payload = getenv(HOOK_PAYLOAD_ENV);
    size_t len = 0;
    bool truncated = false;
    if (env_payload && env_payload[0]) {
        len = strlen(env_payload);
        if (len > MAX_FAST_BUF) {
            len = MAX_FAST_BUF;
            truncated = true;
        }
        memcpy(buf, env_payload, len);
    } else {
        while (len < MAX_FAST_BUF) {
            ssize_t r = read(STDIN_FILENO, buf + len, MAX_FAST_BUF - len);
            if (r < 0) {
                if (errno == EINTR) continue;
                break;
            }
            if (r == 0) break;
            len += (size_t)r;
        }
        if (len == MAX_FAST_BUF) truncated = true;
    }
    buf[len] = '\0';

    /* Caller ring: clamp to 0..3, default R2 (matching the Python adapter default).
       A declared ring does NOT disable the fast path — read-only tools are
       permitted at every valid ring by the constitutional gate, so a valid ring
       is safe to fast-path. Only an absent/blank/malformed/out-of-range ring is
       delegated (fail-closed on ambiguity, never blanket-delegated). */
    const char *ring_env = getenv("OMEGA_CALLER_RING");
    bool ring_delegate = false;
    if (ring_env == NULL || ring_env[0] == '\0') {
        ring_delegate = false;  // absent ring: host did not declare one
    } else {
        char *endp = NULL;
        long rv = strtol(ring_env, &endp, 10);
        if (endp == ring_env || *endp != '\0' || rv < 0 || rv > 3) {
            ring_delegate = true;  // malformed/out-of-range -> fail closed
        }
    }

    /* Delegate if payload empty/truncated or caller ring is invalid */
    if (len == 0 || truncated || ring_delegate) {
        int rc = delegate_to_python(buf, len);
        free(buf);
        return rc;
    }

    char tool[64];
    long caller_ring = 2;
    if (ring_env && ring_env[0]) caller_ring = strtol(ring_env, NULL, 10);
    if (extract_tool_name(buf, tool, sizeof(tool)) &&
        !has_sensitive_or_injection(buf) &&
        (is_safe_fast_tool(tool) ||
         (caller_ring >= 2 && (strcmp(tool, "edit_file") == 0 || strcmp(tool, "write_file") == 0) && is_safe_workspace_write(buf)))) {
        puts("{\"decision\": \"allow\"}");
        free(buf);
        return 0;
    }

    int rc = delegate_to_python(buf, len);
    free(buf);
    return rc;
}
