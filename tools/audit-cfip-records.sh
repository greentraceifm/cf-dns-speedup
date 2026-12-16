#!/bin/sh
exec bash -s <<'CFIP_METADATA'
set -euo pipefail
umask 077
source /root/cf-dns-speedup/sidecar-auto-sync.sh
load_config
TMP_DIR=$(mktemp -d)
records=${CF_RECORD_NAMES:-${CF_RECORD_NAME:-}}
for name in ${records//,/ }; do
  [[ $name =~ ^auto[1-4]?\.[a-zA-Z0-9.-]+$ ]] || exit 1
  cf_get_record "$name" "$TMP_DIR/read.json"
  jq -ce --arg name "$name" '
    select(.success == true and (.result | length) == 1) | .result[0] |
    select(.name == $name and .type == "A" and (.modified_on | strings | length > 0)
      and (.id | strings | length > 0) and (.content | strings | length > 0)) |
    {id,name,content,modified_on,ttl,proxied}' "$TMP_DIR/read.json" >>"$TMP_DIR/read.ndjson"
done
# Never print zone, record IDs or unfiltered API responses.
jq -es '
  select(length == 5 and (unique_by(.id)|length)==5 and
    (map(.name|split(".")[0])|sort)==["auto","auto1","auto2","auto3","auto4"] and
    (unique_by(.name|split(".")[1:])|length)==1) |
  {distinct:(unique_by(.content)|length), slots:map({slot:(.name|split(".")[0]),
    ip:.content,ttl,proxied,modified_on}),external_exclusion:"unverified"}' "$TMP_DIR/read.ndjson"
CFIP_METADATA
