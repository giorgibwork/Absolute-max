/*
 * omega-pre-invoke: Native C fast-path for AntiGem PreInvocation hook.
 *
 * Cuts duplicate/mid-turn PreInvocation hook overhead from ~123ms (Python)
 * to <5ms (~25x faster) by verifying SHA-256(lastUserInput)[:16] against
 * <conv_id>_router.json AND transcript.jsonl mtime against <conv_id>.anchor.json
 * in pure C, delegating to python3 -S pre_invocation_router.py whenever a new
 * prompt arrives or transcript mtime advances (post-compact).
 */
#define _POSIX_C_SOURCE 200809L

#include <ctype.h>
#include <errno.h>
#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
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
static const char *router_script(void) {
    const char *h = omega_home();
    static char path[1024];
    snprintf(path, sizeof(path), "%.900s/projects/Absolute-max/adapters/antigem/pre_invocation_router.py", h);
    return path;
}

/* --- Compact FIPS-180-4 SHA-256 --- */
static const uint32_t K256[64] = {
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
    0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
    0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
    0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
    0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
    0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2
};

static inline uint32_t rotr32(uint32_t x, uint32_t n) { return (x >> n) | (x << (32 - n)); }

static void sha256_hex16(const uint8_t *data, size_t len, char out17[17]) {
    uint32_t h[8] = {
        0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,
        0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19
    };
    size_t bit_len = len * 8;
    size_t padded = ((len + 9 + 63) / 64) * 64;
    uint8_t *msg = calloc(1, padded);
    if (!msg) { out17[0] = '\0'; return; }
    memcpy(msg, data, len);
    msg[len] = 0x80;
    for (int i = 0; i < 8; i++) {
        msg[padded - 1 - i] = (uint8_t)((bit_len >> (8 * i)) & 0xff);
    }
    for (size_t off = 0; off < padded; off += 64) {
        uint32_t w[64];
        for (int i = 0; i < 16; i++) {
            w[i] = ((uint32_t)msg[off + i*4] << 24) | ((uint32_t)msg[off + i*4 + 1] << 16) |
                   ((uint32_t)msg[off + i*4 + 2] << 8) | ((uint32_t)msg[off + i*4 + 3]);
        }
        for (int i = 16; i < 64; i++) {
            uint32_t s0 = rotr32(w[i-15], 7) ^ rotr32(w[i-15], 18) ^ (w[i-15] >> 3);
            uint32_t s1 = rotr32(w[i-2], 17) ^ rotr32(w[i-2], 19) ^ (w[i-2] >> 10);
            w[i] = w[i-16] + s0 + w[i-7] + s1;
        }
        uint32_t a=h[0],b=h[1],c=h[2],d=h[3],e=h[4],f=h[5],g=h[6],hh=h[7];
        for (int i = 0; i < 64; i++) {
            uint32_t S1 = rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25);
            uint32_t ch = (e & f) ^ ((~e) & g);
            uint32_t t1 = hh + S1 + ch + K256[i] + w[i];
            uint32_t S0 = rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22);
            uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
            uint32_t t2 = S0 + maj;
            hh=g; g=f; f=e; e=d+t1; d=c; c=b; b=a; a=t1+t2;
        }
        h[0]+=a; h[1]+=b; h[2]+=c; h[3]+=d; h[4]+=e; h[5]+=f; h[6]+=g; h[7]+=hh;
    }
    free(msg);
    snprintf(out17, 17, "%08x%08x", h[0], h[1]);
}

/* Extract unescaped JSON string value (returns false if escapes present -> delegates to Python) */
static bool extract_plain_json_str(const char *buf, const char *key, char *out, size_t out_sz) {
    char pat[64];
    snprintf(pat, sizeof(pat), "\"%s\"", key);
    const char *p = strstr(buf, pat);
    if (!p) return false;
    p += strlen(pat);
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    if (*p != ':') return false;
    p++;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    if (*p != '"') return false;
    p++;
    size_t i = 0;
    while (*p && *p != '"') {
        if (*p == '\\') return false; /* escaped string: let Python decode accurately */
        if (i + 1 >= out_sz) return false;
        out[i++] = *p++;
    }
    if (*p != '"') return false;
    out[i] = '\0';
    return true;
}

static bool extract_json_double(const char *buf, const char *key, double *val) {
    char pat[64];
    snprintf(pat, sizeof(pat), "\"%s\"", key);
    const char *p = strstr(buf, pat);
    if (!p) return false;
    p += strlen(pat);
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    if (*p != ':') return false;
    p++;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    char *endp = NULL;
    double v = strtod(p, &endp);
    if (endp == p) return false;
    *val = v;
    return true;
}

