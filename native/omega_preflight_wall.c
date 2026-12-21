/* omega_preflight_wall — native fast path for `omega preflight` (no args).
 *
 * Python preflight (omega_core/power_tools.py) writes a stat-signature file
 *   ~/.antigem/state/preflight_cache.<repohash>.json.sigs
 * with lines: <mtime_ns>\t<size>\t<abs_path>
 * covering every omega_core .py file, ruff config files, the ruff binary, and
 * the resolved sys.executable — but ONLY after a full check passed
 * (ok=true, full-tree run).
 *
 * This binary: resolves its repo root via readlink("/proc/self/exe") (falling
 * back to realpath(argv[0]), then cwd), so PATH/symlink invocation works.
 * It scans the state dir for a .sigs candidate whose paths live under this
 * repo, re-stats EVERY line, and only if all match prints the cached-ok
 * verdict JSON and exits 0. Any mismatch / missing sigs / any CLI argument
 * falls back cleanly to the real Python preflight: first <repo>/.venv/bin/
 * python, then python3 from PATH. Exit 127 happens only if no python can be
 * exec'd at all.
 */
#define _POSIX_C_SOURCE 200809L
#include <dirent.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static struct timespec g_t0;

static double elapsed_ms(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (double)(now.tv_sec - g_t0.tv_sec) * 1000.0 +
           (double)(now.tv_nsec - g_t0.tv_nsec) / 1e6;
}

static long long stat_mtime_ns(const struct stat *st) {
    return (long long)st->st_mtim.tv_sec * 1000000000LL + (long long)st->st_mtim.tv_nsec;
}

static int is_repo_root(const char *dir) {
    char p[PATH_MAX];
    snprintf(p, sizeof(p), "%s/omega_core", dir);
    struct stat st;
    return stat(p, &st) == 0 && S_ISDIR(st.st_mode);
}

/* Exec the real python preflight; never returns on success.
 * Strategy 1: <repo>/.venv/bin/python. Strategy 2: python3 on PATH
 * (works when cwd is a repo root). Only if both fail do we exit 127. */
static void fallback_python(const char *repo, int argc, char **argv) {
    char **nargv = calloc((size_t)argc + 4, sizeof(char *));
    if (!nargv) _exit(127);
    if (repo) {
        char py[PATH_MAX];
        snprintf(py, sizeof(py), "%s/.venv/bin/python", repo);
        if (access(py, X_OK) == 0) {
            /* python -m omega_core.cli needs cwd == repo root for imports. */
            if (chdir(repo) != 0) { /* fall through: exec may still resolve */ }
            int i = 0;
            nargv[i++] = py;
            nargv[i++] = "-m";
            nargv[i++] = "omega_core.cli";
            nargv[i++] = "preflight";
            for (int a = 1; a < argc; a++) nargv[i++] = argv[a];
            nargv[i] = NULL;
            execv(py, nargv);
        }
    }
    {
        int i = 0;
        nargv[i++] = "python3";
        nargv[i++] = "-m";
        nargv[i++] = "omega_core.cli";
        nargv[i++] = "preflight";
        for (int a = 1; a < argc; a++) nargv[i++] = argv[a];
        nargv[i] = NULL;
        execvp("python3", nargv);
    }
    fprintf(stderr, "omega_preflight_wall: no python fallback available\n");
    _exit(127);
}

/* exe = <repo>/native/<bin> (or <repo>/<bin>): derive candidate repo root and
 * validate it by the presence of omega_core/. */
static int repo_from_exe_path(const char *exe, char *repo, size_t sz) {
    char tmp[PATH_MAX];
    snprintf(tmp, sizeof(tmp), "%s", exe);
    char *slash = strrchr(tmp, '/');
    if (!slash) return -1;
    *slash = '\0'; /* tmp = dirname(exe) */
    const char *base = strrchr(tmp, '/');
    base = base ? base + 1 : tmp;
    if (strcmp(base, "native") == 0) {
        slash = strrchr(tmp, '/');
        if (!slash) return -1;
        *slash = '\0'; /* tmp = repo root */
    }
    if (strlen(tmp) >= sz) return -1;
    snprintf(repo, sz, "%s", tmp);
    return is_repo_root(repo) ? 0 : -1;
}

