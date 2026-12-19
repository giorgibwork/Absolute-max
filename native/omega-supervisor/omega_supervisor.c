#define _POSIX_C_SOURCE 200809L
#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

typedef struct {
    const char *name;
    int port;
    const char *start_cmd;
    int fail_count;
    time_t next_try;
} Service;

static volatile sig_atomic_t g_stop = 0;
static void on_sig(int s) { (void)s; g_stop = 1; }

static int tcp_probe(int port, int timeout_ms) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return 0;
    struct timeval tv = { timeout_ms / 1000, (timeout_ms % 1000) * 1000 };
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int rc = connect(fd, (struct sockaddr *)&addr, sizeof(addr));
    close(fd);
    return rc == 0;
}

static void spawn_detached(const char *cmd) {
    pid_t pid = fork();
    if (pid == 0) {
        setsid();
        execl("/data/user/0/ai.antigem/files/usr/bin/sh", "sh", "-c", cmd, (char *)NULL);
        _exit(127);
    }
}

int main(int argc, char **argv) {
    int once = 1, json_only = 0;
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--daemon") == 0 || strcmp(argv[i], "serve") == 0) once = 0;
        else if (strcmp(argv[i], "--once") == 0) once = 1;
        else if (strcmp(argv[i], "--status") == 0) { once = 1; json_only = 1; }
    }
    signal(SIGTERM, on_sig);
    signal(SIGINT, on_sig);

    Service svcs[] = {
        {"omega-llm", 8080, "omega-llm start >/dev/null 2>&1", 0, 0},
        {"searxng",   8888, "searxng-start >/dev/null 2>&1", 0, 0},
        {"1mcp",      3050, "command -v 1mcp >/dev/null && [ -f \"$HOME/.config/1mcp/mcp.json\" ] && nohup 1mcp serve --config \"$HOME/.config/1mcp/mcp.json\" --config-dir \"$HOME/.config/1mcp\" --host 127.0.0.1 --port 3050 --enable-lazy-loading >> \"$HOME/.antigem/logs/1mcp.log\" 2>&1 </dev/null &", 0, 0},
        {"omega-ui",  4444, "nohup omega ui --port 4444 >> \"$HOME/.antigem/state/harness_ui.log\" 2>&1 </dev/null & echo $! > \"$HOME/.antigem/state/harness_ui.pid\"", 0, 0},
    };
    const int n = (int)(sizeof(svcs) / sizeof(svcs[0]));

    do {
        time_t now = time(NULL);
        if (json_only) {
            printf("{\"ok\":true,\"services\":{");
            for (int i = 0; i < n; i++) {
                int up = tcp_probe(svcs[i].port, 400);
                printf("%s\"%s\":{\"port\":%d,\"up\":%s}", i ? "," : "", svcs[i].name, svcs[i].port, up ? "true" : "false");
            }
            printf("}}\n");
            fflush(stdout);
            break;
        }
        for (int i = 0; i < n; i++) {
            int up = tcp_probe(svcs[i].port, 400);
            if (up) {
                if (svcs[i].fail_count > 0) {
                    fprintf(stderr, "[supervisor] %s:%d RECOVERED\n", svcs[i].name, svcs[i].port);
                }
                svcs[i].fail_count = 0;
                svcs[i].next_try = 0;
                if (once) printf("[OK] %s (:%d)\n", svcs[i].name, svcs[i].port);
            } else {
                if (once) {
                    printf("[DOWN] %s (:%d)\n", svcs[i].name, svcs[i].port);
                } else if (now >= svcs[i].next_try) {
                    int backoff = 5 << (svcs[i].fail_count < 4 ? svcs[i].fail_count : 4);
                    fprintf(stderr, "[supervisor] %s:%d DOWN -> restarting (backoff=%ds)\n", svcs[i].name, svcs[i].port, backoff);
                    spawn_detached(svcs[i].start_cmd);
                    svcs[i].fail_count++;
                    svcs[i].next_try = now + backoff;
                }
            }
        }
        if (once) break;
        for (int s = 0; s < 15 && !g_stop; s++) sleep(1);
    } while (!g_stop);
    return 0;
}
