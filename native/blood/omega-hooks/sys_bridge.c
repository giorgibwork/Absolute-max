#define _POSIX_C_SOURCE 200809L

#include <arpa/inet.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <sqlite3.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define LEDGER_SCHEMA_VERSION 0x0E770001
#define MAX_DIGEST_ROWS 100

/* Lazy-loaded libsqlite3 symbols so non-SQLite hook hot paths pay 0ms loader overhead */
typedef struct {
    void *handle;
    int (*open_v2)(const char *, sqlite3 **, int, const char *);
    int (*close)(sqlite3 *);
    int (*busy_timeout)(sqlite3 *, int);
    int (*exec)(sqlite3 *, const char *, int (*)(void*,int,char**,char**), void *, char **);
    int (*prepare_v2)(sqlite3 *, const char *, int, sqlite3_stmt **, const char **);
    int (*step)(sqlite3_stmt *);
    int (*finalize)(sqlite3_stmt *);
    int (*column_int)(sqlite3_stmt *, int);
    sqlite3_int64 (*column_int64)(sqlite3_stmt *, int);
    const unsigned char *(*column_text)(sqlite3_stmt *, int);
    int (*column_type)(sqlite3_stmt *, int);
    int (*bind_double)(sqlite3_stmt *, int, double);
    int (*bind_int)(sqlite3_stmt *, int, int);
    int (*bind_null)(sqlite3_stmt *, int);
    int (*bind_text)(sqlite3_stmt *, int, const char *, int, void (*)(void *));
    sqlite3_int64 (*last_insert_rowid)(sqlite3 *);
} SqApi;

static SqApi g_sq;
static int g_sq_loaded = 0;

static int load_sqlite_api(void) {
    if (g_sq_loaded) return g_sq.handle != NULL;
    g_sq_loaded = 1;
    const char *cands[] = {
        "libsqlite3.so",
        "/data/user/0/ai.antigem/files/usr/lib/libsqlite3.so",
        "libsqlite3.so.0",
        NULL
    };
    for (int i = 0; cands[i]; i++) {
        g_sq.handle = dlopen(cands[i], RTLD_LAZY);
        if (g_sq.handle) break;
    }
    if (!g_sq.handle) return 0;
    g_sq.open_v2 = dlsym(g_sq.handle, "sqlite3_open_v2");
    g_sq.close = dlsym(g_sq.handle, "sqlite3_close");
    g_sq.busy_timeout = dlsym(g_sq.handle, "sqlite3_busy_timeout");
    g_sq.exec = dlsym(g_sq.handle, "sqlite3_exec");
    g_sq.prepare_v2 = dlsym(g_sq.handle, "sqlite3_prepare_v2");
    g_sq.step = dlsym(g_sq.handle, "sqlite3_step");
    g_sq.finalize = dlsym(g_sq.handle, "sqlite3_finalize");
    g_sq.column_int = dlsym(g_sq.handle, "sqlite3_column_int");
    g_sq.column_int64 = dlsym(g_sq.handle, "sqlite3_column_int64");
    g_sq.column_text = dlsym(g_sq.handle, "sqlite3_column_text");
    g_sq.column_type = dlsym(g_sq.handle, "sqlite3_column_type");
    g_sq.bind_double = dlsym(g_sq.handle, "sqlite3_bind_double");
    g_sq.bind_int = dlsym(g_sq.handle, "sqlite3_bind_int");
    g_sq.bind_null = dlsym(g_sq.handle, "sqlite3_bind_null");
    g_sq.bind_text = dlsym(g_sq.handle, "sqlite3_bind_text");
    g_sq.last_insert_rowid = dlsym(g_sq.handle, "sqlite3_last_insert_rowid");
    if (!g_sq.open_v2 || !g_sq.close || !g_sq.exec || !g_sq.prepare_v2 || !g_sq.step || !g_sq.finalize) {
        g_sq.handle = NULL;
        return 0;
    }
    return 1;
}

int32_t hook_pid(void) {
    return (int32_t)getpid();
}