static bool read_small_file(const char *path, char *out, size_t max_sz) {
    FILE *f = fopen(path, "r");
    if (!f) return false;
    size_t n = fread(out, 1, max_sz - 1, f);
    fclose(f);
    out[n] = '\0';
    return n > 0;
}

static bool can_fast_skip(const char *buf) {
    if (getenv("OMEGA_HOME") != NULL) return false; /* custom test env -> delegate */

    char raw_cid[128] = "default";
    extract_plain_json_str(buf, "conversationId", raw_cid, sizeof(raw_cid));
    /* Require clean alphanumeric/dash/underscore conversationId */
    size_t clen = strlen(raw_cid);
    if (clen == 0 || clen > 48) return false;
    for (size_t i = 0; i < clen; i++) {
        unsigned char c = (unsigned char)raw_cid[i];
        if (!(isalnum(c) || c == '_' || c == '-')) return false;
    }

    char user_in[4096] = "";
    if (!extract_plain_json_str(buf, "lastUserInput", user_in, sizeof(user_in))) {
        /* If key exists with escapes, must delegate; if missing, empty string */
        if (strstr(buf, "\"lastUserInput\"") != NULL) return false;
    }
    /* Trim whitespace */
    char *s = user_in;
    while (*s && isspace((unsigned char)*s)) s++;
    size_t slen = strlen(s);
    while (slen > 0 && isspace((unsigned char)s[slen - 1])) s[--slen] = '\0';

    char hash16[17] = "";
    if (slen > 0) sha256_hex16((const uint8_t *)s, slen, hash16);

    const char *home = omega_home();

    char st_path[512];
    snprintf(st_path, sizeof(st_path), "%s/.antigem/state/%s_router.json", home, raw_cid);
    char st_buf[4096];
    if (!read_small_file(st_path, st_buf, sizeof(st_buf))) return false;

    char saved_hash[64] = "";
    if (!extract_plain_json_str(st_buf, "last_msg_hash", saved_hash, sizeof(saved_hash))) return false;
    if (strcmp(saved_hash, hash16) != 0) return false;

    /* Verify transcript.jsonl mtime hasn't changed since last anchor check */
    char tfile[512] = "";
    if (!extract_plain_json_str(buf, "transcriptPath", tfile, sizeof(tfile))) {
        if (strstr(buf, "\"transcriptPath\"") != NULL) return false;
        if (strcmp(raw_cid, "default") != 0) {
            snprintf(tfile, sizeof(tfile), "%s/.gemini/antigravity-cli/brain/%s/.system_generated/logs/transcript.jsonl", home, raw_cid);
        }
    }
    if (tfile[0] != '\0') {
        struct stat tst;
        if (stat(tfile, &tst) != 0) return false;
        char anc_path[512];
        snprintf(anc_path, sizeof(anc_path), "%s/.antigem/state/%s.anchor.json", home, raw_cid);
        char anc_buf[8192];
        if (!read_small_file(anc_path, anc_buf, sizeof(anc_buf))) return false;
        double saved_mtime = 0.0;
        if (!extract_json_double(anc_buf, "transcript_mtime", &saved_mtime)) return false;
        double cur_mtime = (double)tst.st_mtim.tv_sec + (double)tst.st_mtim.tv_nsec / 1e9;
        if (fabs(cur_mtime - saved_mtime) > 1e-4) return false;
    }
    return true;
}

static int delegate_to_python(const char *buf, size_t len) {
    int pipefd[2];
    if (pipe(pipefd) != 0) { puts("{}"); return 0; }
    pid_t pid = fork();
    if (pid < 0) { close(pipefd[0]); close(pipefd[1]); puts("{}"); return 0; }
    if (pid == 0) {
        close(pipefd[1]);
        if (dup2(pipefd[0], STDIN_FILENO) < 0) _exit(126);
        close(pipefd[0]);
        char *argv[] = {"python3", "-S", (char *)router_script(), NULL};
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
    if (!buf) { puts("{}"); return 0; }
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

    if (len == 0) { puts("{}"); free(buf); return 0; }
    if (!truncated && can_fast_skip(buf)) {
        puts("{}");
        free(buf);
        return 0;
    }
    int rc = delegate_to_python(buf, len);
    free(buf);
    return rc;
}
