#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(CDPATH= cd "$(dirname "$0")" && pwd)"
REPO_ROOT="${MYSCOUTEE_PACKAGING_PROJECT_ROOT:-$(CDPATH= cd "${SCRIPT_DIR}/../.." && pwd)}"
TRANSPORT_SCRIPT="${SCRIPT_DIR}/remote-transport.sh"
VERIFY_RELEASE_SCRIPT="${SCRIPT_DIR}/verify-release.sh"

usage() {
  cat >&2 <<'USAGE'
Usage:
  npm --prefix config/packaging run client -- install [path/to/myscoutee.deb]
  npm --prefix config/packaging run client -- install GITHUB_RELEASE_DEB_URL

For a GitHub URL, SSH starts the installed host client. The host checks the
signed metadata, downloads the DEB and backs up the existing deployment.

The local target config is gitignored:
  config/packaging/client-tools/install.env

Override the config path with:
  CONFIG_FILE=/path/to/install.env npm --prefix config/packaging run client -- install [path/to/myscoutee.deb]

This is a thin client wrapper. It uploads and installs the package, then calls
the qualification command shipped inside that package. Public deployment
verification remains a separate external command under verify-deployment.

GitHub URLs require the independently pinned RELEASE_PUBLIC_KEY_FINGERPRINT.
LOCAL_SIGNING_REPOSITORY and LOCAL_SIGNING_KEY_PATH optionally enable laptop
approval of checksum-only releases from one repository. Signed local files
also require RELEASE_MANIFEST_PATH and RELEASE_PUBLIC_KEY_PATH.
Locally built unsigned packages require the
explicit ALLOW_UNSIGNED_LOCAL_PACKAGE=true development override.
USAGE
}

fail() {
  echo "fail $1" >&2
  exit 1
}

# Same package-owned identity as the signed-artifact verifier. The client
# archive carries this policy beside the scripts; source checkouts use scripts/.
source "${SCRIPT_DIR}/client-project.sh"
client_project_setup "$SCRIPT_DIR" || fail "select a project with the packaging CLI"
POLICY_DIRECTORY="$CLIENT_PROJECT_POLICY_DIRECTORY"
release_project_load "${POLICY_DIRECTORY}" "$(id -u)" || fail "invalid client project policy"

is_truthy() {
  case "$1" in
    1|true|TRUE|True|yes|YES|Yes|on|ON|On|enabled|ENABLED|Enabled)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

latest_deb() {
  for candidate_dir in \
    "${SCRIPT_DIR}" \
    "${SCRIPT_DIR}/.." \
    "${REPO_ROOT}/build/packaging/dist"; do
    [ -d "$candidate_dir" ] || continue
    find "$candidate_dir" -maxdepth 1 -type f \
      -name "${RELEASE_PROJECT_NAME}_*_*.deb" -printf '%T@ %p\n' 2>/dev/null
  done \
    | sort -nr \
    | awk 'NR == 1 { print $2 }'
}

CONFIG_DIRECTORY="$CLIENT_PROJECT_CONFIG_DIRECTORY"
CONFIG_FILE="${CONFIG_FILE:-${CONFIG_DIRECTORY}/install.env}"
if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  usage
  exit 0