int64_t hook_mtime_ns(const char *path) {
    struct stat st;
    if (!path || stat(path, &st) != 0) return -1;
    return (int64_t)st.st_mtim.tv_sec * 1000000000LL + (int64_t)st.st_mtim.tv_nsec;
}

int64_t hook_file_size(const char *path) {
    struct stat st;
    if (!path || stat(path, &st) != 0) return -1;
    return (int64_t)st.st_size;
}

int32_t hook_file_exists(const char *path) {
    struct stat st;
    if (!path || stat(path, &st) != 0) return 0;
    return S_ISREG(st.st_mode) ? 1 : 0;
}

/* Single O_APPEND write syscall returning resulting file size (-1 on error) */
int64_t hook_append_bytes(const char *path, const uint8_t *data, size_t len) {
    if (!path || !path[0]) return -1;
    int fd = open(path, O_CREAT | O_WRONLY | O_APPEND, 0600);
    if (fd < 0) return -1;
    size_t off = 0;
    while (off < len) {
        ssize_t w = write(fd, data + off, len - off);
        if (w <= 0) {
            if (errno == EINTR) continue;
            close(fd);
            return -1;
        }
        off += (size_t)w;
    }
    struct stat st;
    int64_t sz = (fstat(fd, &st) == 0) ? (int64_t)st.st_size : -1;
    close(fd);
    return sz;
}

/* O(1) tail read of last <=out_len bytes of path */
int32_t hook_read_tail(const char *path, uint8_t *out, size_t out_len) {
    if (!path || !out || out_len == 0) return 0;
    int fd = open(path, O_RDONLY);
    if (fd < 0) return 0;
    struct stat st;
    if (fstat(fd, &st) != 0 || st.st_size <= 0) {
        close(fd);
        return 0;
    }
    off_t sz = st.st_size;
    off_t start = (sz > (off_t)out_len) ? (sz - (off_t)out_len) : 0;
    if (start > 0) lseek(fd, start, SEEK_SET);
    size_t want = (size_t)(sz - start);
    size_t got = 0;
    while (got < want) {
        ssize_t r = read(fd, out + got, want - got);
        if (r <= 0) {
            if (r < 0 && errno == EINTR) continue;
            break;
        }
        got += (size_t)r;
    }
    close(fd);
    return (int32_t)got;
}

static uint64_t fnv64_str(const char *s) {
    uint64_t h = 14695981039346656037ULL;
    for (; *s; s++) {
        h ^= (uint8_t)(*s);
        h *= 1099511628211ULL;
    }
    return h;
}

int32_t hook_flock_acquire(const char *lock_path) {
    if (!lock_path || !lock_path[0]) return -1;
    int fd = open(lock_path, O_CREAT | O_RDWR, 0600);
    if (fd >= 0) {
        if (flock(fd, LOCK_EX) == 0) return fd;
        int e = errno;
        close(fd);
        if (e != ENOSYS && e != EOPNOTSUPP && e != EINVAL) return -1;
    }
    const char *tmp = getenv("TMPDIR");
    if (!tmp || !tmp[0]) tmp = getenv("HOME");
    if (!tmp || !tmp[0]) return -1;
    char dir[512];
    snprintf(dir, sizeof(dir), "%s/omega_locks", tmp);
    mkdir(dir, 0700);
    char mirror[640];
    snprintf(mirror, sizeof(mirror), "%s/%016llx.lock", dir, (unsigned long long)fnv64_str(lock_path));
    fd = open(mirror, O_CREAT | O_RDWR, 0600);
    if (fd < 0) return -1;
    if (flock(fd, LOCK_EX) != 0) {
        close(fd);
        return -1;
    }
    return fd;
}

void hook_flock_release(int32_t fd) {
    if (fd < 0) return;
    flock(fd, LOCK_UN);
    close(fd);
}

