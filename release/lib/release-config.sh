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
  if [[ ! -v SERVER_LANGUAGE && -f "$1/.env" ]]; then
    language="$(sed -n 's/^SERVER_LANGUAGE=//p' "$1/.env" | head -n 1)"
  fi
  language="${language:-go}"
  case "$language" in
    java|go|rust) printf '%s\n' "$language" ;;
    python|nodejs|dotnet|php)
      if [[ ! -f "$1/docker/images/server/$language/e2e/Dockerfile" || ! -d "$1/app/$language" ]]; then
        echo "This project does not provide SERVER_LANGUAGE=$language." >&2
        return 2
      fi
      printf '%s\n' "$language"
      ;;
    *) echo "Unsupported SERVER_LANGUAGE=$language." >&2; return 2 ;;
  esac
}

# CI has a clean application checkout. Fetch only the selected server's Base
# sources at the same compatibility version as the other package consumers.
release_server_build_context() (
  local server="$1" source="$2" language="$3" version target
  [[ "$language" != java ]] || return 0
  version="$(sed -nE 's/^base = "([0-9]+[.][0-9]+[.][0-9]+)-java"$/\1/p' "$server/app/java/gradle/libs.versions.toml")"
  [[ "$version" =~ ^[0-9]+[.][0-9]+[.][0-9]+$ ]] || return 1
  target="$server/../../myscoutee-base"
  if [[ ! -e "$target" ]]; then
    git -c credential.helper= clone --quiet --filter=blob:none --sparse --depth=1 \
      --branch "v$version" -- "$source" "$target" || return
    git -C "$target" -c credential.helper= sparse-checkout set "server/$language" || return
  fi
  [[ -d "$target/server/$language" ]] || return 1
  [[ "$(git -C "$target" rev-parse HEAD)" == "$(git -C "$target" rev-parse "refs/tags/v$version^{commit}")" ]]
)

release_build_backend() (
  local language
  language="$(release_backend_language "$1")" || return
  cd -- "$1" || return
  case "$language" in
    java)
      cd -- app/java || return
      ./gradlew "$(release_config_value .build.backendTask)"
      ;;
    go|rust|python|nodejs|dotnet|php)
      local recipe="$language" output="app/$language/build/libs" temp
      case "$language" in
        go|rust) recipe=native ;;
        *)
          # A directory export must never retain removed source files or dependencies.
          mkdir -p "$output" || return
          temp="$(mktemp -d "app/$language/build/.export.XXXXXXXX")" || return
          trap 'rm -rf -- "$temp"' EXIT
          output="$temp"
          ;;
      esac
      # Build the pinned server submodule with the same isolated inputs as Compose.
      docker buildx build --target artifact \
        --build-arg "SERVER_LANGUAGE=$language" \
        --build-context "server-base=../../myscoutee-base/server/$language" \
        --file "docker/images/server/$recipe/e2e/Dockerfile" \
        --output "type=local,dest=$output" . || return
      if [[ -n "${temp:-}" ]]; then
        [[ -d "$temp/server/app/$language" ]] || return 1
        local dest="app/$language/build/libs/server"
        if [[ -e "$dest" ]]; then mv -- "$dest" "$temp/previous" || return; fi
        if ! mv -- "$temp/server" "$dest"; then
          if [[ -e "$temp/previous" ]]; then mv -- "$temp/previous" "$dest" || trap - EXIT; fi
          return 1
        fi
      fi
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
  local framework="${FRONTEND_FRAMEWORK:-angular}"
  case "$framework" in
    angular) ;;
    react)
      if [[ ! -f "$project/$path/react/package.json" ]]; then
        echo "Missing $path/react/package.json" >&2
        return 1
      fi ;;
    *) echo "Invalid FRONTEND_FRAMEWORK" >&2; return 1 ;;
  esac
  printf '%s/%s/%s\n' "$project" "$path" "$framework"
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
