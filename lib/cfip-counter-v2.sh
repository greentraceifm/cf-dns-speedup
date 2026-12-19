#!/usr/bin/env bash
# Shadow diagnostics only. Neither a complete read nor a repeat proves ownership.
cfip_counter_source() {
  timeout 3 sh -ec '
    cat /proc/net/nf_conntrack
    echo CFIP_NEXT
    cat /proc/net/nf_conntrack
    echo CFIP_END
  '
}

cfip_counter_rows() {
  LC_ALL=C awk -v host="$1" -v port="$2" -v edge="$3" -v phase="$4" -v floor="$5" '
    function address(ip,    a,i) {
      if(split(ip,a,/[.]/)!=4)return 0
      for(i=1;i<=4;i++) if(a[i]!~/^(0|[1-9][0-9]?[0-9]?)$/ || a[i]+0>255)return 0
      return 1
    }
    # Native loopback IPv4/TCP, no retransmission allowance for payload.
    function greeting(p,b,payload,minpkts,    headers) {
      headers=b-payload
      return p>=minpkts && p<=12 && headers>=40*p && headers<=80*p && headers%4==0
    }
    BEGIN {
      # The only non-HTTPS case is the local, greeting-only diagnostic.
      service=(host=="127.0.0.1" && edge=="127.0.0.1" ? 1070 : 443)
      if(!address(host) || !address(edge) || port!~/^[1-9][0-9]*$/ || port+0>65535 ||
         floor!~/^(0|[1-9][0-9]*)$/ || floor+0>26214400 ||
         (phase!="live" && phase!="final"))bad=1
      pass=1
    }
    $0=="CFIP_NEXT" {if(pass!=1)bad=1; pass=2; next}
    $0=="CFIP_END" {if(pass!=2)bad=1; pass=3; next}
    pass>2 {bad=1; next}
    $1=="ipv4" && $3=="tcp" && $7=="src=" host && $8=="dst=" edge &&
    $9=="sport=" port && $10=="dport=" service {
      if(++hits[pass]>1){issue[pass]="duplicate"; next}
      if($6=="ESTABLISHED")state[pass]="established"
      else if($6~/^(FIN_WAIT|CLOSE_WAIT|LAST_ACK|TIME_WAIT|CLOSE)$/)state[pass]="closing"
      else state[pass]="other"
      if(NF<18)issue[pass]="incomplete"
      else if($13!="src=" edge || $14!="dst=" host || $15!="sport=" service ||
              $16!="dport=" port)issue[pass]="reverse"
      else if($11!~/^packets=[1-9][0-9]*$/ || $12!~/^bytes=[1-9][0-9]*$/ ||
              $17!~/^packets=[1-9][0-9]*$/ || $18!~/^bytes=[1-9][0-9]*$/)issue[pass]="format"
      else if(length($18)>14 || substr($18,7)+0>26214400 || length($12)>14 ||
              substr($12,7)+0>26214400 || length($11)>15 || length($17)>15)issue[pass]="range"
      else if(state[pass]=="other")issue[pass]="state"
      else {
        assured=0
        for(i=19;i<=NF;i++){
          if($i=="[ASSURED]")assured++
          if(($i~/^zone=/ && $i!="zone=0") || $i~/^(bytes|packets|src|dst|sport|dport)=/)
            issue[pass]="ambiguous"
          if($i~/^\[(HW_)?OFFLOAD\]$/ || $i=="[UNREPLIED]")issue[pass]="untracked"
        }
        if(assured!=1)issue[pass]="unconfirmed"
        txp[pass]=substr($11,9)+0
        tx[pass]=substr($12,7)+0
        rxp[pass]=substr($17,9)+0
        value[pass]=substr($18,7)+0
        if(service==1070 && (phase!="live" || !greeting(txp[pass],tx[pass],3,3) ||
          !greeting(rxp[pass],value[pass],2,2)))issue[pass]="greeting"
        if(value[pass]<floor+0)issue[pass]="regression"
      }
    }
    END {
      if(bad || pass!=3)exit 1
      for(i=1;i<=2;i++){
        if(!hits[i]){issue[i]="missing"; state[i]="unknown"}
        if(hits[i]>1)state[i]="unknown"
        if(!issue[i])issue[i]="ok"
      }
      status="rejected"
      if(issue[1]=="ok" && issue[2]=="ok"){
        if(state[1]=="closing" && state[2]=="established")issue[2]="reopened"
        else if(value[2]<value[1] || tx[2]<tx[1] || txp[2]<txp[1] || rxp[2]<rxp[1])issue[2]="regression"
        else if(phase=="live" && state[2]=="closing")issue[2]="closing_live"
        else if(phase=="final" && value[2]<20971520)issue[2]="short"
        else status="observed"
      }
      print status,issue[1],state[1],issue[2],state[2],(status=="observed"?value[2]:"-")
    }'
}

cfip_counter_diagnose() {
  local phase=$1 data rc
  [[ $phase == live || $phase == final ]] || return 2
  # Never accept a valid-looking prefix from a failed producer.
  if data=$(
    set -o pipefail
    cfip_counter_source 2>/dev/null | cfip_counter_rows "$2" "$3" "$4" "$phase" "$5" 2>/dev/null
    codes=("${PIPESTATUS[@]}")
    if (( codes[0] != 0 )); then exit "${codes[0]}"; fi
    exit "${codes[1]}"
  ); then
    printf 'counter_v2 %s %s\n' "$phase" "$data"
    [[ $data == "observed "* ]]
  else
    rc=$?
    if (( rc == 124 )); then data=timeout; else data=read_failed; fi
    printf 'counter_v2 %s rejected %s\n' "$phase" "$data"
    return 1
  fi
}