int32_t hook_tcp_alive(int32_t port, int32_t timeout_ms) {
    int sock = socket(AF_INET, SOCK_STREAM, 0);
    if (sock < 0) return 0;
    int flags = fcntl(sock, F_GETFL, 0);
    fcntl(sock, F_SETFL, flags | O_NONBLOCK);

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);

    int rc = connect(sock, (struct sockaddr *)&addr, sizeof(addr));
    int alive = 0;
    if (rc == 0) {
        alive = 1;
    } else if (errno == EINPROGRESS) {
        struct pollfd pfd;
        pfd.fd = sock;
        pfd.events = POLLOUT;
        if (poll(&pfd, 1, timeout_ms > 0 ? timeout_ms : 60) > 0) {
            int err = 0;
            socklen_t len = sizeof(err);
            if (getsockopt(sock, SOL_SOCKET, SO_ERROR, &err, &len) == 0 && err == 0) {
                alive = 1;
            }
        }
    }
    close(sock);
    return alive;
}

int32_t hook_format_iso_now(uint8_t *out, size_t out_len) {
    if (!out || out_len < 32) return 0;
    time_t now = time(NULL);
    struct tm lt;
    if (!localtime_r(&now, &lt)) return 0;
    char raw[32];
    size_t n = strftime(raw, sizeof(raw), "%Y-%m-%dT%H:%M:%S%z", &lt);
    if (n < 24 || n + 2 >= out_len) return 0;
    memcpy(out, raw, n - 2);
    out[n - 2] = ':';
    out[n - 1] = (uint8_t)raw[n - 2];
    out[n] = (uint8_t)raw[n - 1];
    out[n + 1] = '\0';
    return (int32_t)(n + 1);
}

int32_t hook_exec_python(const char *script_path, const uint8_t *payload, size_t payload_len) {
    if (!script_path || !script_path[0]) return 127;
    int pipefd[2];
    if (pipe(pipefd) != 0) return 126;
    pid_t pid = fork();
    if (pid < 0) {
        close(pipefd[0]);
        close(pipefd[1]);
        return 126;
    }
    if (pid == 0) {
        close(pipefd[1]);
        if (dup2(pipefd[0], STDIN_FILENO) < 0) _exit(126);
        close(pipefd[0]);
        setenv("OMEGA_NATIVE_HOOK_DELEGATED", "1", 1);
        char *argv[] = {"python3", "-S", (char *)script_path, NULL};
        execvp("python3", argv);
        _exit(127);
    }
    close(pipefd[0]);
    size_t off = 0;
    while (off < payload_len) {
        ssize_t w = write(pipefd[1], payload + off, payload_len - off);
        if (w <= 0) {
            if (errno == EINTR) continue;
            break;
        }
        off += (size_t)w;
    }
    close(pipefd[1]);
    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    return 1;
}

int64_t hook_sqlite_count_active_missions(const char *db_path) {
    if (!db_path || access(db_path, R_OK) != 0) return 0;
    if (!load_sqlite_api()) return 0;
    sqlite3 *db = NULL;
    if (g_sq.open_v2(db_path, &db, SQLITE_OPEN_READONLY, NULL) != SQLITE_OK) {
        if (db) g_sq.close(db);
        return 0;
    }
    g_sq.busy_timeout(db, 300);
    sqlite3_stmt *st = NULL;
    int64_t count = 0;
    const char *sql = "SELECT COUNT(*) FROM missions WHERE state IN ('ACTIVE', 'WAITING_APPROVAL', 'BLOCKED')";
    if (g_sq.prepare_v2(db, sql, -1, &st, NULL) == SQLITE_OK) {
        if (g_sq.step(st) == SQLITE_ROW) {
            count = g_sq.column_int64(st, 0);
        }
        g_sq.finalize(st);
    }
    g_sq.close(db);
    return count;
}

