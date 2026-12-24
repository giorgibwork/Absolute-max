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
#include <fcntl.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <limits.h>
#include <signal.h>
#include <time.h>
#include <sys/types.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#define MAX_FAST_BUF 262144
#ifndef OMEGA_HOME_DEFAULT
#define OMEGA_HOME_DEFAULT "/data/user/0/ai.antidev/files/home"
#endif

static const char *omega_home(void) {
    const char *h = getenv("HOME");
    return (h && h[0]) ? h : OMEGA_HOME_DEFAULT;
}

static const char *guard_script(void) {
    const char *env = getenv("OMEGA_GUARD_SCRIPT");
    if (env && env[0]) return env;
    const char *repo = getenv("OMEGA_REPO");
    static char path[1024];
    if (repo && repo[0]) {
        snprintf(path, sizeof(path), "%.900s/adapters/antigem/pre_tool_guard.py", repo);
    } else {
        snprintf(path, sizeof(path), "%.900s/projects/Absolute-max/adapters/antigem/pre_tool_guard.py", omega_home());
    }
    return path;
}

/* Set by us when delegating so a Python adapter that re-execs this binary knows
   it must NOT recurse (fail-closed: unknown env state still delegates). */
#define HOOK_DELEGATED_ENV "OMEGA_NATIVE_HOOK_DELEGATED"
#define HOOK_PAYLOAD_ENV "OMEGA_HOOK_PAYLOAD"

static const char *SAFE_R0_TOOLS[] = {
    "read_file",
    "view_file",
    "get_file",
    "list_dir",
    "ask_question",
    "send_message",
    NULL
};

