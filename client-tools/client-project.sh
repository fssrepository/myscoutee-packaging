#!/usr/bin/env bash
# Shared client configuration and source/archive policy binding.

client_project_setup() {
  local directory="$1"
  if [[ -f "$directory/release-project.sh" ]]; then
    CLIENT_PROJECT_POLICY_DIRECTORY="$directory"
    source "$directory/release-project.sh"
    CLIENT_PROJECT_CONFIG_DIRECTORY="$directory"
  else
    [[ -n "${MYSCOUTEE_PACKAGING_PROJECT_ROOT:-}" ]] || return 1
    CLIENT_PROJECT_POLICY_DIRECTORY="$MYSCOUTEE_PACKAGING_PROJECT_ROOT/config/packaging"
    source "$(dirname -- "${BASH_SOURCE[0]}")/../release/lib/release-project.sh"
    CLIENT_PROJECT_CONFIG_DIRECTORY="$MYSCOUTEE_PACKAGING_PROJECT_ROOT/config/packaging/client-tools"
  fi
}

# Client-only selections extend the same trusted policy; they do not add images
# to the release inventory or change the package/update manifest schema.
release_project_client_load() {
  release_project_load "$@" || return 1
  jq -e '
    def name: type == "string" and test("^[a-z][a-z0-9-]{1,63}$");
    def environment: type == "string" and test("^[A-Z][A-Z0-9_]{1,63}$");
    def relative_path:
      type == "string" and test("^[A-Za-z0-9][A-Za-z0-9._/-]{0,255}$")
      and (split("/") | all(. != "" and . != "." and . != ".."));
    def absolute_path: type == "string" and startswith("/") and (.[1:] | relative_path);
    .images as $images | .clientTools |
    type == "object"
    and (keys | sort) == ["composeFiles","installationPendingFile","serverDirectory","services","stateDirectory"]
    and (.serverDirectory | absolute_path) and (.stateDirectory | absolute_path)
    and (.installationPendingFile | relative_path)
    and (.composeFiles | type == "array" and length > 0 and length <= 8
      and length == (unique | length) and all(.[]; relative_path))
    and (.services | type == "array" and length > 0 and length <= 32)
    and ([.services[].name] | length == (unique | length))
    and ([.services[] | select(has("frontendVersionFile"))] | length <= 1)
    and all(.services[];
      . as $selection |
      type == "object" and (.name | name)
      and ((keys - ["allowStopped","container","environment","frontendVersionFile","imageService","labelService","name","sameUpstream","stateDirectory"]) | length == 0)
      and (if has("imageService") then
        (.imageService | name)
        and (has("container") or has("environment") or has("labelService") | not)
        and any($images[]; .service == $selection.imageService and .container != null)
      else
        (.container | name) and (.environment | environment) and (.labelService | name)
      end)
      and (if has("stateDirectory") then (.stateDirectory | relative_path) else true end)
      and (if has("frontendVersionFile") then (.frontendVersionFile | absolute_path) else true end)
      and (if has("allowStopped") then (.allowStopped | type == "boolean") else true end)
      and (if has("sameUpstream") then (.sameUpstream | type == "boolean") else true end))
  ' "$RELEASE_PROJECT_POLICY" >/dev/null
}

release_project_client_service() {
  local name="$1"
  jq -ce --arg name "$name" '
    . as $project | .clientTools.services[] | select(.name == $name) | . as $selection |
    (if has("imageService") then
      $project.images[] | select(.service == $selection.imageService) |
      {container, environment, labelService: .service}
    else {container, environment, labelService} end) + $selection
  ' "$RELEASE_PROJECT_POLICY"
}

# The pre-rename API retains its Compose name and partial-update history.
release_project_service_state() {
  local policy="$1" root="$2" compose="$3"
  jq -er --arg compose "$compose" --arg root "$root" '
    select(.name == $compose or
      (.name == "server" and $compose == "profilemanagement" and .environment == "MYSCOUTEE_PRODUCTION_IMAGE")) |
    $root + "/" + (.stateDirectory // ("temporary-images/" + $compose))
  ' <<< "$policy"
}

# A partial update changes the active image, not dpkg. Only a completed
# update of this exact service can establish a patch line on an older DEB.
# CI calls this read-only check before migration. The installer repeats it
# under the service lock, where a deliberately stopped API is also valid.
release_project_applied_patch() {
  local target="$1" deb="$2" policy="$3" root="$4" directory="$5" locked_id="${6:-}" receipt="${7:-}"
  local container info compose project image active label
  [[ "$target" =~ ^[0-9]+\.[0-9]+\.[1-9][0-9]*$ ]] || return 1
  container="$(jq -er .container <<< "$policy")" || return 1
  label="$(jq -er .labelService <<< "$policy")" || return 1
  info="$(docker inspect "$container" | jq -ec --arg dir "$directory" --arg id "$locked_id" '
    .[0] | .Config.Labels as $l |
    select($l["com.docker.compose.project.working_dir"] == $dir) |
    select(if $id == "" then .State.Health.Status == "healthy" and .State.Status == "running" else .Image == $id end) |
    {image:.Image, compose:$l["com.docker.compose.service"], project:$l["com.docker.compose.project"]}
  ')" || return 1
  image="$(jq -er .image <<< "$info")" || return 1
  [[ "$image" =~ ^sha256:[a-f0-9]{64}$ ]] || return 1
  compose="$(jq -er .compose <<< "$info")" || return 1
  project="$(jq -er .project <<< "$info")" || return 1
  if [[ -z "$receipt" ]]; then
    receipt="$(release_project_service_state "$policy" "$root" "$compose")/state.json" || return 1
  fi
  [[ -f "$receipt" && ! -L "$receipt" ]] || return 1
  jq -e --arg deb "$deb" --arg id "$image" --arg project "$project" --argjson policy "$policy" '
    .phase == "applied" and .version == $deb and .targetId == $id and
    .project == $project and .service == $policy.name and .targetSetting == ($policy.environment + "=" + .reference)
  ' "$receipt" >/dev/null || return 1
  active="$(docker image inspect "$image" | jq -er --arg service "$label" '
    .[0].Config.Labels | select(.["io.myscoutee.service"] == $service) | .["io.myscoutee.package-version"]
  ')" || return 1
  [[ "$active" =~ ^[0-9]+\.[0-9]+\.[1-9][0-9]*$ && "${active%.*}" == "${target%.*}" ]] &&
    dpkg --compare-versions "$active" le "$target"
}

# The target may still have the older client tools. Send only the read-only
# check from this release and supply all deployment values as arguments.
release_project_patch_probe() {
  declare -f release_project_service_state release_project_applied_patch
  printf '%s\n' 'release_project_applied_patch "$@"'
}

