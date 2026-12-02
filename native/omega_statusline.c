/*
 * omega_statusline.c — Native ARM64 C StatusLine for Antigravity CLI (OMEGA APEX v9.5)
 * Target latency: <2ms (30x faster than Python). Zero external dependencies.
 * Reads Antigravity CLI JSON state from stdin + /proc/meminfo and prints compact ANSI bar.
 */
#define _POSIX_C_SOURCE 200809L
#include <ctype.h>
#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define MAX_STDIN_BYTES (64 * 1024)

static const char *skip_ws(const char *p) {
    while (*p && (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n')) p++;
    return p;
}

/* Locate `"key" :` inside a JSON slice [start, end), skipping quoted string values cleanly. */
static const char *find_json_key(const char *start, const char *end, const char *key) {
    size_t klen = strlen(key);
    const char *p = start;
    while (p < end) {
        if (*p == '"') {
            const char *s = p + 1;
            const char *q = s;
            while (q < end && *q != '"') {
                if (*q == '\\' && q + 1 < end) q++;
                q++;
            }
            if (q >= end) return NULL;
            size_t tok_len = (size_t)(q - s);
            const char *after = skip_ws(q + 1);
            if (after < end && *after == ':') {
                if (tok_len == klen && memcmp(s, key, klen) == 0) {
                    return skip_ws(after + 1);
                }
            }
            p = q + 1;
        } else {
            p++;
        }
    }
    return NULL;
}

/* Extract JSON string value at val (pointing to '"') into out[out_sz]. */
static bool extract_json_str(const char *val, const char *end, char *out, size_t out_sz) {
    if (!val || val >= end || *val != '"' || out_sz == 0) return false;
    val++;
    size_t n = 0;
    while (val < end && *val != '"') {
        if (*val == '\\' && val + 1 < end) {
            val++;
        }
        if (n + 1 < out_sz) out[n++] = *val;
        val++;
    }
    out[n] = '\0';
    return n > 0;
}

/* Extract JSON number at val into *out. Rejects non-finite (1e400 -> inf) and
 * trailing garbage (`12xyz`), so every downstream int cast is safe. */
static bool extract_json_num(const char *val, const char *end, double *out) {
    if (!val || val >= end) return false;
    if (*val != '-' && !isdigit((unsigned char)*val)) return false;
    char *ep = NULL;
    double v = strtod(val, &ep);
    if (ep == val || ep > end || !isfinite(v)) return false;
    if (*ep && !strchr(",}] \t\r\n", *ep)) return false;
    *out = v;
    return true;
}

/* Find matching closing brace/bracket for object/array starting at p. */
static const char *find_block_end(const char *p, const char *end) {
    if (!p || p >= end || (*p != '{' && *p != '[')) return NULL;
    char open = *p;
    char close = (open == '{') ? '}' : ']';
    int depth = 0;
    bool in_str = false;
    while (p < end) {
        if (in_str) {
            if (*p == '\\' && p + 1 < end) {
                p += 2;
                continue;
            }
            if (*p == '"') in_str = false;
        } else {
            if (*p == '"') in_str = true;
            else if (*p == open) depth++;
            else if (*p == close) {
                depth--;
                if (depth == 0) return p + 1;
            }
        }
        p++;
    }
    return end;
}

static bool contains_ci(const char *hay, const char *needle) {
    size_t nlen = strlen(needle);
    if (nlen == 0) return true;
    for (const char *p = hay; *p; p++) {
        size_t i = 0;
        while (i < nlen && p[i] && tolower((unsigned char)p[i]) == tolower((unsigned char)needle[i])) {
            i++;
        }
        if (i == nlen) return true;
    }
    return false;
}

static long read_ram_avail_mb(void) {
    FILE *f = fopen("/proc/meminfo", "r");
    if (!f) return 0;
    char line[160];
    long mb = 0;
    while (fgets(line, sizeof(line), f)) {
        if (strncmp(line, "MemAvailable:", 13) == 0) {
            const char *p = line + 13;
            while (*p && !isdigit((unsigned char)*p)) p++;
            long kb = strtol(p, NULL, 10);
            mb = kb / 1024;
            break;
        }
    }
    fclose(f);
    return mb;
}

int main(void) {
    char *buf = (char *)malloc(MAX_STDIN_BYTES + 1);
    if (!buf) {
        puts("\x1b[36mOMEGA v10\x1b[0m");
        return 0;
    }
    size_t total = 0;
    while (total < MAX_STDIN_BYTES) {
        size_t n = fread(buf + total, 1, MAX_STDIN_BYTES - total, stdin);
        if (n == 0) {
            if (ferror(stdin)) total = 0;  /* read error: parse nothing, use safe defaults */
            break;
        }
        total += n;
    }
    buf[total] = '\0';
    const char *end = buf + total;

    char model[128] = "Gemini 4 Neon";
    char effort[32] = "";
    const char *m_val = find_json_key(buf, end, "model");
    if (m_val && *m_val == '{') {
        const char *m_end = find_block_end(m_val, end);
        const char *dn = find_json_key(m_val, m_end, "display_name");
        if (!extract_json_str(dn, m_end, model, sizeof(model))) {
            const char *id = find_json_key(m_val, m_end, "id");
            extract_json_str(id, m_end, model, sizeof(model));
        }
        const char *ef = find_json_key(m_val, m_end, "effort");
        extract_json_str(ef, m_end, effort, sizeof(effort));
    }

    char model_disp[168];
    if (effort[0] && !contains_ci(model, effort)) {
        snprintf(model_disp, sizeof(model_disp), "%s (%s)", model, effort);
    } else {
        snprintf(model_disp, sizeof(model_disp), "%s", model);
    }

    double used_pct = 0.0;
    double cw_size = 0.0;
    double inp = 0.0;
    double cached = 0.0;
    const char *cw = find_json_key(buf, end, "context_window");
    if (cw && *cw == '{') {
        const char *cw_end = find_block_end(cw, end);
        if (!extract_json_num(find_json_key(cw, cw_end, "used_percentage"), cw_end, &used_pct)
            || !isfinite(used_pct) || used_pct < 0.0) used_pct = 0.0;
        if (!extract_json_num(find_json_key(cw, cw_end, "context_window_size"), cw_end, &cw_size)
            || !isfinite(cw_size) || cw_size <= 0.0) cw_size = 0.0;
        const char *cu = find_json_key(cw, cw_end, "current_usage");
        if (cu && *cu == '{') {
            const char *cu_end = find_block_end(cu, cw_end);
            extract_json_num(find_json_key(cu, cu_end, "input_tokens"), cu_end, &inp);
            if (!extract_json_num(find_json_key(cu, cu_end, "cache_read_tokens"), cu_end, &cached)) {
                extract_json_num(find_json_key(cu, cu_end, "cache_read_input_tokens"), cu_end, &cached);
            }
        }
    }

    /* Handle both Antigravity CLI delta input_tokens (cached > inp) and inclusive formats accurately (0-100%) */
    int cache_pct = 0;
    if (isfinite(inp) && isfinite(cached) && inp >= 0.0 && cached > 0.0) {
        double denom = (cached > inp) ? (inp + cached) : inp;
        if (isfinite(denom) && denom > 0.0) {
            double raw = (cached / denom) * 100.0;
            if (raw > 100.0) raw = 100.0;
            if (raw < 0.0) raw = 0.0;
            cache_pct = (int)(raw + 0.5);
        }
    }

    /* Quota remaining_fraction / remaining_percentage */
    char quota_str[64] = "";
    const char *qv = find_json_key(buf, end, "quota");
    if (qv && *qv == '{') {
        const char *q_end = find_block_end(qv, end);
        double pct_direct = -1.0;
        if (extract_json_num(find_json_key(qv, q_end, "remaining_percentage"), q_end, &pct_direct)
            && isfinite(pct_direct) && pct_direct >= 0.0 && pct_direct <= 100.0) {
            snprintf(quota_str, sizeof(quota_str), "%d%%", (int)(pct_direct + 0.5));
        } else {
            const char *scan = qv;
            int found = 0;
            size_t pos = 0;
            while (found < 2 && scan < q_end) {
                const char *rf = find_json_key(scan, q_end, "remaining_fraction");
                if (!rf) break;
                double frac = 0.0;
                if (extract_json_num(rf, q_end, &frac) && isfinite(frac) && frac >= 0.0 && frac <= 1.0) {
                    int pct = (int)(frac * 100.0 + 0.5);
                    int w = snprintf(quota_str + pos, sizeof(quota_str) - pos, "%s%d%%", found ? "/" : "", pct);
                    if (w < 0 || (size_t)w >= sizeof(quota_str) - pos) break;
                    pos += (size_t)w;
                    found++;
                }
                scan = rf + 1;
            }
        }
    }

    /* Running subagents & background tasks */
    int running_subs = 0;
    const char *sv = find_json_key(buf, end, "subagents");
    if (sv && *sv == '[') {
        const char *s_end = find_block_end(sv, end);
        const char *scan = sv;
        while (scan < s_end) {
            const char *st = find_json_key(scan, s_end, "status");
            if (!st) break;
            char stv[32] = "";
            if (extract_json_str(st, s_end, stv, sizeof(stv)) && strcmp(stv, "running") == 0) {
                running_subs++;
            }
            scan = st + 1;
        }
    }
    double tasks_d = 0.0;
    extract_json_num(find_json_key(buf, end, "task_count"), end, &tasks_d);
    if (!isfinite(tasks_d) || tasks_d < 0.0) tasks_d = 0.0;
    if (tasks_d > 2147483647.0) tasks_d = 2147483647.0;
    int tasks = (int)tasks_d;
    long ram_mb = read_ram_avail_mb();

    char cw_cap[24] = "";
    if (cw_size >= 999500.0) {
        snprintf(cw_cap, sizeof(cw_cap), "/%.1fM", cw_size / 1000000.0);
    } else if (cw_size >= 1000.0) {
        snprintf(cw_cap, sizeof(cw_cap), "/%dk", (int)(cw_size / 1000.0 + 0.5));
    }
    const char *ac_env = getenv("AGY_CLI_AUTO_COMPACT_OVERRIDE");
    char ac_badge[32] = "";
    if (ac_env && ac_env[0]) {
        snprintf(ac_badge, sizeof(ac_badge), "[%.12s]", ac_env);
    }
    printf("\x1b[36mOMEGA v10\x1b[0m | \x1b[32m%s\x1b[0m | ctx:\x1b[33m%.1f%%%s%s\x1b[0m", model_disp, used_pct, cw_cap, ac_badge);
    if (cache_pct > 0) {
        const char *c_col = (cache_pct >= 97) ? "\x1b[32m" : "\x1b[35m";
        printf(" | cache:%s%d%%\x1b[0m", c_col, cache_pct);
    }
    if (quota_str[0]) {
        printf(" | quota:%s", quota_str);
    }
    if (running_subs > 0 || tasks > 0) {
        printf(" | bg:%da/%dt", running_subs, tasks);
    }
    if (ram_mb > 0) {
        printf(" | ram:%ldM", ram_mb);
    }
    const char *home_dir = getenv("HOME");
    if (home_dir && home_dir[0]) {
        char bk_path[512];
        snprintf(bk_path, sizeof(bk_path), "%s/.antigem/state/backup_fail.json", home_dir);
        if (access(bk_path, F_OK) == 0) {
            printf(" | \x1b[31m!bk\x1b[0m");
        }
    }
    putchar('\n');

    free(buf);
    return 0;
}