static int resolve_repo(const char *argv0, char *repo, size_t sz) {
    char exe[PATH_MAX];
    ssize_t n = readlink("/proc/self/exe", exe, sizeof(exe) - 1);
    if (n > 0) {
        exe[n] = '\0';
        if (repo_from_exe_path(exe, repo, sz) == 0) return 0;
    }
    if (argv0 && strchr(argv0, '/')) {
        char *rp = realpath(argv0, exe);
        if (rp && repo_from_exe_path(exe, repo, sz) == 0) return 0;
    }
    char cwd[PATH_MAX];
    if (getcwd(cwd, sizeof(cwd)) && is_repo_root(cwd)) {
        snprintf(repo, sz, "%s", cwd);
        return 0;
    }
    return -1;
}

/* Verify one .sigs candidate against this repo. Returns .py count under repo
 * on full match, or -1 on any mismatch / too few lines. */
static int verify_sigs(const char *path, const char *repo) {
    FILE *f = fopen(path, "r");
    if (!f) return -1;
    char *line = NULL;
    size_t cap = 0;
    ssize_t len;
    int total = 0, repo_py = 0;
    size_t repo_len = strlen(repo);
    while ((len = getline(&line, &cap, f)) >= 0) {
        while (len > 0 && (line[len - 1] == '\n' || line[len - 1] == '\r')) line[--len] = '\0';
        if (len == 0) continue;
        char *t1 = strchr(line, '\t');
        if (!t1) { free(line); fclose(f); return -1; }
        char *t2 = strchr(t1 + 1, '\t');
        if (!t2) { free(line); fclose(f); return -1; }
        *t1 = '\0';
        *t2 = '\0';
        long long want_ns = strtoll(line, NULL, 10);
        long long want_sz = strtoll(t1 + 1, NULL, 10);
        const char *p = t2 + 1;
        struct stat st;
        if (stat(p, &st) != 0) { free(line); fclose(f); return -1; }
        if (stat_mtime_ns(&st) != want_ns || (long long)st.st_size != want_sz) {
            free(line); fclose(f); return -1;
        }
        total++;
        if (strncmp(p, repo, repo_len) == 0 && p[repo_len] == '/') {
            size_t pl = strlen(p);
            if (pl > 3 && strcmp(p + pl - 3, ".py") == 0) repo_py++;
        }
    }
    free(line);
    fclose(f);
    if (total < 50 || repo_py < 50) return -1;
    return repo_py;
}

int main(int argc, char **argv) {
    clock_gettime(CLOCK_MONOTONIC, &g_t0);

    char repo[PATH_MAX];
    int have_repo = resolve_repo(argv[0], repo, sizeof(repo)) == 0;
    const char *repo_ptr = have_repo ? repo : NULL;

    if (argc > 1) fallback_python(repo_ptr, argc, argv);
    if (!have_repo) fallback_python(NULL, argc, argv);

    const char *home = getenv("HOME");
    if (!home) fallback_python(repo_ptr, argc, argv);
    char statedir[PATH_MAX];
    snprintf(statedir, sizeof(statedir), "%.3800s/.antigem/state", home);
    DIR *d = opendir(statedir);
    if (!d) fallback_python(repo_ptr, argc, argv);

    int files_checked = -1;
    struct dirent *de;
    while ((de = readdir(d)) != NULL) {
        const char *name = de->d_name;
        size_t nl = strlen(name);
        if (strncmp(name, "preflight_cache.", 16) != 0) continue;
        if (nl < 5 || strcmp(name + nl - 5, ".sigs") != 0) continue;
        char cand[PATH_MAX];
        snprintf(cand, sizeof(cand), "%.3800s/%.255s", statedir, name);
        int n = verify_sigs(cand, repo);
        if (n >= 50) { files_checked = n; break; }
    }
    closedir(d);

    if (files_checked < 0) fallback_python(repo_ptr, argc, argv);

    printf("{\n  \"ok\": true,\n  \"ms\": %.1f,\n  \"files_checked\": %d,\n"
           "  \"compile_errors\": [],\n  \"ruff_runtime_errors\": [],\n"
           "  \"argparse_ok\": true,\n  \"argparse_err\": \"\"\n}\n",
           elapsed_ms(), files_checked);
    return 0;
}
