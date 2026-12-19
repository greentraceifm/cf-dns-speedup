/* Disconnected fixture only. stdin carries the ephemeral SOCKS password and
 * one decision byte. stdout carries the local port, then the HTTP response. */
#include "../lib/cfip-prereq-v2.h"
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

static int decision(int source, void *ctx)
{
    (void)ctx;
    if (printf("%d\n", source) < 0 || fflush(stdout)) return 0;
    return getchar() == '1';
}

#define SET(option, value) do { if (curl_easy_setopt(c, option, value)) return 2; } while (0)

int main(int argc, char **argv)
{
    if (argc != 4 || !getuid()) return 2;
    alarm(45);
    int listener = atoi(argv[1]), target = atoi(argv[2]);
    char secret[35], url[96], proxy[64];
    if ((listener != 29080 && listener != 21070) || target < 1 || target > 65535 ||
        !fgets(secret, sizeof(secret), stdin)) return 2;
    secret[strcspn(secret, "\n")] = 0;
    if (strlen(secret) != (listener == 29080 ? 32U : 0U)) return 2;
    snprintf(url, sizeof(url), "https://object.route.test:%d/20MiB", target);
    snprintf(proxy, sizeof(proxy), "socks5h://127.0.0.1:%d", listener);
    struct cfip_gate gate = {listener, 0, decision, NULL};
    CURL *c = curl_easy_init();
    if (!c) return 2;
    struct curl_slist *fields = curl_slist_append(NULL, "Host: object.route.test");
    if (!fields) return 2;
    fields = curl_slist_append(fields, "Accept-Encoding: identity");
    if (!fields) return 2;
    SET(CURLOPT_URL, url);
    SET(CURLOPT_PROXY, proxy);
    SET(CURLOPT_NOPROXY, "");
    if (secret[0]) {
        SET(CURLOPT_PROXYUSERNAME, "lab");
        SET(CURLOPT_PROXYPASSWORD, secret);
    }
    SET(CURLOPT_CAINFO, argv[3]);
    SET(CURLOPT_HTTPHEADER, fields);
    SET(CURLOPT_HTTP_VERSION, (long)CURL_HTTP_VERSION_1_1);
    SET(CURLOPT_MAX_RECV_SPEED_LARGE, (curl_off_t)(12 * 1024 * 1024));
    SET(CURLOPT_MAXFILESIZE_LARGE, (curl_off_t)(20 * 1024 * 1024));
    SET(CURLOPT_HEADER, 1L);
    SET(CURLOPT_TIMEOUT, 40L);
    SET(CURLOPT_CONNECTTIMEOUT, 8L);
    SET(CURLOPT_FRESH_CONNECT, 1L);
    SET(CURLOPT_FORBID_REUSE, 1L);
    SET(CURLOPT_PREREQFUNCTION, cfip_prereq);
    SET(CURLOPT_PREREQDATA, &gate);
    if (setvbuf(stdout, NULL, _IONBF, 0)) return 2;
    CURLcode result = curl_easy_perform(c);
    curl_easy_cleanup(c);
    curl_slist_free_all(fields);
    curl_global_cleanup();
    return gate.called ? (int)result : 2;
}