static void write_md_cell(FILE *f, const char *text, size_t max_len) {
    if (!text) { fputs("-", f); return; }
    while (*text == ' ' || *text == '\t' || *text == '\r' || *text == '\n') text++;
    size_t len = strlen(text);
    while (len > 0 && (text[len - 1] == ' ' || text[len - 1] == '\t' || text[len - 1] == '\r' || text[len - 1] == '\n')) len--;
    if (len == 0) { fputs("-", f); return; }
    size_t written = 0;
    size_t lim = max_len > 3 ? max_len - 3 : max_len;
    for (size_t i = 0; i < len; i++) {
        if (written >= lim && i < len - 1 && len > max_len) {
            fputs("...", f);
            break;
        }
        unsigned char c = (unsigned char)text[i];
        if (c == '\r') { fputc(' ', f); written++; }
        else if (c == '\n') { fputs(" \xe2\x86\xb5 ", f); written += 3; }
        else if (c == '|') { fputs("\\|", f); written += 2; }
        else { fputc(c, f); written++; }
    }
}

static int ensure_ledger_schema(sqlite3 *db) {
    sqlite3_stmt *st = NULL;
    int uv = 0;
    if (g_sq.prepare_v2(db, "PRAGMA user_version;", -1, &st, NULL) == SQLITE_OK) {
        if (g_sq.step(st) == SQLITE_ROW) uv = g_sq.column_int(st, 0);
        g_sq.finalize(st);
    }
    if (uv == LEDGER_SCHEMA_VERSION) return 1;
    const char *ddl =
        "PRAGMA journal_mode=WAL;"
        "PRAGMA synchronous=NORMAL;"
        "CREATE TABLE IF NOT EXISTS tool_errors ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " ts REAL NOT NULL,"
        " ts_iso TEXT NOT NULL,"
        " conv_id TEXT NOT NULL DEFAULT 'default',"
        " model TEXT NOT NULL DEFAULT '',"
        " source TEXT NOT NULL,"
        " tool TEXT NOT NULL DEFAULT '',"
        " decision TEXT NOT NULL DEFAULT '',"
        " exit_code INTEGER,"
        " error_class TEXT NOT NULL DEFAULT '',"
        " reason TEXT NOT NULL DEFAULT '',"
        " cmd_preview TEXT NOT NULL DEFAULT '',"
        " elapsed_ms REAL NOT NULL DEFAULT 0.0,"
        " is_test INTEGER NOT NULL DEFAULT 0"
        ");"
        "CREATE INDEX IF NOT EXISTS idx_tool_errors_real_ts ON tool_errors(is_test, ts DESC, id DESC);"
        "CREATE INDEX IF NOT EXISTS idx_tool_errors_conv ON tool_errors(conv_id, ts DESC);"
        "CREATE INDEX IF NOT EXISTS idx_tool_errors_source ON tool_errors(source, ts DESC);"
        "PRAGMA user_version = 242679809;";
    return g_sq.exec(db, ddl, NULL, NULL, NULL) == SQLITE_OK ? 1 : 0;
}

