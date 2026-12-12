# Read-only query of the visible router canary observations, in Beijing time.
# TZ=CST-8 LC_ALL=C busybox awk -v asof="$(date +%s)" -f audit-stable-supply.awk slots.tsv router-candidate-canary-history.tsv
# Provide frozen inputs available at asof. Slots are the five verified name/IP
# pairs at that instant, with an optional name<TAB>ip header. Use auto..auto4
# or their names in one verified DNS zone. A snapshot has no historical tenure.
#
# The append precedes qualification refresh and sync finalization. These files
# have no run manifest, expected row count, ingestion timestamp or commit
# marker. A missing complete line and a failed update can both be invisible.
# fresh_retest_to_verify counts only visible evidence. Check the run log and
# sidecar-auto-sync-history.tsv before interpreting it as a retest shortlist.
# Export epochs distinguish probe cycles; a retained IP can be absent from
# that cycle's staging export. Real-path evidence has its own six-hour clock.

function fail(message) {
    print "audit-stable-supply: " location ": " message > "/dev/stderr"
    exit 2
}

function ipv4(ip,    octet,i,n) {
    if (split(ip,octet,/[.]/) != 4) return -1
    for (i=1; i<=4; i++) {
        if (octet[i] !~ /^(0|[1-9][0-9]?[0-9]?)$/ || octet[i]+0 > 255) return -1
        n=n*256+octet[i]
    }
    return n
}

# Same candidate ranges as router-candidate-gate.sh.
function init_ranges(    cidrs,c,i,bit,size) {
    range_count=split("173.245.48.0/20 103.21.244.0/22 103.22.200.0/22 103.31.4.0/22 141.101.64.0/18 108.162.192.0/18 190.93.240.0/20 188.114.96.0/20 197.234.240.0/22 198.41.128.0/17 162.158.0.0/15 104.16.0.0/13 104.24.0.0/14 172.64.0.0/13 131.0.72.0/22",cidrs," ")
    for (i=1; i<=range_count; i++) {
        split(cidrs[i],c,"/")
        first[i]=ipv4(c[1])
        size=1
        for (bit=c[2]; bit<32; bit++) size*=2
        limit[i]=first[i]+size
    }
}

function allowed(ip,    n,i) {
    n=ipv4(ip)
    for (i=1; i<=range_count; i++) if (first[i]<=n && n<limit[i]) return 1
    return 0
}

function read_slot(    name,zone) {
    if (line==1 && $0=="name\tip") return
    name=$1
    sub(/[.].*$/,"",name)
    zone=substr($1,length(name)+1)
    if (NF!=2 || name !~ /^auto[1-4]?$/ || (name in names) || !allowed($2) || ($2 in occupied))
        fail("invalid or duplicate slot name/IP")
    if (zone!="" && zone !~ /^([.][a-z0-9]([a-z0-9-]*[a-z0-9])?)+$/) fail("invalid slot zone")
    if (slot_count && zone!=slot_zone) fail("mixed slot zones")
    names[name]=1
    occupied[$2]=1
    slot_zone=zone
    slot_count++
}

function epoch(stamp,    fields,t) {
    if (length(stamp)!=19 || stamp !~ /^[0-9]+-[0-9]+-[0-9]+ [0-9]+:[0-9]+:[0-9]+$/) return -1
    fields=stamp
    gsub(/[-:]/," ",fields)
    t=mktime(fields)
    return (t>0 && strftime("%Y-%m-%d %H:%M:%S",t)==stamp) ? t : -1
}

function day(t) { return int((t+28800)/86400) }
function speed(s) { return length(s)<=12 && s ~ /^[0-9]+([.][0-9][0-9]?)?$/ }
function integer(s) { return length(s)<=15 && s ~ /^(0|[1-9][0-9]*)$/ }
function cents(s) { return int(s*100+0.5) }