static const char *SAFE_R1_ORCH_TOOLS[] = {
    "manage_task",
    "invoke_subagent",
    "define_subagent",
    "manage_subagents",
    "schedule",
    "exit_plan_mode",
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
    /* JSON unicode escapes could conceal secret prefixes (\u0067hp_) -> delegate to Python json.loads */
    if (contains_ci(buf, "\\u00")) {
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
    /* Prefer canonical AntiGem toolCall.name first so nested args cannot spoof tool_name */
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

static bool under_sub(const char *p, const char *base, const char *sub) {
    char root[512];
    int n = snprintf(root, sizeof(root), "%s/%s", base, sub);
    if (n <= 0 || (size_t)n >= sizeof(root)) return false;
    return (strcmp(p, root) == 0) || (strncmp(p, root, (size_t)n) == 0 && p[n] == '/');
}

static bool path_in_safe_roots(const char *p) {
    const char *h = omega_home();
    const char *oh = getenv("OMEGA_HOME");
    const char *tmp = getenv("TMPDIR");
    return under_sub(p, h, "projects/Absolute-max") ||
           under_sub(p, h, ".antigem") ||
           (oh && oh[0] && under_sub(p, oh, "")) ||
           (tmp && tmp[0] && under_sub(p, tmp, "")) ||
           (strncmp(p, "/sdcard/Documents/OmegaVault/", 29) == 0) ||
           (strcmp(p, "/sdcard/Documents/OmegaVault") == 0);
}

static bool path_is_sensitive(const char *path) {
    return strstr(path, ".git/") || strstr(path, ".ssh/") || strstr(path, ".gemini/") ||
           strstr(path, ".bashrc") || strstr(path, ".profile") ||
           strstr(path, ".env") || strstr(path, ".secret") ||
           strstr(path, ".key") || strstr(path, ".pem") || contains_ci(path, "token") ||
           contains_ci(path, "credential") || contains_ci(path, "auth");
}

/* Check <state_dir>/<cid>.orchestrator.lock (<0.02ms): when active, delegate workspace writes to Python ROLE_CONTRACT_BLOCK */
static bool has_orchestrator_lock(const char *buf) {
    const char *p = strstr(buf, "\"conversationId\"");
    if (!p) return false;
    p += 16;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    if (*p != ':') return false;
    p++;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    if (*p != '"') return false;
    p++;
    char cid[65];
    size_t i = 0;
    while (*p && *p != '"' && i < 64) {
        unsigned char ch = (unsigned char)*p++;
        if (isalnum(ch) || ch == '_' || ch == '-') {
            cid[i++] = (char)ch;
        }
    }
    if (i == 0) return false;
    cid[i] = '\0';
    if (strcmp(cid, "default") == 0) return false;
    const char *ohome = getenv("OMEGA_HOME");
    const char *home = getenv("HOME");
    char lockpath[768];
    if (ohome && ohome[0]) {
        snprintf(lockpath, sizeof(lockpath), "%s/state/%s.orchestrator.lock", ohome, cid);
    } else if (home && home[0]) {
        snprintf(lockpath, sizeof(lockpath), "%s/.antigem/state/%s.orchestrator.lock", home, cid);
    } else {
        return false;
    }
    return access(lockpath, F_OK) == 0;
}

/* Delegate edits/writes targeting test files to Python AST test-tampering guard */
static bool is_test_file_path(const char *path) {
    return contains_ci(path, "/tests/") || contains_ci(path, "/test/") ||
           contains_ci(path, "/test_") || contains_ci(path, "_test.py") ||
           contains_ci(path, "conftest.py") || contains_ci(path, ".test.js") ||
           contains_ci(path, ".spec.js") || contains_ci(path, ".test.ts") ||
           contains_ci(path, ".spec.ts") || contains_ci(path, ".test.tsx") ||
           contains_ci(path, ".spec.tsx");
}

static const char *find_unescaped_key(const char *buf, const char *key) {
    const char *p = buf;
    while ((p = strstr(p, key)) != NULL) {
        if (p == buf || p[-1] != '\\') return p;
        p += strlen(key);
    }
    return NULL;
}

static bool is_safe_workspace_write(const char *buf) {
    if (has_orchestrator_lock(buf)) return false;
    const char *base = strstr(buf, "\"args\"");
    const char *start = base ? base : buf;
    /* Reject ambiguous payloads with multiple path keys -> delegate to full Python JSON parser */
    const char *k_path = find_unescaped_key(start, "\"Path\"");
    const char *k_fp = find_unescaped_key(start, "\"file_path\"");
    const char *k_tf = find_unescaped_key(start, "\"TargetFile\"");
    const char *k_ap = find_unescaped_key(start, "\"AbsolutePath\"");
    const char *k_camel = find_unescaped_key(start, "\"filePath\"");
    int key_cnt = (k_path != NULL) + (k_fp != NULL) + (k_tf != NULL) + (k_ap != NULL) + (k_camel != NULL);
    if (key_cnt != 1) return false;
    const char *p = k_path ? k_path : (k_fp ? k_fp : (k_tf ? k_tf : (k_ap ? k_ap : k_camel)));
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
    if (!path_in_safe_roots(path) || path_is_sensitive(path) || is_test_file_path(path)) return false;
    /* Symlink-escape defense: resolve target (or parent dir for new files) via realpath */
    char resolved[PATH_MAX];
    if (realpath(path, resolved) != NULL) {
        if (!path_in_safe_roots(resolved) || path_is_sensitive(resolved) || is_test_file_path(resolved)) return false;
        return true;
    }
    char parent[520];
    memcpy(parent, path, plen + 1);
    char *slash = strrchr(parent, '/');
    if (!slash || slash == parent) return false;
    *slash = '\0';
    if (realpath(parent, resolved) == NULL) return false;
    if (!path_in_safe_roots(resolved) || path_is_sensitive(resolved)) return false;
    return true;
}

static bool is_safe_fast_tool(const char *tool, long caller_ring) {
    for (int i = 0; SAFE_R0_TOOLS[i]; i++) {
        if (strcmp(tool, SAFE_R0_TOOLS[i]) == 0) return true;
    }
    if (caller_ring >= 1) {
        for (int i = 0; SAFE_R1_ORCH_TOOLS[i]; i++) {
            if (strcmp(tool, SAFE_R1_ORCH_TOOLS[i]) == 0) return true;
        }
    }
    return false;
}

/* Active action constraints or tx fields must delegate to Python tx_gate parity. */
static bool has_active_constraints_or_tx_fields(const char *buf, const char *tool) {
    const char *env_file = getenv("OMEGA_ACTION_CONSTRAINTS_FILE");
    if (env_file && env_file[0]) return true;
    static const char *tx_keys[] = {
        "\"constraints\"", "\"hours_to_close\"", "\"close_time\"", "\"expiry\"",
        "\"stake\"", "\"cost_usd\"", "\"capital\"", "\"remaining_capital\"", "\"market\"",
        NULL
    };
    if (buf) {
        for (int i = 0; tx_keys[i]; i++) {
            if (strstr(buf, tx_keys[i])) return true;
        }
    }
    (void)tool;
    {
        const char *ohome = getenv("OMEGA_HOME");
        const char *home = getenv("HOME");
        char cpath[768];
        struct stat st;
        if (ohome && ohome[0]) {
            snprintf(cpath, sizeof(cpath), "%s/state/action_constraints.json", ohome);
        } else if (home && home[0]) {
            snprintf(cpath, sizeof(cpath), "%s/.antigem/state/action_constraints.json", home);
        } else {
            cpath[0] = '\0';
        }
        if (cpath[0] && stat(cpath, &st) == 0 && st.st_size > 2) return true;
    }
    return false;
}

/* Stack-safe JSON string escape + basic secret prefix redaction for C spool logging. */
static size_t json_esc_buf(char *dst, size_t cap, const char *src, size_t max_in) {
    if (!dst || cap < 2) return 0;
    size_t o = 0;
    if (!src) { dst[0] = '\0'; return 0; }
    size_t slen = strlen(src);
    if (slen > max_in) slen = max_in;
    for (size_t i = 0; i < slen && o + 6 < cap; i++) {
        if ((strncmp(src + i, "ghp_", 4) == 0 || strncmp(src + i, "gho_", 4) == 0 ||
             strncmp(src + i, "ghu_", 4) == 0 || strncmp(src + i, "ghs_", 4) == 0 ||
             strncmp(src + i, "ghr_", 4) == 0 || strncmp(src + i, "sk-", 3) == 0 ||
             strncmp(src + i, "AIza", 4) == 0) && o + 18 < cap) {
            memcpy(dst + o, "[REDACTED_SECRET]", 17);
            o += 17;
            while (i < slen && (isalnum((unsigned char)src[i]) || src[i] == '_' || src[i] == '-')) i++;
            if (i > 0) i--;
            continue;
        }
        unsigned char c = (unsigned char)src[i];
        if (c == '"' || c == '\\') { dst[o++] = '\\'; dst[o++] = (char)c; }
        else if (c == '\n') { dst[o++] = '\\'; dst[o++] = 'n'; }
        else if (c == '\r') { dst[o++] = '\\'; dst[o++] = 'r'; }
        else if (c == '\t') { dst[o++] = '\\'; dst[o++] = 't'; }
        else if (c < 0x20) { dst[o++] = ' '; }
        else { dst[o++] = (char)c; }
    }
    dst[o] = '\0';
    return o;
}

static void extract_json_str_field(const char *buf, const char *key, char *out, size_t out_sz) {
    if (!out || out_sz == 0) return;
    out[0] = '\0';
    if (!buf || !key) return;
    const char *p = strstr(buf, key);
    if (!p) return;
    p += strlen(key);
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    if (*p != ':') return;
    p++;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    if (*p != '"') return;
    p++;
    size_t i = 0;
    while (*p && *p != '"' && i + 1 < out_sz) {
        if (*p == '\\' && p[1]) { p++; }
        out[i++] = *p++;
    }
    out[i] = '\0';
}

static void log_c_ledger_deny(const char *action_class, const char *reason, const char *raw_buf, bool flush_now) {
    const char *ohome = getenv("OMEGA_HOME");
    char sdir[768];
    char spool[832];
    if (ohome && ohome[0]) {
        snprintf(sdir, sizeof(sdir), "%.700s/state", ohome);
    } else {
        snprintf(sdir, sizeof(sdir), "%.700s/.antigem/state", omega_home());
    }
    mkdir(sdir, 0700);
    snprintf(spool, sizeof(spool), "%.760s/tool_errors.pending.jsonl", sdir);

    char cid[80];
    char tool[80];
    char model[80];
    extract_json_str_field(raw_buf, "\"conversationId\"", cid, sizeof(cid));
    if (!cid[0]) snprintf(cid, sizeof(cid), "default");
    if (!extract_tool_name(raw_buf ? raw_buf : "", tool, sizeof(tool))) tool[0] = '\0';
    extract_json_str_field(raw_buf, "\"model\"", model, sizeof(model));
    if (!model[0]) {
        const char *em = getenv("OMEGA_MODEL");
        if (em && em[0]) snprintf(model, sizeof(model), "%.79s", em);
    }

    char esc_cid[160], esc_tool[160], esc_model[160], esc_cls[128], esc_reason[512], esc_prev[512];
    json_esc_buf(esc_cid, sizeof(esc_cid), cid, 64);
    json_esc_buf(esc_tool, sizeof(esc_tool), tool, 64);
    json_esc_buf(esc_model, sizeof(esc_model), model, 64);
    json_esc_buf(esc_cls, sizeof(esc_cls), action_class ? action_class : "NATIVE_DENY", 64);
    json_esc_buf(esc_reason, sizeof(esc_reason), reason ? reason : "", 240);
    json_esc_buf(esc_prev, sizeof(esc_prev), raw_buf ? raw_buf : "", 220);

    char line[2048];
    long now = (long)time(NULL);
    int n = snprintf(
        line, sizeof(line),
        "{\"ts\":%ld,\"conv_id\":\"%s\",\"model\":\"%s\",\"source\":\"omega-pre-tool\","
        "\"tool\":\"%s\",\"decision\":\"deny\",\"error_class\":\"%s\","
        "\"reason\":\"%s\",\"cmd_preview\":\"%s\"}\n",
        now, esc_cid, esc_model, esc_tool, esc_cls, esc_reason, esc_prev
    );
    if (n > 0 && (size_t)n < sizeof(line)) {
        int fd = open(spool, O_WRONLY | O_CREAT | O_APPEND, 0600);
        if (fd >= 0) {
            ssize_t _w = write(fd, line, (size_t)n);
            (void)_w;
            close(fd);
        }
    }

    if (flush_now) {
        pid_t fpid = fork();
        if (fpid == 0) {
            const char *repo = getenv("OMEGA_REPO");
            char repo_buf[900];
            if (repo && repo[0]) {
                snprintf(repo_buf, sizeof(repo_buf), "%.890s", repo);
            } else {
                snprintf(repo_buf, sizeof(repo_buf), "%.850s/projects/Absolute-max", omega_home());
            }
            int dn = open("/dev/null", O_WRONLY);
            if (dn >= 0) {
                dup2(dn, STDOUT_FILENO);
                dup2(dn, STDERR_FILENO);
                close(dn);
            }
            char *pycode = "import sys; sys.path.insert(0, sys.argv[1]); from omega_core.error_ledger import flush_pending; flush_pending(render=True)";
            char *fargv[] = {"python3", "-S", "-c", pycode, repo_buf, NULL};
            execvp("python3", fargv);
            _exit(127);
        } else if (fpid > 0) {
            int fst = 0;
            while (waitpid(fpid, &fst, 0) < 0 && errno == EINTR) {}
        }
    }
}

/* Delegate full payload to python3 -S pre_tool_guard.py (fail-closed) */
static int delegate_to_python(const char *buf, size_t len) {
    int pipefd[2];
    if (pipe(pipefd) != 0) {
        log_c_ledger_deny("NATIVE_PIPE_FAIL", "Fail-closed: pipe failed in omega-pre-tool.", buf, false);
        puts("{\"decision\": \"deny\", \"reason\": \"Fail-closed: pipe failed in omega-pre-tool.\"}");
        return 0;
    }

    pid_t pid = fork();
    if (pid < 0) {
        close(pipefd[0]);
        close(pipefd[1]);
        log_c_ledger_deny("NATIVE_FORK_FAIL", "Fail-closed: fork failed in omega-pre-tool.", buf, false);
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
        const char *acf = getenv("OMEGA_ACTION_CONSTRAINTS_FILE");
        const char *gscript = getenv("OMEGA_GUARD_SCRIPT");
        if (home && !getenv("OMEGA_HOME") && !(acf && acf[0]) && !(gscript && gscript[0])) {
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
        log_c_ledger_deny("NATIVE_GUARD_EXIT", "Fail-closed: python pre_tool_guard exited abnormally.", buf, true);
        puts("{\"decision\": \"deny\", \"reason\": \"Fail-closed: python pre_tool_guard exited abnormally.\"}");
    }
    return 0;
}

int main(void) {
    signal(SIGPIPE, SIG_IGN);
    char *buf = malloc(MAX_FAST_BUF + 2);
    if (!buf) {
        log_c_ledger_deny("NATIVE_OOM", "Fail-closed: OOM in omega-pre-tool.", NULL, false);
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
    if (len > MAX_FAST_BUF) len = MAX_FAST_BUF;
    buf[len] = '\0';

    /* Missing, blank, malformed, or out-of-range identity always delegates to
       the Python R0 fail-closed fallback. A declared valid ring may use the
       fast path without weakening the underlying policy. */
    const char *ring_env = getenv("OMEGA_CALLER_RING");
    bool ring_delegate = false;
    if (ring_env == NULL) {
        ring_delegate = true;
    } else if (ring_env[0] == '\0') {
        ring_delegate = true;   // blank ring -> fail closed via Python parity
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
    long caller_ring = 0;
    if (ring_env && ring_env[0]) caller_ring = strtol(ring_env, NULL, 10);
    if (extract_tool_name(buf, tool, sizeof(tool)) &&
        !has_active_constraints_or_tx_fields(buf, tool) &&
        !has_sensitive_or_injection(buf) &&
        (is_safe_fast_tool(tool, caller_ring) ||
         (caller_ring >= 2 && (strcmp(tool, "edit_file") == 0 || strcmp(tool, "write_file") == 0 || strcmp(tool, "write_to_file") == 0) && is_safe_workspace_write(buf)))) {
        puts("{\"decision\": \"allow\"}");
        free(buf);
        return 0;
    }

    int rc = delegate_to_python(buf, len);
    free(buf);
    return rc;
}
