/* Offline contract test. Never contacts an external destination. */
#include "../lib/cfip-prereq-v2.h"
#include <arpa/inet.h>
#include <assert.h>
#include <stdio.h>
#include <unistd.h>

static int unknown(int source, void *ctx)
{
    *(int *)ctx = source;
    return 0;
}

int main(void)
{
    int sock = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in addr = {.sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    socklen_t len = sizeof(addr);
    assert(sock >= 0 && !bind(sock, (void *)&addr, len) && !listen(sock, 1));
    assert(!getsockname(sock, (void *)&addr, &len));
    int observed = 0;
    struct cfip_gate gate = {ntohs(addr.sin_port), 0, unknown, &observed};
    char url[64];
    snprintf(url, sizeof(url), "http://127.0.0.1:%d/", gate.listener);
    CURL *c = curl_easy_init();
    assert(c && !curl_easy_setopt(c, CURLOPT_URL, url));
    assert(!curl_easy_setopt(c, CURLOPT_PROXY, ""));
    assert(!curl_easy_setopt(c, CURLOPT_TIMEOUT, 3L));
    assert(!curl_easy_setopt(c, CURLOPT_PREREQFUNCTION, cfip_prereq));
    assert(!curl_easy_setopt(c, CURLOPT_PREREQDATA, &gate));
    assert(curl_easy_perform(c) == CURLE_ABORTED_BY_CALLBACK && gate.called && observed > 0);
    curl_easy_cleanup(c);
    int client = accept(sock, (void *)&addr, &len);
    assert(client >= 0 && observed == ntohs(addr.sin_port));
    char first;
    assert(read(client, &first, 1) == 0);
    close(client);
    close(sock);
    curl_global_cleanup();
    puts("CFIP_PREREQ=PASS unknown_session_http_bytes=0");
    return 0;
}
