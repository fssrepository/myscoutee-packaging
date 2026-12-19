#!/usr/bin/env bash
# Source-checkout release data. Values remain data; never evaluate JSON as shell.
release_config_load() {
  local project="$1" source policy
  source="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
  policy="${project}/config/packaging/release/settings.json"
  RELEASE_SETTINGS="$(jq -es '
    if all(.[]; type == "object" and .schemaVersion == 1)
    then reduce .[] as $item ({}; . * $item)
    else error("Invalid release settings") end
  ' "${source}/defaults.json" "$policy")" || return 1
  local -a debian_inputs=("${source}/../../debian/defaults.json")
  if [[ -f "${project}/config/packaging/debian/lifecycle.json" ]]; then
    debian_inputs+=("${project}/config/packaging/debian/lifecycle.json")
  fi
  RELEASE_DEBIAN_SETTINGS="$(jq -es '.[0].lifecycle * (.[1] // {})' "${debian_inputs[@]}")" || return 1
}

release_backend_language() {
  local language="${SERVER_LANGUAGE:-}"
  if [[ -z "$language" && -f "$1/.env" ]]; then
    language="$(sed -n 's/^SERVER_LANGUAGE=//p' "$1/.env" | head -n 1)"
  fi
  case "${language:-java}" in
    java|go|rust) printf '%s\n' "${language:-java}" ;;
    *) echo "Unsupported SERVER_LANGUAGE=$language. Available: java, go, rust." >&2; return 2 ;;
  esac
}

release_build_backend() (
  local language
  language="$(release_backend_language "$1")" || return
  cd -- "$1" || return
  case "$language" in
    java)
      cd -- app/java || return
      ./gradlew "$(release_config_value .build.backendTask)"
      ;;
    go|rust)
      # Build the pinned server submodule with the same isolated inputs as Compose.
      docker buildx build --target artifact \
        --build-arg "SERVER_LANGUAGE=$language" \
        --build-context "server-base=../../myscoutee-base/server/$language" \
        --file docker/images/server/native/e2e/Dockerfile \
        --output "type=local,dest=app/$language/build/libs" .
      ;;
  esac
)

release_frontend_directory() {
  local project="$1" path=frontend
  if [[ -n "${MYSCOUTEE_FRONTEND_DIR:-}" ]]; then
    printf '%s\n' "$MYSCOUTEE_FRONTEND_DIR"
    return
  fi
  if [[ -f "$project/.gitmodules" ]]; then
    path="$(git config --file "$project/.gitmodules" --get submodule.frontend.path)" || return 1
  fi
  printf '%s/%s\n' "$project" "$path"
}

release_image_compatibility() {
  local policy="$1/config/ci/project.json" versions="${MYSCOUTEE_COMPATIBLE_PACKAGE_VERSIONS:-}"
  if [[ ! -v MYSCOUTEE_COMPATIBLE_PACKAGE_VERSIONS && -f "$policy" ]]; then
    versions="$(jq -er '.variables.MYSCOUTEE_COMPATIBLE_PACKAGE_VERSIONS // "" | strings' "$policy")" || return 1
  fi
  local version='[0-9]+\.[0-9]+\.[0-9]+(-qa\.[0-9]+)?'
  if [[ -n "$versions" && ! "$versions" =~ ^${version}(,${version})*$ ]]; then
    echo 'Invalid MYSCOUTEE_COMPATIBLE_PACKAGE_VERSIONS' >&2
    return 1
  fi
  export MYSCOUTEE_COMPATIBLE_PACKAGE_VERSIONS="$versions"
}

release_config_value() {
  jq -er "$1" <<< "$RELEASE_SETTINGS"
}

release_official_image() {
  jq -er --arg environment "$1" '.requiredImages[] | select(.environment == $environment) | .default' \
    <<< "$RELEASE_DEBIAN_SETTINGS"
}