fi
local_install=false
approval=()
if [[ "${1:-}" == --local ]]; then
  [[ $# == 3 || $# == 7 ]] || fail "invalid host installation arguments"
  local_install=true
  DEB_PATH="$2"
  RELEASE_PUBLIC_KEY_FINGERPRINT="$3"
  approval=("${@:4}")
else
  [ -f "$CONFIG_FILE" ] || fail "config file not found: $CONFIG_FILE"
  [ -f "$TRANSPORT_SCRIPT" ] || fail "transport helper not found: $TRANSPORT_SCRIPT"
  . "$CONFIG_FILE"
  . "$TRANSPORT_SCRIPT"
fi

run_on_target() {
  if [[ "$local_install" == true ]]; then
    "$@"
  else
    remote_transport_run_root "$@"
  fi
}

fetch_release_file() {
  curl --disable --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --max-filesize "$3" --output "$2" -- "$1"
}

validate_release_url() {
  local url="$1" directory="${1%/*}" filename="${1##*/}"
  [[ "$url" =~ ^https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_-]+/releases/download/v[0-9.]+/[A-Za-z0-9_.-]+\.deb$ ]] \
    || fail "expected a GitHub release DEB URL"
  deb_version="${filename#"${RELEASE_PROJECT_NAME}_"}"
  deb_version="${deb_version%_amd64.deb}"
  release_project_parse_deb "$deb_version" &&
    [[ "$filename" == "${RELEASE_PROJECT_NAME}_${deb_version}_amd64.deb" && "${directory##*/}" == "v$RELEASE_PRODUCT_VERSION" ]] \
    || fail "GitHub release tag, product or Debian filename mismatch"
}

# Bind approval to the exact URL as well as the bytes. This is not a vendor
# package signature and cannot be replayed as one by the Operator updater.
approval_message() {
  printf '%s\n' myscoutee-install-approval-v1 "$DEB_PATH" "$1" "$2"
}

prepare_approval() {
  local repo="${DEB_PATH#https://github.com/}" filename="${DEB_PATH##*/}"
  local tag="v$RELEASE_PRODUCT_VERSION" metadata size hash key mode
  repo="${repo%%/releases/*}"
  [[ -n "${LOCAL_SIGNING_REPOSITORY:-}" && "$repo" == "$LOCAL_SIGNING_REPOSITORY" ]] || return 0
  # A failed request (including 404) is never evidence of an unsigned release.
  fetch_release_file "https://api.github.com/repos/$repo/releases/tags/$tag" "$approval_dir/release" 4194304
  metadata="$(jq -er --arg tag "$tag" --arg url "$DEB_PATH" '
    select(.tag_name == $tag and .draft == false and (.assets | type == "array")) |
    if any(.assets[]; .name | test("-release_.*[.]json$|^release-public[.]pem$|^myscoutee-update.*[.]json$"))
    then "signed"
    else [.assets[] | select(.browser_download_url == $url and .state == "uploaded")] |
      select(length == 1) | .[0] | [.size, .digest] | @tsv end' "$approval_dir/release")" \
    || fail "invalid or incomplete GitHub release"
  [[ "$metadata" != signed ]] || return 0
  read -r size hash <<< "$metadata"
  [[ "$size" =~ ^[1-9][0-9]*$ && "$hash" =~ ^sha256:[0-9a-f]{64}$ ]] || fail "invalid GitHub package digest"
  fetch_release_file "$DEB_PATH.sha256" "$approval_dir/checksum" 512
  printf '%s  %s\n' "${hash#sha256:}" "$filename" | cmp -s - "$approval_dir/checksum" \
    || fail "GitHub checksum does not match the release asset"
  key="${LOCAL_SIGNING_KEY_PATH:?Local signing requires LOCAL_SIGNING_KEY_PATH}"
  [[ -f "$key" && ! -L "$key" ]] || fail "invalid local signing key file"
  mode="$(stat -c %a "$key")"
  (( (8#$mode & 077) == 0 )) || fail "local signing key must be private"
  openssl pkey -in "$key" -passin pass: -pubout -outform DER -out "$approval_dir/public.der"
  check_approval_key "$approval_dir/public.der"
  approval_message "$size" "$hash" > "$approval_dir/message"
  openssl pkeyutl -sign -inkey "$key" -passin pass: -rawin -in "$approval_dir/message" -out "$approval_dir/signature"
  approval=("$size" "$hash" "$(base64 -w0 "$approval_dir/public.der")" "$(base64 -w0 "$approval_dir/signature")")
}

check_approval_key() {
  [[ "$(stat -c %s "$1")" == 44 && "$(od -An -tx1 -N12 "$1" | tr -d ' \n')" == 302a300506032b6570032100 &&
     "sha256:$(sha256sum "$1" | cut -d' ' -f1)" == "$RELEASE_PUBLIC_KEY_FINGERPRINT" ]] \
    || fail "local signing key does not match the pinned Ed25519 fingerprint"
}

download_release() {
  local url="$1" directory="${1%/*}" filename="${1##*/}" metadata tag expected size hash
  download_dir="$(mktemp -d /tmp/"$RELEASE_PROJECT_NAME"-install.XXXXXXXX)"
  trap 'rm -rf -- "$download_dir"' EXIT
  if (( ${#approval[@]} )); then
    size="${approval[0]}"
    hash="${approval[1]}"
    [[ "$size" =~ ^[1-9][0-9]*$ && "$hash" =~ ^sha256:[0-9a-f]{64}$ ]] || fail "invalid approval"
    printf %s "${approval[2]}" | base64 -d > "$download_dir/public.der"
    check_approval_key "$download_dir/public.der"
    printf %s "${approval[3]}" | base64 -d > "$download_dir/signature"
    approval_message "$size" "$hash" > "$download_dir/message"
    openssl pkeyutl -verify -pubin -keyform DER -inkey "$download_dir/public.der" -rawin \
      -in "$download_dir/message" -sigfile "$download_dir/signature" >/dev/null || fail "invalid installation approval"
  else
    RELEASE_MANIFEST_PATH="$download_dir/manifest.json"
    RELEASE_PUBLIC_KEY_PATH="$download_dir/release-public.pem"
    fetch_release_file "$directory/${RELEASE_PROJECT_NAME}-release_${deb_version}.json" "$RELEASE_MANIFEST_PATH" 65536
    fetch_release_file "$directory/release-public.pem" "$RELEASE_PUBLIC_KEY_PATH" 4096
    metadata="$("$VERIFY_RELEASE_SCRIPT" --deb-metadata "$RELEASE_MANIFEST_PATH" \
      "$RELEASE_PUBLIC_KEY_PATH" "$RELEASE_PUBLIC_KEY_FINGERPRINT")"
    read -r tag expected size hash <<< "$metadata"
    [[ "$tag" == "$RELEASE_PRODUCT_VERSION" && "$expected" == "$filename" ]] || fail "unexpected signed release"
  fi
  DEB_PATH="$download_dir/$filename"
  fetch_release_file "$url" "$DEB_PATH" "$size"
  [[ "$(stat -c %s "$DEB_PATH")" == "$size" && "sha256:$(sha256sum "$DEB_PATH" | cut -d' ' -f1)" == "$hash" ]] \
    || fail "download does not match signed release"
}

REMOTE_HOST="${REMOTE_HOST:-}"
REMOTE_USER="${REMOTE_USER:-}"
REMOTE_DEB_PATH="${REMOTE_DEB_PATH:-/tmp/${RELEASE_PROJECT_NAME}.deb}"
RUN_APT_UPDATE="${RUN_APT_UPDATE:-false}"
START_SERVICE="${START_SERVICE:-true}"
STOP_ON_FAILURE="${STOP_ON_FAILURE:-true}"
QUALIFY_TIMEOUT_SECONDS="${QUALIFY_TIMEOUT_SECONDS:-300}"
ALLOW_DOWNGRADE="${ALLOW_DOWNGRADE:-false}"
ALLOW_UNSIGNED_LOCAL_PACKAGE="${ALLOW_UNSIGNED_LOCAL_PACKAGE:-false}"
RELEASE_MANIFEST_PATH="${RELEASE_MANIFEST_PATH:-}"
RELEASE_PUBLIC_KEY_PATH="${RELEASE_PUBLIC_KEY_PATH:-}"
RELEASE_PUBLIC_KEY_FINGERPRINT="${RELEASE_PUBLIC_KEY_FINGERPRINT:-}"
VERIFY_DEPLOYMENT_URL="${VERIFY_DEPLOYMENT_URL:-}"
DEB_PATH="${DEB_PATH:-${1:-}}"
DEPLOYMENT_VERIFIER=""

if [[ "$local_install" == true || "$DEB_PATH" == https://* ]]; then
  validate_release_url "$DEB_PATH"
  [[ "$RELEASE_PUBLIC_KEY_FINGERPRINT" =~ ^sha256:[0-9a-f]{64}$ ]] || fail "trusted release fingerprint required"
  if [[ "$local_install" == false ]]; then
    approval_dir="$(mktemp -d)"
    trap 'rm -rf -- "$approval_dir"; remote_transport_cleanup' EXIT
    prepare_approval
    remote_transport_setup "$CONFIG_FILE"
    remote_transport_run_root "/usr/share/$RELEASE_PROJECT_NAME/client-tools/install.sh" \
      --local "$DEB_PATH" "$RELEASE_PUBLIC_KEY_FINGERPRINT" "${approval[@]}"
    exit 0
  fi
  download_release "$DEB_PATH"
fi

if [ -f "${SCRIPT_DIR}/verify-deployment/run.mjs" ]; then
  deployment_verifier_dir="$(
    CDPATH= cd "${SCRIPT_DIR}/verify-deployment" && pwd
  )"
  DEPLOYMENT_VERIFIER="${deployment_verifier_dir}/run.mjs"
elif [ -f "${SCRIPT_DIR}/../verify-deployment/run.mjs" ]; then
  deployment_verifier_dir="$(
    CDPATH= cd "${SCRIPT_DIR}/../verify-deployment" && pwd
  )"
  DEPLOYMENT_VERIFIER="${deployment_verifier_dir}/run.mjs"
elif [ -f "${SCRIPT_DIR}/../verification/public/run.mjs" ]; then
  DEPLOYMENT_VERIFIER="$(CDPATH= cd "${SCRIPT_DIR}/../verification/public" && pwd)/run.mjs"
fi

if [ -z "$DEB_PATH" ]; then
  DEB_PATH="$(latest_deb)"
fi
[ -n "$DEB_PATH" ] \
  || fail "DEB_PATH is not set and no deb was found beside the helper or under build/packaging/dist"
[ -f "$DEB_PATH" ] || fail "deb file not found: $DEB_PATH"
printf '%s\n' "$REMOTE_DEB_PATH" \
  | grep -Eq '^/tmp/[A-Za-z0-9][A-Za-z0-9._-]*\.deb$' \
  || fail "REMOTE_DEB_PATH must be a simple absolute .deb path directly under /tmp"
case "$QUALIFY_TIMEOUT_SECONDS" in
  ""|*[!0-9]*)
    fail "QUALIFY_TIMEOUT_SECONDS must be numeric"
    ;;
esac
if [ "$QUALIFY_TIMEOUT_SECONDS" -lt 1 ] \
    || [ "$QUALIFY_TIMEOUT_SECONDS" -gt 9999 ]; then
  fail "QUALIFY_TIMEOUT_SECONDS must be between 1 and 9999"
fi
if [ -n "$VERIFY_DEPLOYMENT_URL" ]; then
  case "$VERIFY_DEPLOYMENT_URL" in
    https://*)
      ;;
    *)
      fail "VERIFY_DEPLOYMENT_URL must use https://"
      ;;
  esac
fi

command -v dpkg-deb >/dev/null 2>&1 \
  || fail "dpkg-deb is required to inspect ${DEB_PATH}"
PACKAGE_NAME="$(dpkg-deb -f "$DEB_PATH" Package)"
PACKAGE_VERSION="$(dpkg-deb -f "$DEB_PATH" Version)"
[ "$PACKAGE_NAME" = "$RELEASE_PROJECT_NAME" ] \
  || fail "expected package ${RELEASE_PROJECT_NAME}, got ${PACKAGE_NAME:-missing}"
release_project_parse_deb "$PACKAGE_VERSION" || fail "invalid Debian version or server variant"
dpkg --validate-version "$PACKAGE_VERSION" >/dev/null 2>&1 \
  || fail "invalid Debian package version: ${PACKAGE_VERSION}"

release_verification_configured=false
for release_value in \
  "$RELEASE_MANIFEST_PATH" \
  "$RELEASE_PUBLIC_KEY_PATH" \
  "$RELEASE_PUBLIC_KEY_FINGERPRINT"; do
  if [ -n "$release_value" ]; then
    release_verification_configured=true
  fi
done
if [[ "$local_install" == true ]]; then
  [[ "${DEB_PATH##*/}" == "${PACKAGE_NAME}_${PACKAGE_VERSION}_$(dpkg-deb -f "$DEB_PATH" Architecture).deb" ]] \
    || fail "downloaded Debian identity mismatch"
elif [ "$release_verification_configured" = true ]; then
  [ -n "$RELEASE_MANIFEST_PATH" ] \
    || fail "RELEASE_MANIFEST_PATH is required for signed release verification"
  [ -n "$RELEASE_PUBLIC_KEY_PATH" ] \
    || fail "RELEASE_PUBLIC_KEY_PATH is required for signed release verification"
  [ -n "$RELEASE_PUBLIC_KEY_FINGERPRINT" ] \
    || fail "RELEASE_PUBLIC_KEY_FINGERPRINT is required for signed release verification"
  [ -x "$VERIFY_RELEASE_SCRIPT" ] \
    || fail "release verifier is missing or not executable: $VERIFY_RELEASE_SCRIPT"
  "$VERIFY_RELEASE_SCRIPT" \
    "$DEB_PATH" \
    "$RELEASE_MANIFEST_PATH" \
    "$RELEASE_PUBLIC_KEY_PATH" \
    "$RELEASE_PUBLIC_KEY_FINGERPRINT"
elif is_truthy "$ALLOW_UNSIGNED_LOCAL_PACKAGE"; then
  echo "WARNING: using the explicit unsigned local-package development override." >&2
else
  fail "unsigned package refused; configure release verification or set ALLOW_UNSIGNED_LOCAL_PACKAGE=true only for a local build"
fi

if [[ "$local_install" == true ]]; then
  REMOTE_DEB_PATH="$DEB_PATH"
  installed_version="$(dpkg-query -W -f='${Version}' "$RELEASE_PROJECT_NAME")"
else
  remote_transport_setup "$CONFIG_FILE"
  trap remote_transport_cleanup EXIT
  echo "Target: ${REMOTE_TRANSPORT_TARGET}"
  echo "Config: ${CONFIG_FILE}"
  installed_version="$(
    remote_transport_run sh -c \
      "dpkg-query -W -f='\${Version}' '${RELEASE_PROJECT_NAME}' 2>/dev/null || true"
  )"
fi
echo "Debian package: ${DEB_PATH}"
echo "Package: ${PACKAGE_NAME} ${PACKAGE_VERSION}"
echo "Remote path: ${REMOTE_DEB_PATH}"

installed_product=
if [ -z "$installed_version" ]; then
  echo "Remote package state: fresh install"
else
  installed_product="$(release_project_parse_deb "$installed_version" && printf '%s' "$RELEASE_PRODUCT_VERSION")" \
    || fail "invalid installed Debian version"
  echo "Remote package state: ${installed_version} -> ${PACKAGE_VERSION}"
fi

# Language suffixes select a build. Only the product version orders upgrades.
if [[ -n "$installed_product" ]] && dpkg --compare-versions \
    "${installed_product/-/\~}" gt "${RELEASE_PRODUCT_VERSION/-/\~}"; then
  if ! is_truthy "$ALLOW_DOWNGRADE"; then
    fail "refusing downgrade ${installed_version} -> ${PACKAGE_VERSION}; set ALLOW_DOWNGRADE=true explicitly"
  fi
fi

if [[ "$local_install" == true ]]; then
  env MYSCOUTEE_BACKUP_REQUIRE_COMPLETE=true "${RELEASE_PROJECT_ROOT}/packaging/scripts/backup-production.sh"
else
  echo "Uploading Debian package..."
  remote_transport_scp "$DEB_PATH" "$REMOTE_DEB_PATH"
fi

if is_truthy "$RUN_APT_UPDATE"; then
  echo "Refreshing remote APT metadata..."
  run_on_target apt-get update
fi

if [ "$installed_product" = "$RELEASE_PRODUCT_VERSION" ]; then
  echo "Refreshing same-version package payload..."
  run_on_target dpkg --unpack "$REMOTE_DEB_PATH"
  echo "Resolving dependencies and configuring package..."
  run_on_target \
    env DEBIAN_FRONTEND=noninteractive \
    apt-get -f install -y --no-remove
else
  echo "Installing package..."
  set -- env DEBIAN_FRONTEND=noninteractive apt-get install -y
  if [ -n "$installed_version" ] && is_truthy "$ALLOW_DOWNGRADE"; then
    set -- "$@" --allow-downgrades
  fi
  set -- "$@" "$REMOTE_DEB_PATH"
  run_on_target "$@"
fi

qualification_mode="check"
if is_truthy "$START_SERVICE"; then
  qualification_mode="restart-and-check"
fi
set -- \
  "${RELEASE_PROJECT_ROOT}/packaging/scripts/qualify-deployment.sh" \
  "$qualification_mode" \
  --expected-version "$PACKAGE_VERSION" \
  --timeout-seconds "$QUALIFY_TIMEOUT_SECONDS"
if ! is_truthy "$STOP_ON_FAILURE"; then
  set -- "$@" --leave-running-on-failure
fi

echo "Running package-provided deployment qualification..."
run_on_target "$@"

run_on_target "${RELEASE_PROJECT_ROOT}/packaging/scripts/record-installed-package.sh" "$REMOTE_DEB_PATH"

echo "Install and host qualification passed."
if [ -n "$VERIFY_DEPLOYMENT_URL" ]; then
  echo "Run the separate external deployment verification from this client:"
  if [ -n "$DEPLOYMENT_VERIFIER" ]; then
    if [ -n "${MYSCOUTEE_PACKAGING_PROJECT_ROOT:-}" ]; then
      echo "  npm --prefix \"${MYSCOUTEE_PACKAGING_PROJECT_ROOT}/config/packaging\" run verify -- --url ${VERIFY_DEPLOYMENT_URL} --expected-version ${RELEASE_PRODUCT_VERSION}"
    else
      echo "  node \"${DEPLOYMENT_VERIFIER}\" --url ${VERIFY_DEPLOYMENT_URL} --expected-version ${RELEASE_PRODUCT_VERSION}"
    fi
  else
    echo "  deployment verifier missing; expected verify-deployment/run.mjs beside the client tools"
  fi
else
  echo "External deployment verification was not run; set VERIFY_DEPLOYMENT_URL and invoke verify-deployment separately."
fi
