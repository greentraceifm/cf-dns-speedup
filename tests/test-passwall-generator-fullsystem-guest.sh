#!/bin/sh
# Refuse all non-fixture hosts before installing an EXIT trap or writing.
set -eu
validate() {
    test "$(cat /sys/class/dmi/id/product_name)" = PWGen-OpenWrt-Offline-25.12.5 || return 1
    test "$(uname -r)" = 6.12.94 && test "$(readlink /proc/1/exe)" = /sbin/procd || return 1
    grep -qx "DISTRIB_REVISION='r33051-f5dae5ece4'" /etc/openwrt_release || return 1
    test -b /dev/vdb && test "$(cat /sys/block/vdb/ro)" = 1 || return 1
    awk -v dev="$(cat /sys/block/vdb/dev)" '
        $5 == "/tmp/seed" {
            count++
            if ($3 == dev && $4 == "/" && $6 ~ /(^|,)ro(,|$)/ &&
                $(NF-2) == "ext4" && $(NF-1) == "/dev/vdb" && $NF ~ /(^|,)ro(,|$)/) ok++
        } END { exit !(count == 1 && ok == 1) }' /proc/self/mountinfo || return 1
    test "$(cat /tmp/seed/.fixture)" = PWGen-OpenWrt-Offline-25.12.5 || return 1
    test "$0" = /tmp/seed/test-passwall-generator-fullsystem-guest.sh && test "$(readlink -f "$0")" = "$0" || return 1
    for file in test-passwall-generator-fullsystem-guest.sh test-passwall-generator-fullsystem-guest.py; do
        grep -Eq "^[0-9a-f]{64}  ${file%.*}[.]${file##*.}$" /tmp/seed/pinned || return 1
    done
    for dev in /sys/class/net/*/device; do test ! -e "$dev" || return 1; done
    routes=$(ip -4 route show default && ip -6 route show default) && test -z "$routes" || return 1
    (cd /tmp/seed && sha256sum -c pinned)
}
validate >/dev/null 2>&1 || { printf '%s\n' 'guest fixture isolation guard rejected environment' >&2; exit 64; }
case ${1:-} in --guard-only) exit 0 ;; '') ;; *) exit 64 ;; esac
stage=boot
finish() {
    status=$?
    echo "LAB_FINISH stage=$stage rc=$status" >/dev/console
    sync
    poweroff -f
}
trap finish EXIT
ubus -t 30 wait_for service network.interface
nft list table inet fw4 >/dev/null
echo 'LAB_OK procd_pid1 fw4_present no_default_routes' >/dev/console
stage=packages
cd /tmp/seed
apk adbdump passwall.apk | grep -qx '  version: 26.12.1-r1'
./xray version | grep -q '^Xray 26\.11\.9 .* 676eaf6 '
apk list --installed kernel | grep -q '^kernel-6.12.94~a7bc15f451f9652701ba04af9cfb0b95-r1 '
echo 'LAB_OK openwrt=25.12.5 revision=r33051-f5dae5ece4 kernel=6.12.94 passwall=26.12.1-r1 xray=26.11.9-676eaf6' >/dev/console
cache=$(mktemp -d /tmp/pwgen-apk.XXXXXX)
cp -R feed/. "$cache/"
stage=remove_dnsmasq
apk --no-network --cache-dir "$cache" del dnsmasq
stage=install_runtime_packages
apk --no-network --cache-dir "$cache" add dnsmasq-full kmod-nft-tproxy kmod-nft-socket ip-full lua luci-compat luci-lib-jsonc libuci-lua coreutils-nohup coreutils-base64 coreutils-timeout curl flock lyaml resolveip openssl-util python3
stage=extract_passwall
apk extract --allow-untrusted --destination / passwall.apk
stage=passwall_defaults
sh /etc/uci-defaults/luci-app-passwall
stage=synthetic_config
cat > /etc/config/passwall <<'UCI'
config global 'base'
 option enabled '1'
 option node 'node_a'
 option socks_enabled '0'
 option node_socks_port '21070'
 option node_socks_bind_local '1'
 option dns_shunt 'dnsmasq'
 option dns_mode 'xray'
 option v2ray_dns_mode 'tcp'
 option direct_dns_mode 'udp'
 option direct_dns '127.0.0.1:19153'
 option remote_dns '127.0.0.1:19153'
 option dns_redirect '0'
 option filter_proxy_ipv6 '0'
 option use_direct_list '0'
 option use_proxy_list '0'
 option use_block_list '0'
 option use_gfw_list '0'
 option chn_list '0'
 option tcp_proxy_mode 'proxy'
 option udp_proxy_mode 'disable'
 option localhost_proxy '1'
 option client_proxy '1'
config global_forwarding
 option prefer_nft '1'
 option tcp_redir_ports '18980'
 option udp_redir_ports 'disable'
 option tcp_proxy_way 'redirect'
config global_delay
 option start_daemon '0'
config global_app
 option xray_file '/usr/bin/xray'
config nodes 'node_a'
 option type 'Xray'
 option protocol 'vmess'
 option address '127.0.0.2'
 option port '24443'
 option security 'auto'
 option transport 'ws'
 option ws_host 'upgrade.route.test'
 option ws_path '/fixture/transport'
 option tls '1'
 option tls_serverName 'cfip.test'
 option alpn 'http/1.1'
UCI
ln -s /tmp/seed/xray /usr/bin/xray
mkdir -p /lab /tmp/etc/passwall
ln -s /usr/bin/xray /lab/xray
ln -s /tmp/seed/test-xray-client-route.py /lab/test-xray-client-route.py
stage=runtime
python3 -IBu /tmp/seed/test-passwall-generator-fullsystem-guest.py >/dev/console
stage=complete
