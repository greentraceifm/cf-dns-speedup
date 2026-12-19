/* One established TCP tuple supplied by the local session observer.
 * No table dump. The caller verifies process ownership and session binding. */
#include <arpa/inet.h>
#include <errno.h>
#include <inttypes.h>
#include <linux/inet_diag.h>
#include <linux/netlink.h>
#include <linux/rtnetlink.h>
#include <linux/sock_diag.h>
#include <linux/tcp.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/time.h>
#include <unistd.h>

static int port(const char *s, __be16 *dest)
{
    char *end;
    unsigned long v = strtoul(s, &end, 10);
    if (*end || !v || v > 65535) return 0;
    *dest = htons((uint16_t)v);
    return 1;
}

int main(int argc, char **argv)
{
    struct {
        struct nlmsghdr header;
        struct inet_diag_req_v2 query;
    } req = {
        .header = {.nlmsg_len = sizeof(req), .nlmsg_type = SOCK_DIAG_BY_FAMILY,
                   .nlmsg_flags = NLM_F_REQUEST, .nlmsg_seq = 1},
        .query = {.sdiag_family = AF_INET, .sdiag_protocol = IPPROTO_TCP,
                  .idiag_states = 1U << 1, .idiag_ext = 1U << (INET_DIAG_INFO - 1),
                  .id.idiag_cookie = {INET_DIAG_NOCOOKIE, INET_DIAG_NOCOOKIE}}
    };
    struct inet_diag_sockid *id = &req.query.id;
    if ((argc != 5 && argc != 6) || inet_pton(AF_INET, argv[1], id->idiag_src) != 1 ||
        inet_pton(AF_INET, argv[3], id->idiag_dst) != 1 ||
        !port(argv[2], &id->idiag_sport) || !port(argv[4], &id->idiag_dport)) return 2;
    uint32_t expected = 0, mark = 0;
    if (argc == 6) {
        char *end;
        errno = 0;
        unsigned long v = strtoul(argv[5], &end, 10);
        if (errno || *end || !v || v > UINT32_MAX || argv[5][0] < '1' || argv[5][0] > '9') return 2;
        expected = (uint32_t)v;
    }
    struct sockaddr_nl kernel = {.nl_family = AF_NETLINK};
    struct timeval timeout = {.tv_sec = 1};
    int fd = socket(AF_NETLINK, SOCK_RAW | SOCK_CLOEXEC, NETLINK_SOCK_DIAG);
    if (fd < 0 || setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) ||
        sendto(fd, &req, sizeof(req), 0, (void *)&kernel, sizeof(kernel)) != sizeof(req)) return 3;
    union { struct nlmsghdr hdr; unsigned char data[8192]; } reply;
    struct sockaddr_nl source = {0};
    socklen_t len = sizeof(source);
    ssize_t n = recvfrom(fd, reply.data, sizeof(reply.data), MSG_TRUNC, (void *)&source, &len);
    close(fd);
    struct nlmsghdr *h = &reply.hdr;
    if (n < (ssize_t)NLMSG_LENGTH(sizeof(struct inet_diag_msg)) ||
        n > (ssize_t)sizeof(reply.data) || len != sizeof(source) || source.nl_pid != 0 ||
        h->nlmsg_len != n || h->nlmsg_seq != 1 || h->nlmsg_type != SOCK_DIAG_BY_FAMILY ||
        (h->nlmsg_flags & NLM_F_MULTI)) return 4;
    struct inet_diag_msg *m = NLMSG_DATA(h);
    if (m->idiag_family != AF_INET || m->idiag_state != 1 || !m->idiag_inode ||
        memcmp(id, &m->id, offsetof(struct inet_diag_sockid, idiag_if))) return 5;
    uint64_t cookie = m->id.idiag_cookie[0] | ((uint64_t)m->id.idiag_cookie[1] << 32);
    int left = NLMSG_PAYLOAD(h, sizeof(*m));
    struct tcp_info info = {0};
    int found = 0, marked = 0;
    for (struct rtattr *a = (void *)(m + 1); RTA_OK(a, left); a = RTA_NEXT(a, left)) {
        if (a->rta_type == INET_DIAG_MARK) {
            if (marked++ || RTA_PAYLOAD(a) != sizeof(mark)) return 6;
            memcpy(&mark, RTA_DATA(a), sizeof(mark));
        }
        if (a->rta_type != INET_DIAG_INFO) continue;
        size_t size = RTA_PAYLOAD(a);
        if (found++ || size < offsetof(struct tcp_info, tcpi_bytes_received) + sizeof(info.tcpi_bytes_received))
            return 6;
        memcpy(&info, RTA_DATA(a), size < sizeof(info) ? size : sizeof(info));
    }
    if (left || !cookie || cookie == UINT64_MAX || !found || info.tcpi_state != 1) return 7;
    /* Compare the mark in the same kernel reply as the cookie. Do not emit it. */
    if (expected && !marked) return 8;
    if (expected && mark != expected) return 9;
    printf("%u %" PRIu64 " %" PRIu64 " %" PRIu64 "\n", m->idiag_inode, cookie,
           (uint64_t)info.tcpi_bytes_acked, (uint64_t)info.tcpi_bytes_received);
    return 0;
}
