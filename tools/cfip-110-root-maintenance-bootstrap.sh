#!/bin/bash
set -Eeuo pipefail
umask 077
trap 'printf "CFIP_ROOT_CHANNEL_FAILED_LINE=%s RC=%s\n" "$LINENO" "$?" >&2' ERR
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH

MAINT_PUBLIC_KEY='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIChhJBM808BA7y8dkHqJD6Mz7BOX/swLZrfrUhgPnzjS cfip-110-root-maint-20261207'
AUTH=/home/ollama/.ssh/authorized_keys
WRAPPER=/usr/local/sbin/cfip-root-maintenance-v1
SUDOERS=/etc/sudoers.d/cfip-root-maintenance-v1
BACKUPS=/var/backups/cfip-root-maintenance
LEGACY_WRAPPER_SHA256=650d5a5f1a8ab5ff11db5a085a692ab136d0bd0f27bc9a8deadcdb9c9c6f0fc8
DEPLOYED_WRAPPER_SHA256=4eddd599a6748aef5e64bf3974bcf2128b699cdb650e46deb8547ed73c529293

wrapper_body() {
  cat <<'WRAPPER_BODY'
#!/bin/bash
set -Eeuo pipefail
umask 077
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
test "$#" -eq 0 || exit 126
APP=/opt/cfip-sidecar
RUN=/run/cfip-sidecar
BACKUPS=/var/backups/cfip-root-maintenance
REPO=https://raw.githubusercontent.com/greentraceifm/cf-dns-speedup
READER_MANIFEST_SHA256=7da66a1af8722f399e0433264ec72d4ec567e2ed61ffb01e30f710f7b153ea67
files=(cfip-sidecar.sh export-reserve-candidates.py)

die() { printf 'CFIP_ROOT_CHANNEL_ERROR=%s\n' "$1" >&2; exit 1; }
protected() {
  local mode
  [[ ! -L $1 && $(stat -c %u:%g -- "$1") == 0:0 ]] || die unsafe_owner_or_link
  mode=$(stat -c %a -- "$1")
  (( (8#$mode & 022) == 0 )) || die unsafe_permissions
}
check_files() {
  local file
  protected "$APP"
  for file in "${files[@]}"; do
    [[ -f $APP/$file && -x $APP/$file ]] || die missing_executable
    protected "$APP/$file"
  done
}
check_systemd() {
  [[ $(systemctl is-enabled cfip-sidecar.timer) == enabled ]] || die timer_not_enabled
  [[ $(systemctl is-active cfip-sidecar.timer) == active ]] || die timer_not_active
  [[ $(systemctl show -p LoadState --value cfip-sidecar.service) == loaded ]] || die service_not_loaded
}
syntax() {
  bash -n "$1/cfip-sidecar.sh"
  python3 -I -c 'import ast,pathlib,sys; ast.parse(pathlib.Path(sys.argv[1]).read_bytes())' "$1/export-reserve-candidates.py"
  if [[ -f $1/cfip_inventory.py ]]; then
    protected "$1/cfip_inventory.py"
    python3 -I -c 'import ast,pathlib,sys; ast.parse(pathlib.Path(sys.argv[1]).read_bytes())' "$1/cfip_inventory.py"
  fi
}
fetch() {
  curl -q --fail --silent --show-error --proto '=https' --connect-timeout 5 --max-time 25 \
    --max-filesize "$3" --output "$2" "$REPO/$1"
  [[ -s $2 && $(stat -c %s "$2") -le $3 ]] || die invalid_download_size
}
deploy_reader() (
  local dir=/usr/local/libexec/cfip-sidecar name=read-cfip-reserve-export
  local export_dir=/var/lib/cfip-sidecar-export
  local export_file=$export_dir/reserve-candidates.latest.tsv
  local dest=$dir/$name stage backup='' replacing=0 rc hash release path current current_meta previous cmd
  local -a manifest
  reader_cleanup_name=$name
  reader_cleanup_dest=$dest
  reader_cleanup_stage=''
  reader_cleanup_backup=''
  reader_cleanup_replacing=0
  reader_cleanup_result=''
  reader_cleanup_release=''
  reader_cleanup_hash=''
  for cmd in curl flock runuser systemctl sha256sum stat cmp mv cp chmod rm grep cut mktemp sh awk cat head tr wc; do
    command -v "$cmd" >/dev/null || die "missing_dependency_$cmd"
  done
  for path in /usr /usr/local /usr/local/libexec "$dir" /var /var/backups "$BACKUPS" /run "$RUN" /var/lib "$export_dir" /etc /etc/cfip-sidecar; do
    [[ -d $path ]] || die missing_directory; protected "$path"
  done
  [[ -f /etc/cfip-sidecar/sidecar.env ]] || die missing_sidecar_config
  protected /etc/cfip-sidecar/sidecar.env
  [[ -f $BACKUPS/upgrade.lock && ! -L $BACKUPS/upgrade.lock ]] || die unsafe_upgrade_lock
  protected "$BACKUPS/upgrade.lock"
  exec 8<"$BACKUPS/upgrade.lock"; flock -sn 8 || die upgrade_busy
  [[ -f $dest && -x $dest ]] || die missing_reader; protected "$dest"
  check_systemd
  stage=$(mktemp -d "$dir/.reader-XXXXXXXX")
  reader_cleanup_stage=$stage
  cleanup_reader() {
    rc=$?; cleanup_failed=0; trap - EXIT HUP INT TERM
    if (( reader_cleanup_replacing )); then
      if ! cp -p -- "$reader_cleanup_backup/$reader_cleanup_name" "$reader_cleanup_stage/restore" || ! mv -T -- "$reader_cleanup_stage/restore" "$reader_cleanup_dest" || ! cmp -s "$reader_cleanup_dest" "$reader_cleanup_backup/$reader_cleanup_name" \
        || [[ $(stat -c %u:%g:%a -- "$reader_cleanup_dest") != "$(stat -c %u:%g:%a -- "$reader_cleanup_backup/$reader_cleanup_name")" ]]; then
        printf 'CFIP_READER_ROLLBACK_FAILED=%s\n' "$reader_cleanup_backup" >&2
        cleanup_failed=1
      fi
      if (( ! cleanup_failed )); then
        printf 'CFIP_READER_ROLLBACK=%s\n' "$reader_cleanup_backup" >&2
      fi
    elif (( rc != 0 )) && [[ -n $reader_cleanup_backup ]]; then
      if ! rm -rf -- "$reader_cleanup_backup"; then
        printf 'CFIP_READER_BACKUP_CLEANUP_FAILED=%s\n' "$reader_cleanup_backup" >&2
        cleanup_failed=1
      fi
    fi
    if [[ -n $reader_cleanup_stage ]] && ! rm -rf -- "$reader_cleanup_stage"; then
      printf 'CFIP_READER_STAGE_CLEANUP_FAILED=%s\n' "$reader_cleanup_stage" >&2
      cleanup_failed=1
    fi
    (( cleanup_failed )) && rc=1
    if (( rc == 0 )) && [[ -n $reader_cleanup_result ]]; then
      printf 'CFIP_READER_DEPLOY=%s\n' "$reader_cleanup_result"
      [[ -z $reader_cleanup_backup ]] || printf 'CFIP_READER_BACKUP=%s\n' "$reader_cleanup_backup"
      printf 'CFIP_READER_RELEASE=%s\nCFIP_READER_SHA256=%s\n' "$reader_cleanup_release" "$reader_cleanup_hash"
    fi
    exit "$rc"
  }
  trap cleanup_reader EXIT; trap 'exit 1' HUP INT TERM
  fetch main/sidecar/approved-reader-release.txt "$stage/manifest" 256
  [[ $(sha256sum "$stage/manifest" | cut -d' ' -f1) == "$READER_MANIFEST_SHA256" ]] || die reader_manifest_digest_mismatch
  mapfile -t manifest <"$stage/manifest"
  [[ ${#manifest[@]} == 3 && ${manifest[0]} =~ ^[0-9a-f]{40}$ && ${manifest[2]} =~ ^previous_sha256=[0-9a-f]{64}$ ]] || die invalid_reader_manifest
  previous=${manifest[2]#previous_sha256=}
  release=${manifest[0]}; hash=${manifest[1]%% *}
  [[ $hash =~ ^[0-9a-f]{64}$ && ${manifest[1]} == "$hash  $name.sh" ]] || die invalid_reader_manifest
  fetch "$release/sidecar/$name.sh" "$stage/new" 32768
  [[ $(sha256sum "$stage/new" | cut -d' ' -f1) == "$hash" ]] || die reader_digest_mismatch
  sh -n "$stage/new"; chmod 0755 "$stage/new"
  lock_sidecar
  [[ -f $export_file ]] || die missing_reserve_export; protected "$export_file"
  current=$(sha256sum "$dest" | cut -d' ' -f1)
  if [[ $current != "$hash" ]]; then
    [[ $current == "$previous" ]] || die unrecognized_reader
    current_meta=$(stat -c '%u:%g:%a' -- "$dest")
    backup=$(mktemp -d "$BACKUPS/reader-XXXXXXXX"); reader_cleanup_backup=$backup
    cp -p -- "$dest" "$backup/$name"
    [[ $(sha256sum "$backup/$name" | cut -d' ' -f1) == "$current" &&
      $(stat -c '%u:%g:%a' -- "$backup/$name") == "$current_meta" ]] || die reader_backup_verification_failed
    replacing=1; reader_cleanup_replacing=1; mv -T -- "$stage/new" "$dest"
  fi
  protected "$dest"
  [[ $(stat -c %a -- "$dest") == 755 && $(sha256sum "$dest" | cut -d' ' -f1) == "$hash" ]] || die reader_metadata_or_digest_mismatch
  runuser -u ollama -- "$dest" | cmp -s - "$export_file" || die reader_postcheck_failed
  check_systemd
  [[ $(systemctl show -p ActiveState --value cfip-sidecar.service) == inactive ]] || die service_busy
  replacing=0; reader_cleanup_replacing=0
  reader_cleanup_result=already_current
  [[ -z $backup ]] || reader_cleanup_result=PASS
  reader_cleanup_release=$release
  reader_cleanup_hash=$hash
)
lock_sidecar() {
  [[ -r /etc/cfip-sidecar/sidecar.env ]] || die missing_sidecar_config
  if grep -Eq '^[[:space:]]*(export[[:space:]]+)?SIDECAR_RUN_DIR=' /etc/cfip-sidecar/sidecar.env; then
    grep -Eq '^SIDECAR_RUN_DIR=/run/cfip-sidecar$' /etc/cfip-sidecar/sidecar.env || die unsupported_run_dir
    [[ $(grep -Ec '^[[:space:]]*(export[[:space:]]+)?SIDECAR_RUN_DIR=' /etc/cfip-sidecar/sidecar.env) == 1 ]] || die ambiguous_run_dir
  fi
  protected "$RUN"; [[ ! -L $RUN/sidecar.lock && ( ! -e $RUN/sidecar.lock || -f $RUN/sidecar.lock ) ]] || die unsafe_lock
  exec 9>>"$RUN/sidecar.lock"; flock -n 9 || die sidecar_busy
  [[ $(systemctl show -p ActiveState --value cfip-sidecar.service) == inactive ]] || die service_busy
}
deploy() (
  local index
  local -a original_hashes
  deploy_cleanup_stage=''
  deploy_cleanup_backup=''
  deploy_cleanup_replacing=0
  deploy_cleanup_original_metadata=()
  deploy_inventory_new=0
  deploy_cleanup_result=''
  check_files
  check_systemd
  protected "$BACKUPS"
  stage=$(mktemp -d "$APP/.maintenance-XXXXXXXX")
  deploy_cleanup_stage=$stage
  backup=''
  replacing=0
  cleanup() {
    rc=$?; cleanup_failed=0; trap - EXIT HUP INT TERM
    if (( deploy_cleanup_replacing )); then
      for index in "${!files[@]}"; do
        file=${files[index]}
        if [[ $file == cfip_inventory.py && $deploy_inventory_new == 1 ]]; then
          if ! rm -f -- "$APP/cfip_inventory.py" || [[ -e $APP/cfip_inventory.py || -L $APP/cfip_inventory.py ]]; then
            printf 'CFIP_ROOT_CHANNEL_ROLLBACK_FILE_FAILED=%s\n' "$file" >&2
            cleanup_failed=1
          fi
          continue
        fi
        if ! cp -p -- "$deploy_cleanup_backup/$file" "$deploy_cleanup_stage/restore"; then
          printf 'CFIP_ROOT_CHANNEL_ROLLBACK_FILE_FAILED=%s\n' "$file" >&2
          cleanup_failed=1
          continue
        fi
        if ! mv -T -- "$deploy_cleanup_stage/restore" "$APP/$file"; then
          printf 'CFIP_ROOT_CHANNEL_ROLLBACK_FILE_FAILED=%s\n' "$file" >&2
          cleanup_failed=1
          continue
        fi
        if ! cmp -s "$APP/$file" "$deploy_cleanup_backup/$file" ||
          [[ $(stat -c '%u:%g:%a' -- "$APP/$file") != "${deploy_cleanup_original_metadata[index]}" ]]; then
          printf 'CFIP_ROOT_CHANNEL_ROLLBACK_FILE_FAILED=%s\n' "$file" >&2
          cleanup_failed=1
        fi
      done
      if (( cleanup_failed )); then
        printf 'CFIP_ROOT_CHANNEL_ROLLBACK_FAILED=%s\n' "$deploy_cleanup_backup" >&2
      else
        printf 'CFIP_ROOT_CHANNEL_ROLLBACK=%s\n' "$deploy_cleanup_backup" >&2
      fi
    elif (( rc != 0 )) && [[ -n $deploy_cleanup_backup ]]; then
      if ! rm -rf -- "$deploy_cleanup_backup"; then
        printf 'CFIP_ROOT_CHANNEL_BACKUP_CLEANUP_FAILED=%s\n' "$deploy_cleanup_backup" >&2
        cleanup_failed=1
      fi
    fi
    if [[ -n $deploy_cleanup_stage ]] && ! rm -rf -- "$deploy_cleanup_stage"; then
      printf 'CFIP_ROOT_CHANNEL_STAGE_CLEANUP_FAILED=%s\n' "$deploy_cleanup_stage" >&2
      cleanup_failed=1
    fi
    (( cleanup_failed )) && rc=1
    if (( rc == 0 )) && [[ -n $deploy_cleanup_result ]]; then
      printf 'CFIP_ROOT_CHANNEL_DEPLOY=%s\n' "$deploy_cleanup_result"
      if [[ -n $deploy_cleanup_backup ]]; then
        printf 'CFIP_ROOT_CHANNEL_BACKUP=%s\nCFIP_ROOT_CHANNEL_RESTARTED=0\n' "$deploy_cleanup_backup"
      fi
    fi
    exit "$rc"
  }
  trap cleanup EXIT
  trap 'exit 1' HUP INT TERM
  fetch main/sidecar/approved-release.txt "$stage/manifest" 350
  mapfile -t manifest <"$stage/manifest"
  if [[ ${#manifest[@]} == 4 ]]; then files+=(cfip_inventory.py); fi
  [[ ${#manifest[@]} == $((${#files[@]}+1)) && ${manifest[0]} =~ ^[0-9a-f]{40}$ ]] || die invalid_release
  release=${manifest[0]}
  for index in "${!files[@]}"; do
    file=${files[index]}; line=${manifest[index+1]}; hash=${line%% *}
    [[ $hash =~ ^[0-9a-f]{64}$ && $line == "$hash  $file" ]] || die invalid_release_manifest
    fetch "$release/sidecar/$file" "$stage/$file" 524288
    [[ $(sha256sum "$stage/$file" | cut -d' ' -f1) == "$hash" ]] || die release_digest_mismatch
    chmod 0755 "$stage/$file"
  done
  syntax "$stage"
  # Use the same inode as the observation job. Refuse unknown local overrides.
  lock_sidecar
  printf 'CFIP_ROOT_CHANNEL_RELEASE=%s\n' "$release"
  local changed=0
  if [[ -L $APP/cfip_inventory.py || -e $APP/cfip_inventory.py ]]; then
    [[ ${#files[@]} == 3 && -f $APP/cfip_inventory.py && -x $APP/cfip_inventory.py ]] || die unexpected_inventory
    protected "$APP/cfip_inventory.py"
  elif [[ ${#files[@]} == 3 ]]; then
    deploy_inventory_new=1
  fi
  for file in "${files[@]}"; do
    cmp -s "$stage/$file" "$APP/$file" || changed=1
  done
  if (( ! changed )); then
    deploy_cleanup_result=already_current; exit 0
  fi
  for index in "${!files[@]}"; do
    file=${files[index]}
    if [[ $file == cfip_inventory.py && $deploy_inventory_new == 1 ]]; then continue; fi
    original_hashes[index]=$(sha256sum "$APP/$file" | cut -d' ' -f1)
    deploy_cleanup_original_metadata[index]=$(stat -c '%u:%g:%a' -- "$APP/$file")
  done
  backup=$(mktemp -d "$BACKUPS/deploy-XXXXXXXX"); deploy_cleanup_backup=$backup
  for index in "${!files[@]}"; do
    file=${files[index]}
    if [[ $file == cfip_inventory.py && $deploy_inventory_new == 1 ]]; then
      printf 'absent\n' >"$backup/cfip_inventory.py.absent"
      continue
    fi
    cp -p -- "$APP/$file" "$backup/$file"
    [[ $(sha256sum "$backup/$file" | cut -d' ' -f1) == "${original_hashes[index]}" &&
      $(stat -c '%u:%g:%a' -- "$backup/$file") == "${deploy_cleanup_original_metadata[index]}" ]] || die backup_verification_failed
  done
  replacing=1; deploy_cleanup_replacing=1
  for file in "${files[@]}"; do mv -T -- "$stage/$file" "$APP/$file"; done
  check_files; syntax "$APP"; check_systemd
  replacing=0; deploy_cleanup_replacing=0
  deploy_cleanup_result=PASS
)
case ${SSH_ORIGINAL_COMMAND:-} in
  'cfip-root-maintenance-v1 status')
    check_files; printf 'CFIP_ROOT_CHANNEL=active\nCFIP_ROOT_CHANNEL_UID=%s\n' "$(id -u)"
    printf 'CFIP_ROOT_CHANNEL_DEPLOY_READER=supported\n'
    printf 'CFIP_ROOT_CHANNEL_DEPLOY_INVENTORY=supported\n'
    if [[ -e $APP/cfip_inventory.py || -L $APP/cfip_inventory.py ]]; then
      [[ -f $APP/cfip_inventory.py && -x $APP/cfip_inventory.py ]] || die unexpected_inventory
      protected "$APP/cfip_inventory.py"
      sha256sum "$APP/cfip_inventory.py"
    else
      printf 'CFIP_INVENTORY_MODULE=absent\n'
    fi
    sha256sum "$0" "$APP/${files[0]}" "$APP/${files[1]}"
    systemctl show -p ActiveState -p Result -p ExecMainStatus cfip-sidecar.service
    systemctl show -p ActiveState -p UnitFileState cfip-sidecar.timer ;;
  'cfip-root-maintenance-v1 self-test')
    check_files; check_systemd; syntax "$APP"; printf 'CFIP_ROOT_CHANNEL_SELFTEST=PASS\n' ;;
  'cfip-root-maintenance-v1 deploy-sidecar') deploy </dev/null ;;
  'cfip-root-maintenance-v1 deploy-reader') deploy_reader </dev/null ;;
  *) die unsupported_command ;;
esac
WRAPPER_BODY
}

channel_directory() {
  local p=$1 mode
  [[ -d $p && ! -L $p && $(stat -c %u:%g -- "$p") == 0:0 ]] || return 1
  mode=$(stat -c %a -- "$p"); (( (8#$mode & 022) == 0 ))
}

lock_channel() {
  local operation=$1 p mode lock_file=$BACKUPS/upgrade.lock
  [[ $(id -u) == 0 && $(hostname -s) == ollama-server ]] || { echo CFIP_READER_CHANNEL_BLOCKED=wrong_host_or_user >&2; exit 1; }
  for p in /usr /usr/local /usr/local/sbin /var /var/backups; do
    channel_directory "$p" || { echo CFIP_READER_CHANNEL_BLOCKED=unsafe_directory >&2; exit 1; }
  done
  if [[ $operation == install && ! -e $BACKUPS && ! -L $BACKUPS ]]; then
    mkdir -m 0700 -- "$BACKUPS" || [[ -d $BACKUPS ]]
  fi
  channel_directory "$BACKUPS" || { echo CFIP_READER_CHANNEL_BLOCKED=unsafe_directory >&2; exit 1; }
  [[ ! -L $lock_file && ( ! -e $lock_file || -f $lock_file ) ]] || { echo CFIP_READER_CHANNEL_BLOCKED=unsafe_upgrade_lock >&2; exit 1; }
  if [[ -e $lock_file ]]; then
    [[ $(stat -c %u:%g -- "$lock_file") == 0:0 ]] || { echo CFIP_READER_CHANNEL_BLOCKED=unsafe_upgrade_lock_owner >&2; exit 1; }
    mode=$(stat -c %a -- "$lock_file"); (( (8#$mode & 022) == 0 )) || { echo CFIP_READER_CHANNEL_BLOCKED=unsafe_upgrade_lock_permissions >&2; exit 1; }
  fi
  exec 8>>"$lock_file"; flock -n 8 || { echo CFIP_READER_CHANNEL_BLOCKED=upgrade_busy >&2; exit 1; }
}

# Upgrade only the already registered dispatcher. Keep its SSH key and sudo rule intact.
upgrade_channel() (
  local mode current current_meta backup='' replacing=0 stage cmd
  upgrade_cleanup_stage=''
  upgrade_cleanup_backup=''
  upgrade_cleanup_replacing=0
  upgrade_cleanup_success=0
  for cmd in runuser sudo flock sha256sum stat cmp mv cp chmod rm cut mktemp cat bash env python3 systemctl; do
    command -v "$cmd" >/dev/null || { printf 'CFIP_READER_CHANNEL_BLOCKED=missing_dependency_%s\n' "$cmd" >&2; exit 1; }
  done
  lock_channel upgrade
  [[ -f $WRAPPER && ! -L $WRAPPER && -x $WRAPPER && $(stat -c %u:%g -- "$WRAPPER") == 0:0 ]] || exit 1
  mode=$(stat -c %a -- "$WRAPPER"); (( (8#$mode & 022) == 0 )) || exit 1
  stage=$(mktemp -d /usr/local/sbin/.cfip-wrapper-XXXXXXXX)
  upgrade_cleanup_stage=$stage
  cleanup_upgrade() {
    local rc=$? cleanup_failed=0; trap - EXIT HUP INT TERM
    if (( upgrade_cleanup_replacing )); then
      if ! cp -p -- "$upgrade_cleanup_backup/wrapper" "$upgrade_cleanup_stage/restore" || ! mv -T -- "$upgrade_cleanup_stage/restore" "$WRAPPER" \
        || ! cmp -s "$WRAPPER" "$upgrade_cleanup_backup/wrapper" \
        || [[ $(stat -c %u:%g:%a -- "$WRAPPER") != "$(stat -c %u:%g:%a -- "$upgrade_cleanup_backup/wrapper")" ]]; then
        printf 'CFIP_CHANNEL_ROLLBACK_FAILED=%s\n' "$upgrade_cleanup_backup" >&2
        cleanup_failed=1
      fi
      if (( ! cleanup_failed )); then
        printf 'CFIP_CHANNEL_ROLLBACK=%s\n' "$upgrade_cleanup_backup" >&2
      fi
    elif (( rc != 0 )) && [[ -n $upgrade_cleanup_backup ]]; then
      if ! rm -rf -- "$upgrade_cleanup_backup"; then
        printf 'CFIP_CHANNEL_BACKUP_CLEANUP_FAILED=%s\n' "$upgrade_cleanup_backup" >&2
        cleanup_failed=1
      fi
    fi
    if [[ -n $upgrade_cleanup_stage ]] && ! rm -rf -- "$upgrade_cleanup_stage"; then
      printf 'CFIP_CHANNEL_STAGE_CLEANUP_FAILED=%s\n' "$upgrade_cleanup_stage" >&2
      cleanup_failed=1
    fi
    (( cleanup_failed )) && rc=1
    if (( rc == 0 && upgrade_cleanup_success )); then
      [[ -z $upgrade_cleanup_backup ]] || printf 'CFIP_CHANNEL_BACKUP=%s\n' "$upgrade_cleanup_backup"
      echo CFIP_ROOT_CHANNEL_UPGRADE=PASS
    fi
    exit "$rc"
  }
  trap cleanup_upgrade EXIT; trap 'exit 1' HUP INT TERM
  wrapper_body >"$stage/new"; bash -n "$stage/new"; chmod 0755 "$stage/new"
  if ! cmp -s "$stage/new" "$WRAPPER"; then
    current=$(sha256sum "$WRAPPER" | cut -d' ' -f1)
    [[ $current == "$LEGACY_WRAPPER_SHA256" || $current == "$DEPLOYED_WRAPPER_SHA256" ]] || { echo CFIP_READER_CHANNEL_BLOCKED=unrecognized_wrapper >&2; exit 1; }
    current_meta=$(stat -c '%u:%g:%a' -- "$WRAPPER")
    backup=$(mktemp -d "$BACKUPS/upgrade-XXXXXXXX"); upgrade_cleanup_backup=$backup
    cp -p -- "$WRAPPER" "$backup/wrapper"
    [[ $(sha256sum "$backup/wrapper" | cut -d' ' -f1) == "$current" &&
      $(stat -c '%u:%g:%a' -- "$backup/wrapper") == "$current_meta" ]] || { echo CFIP_READER_CHANNEL_BLOCKED=wrapper_backup_verification_failed >&2; exit 1; }
    replacing=1; upgrade_cleanup_replacing=1; mv -T -- "$stage/new" "$WRAPPER"
  fi
  [[ $(stat -c %u:%g:%a -- "$WRAPPER") == 0:0:755 ]] || { echo CFIP_READER_CHANNEL_BLOCKED=wrapper_metadata_mismatch >&2; exit 1; }
  for op in status self-test; do
    runuser -u ollama -- env SSH_ORIGINAL_COMMAND="cfip-root-maintenance-v1 $op" /usr/bin/sudo -n "$WRAPPER"
  done
  replacing=0; upgrade_cleanup_replacing=0
  upgrade_cleanup_success=1
)

install_channel() (
  for cmd in runuser visudo sudo ssh-keygen curl flock python3 systemctl; do command -v "$cmd" >/dev/null; done
  lock_channel install
  for path in /etc /etc/sudoers.d; do channel_directory "$path" || exit 1; done
  local fresh=0 backup key_result
  install_cleanup_fresh=0
  install_cleanup_backup=''
  backup=$(mktemp -d "$BACKUPS/bootstrap-XXXXXXXX")
  install_cleanup_backup=$backup
  trap 'rm -rf -- "$install_cleanup_backup"' EXIT
  wrapper_body >"$backup/new-wrapper"; bash -n "$backup/new-wrapper"
  command_line="from=\"192.168.1.140\",restrict,command=\"/usr/bin/sudo -n $WRAPPER\" $MAINT_PUBLIC_KEY"
  # Read and change the user's SSH file as that user, never with root filesystem privileges.
  runuser -u ollama -- cat "$AUTH" >"$backup/authorized_keys"
  printf '%s\n' "Defaults!$WRAPPER env_keep += \"SSH_ORIGINAL_COMMAND\"" "Defaults!$WRAPPER !use_pty" \
    "ollama ALL=(root) NOPASSWD: $WRAPPER \"\"" >"$backup/new-sudoers"
  visudo -cf "$backup/new-sudoers" >/dev/null
  if [[ ! -e $WRAPPER && ! -L $WRAPPER && ! -e $SUDOERS && ! -L $SUDOERS ]]; then
    fresh=1; install_cleanup_fresh=1
  elif [[ -L $WRAPPER || ! -f $WRAPPER || -L $SUDOERS || ! -f $SUDOERS ]] ||
    [[ $(stat -c %u:%g:%a -- "$WRAPPER") != 0:0:755 || $(stat -c %u:%g:%a -- "$SUDOERS") != 0:0:440 ]] ||
    ! cmp -s "$backup/new-wrapper" "$WRAPPER" || ! cmp -s "$backup/new-sudoers" "$SUDOERS"; then
    echo CFIP_ROOT_CHANNEL_BLOCKED=unrecognized_installation >&2; exit 1
  fi
  rollback() {
    rc=$?; trap - EXIT HUP INT TERM
    if (( rc && install_cleanup_fresh )); then
      rm -f -- "$SUDOERS" "$WRAPPER" || { echo CFIP_ROOT_CHANNEL_BOOTSTRAP_ROLLBACK_FAILED >&2; exit 1; }
      printf 'CFIP_ROOT_CHANNEL_BOOTSTRAP_ROLLBACK=%s\n' "$install_cleanup_backup" >&2
    elif (( rc )); then
      rm -rf -- "$install_cleanup_backup"
    fi
    exit "$rc"
  }
  trap rollback EXIT; trap 'exit 1' HUP INT TERM
  if (( fresh )); then
    install -o root -g root -m 0755 "$backup/new-wrapper" "$WRAPPER"
    install -o root -g root -m 0440 "$backup/new-sudoers" "$SUDOERS"
  fi
  visudo -c >/dev/null
  for op in status self-test; do
    runuser -u ollama -- env SSH_ORIGINAL_COMMAND="cfip-root-maintenance-v1 $op" \
      /usr/bin/sudo -n "$WRAPPER" >/dev/null
  done
  # Last mutation is atomic. On a refusal the original SSH file stays in place.
  key_result=$(runuser -u ollama -- python3 -I - "$AUTH" "$command_line" <<'PY'
import os, pathlib, stat, sys, tempfile
path = pathlib.Path(sys.argv[1]); key = sys.argv[2].encode('ascii')
if path.is_symlink() or not path.is_file() or path.stat().st_uid != os.getuid():
    sys.exit('authorized_keys_unsafe')
with path.open('rb') as handle:
    data = handle.read(); original = os.fstat(handle.fileno())
blob = key.split()[-2]
matches = [line for line in data.splitlines() if blob in line.split()]
if matches == [key]:
    print('CFIP_ROOT_CHANNEL_KEY=already_present'); sys.exit(0)
if matches:
    sys.exit('maintenance_key_has_conflicting_options')
fd, tmp = tempfile.mkstemp(dir=path.parent)
try:
    with os.fdopen(fd, 'wb') as handle:
        os.fchmod(handle.fileno(), stat.S_IMODE(original.st_mode) & 0o600)
        handle.write(data + (b'\n' if data and not data.endswith(b'\n') else b'') + key + b'\n')
        handle.flush(); os.fsync(handle.fileno())
    if path.is_symlink() or not os.path.samestat(path.stat(), original) or path.read_bytes() != data:
        sys.exit('authorized_keys_changed')
    os.replace(tmp, path)
finally:
    pathlib.Path(tmp).unlink(missing_ok=True)
print('CFIP_ROOT_CHANNEL_KEY=installed')
PY
  )
  trap - EXIT HUP INT TERM
  printf '%s\n' "$key_result"
  if [[ $fresh == 0 && $key_result == CFIP_ROOT_CHANNEL_KEY=already_present ]]; then
    rm -rf -- "$backup"
  else
    printf 'CFIP_ROOT_CHANNEL_BACKUP=%s\n' "$backup"
  fi
  printf 'CFIP_ROOT_CHANNEL_INSTALL=PASS\nCFIP_ROOT_CHANNEL_RESTARTED=0\n'
)
case ${1:-} in
  --self-test) wrapper_body | bash -n; printf 'CFIP_ROOT_CHANNEL_BOOTSTRAP_SELFTEST=PASS\n' ;;
  upgrade-channel) upgrade_channel ;;
  install) install_channel ;;
  *) exit 64 ;;
esac