static void render_markdown_from_db(sqlite3 *db, const char *db_path, const char *md_path, const char *now_iso) {
    char tmp_path[1024];
    snprintf(tmp_path, sizeof(tmp_path), "%s.%d.tmp", md_path, (int)getpid());
    FILE *f = fopen(tmp_path, "w");
    if (!f) return;

    int64_t real_total = 0, test_total = 0;
    sqlite3_stmt *st = NULL;
    if (g_sq.prepare_v2(db,
        "SELECT SUM(CASE WHEN is_test = 0 THEN 1 ELSE 0 END), SUM(CASE WHEN is_test = 1 THEN 1 ELSE 0 END) FROM tool_errors",
        -1, &st, NULL) == SQLITE_OK) {
        if (g_sq.step(st) == SQLITE_ROW) {
            real_total = g_sq.column_int64(st, 0);
            test_total = g_sq.column_int64(st, 1);
        }
        g_sq.finalize(st);
    }

    int64_t showing = real_total < MAX_DIGEST_ROWS ? real_total : MAX_DIGEST_ROWS;
    fprintf(f, "# TOOL_ERRORS.md \xe2\x80\x94 Unified Error & Tool-Denial Ledger\n\n");
    fprintf(f, "- **Updated:** `%s`\n", now_iso ? now_iso : "");
    fprintf(f, "- **Database:** `%s` (SQLite WAL)\n", db_path);
    fprintf(f, "- **Real Events Stored:** `%lld` (showing latest `%lld`, cap `%d`; `%lld` test event(s) hidden)\n",
            (long long)real_total, (long long)showing, MAX_DIGEST_ROWS, (long long)test_total);

    if (g_sq.prepare_v2(db,
        "SELECT source, COUNT(*) AS cnt FROM tool_errors WHERE is_test = 0 GROUP BY source ORDER BY cnt DESC, source ASC",
        -1, &st, NULL) == SQLITE_OK) {
        int first = 1;
        while (g_sq.step(st) == SQLITE_ROW) {
            const char *src = (const char *)g_sq.column_text(st, 0);
            int64_t cnt = g_sq.column_int64(st, 1);
            if (first) { fputs("- **By Source:** ", f); first = 0; }
            else { fputs(" \xc2\xb7 ", f); }
            fprintf(f, "`%s`: %lld", src ? src : "unknown", (long long)cnt);
        }
        if (!first) fputc('\n', f);
        g_sq.finalize(st);
    }

    fputs("\n| # | Time | Model | Conv | Source | Tool | Decision / Exit | Error Class | Reason | Command / Args |\n", f);
    fputs("|---:|---|---|---|---|---|---|---|---|---|\n", f);

    int row_count = 0;
    if (g_sq.prepare_v2(db,
        "SELECT id, ts_iso, conv_id, model, source, tool, decision, exit_code, error_class, reason, cmd_preview "
        "FROM tool_errors WHERE is_test = 0 ORDER BY ts DESC, id DESC LIMIT 100",
        -1, &st, NULL) == SQLITE_OK) {
        while (g_sq.step(st) == SQLITE_ROW) {
            row_count++;
            int64_t eid = g_sq.column_int64(st, 0);
            const char *ts_iso = (const char *)g_sq.column_text(st, 1);
            const char *conv_id = (const char *)g_sq.column_text(st, 2);
            const char *model = (const char *)g_sq.column_text(st, 3);
            const char *source = (const char *)g_sq.column_text(st, 4);
            const char *tool = (const char *)g_sq.column_text(st, 5);
            const char *decision = (const char *)g_sq.column_text(st, 6);
            int has_ec = g_sq.column_type(st, 7) != SQLITE_NULL;
            int ec = has_ec ? g_sq.column_int(st, 7) : 0;
            const char *err_cls = (const char *)g_sq.column_text(st, 8);
            const char *reason = (const char *)g_sq.column_text(st, 9);
            const char *cmd_prev = (const char *)g_sq.column_text(st, 10);

            char conv_short[16];
            if (conv_id && conv_id[0]) snprintf(conv_short, sizeof(conv_short), "%.12s", conv_id);
            else strcpy(conv_short, "-");

            char dec_exit[64];
            if (has_ec) {
                if (decision && decision[0]) snprintf(dec_exit, sizeof(dec_exit), "%s (exit %d)", decision, ec);
                else snprintf(dec_exit, sizeof(dec_exit), "exit %d", ec);
            } else {
                snprintf(dec_exit, sizeof(dec_exit), "%s", (decision && decision[0]) ? decision : "-");
            }

            fprintf(f, "| %lld | `", (long long)eid);
            write_md_cell(f, ts_iso, 32);
            fputs("` | `", f);
            write_md_cell(f, (model && model[0]) ? model : "-", 32);
            fputs("` | `", f);
            write_md_cell(f, conv_short, 16);
            fputs("` | `", f);
            write_md_cell(f, source, 24);
            fputs("` | `", f);
            write_md_cell(f, (tool && tool[0]) ? tool : "-", 24);
            fputs("` | `", f);
            write_md_cell(f, dec_exit, 24);
            fputs("` | `", f);
            write_md_cell(f, (err_cls && err_cls[0]) ? err_cls : "-", 32);
            fputs("` | ", f);
            write_md_cell(f, reason, 260);
            fputs(" | `", f);
            write_md_cell(f, (cmd_prev && cmd_prev[0]) ? cmd_prev : "-", 160);
            fputs("` |\n", f);
        }
        g_sq.finalize(st);
    }
    if (row_count == 0) {
        fputs("| \xe2\x80\x94 | \xe2\x80\x94 | \xe2\x80\x94 | \xe2\x80\x94 | \xe2\x80\x94 | \xe2\x80\x94 | \xe2\x80\x94 | \xe2\x80\x94 | No real errors recorded. | \xe2\x80\x94 |\n", f);
    }
    fputc('\n', f);
    fclose(f);
    rename(tmp_path, md_path);
}

