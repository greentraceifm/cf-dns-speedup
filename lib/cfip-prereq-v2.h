#ifndef CFIP_PREREQ_V2_H
#define CFIP_PREREQ_V2_H
#include <curl/curl.h>
#include <string.h>

struct cfip_gate {
    int listener;
    int called;
    int (*verify_session)(int local_port, void *ctx);
    void *ctx;
};

/* The proxy IP is only the first hop. Require a separate session verdict. */
static int cfip_prereq(void *opaque, char *remote, char *local, int port, int source)
{
    struct cfip_gate *g = opaque;
    if (!g || g->called || !remote || !local || !g->verify_session) return CURL_PREREQFUNC_ABORT;
    g->called = 1;
    if (strcmp(remote, "127.0.0.1") || strcmp(local, "127.0.0.1") ||
        port != g->listener || source < 1 || source > 65535 ||
        g->verify_session(source, g->ctx) != 1) return CURL_PREREQFUNC_ABORT;
    return CURL_PREREQFUNC_OK;
}
#endif
