/* Disconnected lab only. No packet buffer or capture file in userspace.
 * The controller supplies the ephemeral port of an already bound test flow. */
#include <arpa/inet.h>
#include <errno.h>
#include <linux/audit.h>
#include <linux/capability.h>
#include <linux/filter.h>
#include <linux/if_ether.h>
#include <linux/if_packet.h>
#include <linux/seccomp.h>
#include <net/if.h>
#include <poll.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/un.h>
#include <unistd.h>

static const unsigned int CLIENT = 0xc0000201U, EDGE = 0xc0000202U;
enum { PORT = 24443, CHANNELS = 4, RUNS = 4 };

/* Pre-open inactive descriptors, then drop every capability. A packet socket
 * can still transmit after capset, so allow output only on the control fd. */
static int restrict_counter(int control)
{
    struct __user_cap_header_struct header = { .version = _LINUX_CAPABILITY_VERSION_3 };
    struct __user_cap_data_struct empty[2] = {0};
    if (syscall(SYS_capset, &header, empty) || prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)) return -1;
#define ALLOW(call) BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_##call, 0, 1), \
                    BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW)
    struct sock_filter code[] = {
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, arch)),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AUDIT_ARCH_X86_64, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
        ALLOW(accept), ALLOW(close), ALLOW(bind), ALLOW(setsockopt), ALLOW(getsockopt),
        ALLOW(poll), ALLOW(recvfrom), ALLOW(exit), ALLOW(exit_group),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_sendto, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, args[0])),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, (unsigned int)control, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW)
    };
#undef ALLOW
    struct sock_fprog filter = { .len = sizeof(code) / sizeof(code[0]), .filter = code };
    return prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &filter);
}

static int counter(int fd, unsigned int iface, int incoming, unsigned int local, unsigned int remote)
{
    /* SOCK_DGRAM starts at IPv4. Reject options, fragments and non-TCP.
     * Each mismatch exits immediately. Keep at most the IPv4 version byte. */
#define REQUIRE_EQ(x) BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, (x), 1, 0), BPF_STMT(BPF_RET | BPF_K, 0)
    struct sock_filter code[] = {
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, SKF_AD_OFF + SKF_AD_PKTTYPE),
        REQUIRE_EQ(incoming ? PACKET_HOST : PACKET_OUTGOING),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, SKF_AD_OFF + SKF_AD_PROTOCOL),
        REQUIRE_EQ(ETH_P_IP),
        BPF_STMT(BPF_LD | BPF_B | BPF_ABS, 0), REQUIRE_EQ(0x45),
        BPF_STMT(BPF_LD | BPF_H | BPF_ABS, 6),
        BPF_STMT(BPF_ALU | BPF_AND | BPF_K, 0x3fff), REQUIRE_EQ(0),
        BPF_STMT(BPF_LD | BPF_B | BPF_ABS, 9), REQUIRE_EQ(IPPROTO_TCP),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, 12), REQUIRE_EQ(incoming ? EDGE : CLIENT),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, 16), REQUIRE_EQ(incoming ? CLIENT : EDGE),
        BPF_STMT(BPF_LD | BPF_H | BPF_ABS, 20), REQUIRE_EQ(incoming ? remote : local),
        BPF_STMT(BPF_LD | BPF_H | BPF_ABS, 22), REQUIRE_EQ(incoming ? local : remote),
        BPF_STMT(BPF_RET | BPF_K, 1)
    };
#undef REQUIRE_EQ
    struct sock_fprog filter = { .len = sizeof(code) / sizeof(code[0]), .filter = code };
    struct sockaddr_ll addr = { .sll_family = AF_PACKET, .sll_protocol = htons(ETH_P_ALL),
                                .sll_ifindex = (int)iface };
    int lock = 1, size = 1024 * 1024;
    /* Protocol zero keeps the socket inactive until the locked filter is installed. */
    if (!iface ||
        setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &size, sizeof(size)) ||
        setsockopt(fd, SOL_SOCKET, SO_ATTACH_FILTER, &filter, sizeof(filter)) ||
        setsockopt(fd, SOL_SOCKET, SO_LOCK_FILTER, &lock, sizeof(lock)) ||
        bind(fd, (void *)&addr, sizeof(addr))) return -1;
    return fd;
}