int64_t hook_sqlite_record_error(
    const char *db_path,
    const char *md_path,
    double ts_sec,
    const char *ts_iso,
    const char *conv_id,
    const char *model,
    const char *source,
    const char *tool,
    const char *decision,
    int32_t has_exit_code,
    int32_t exit_code,
    const char *error_class,
    const char *reason,
    const char *cmd_preview,
    double elapsed_ms,
    int32_t is_test,
    int32_t do_render
) {
    if (!db_path || !db_path[0]) return 0;
    if (!load_sqlite_api()) return 0;
    sqlite3 *db = NULL;
    if (g_sq.open_v2(db_path, &db, SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE, NULL) != SQLITE_OK) {
        if (db) g_sq.close(db);
        return 0;
    }
    g_sq.busy_timeout(db, 5000);
    g_sq.exec(db, "PRAGMA temp_store=MEMORY; PRAGMA mmap_size=33554432;", NULL, NULL, NULL);
    if (!ensure_ledger_schema(db)) {
        g_sq.close(db);
        return 0;
    }

    sqlite3_stmt *st = NULL;
    const char *sql =
        "INSERT INTO tool_errors "
        "(ts, ts_iso, conv_id, model, source, tool, decision, exit_code, error_class, reason, cmd_preview, elapsed_ms, is_test) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)";
    int64_t row_id = 0;
    if (g_sq.prepare_v2(db, sql, -1, &st, NULL) == SQLITE_OK) {
        g_sq.bind_double(st, 1, ts_sec);
        g_sq.bind_text(st, 2, ts_iso ? ts_iso : "", -1, SQLITE_TRANSIENT);
        g_sq.bind_text(st, 3, conv_id ? conv_id : "default", -1, SQLITE_TRANSIENT);
        g_sq.bind_text(st, 4, model ? model : "", -1, SQLITE_TRANSIENT);
        g_sq.bind_text(st, 5, source ? source : "unknown", -1, SQLITE_TRANSIENT);
        g_sq.bind_text(st, 6, tool ? tool : "", -1, SQLITE_TRANSIENT);
        g_sq.bind_text(st, 7, decision ? decision : "", -1, SQLITE_TRANSIENT);
        if (has_exit_code) g_sq.bind_int(st, 8, exit_code);
        else g_sq.bind_null(st, 8);
        g_sq.bind_text(st, 9, error_class ? error_class : "", -1, SQLITE_TRANSIENT);
        g_sq.bind_text(st, 10, reason ? reason : "", -1, SQLITE_TRANSIENT);
        g_sq.bind_text(st, 11, cmd_preview ? cmd_preview : "", -1, SQLITE_TRANSIENT);
        g_sq.bind_double(st, 12, elapsed_ms);
        g_sq.bind_int(st, 13, is_test ? 1 : 0);
        if (g_sq.step(st) == SQLITE_DONE) {
            row_id = g_sq.last_insert_rowid(db);
        }
        g_sq.finalize(st);
    }

    if (do_render && md_path && md_path[0]) {
        int md_exists = access(md_path, F_OK) == 0;
        if (!is_test || !md_exists) {
            render_markdown_from_db(db, db_path, md_path, ts_iso);
        }
    }
    g_sq.close(db);
    return row_id;
}