function observe(    t,ip,src,d,k,sk,i,r1,r2,m,a,complete) {
    if (NF!=13 || $13!="router_isolated_xray") fail("expected a 13-column candidate-path row")
    t=epoch($1)
    if (t<0 || t>asof) fail("invalid or future observation time")
    ip=$2
    src=$3
    if (!allowed(ip) || length(src)!=10 || src !~ /^[1-9][0-9]+$/ || src+0>t)
        fail("invalid candidate or source epoch")
    for (i=4; i<=7; i++) if (!speed($i)) fail("invalid speed")
    r1=cents($4); r2=cents($5); m=cents($6); a=cents($7)
    if (m!=(r1<r2 ? r1 : r2) || 2*a-r1-r2 < -1 || 2*a-r1-r2 > 1)
        fail("inconsistent speed summary")
    if ($8 !~ /^(000|[1-5][0-9][0-9])$/ || $9 !~ /^(000|[1-5][0-9][0-9])$/ ||
        !integer($10) || !integer($11) || $12 !~ /^(low|pass)$/) fail("invalid round or status")
    if (t>last_seen) last_seen=t
    if (asof-t>window_s) return

    d=day(t); k=ip SUBSEP d; sk=ip SUBSEP src
    if (!(ip in latest)) {
        # Numeric IP order, independent of history order and awk hash order.
        i=++nips
        while (i>1 && ipv4(order[i-1])>ipv4(ip)) { order[i]=order[i-1]; i-- }
        order[i]=ip
    }
    if (t>latest[ip]) { latest[ip]=t; latest_min[ip]=$6+0 }
    else if (t==latest[ip] && $6+0<latest_min[ip]) latest_min[ip]=$6+0

    seen_day[d]=1
    rows[k]++
    if ((ip SUBSEP t in seen_stamp) || (k SUBSEP src in day_source)) repeated[k]=1
    seen_stamp[ip,t]=day_source[k,src]=1
    complete=($8=="200" && $9=="200" && $10=="20971520" && $11=="20971520")
    if (!complete) incomplete[k]=1
    if (!complete || $12!="pass" || m<650 || t-src>source_age_s || asof-src>window_s) veto[k]=1
    # Credit each export only on the first day it was observed for this IP,
    # including a low/failed first observation. A repeat cannot repair a gap.
    if (!(sk in first_day) || d<first_day[sk]) first_day[sk]=d
}

function read_input(path,slots,    rc) {
    line=0
    while ((rc=(getline < path))>0) {
        location=path ":" ++line
        if (RT!="\n") fail("missing LF terminator or unsupported awk RT")
        if (slots) read_slot()
        else if (line==1) {
            if ($0!=header) fail("unexpected history header")
        } else observe()
    }
    location=path
    close(path)
    if (rc<0) fail("read failed")
    if (slots && slot_count!=5) fail("expected five distinct slots")
    if (!slots && !line) fail("missing history header")
}

function report_ip(ip,    end_day,d,k,observed,full,pass5,passes,streak,age,state) {
    end_day=day(latest[ip])
    for (d=end_day; d>=day(asof-window_s); d--) {
        k=ip SUBSEP d
        if (!(k in rows)) continue
        if (d>=today-4) {
            observed++
            if (!incomplete[k] && !repeated[k]) full++
        }
        if (veto[k] || repeated[k] || !(k in independent)) continue
        passes++
        if (d>=today-4) pass5++
        if (d==end_day-(streak+0)) streak++
    }
    age=asof-latest[ip]
    k=ip SUBSEP end_day
    if (ip in occupied) state="occupied"
    else if (repeated[k]) state="duplicate_or_conflict"
    else if (veto[k]) state="latest_day_failed"
    else if (!(k in independent)) state="reused_export"
    else if (streak<required_days) state="short_streak"
    else if (age>fresh_s) state="stale"
    else {
        state="verify_run"
        shortlist++
        if (full==5) five_complete++
    }
    print ip,strftime("%Y-%m-%d %H:%M:%S",latest[ip]),age,sprintf("%.2f",latest_min[ip]), \
          observed+0,full+0,pass5+0,passes+0,streak+0,state
}

BEGIN {
    FS=OFS="\t"
    location="arguments"
    if (ARGC!=3 || ARGV[1]==ARGV[2]) fail("supply a verified slots file followed by raw history")
    if (ENVIRON["TZ"]!="CST-8") fail("set TZ=CST-8 for Beijing calendar dates")
    if (length(asof)!=10 || asof !~ /^[1-9][0-9]+$/ || asof+0>systime()) fail("invalid or future asof epoch")
    window_s=604800
    source_age_s=172800
    required_days=3
    fresh_s=21600
    today=day(asof)
    header="observed_at\tcandidate_ip\tsource_export_epoch\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\tpath_mode"
    init_ranges()
    read_input(ARGV[1],1)
    read_input(ARGV[2],0)
    for (sk in first_day) {
        split(sk,parts,SUBSEP)
        independent[parts[1],first_day[sk]]=1
    }
    for (d=today-4; d<=today; d++) if (d in seen_day) coverage++
    print "asof_bjt",strftime("%Y-%m-%d %H:%M:%S",asof),"latest_visible_bjt",(last_seen ? strftime("%Y-%m-%d %H:%M:%S",last_seen) : "none")
    print "qualification_window_s",window_s,"source_max_age_at_probe_s",source_age_s,"required_days",required_days,"fresh_s",fresh_s,"observed_dates_5d",coverage+0
    print "candidate_ip","latest_bjt","age_s","latest_min_MiBps","seen_days_5d","complete_days_5d","pass_days_5d","pass_days_window","ending_streak","disposition"
    for (i=1; i<=nips; i++) report_ip(order[i])
    print "fresh_retest_to_verify",shortlist+0,"with_five_complete_days",five_complete+0,"confirmed_retest","unknown","sync_outcome","unverified","history_completeness","unverified"
    exit
}
