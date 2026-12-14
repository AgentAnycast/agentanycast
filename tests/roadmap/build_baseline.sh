#!/usr/bin/env bash
# Generate a clean RPC module without modifying any of the sibling checkouts.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
output="$(mkdir -p "${1:?Supply a build output directory}" && cd "$1" && pwd)"
go_bin="${GO_BIN:-go}"
buf_bin="${BUF_BIN:-buf}"
work="$(mktemp -d "$output/build.XXXXXXXX")"
trap 'rm -rf "$work"' EXIT
mkdir "$work/proto"
cp -R "$root/agentanycast/proto/"{agentanycast,buf.yaml,buf.gen.go.yaml,go.mod,go.sum} "$work/proto/"
(cd "$work/proto" && "$buf_bin" generate --template buf.gen.go.yaml)

build() {
    local repo="$1" target="$2" package="$3"
    local modules=("$root/$repo" "$work/proto")
    if [[ "$repo" == agentanycast-node ]]; then
        modules+=("$root/agentanycast-identity")
    else
        make -C "$root/$repo" build-web
    fi
    # Absolute replace paths survive -trimpath in Go build metadata. Workspace
    # modules keep paths out of the binary and isolate the two dependency graphs.
    mkdir "$work/$repo"
    (cd "$work/$repo" && GOWORK=off "$go_bin" work init "${modules[@]}")
    (
        cd "$root/$repo"
        export GOWORK="$work/$repo/go.work"
        "$go_bin" build -trimpath -o "$output/$target" "$package"
        if [[ "$("$go_bin" env GOOS GOARCH)" == "$("$go_bin" env GOHOSTOS GOHOSTARCH)" ]]; then
            "$output/$target" --version
        fi
    )
}

build agentanycast-node agentanycastd ./cmd/agentanycastd
build agentanycast-relay agentanycast-relay ./cmd/relay
(
    cd "$root/agentanycast/tests/roadmap/profile_peer"
    GOWORK=off "$go_bin" build -trimpath -mod=readonly -o "$output/profile_peer" .
)