static int measure(int control, unsigned int iface, unsigned int loop, const int *raw)
{
    uint16_t port;
    if (recv(control, &port, sizeof(port), MSG_TRUNC) != sizeof(port) || ntohs(port) < 1024) return 2;
    unsigned int local = ntohs(port);
    struct pollfd fds[] = {
        {counter(raw[0], iface, 0, local, PORT), POLLIN, 0},
        {counter(raw[1], iface, 1, local, PORT), POLLIN, 0},
        {counter(raw[2], loop, 0, local, PORT), POLLIN, 0},
        {counter(raw[3], iface, 0, local, PORT+1), POLLIN, 0},
        {control, POLLIN, 0}
    };
    unsigned int drained[CHANNELS] = {0}, totals[CHANNELS] = {0};
    for (int i = 0; i < CHANNELS; i++) if (fds[i].fd < 0) return 3;
    if (send(control, "R", 1, MSG_NOSIGNAL) != 1) return 4;
    for (;;) {
        if (poll(fds, CHANNELS+1, 8000) <= 0) return 5;
        for (int i = 0; i < CHANNELS; i++) {
            if (fds[i].revents & ~POLLIN) return 6;
            /* Discard each match with a zero-length userspace destination. */
            ssize_t n;
            while ((n = recv(fds[i].fd, NULL, 0, MSG_TRUNC)) == 1)
                if (++drained[i] > 100000) return 7;
            if (n != -1 || errno != EAGAIN) return 8;
        }
        if (!fds[CHANNELS].revents) continue;
        char command;
        if (recv(control, &command, 1, MSG_TRUNC) != 1 || (command != 'S' && command != 'E')) return 9;
        unsigned int result[CHANNELS];
        for (int i = 0; i < CHANNELS; i++) {
            struct tpacket_stats stats;
            socklen_t size = sizeof(stats);
            /* This read resets the kernel interval and defines this channel's
             * cutoff. Include matches queued since the last nonblocking drain. */
            if (getsockopt(fds[i].fd, SOL_PACKET, PACKET_STATISTICS, &stats, &size) ||
                size != sizeof(stats) || stats.tp_drops || stats.tp_packets > 100000 - totals[i]) return 10;
            totals[i] += stats.tp_packets;
            if (drained[i] > totals[i]) return 10;
            result[i] = htonl(totals[i]);
            if (command == 'E') close(fds[i].fd);
        }
        if (send(control, result, sizeof(result), MSG_NOSIGNAL) != sizeof(result)) return 11;
        if (command == 'E') return 0;
    }
}

int main(int argc, char **argv)
{
    alarm(70);
    if (argc != 2 || (strcmp(argv[1], "direct") && strcmp(argv[1], "bridge"))) return 1;
    int bridge = !strcmp(argv[1], "bridge");
    /* In the bridge fixture nft measures the master, this observer the only port. */
    unsigned int master = if_nametoindex("cfip0"), loop = if_nametoindex("lo");
    unsigned int iface = bridge ? if_nametoindex("cfipport") : master;
    struct if_nameindex *list = if_nameindex();
    if (!iface || !master || !loop || !list || (bridge && iface == master)) return 1;
    unsigned int count = 0;
    while (list[count].if_index) count++;
    if (count != (bridge ? 3U : 2U)) return 1;
    if_freenameindex(list);
    const char name[] = "\0cfip.lab.count.v1";
    struct sockaddr_un addr = {.sun_family = AF_UNIX};
    memcpy(addr.sun_path, name, sizeof(name)-1);
    int listener = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
    if (listener < 0 || bind(listener, (void *)&addr, offsetof(struct sockaddr_un, sun_path)+sizeof(name)-1)
        || listen(listener, 1)) return 1;
    int slot = dup(listener), raw[RUNS][CHANNELS];
    if (slot < 0) return 1;
    for (int i = 0; i < RUNS; i++) {
        for (int j = 0; j < CHANNELS; j++) {
            raw[i][j] = socket(AF_PACKET, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
            if (raw[i][j] <= slot) return 1;
        }
    }
    puts("READY");
    fflush(stdout);
    if (close(slot) || restrict_counter(slot)) return 12;
    /* No test traffic: this inactive socket must be denied even a zero-byte send. */
    if (send(raw[0][0], NULL, 0, MSG_NOSIGNAL) != -1 || errno != EPERM) return 13;
    for (int i = 0; i < RUNS; i++) {
        int control = accept(listener, NULL, NULL);
        if (control != slot) return 1;
        int rc = measure(control, iface, loop, raw[i]);
        close(control);
        if (rc) return rc;
    }
    return 0;
}
