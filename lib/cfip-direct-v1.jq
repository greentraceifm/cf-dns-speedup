# Functions only. On VM36 the only consumer is cfip_shape, which emits booleans.
# Only the disconnected test harness materializes a child, using synthetic input.
def cfip_mux_off:
  (has("mux") | not) or .mux.enabled == false;

def cfip_source($port):
  [.inbounds[] | select(.port == $port)] as $in |
  .outbounds[0] as $o | $o.streamSettings as $s |
  .routing.rules[0] as $r |
  if (
    (keys - ["log","env","version","inbounds","outbounds","routing","policy"] | length) == 0 and
    (.env | keys) == ["XRAY_LOCATION_ASSET"] and (.env.XRAY_LOCATION_ASSET | type) == "string" and
    (.version | type) == "object" and (.policy | keys) == ["levels"] and
    (.policy.levels | type) == "object" and (.policy.levels | length) > 0 and
    ($in | length) == 1 and $in[0].protocol == "socks" and
    $in[0].streamSettings == null and (($in[0].settings.userLevel // 0) == 0) and
    $in[0].sniffing.enabled == true and ($in[0].sniffing.routeOnly // false) == false and
    ($in[0].sniffing.destOverride | index("tls")) != null and
    .routing.domainStrategy == "AsIs" and (.routing.rules | length) == 1 and
    ((.routing.balancers // []) | length) == 0 and
    ($r | keys) == ["network","outboundTag","ruleTag"] and
    ($r.network == "tcp" or $r.network == "tcp,udp") and
    ($o.tag | type) == "string" and ($o.tag | length) > 0 and $r.outboundTag == $o.tag and
    $o.protocol == "vmess" and ($o | cfip_mux_off) and
    ($o | keys - ["tag","protocol","settings","streamSettings","mux"] | length) == 0 and
    ($s.method // $s.network) == "ws" and $s.security == "tls" and
    ($s.wsSettings.host | type) == "string" and ($s.wsSettings.host | length) > 0 and
    ($s.tlsSettings.serverName | type) == "string" and ($s.tlsSettings.serverName | length) > 0 and
    $s.tlsSettings.allowInsecure != true and
    ($s.sockopt | keys) == ["domainStrategy","mark"] and
    ($s.sockopt.mark | type) == "number" and $s.sockopt.mark >= 0 and
    ($s.sockopt.domainStrategy | type) == "string"
  ) then {entry:$in[0],main:$o} else error("unreviewed shape") end;

def cfip_child($spec):
  cfip_source($spec.source) as $base |
  {log:{loglevel:"none",access:"none",error:"none"},env:.env,version:.version,policy:.policy,
   inbounds:[{tag:"probe",listen:"127.0.0.1",port:$spec.port,protocol:"socks",
              sniffing:$base.entry.sniffing,
              settings:{auth:"password",accounts:[$spec.account],udp:false}}],
   outbounds:[{protocol:"blackhole",tag:"deny"},
              ($base.main | .tag="test-path" | .settings.address=$spec.ip)],
   routing:{domainStrategy:"AsIs",rules:[
     {type:"field",inboundTag:["probe"],network:"tcp",port:$spec.target_port,
      domain:[("full:"+$spec.host)],outboundTag:"test-path"},
     {type:"field",inboundTag:["probe"],outboundTag:"deny"}]}};

def cfip_shape($spec):
  cfip_source($spec.source) as $base |
  cfip_child($spec) as $child |
  $child.outbounds[1] as $path |
  {tls_sniff:($base.entry.sniffing == $child.inbounds[0].sniffing),
   process_config:(.policy == $child.policy and .env == $child.env and .version == $child.version),
   native_dial:($path.streamSettings.sockopt.dialerProxy == null and ($path | cfip_mux_off)),
   mark_present:($base.main.streamSettings.sockopt.mark > 0),
   socket_options:($base.main.streamSettings.sockopt == $path.streamSettings.sockopt),
   transport:($base.main.streamSettings == $path.streamSettings),
   fixed_address:($path.settings.address == $spec.ip and
      ($path | .tag=$base.main.tag | .settings.address=$base.main.settings.address) == $base.main),
   restricted:(($child.inbounds | length) == 1 and $child.inbounds[0].listen == "127.0.0.1" and
      $child.inbounds[0].settings.auth == "password" and $child.inbounds[0].settings.udp == false and
      ($child.outbounds | length) == 2 and $child.outbounds[0].protocol == "blackhole" and
      $child.routing.rules[0].domain == [("full:"+$spec.host)] and
      $child.routing.rules[0].port == $spec.target_port and $child.routing.rules[1].outboundTag == "deny")};
