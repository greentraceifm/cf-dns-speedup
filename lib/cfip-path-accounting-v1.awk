# Two local /proc snapshots. Only aggregates may leave the router.
# The caller supplies a validated IPv4 address and its little-endian TCP key.
function reject() { bad=1; exit 1 }
function localkey(ip,port,    a,i) {
    if (split(ip,a,/[.]/)!=4 || port !~ /^[1-9][0-9]*$/ || port+0>65535) reject()
    for(i=1;i<=4;i++) if(a[i] !~ /^[0-9]+$/ || a[i]+0>255) reject()
    return sprintf("%02X%02X%02X%02X:%04X",a[4],a[3],a[2],a[1],port)
}
function counter(field,    n) {
    if(field !~ /^bytes=(0|[1-9][0-9]*)$/) reject()
    n=substr(field,7)
    # Keep comparisons exact even on awk implementations using doubles.
    if(length(n)>15) reject()
    return n+0
}
$0=="CFIP_FRAME" {
    if(++frame>2 || (frame==2 && (!owners[1] || tables[1]!=2 || pass!=4 || !tracked))) reject()
    pass=tracked=0
    next
}
!frame { reject() }
$0=="CFIP_TRACK" {
    if(tables[frame]!=2 || (pass && !tracked) || ++pass>4) reject()
    tracked=0
    next
}
$1=="ino:" && !tables[frame] {
    if($2 !~ /^[0-9]+$/) reject()
    owner[frame,$2]=1
    owners[frame]++
    next
}
$1=="sl" && $2=="local_address" { tables[frame]++; next }
tables[frame] && $1 ~ /^[0-9]+:$/ {
    if(pass || NF<10 || $10 !~ /^[0-9]+$/) reject()
    if($10==0 || !((frame,$10) in owner) || $4=="0A") next
    if($4!="01") { changing[frame]++; next }
    est[frame]++
    dst=$3
    sub(/^0000000000000000FFFF0000/,"",dst)
    if(dst!=edge) next
    src=$2
    sub(/^0000000000000000FFFF0000/,"",src)
    if(length(src)!=13 || src !~ /^[0-9A-F]+:[0-9A-F]+$/ ||
       (frame,src) in inode || ++matched[frame]>1024) reject()
    inode[frame,src]=$10
    endpoints[src]=1
    next
}
$1=="ipv4" && $3=="tcp" {
    if(!pass) reject()
    tracked++
    if($8!="dst=" active || $10!="dport=443") next
    if($7 !~ /^src=/ || $9 !~ /^sport=/) reject()
    src=localkey(substr($7,5),substr($9,7))
    if(!((frame,src) in inode)) next
    if($6!="ESTABLISHED" || $13!="src=" active || $14!="dst=" substr($7,5) ||
       $15!="sport=443" || $16!="dport=" substr($9,7) || ++seen[frame,pass,src]!=1) reject()
    for(i=19;i<=NF;i++) if($i ~ /^zone=/ && $i!="zone=0") reject()
    sent=counter($12)
    received=counter($18)
    if((src in tx) && (sent<tx[src] || received<rx[src])) reject()
    if(!(src in tx)) { initial_tx[src]=sent; initial_rx[src]=received }
    tx[src]=sent
    rx[src]=received
    next
}
END {
    if(bad || frame!=2 || !owners[2] || tables[2]!=2 || pass!=4 || !tracked) exit 1
    for(k in endpoints) {
        for(i=1;i<=2;i++) if((i,k) in inode) {
            if(!seen[i,1,k] || !seen[i,2,k]) warm[i]++
            if(!seen[i,3,k] || !seen[i,4,k]) missing[i]++
        }
        if(!((1,k) in inode) || !((2,k) in inode)) continue
        if(inode[1,k]!=inode[2,k]) exit 1
        common++
        if(tx[k]>initial_tx[k] || rx[k]>initial_rx[k]) moving++
    }
    for(i=1;i<=2;i++) print est[i]+0,matched[i]+0,changing[i]+0
    print common+0,(missing[1]+missing[2] ? 0 : moving+0),warm[1]+0,warm[2]+0,missing[1]+0,missing[2]+0
}
