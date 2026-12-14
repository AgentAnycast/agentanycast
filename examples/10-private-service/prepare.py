"""Prepare a fresh, isolated TOML configuration for a single paired HTTP route."""

import argparse
import ipaddress
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit


def port(value):
    value = int(value)
    if not 1 <= value <= 65535:
        raise ValueError("An explicit TCP port between 1 and 65535 is required")
    return value


def route(value):
    if not re.fullmatch(r"/[a-zA-Z0-9._~/-]*", value) or any(
        part in {"", ".", ".."} for part in value[1:].split("/")
    ):
        raise ValueError("Use a canonical route such as /mcp or /a2a")
    return value


def tcp(value):
    match = re.fullmatch(r"/ip4/([0-9.]+)/tcp/([0-9]+)", value)
    if not match:
        raise ValueError("Use an IPv4 TCP multiaddress such as /ip4/127.0.0.1/tcp/9100")
    address = ipaddress.IPv4Address(match[1])
    if address.is_unspecified or address.is_multicast:
        raise ValueError("Use a single host address")
    return f"/ip4/{address}/tcp/{port(match[2])}"


def peer_address(value):
    address, _, peer = value.partition("/p2p/")
    if not re.fullmatch(r"12D3KooW[1-9A-HJ-NP-Za-km-z]{44}", peer):
        raise ValueError("Expected the full address of an Ed25519 peer")
    return f"{tcp(address)}/p2p/{peer}"


def config(args):
    root = args.directory.expanduser().resolve()
    if len(os.fsencode(root / "rpc.sock")) > 100:
        raise ValueError("Choose a shorter directory for the Unix control socket")
    path = route(args.path)
    listener = []
    reservations = []
    if args.side == "owner":
        url = urlsplit(args.upstream)
        if url.scheme != "http" or url.hostname != "127.0.0.1" or url.port is None:
            raise ValueError("Use an explicit 127.0.0.1 HTTP service with a port and path")
        # A2A servers may bind JSON-RPC at the exact root. The public route
        # remains a separate, explicit non-root path such as /a2a.
        upstream_path = "/" if url.path == "/" else route(url.path)
        wanted = f"http://127.0.0.1:{port(url.port)}{upstream_path}"
        if args.upstream != wanted:
            raise ValueError("Use the canonical upstream URL without credentials or query")
        if args.relay:
            reservations.append(peer_address(args.relay))
        else:
            listener.append(tcp(args.listen))
        section = "exports"
        values = {"upstream": wanted, "grant_dir": str(root / "grants")}
    else:
        if args.relay:
            relay = peer_address(args.relay)
            if not re.fullmatch(r"12D3KooW[1-9A-HJ-NP-Za-km-z]{44}", args.owner):
                raise ValueError("Supply the owner's verified Ed25519 peer ID with --relay")
            peer = f"{relay}/p2p-circuit/p2p/{args.owner}"
        else:
            peer = peer_address(args.owner)
        section = "imports"
        values = {"peer": peer, "listen": f"127.0.0.1:{args.port}"}

    settings = {
        "key_path": str(root / "key"),
        "store_path": str(root / "store"),
        "grpc_listen": "unix://" + str(root / "rpc.sock"),
        "listen_addrs": listener,
        "relay_reservations": reservations,
        "bootstrap_peers": [],
        "enable_relay_client": bool(args.relay),
        "enable_hole_punching": False,
        "enable_webtransport": False,
        "enable_mdns": False,
    }
    text = "".join(
        f"{key} = {json.dumps(value, ensure_ascii=False)}\n" for key, value in settings.items()
    )
    text += "\n[anycast]\nauto_register = false\nenable_dht = false\n"
    text += f"\n[[private_http.{section}]]\n"
    for key, value in {"path": path, **values}.items():
        text += f"{key} = {json.dumps(value, ensure_ascii=False)}\n"
    return root, text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="side", required=True)
    owner = modes.add_parser("owner")
    caller = modes.add_parser("caller")
    for mode in (owner, caller):
        mode.add_argument("directory", type=Path)
        mode.add_argument("--path", required=True)
    owner.add_argument("--upstream", required=True)
    transport = owner.add_mutually_exclusive_group(required=True)
    transport.add_argument("--listen", help="One local IPv4 TCP multiaddress")
    transport.add_argument("--relay", help="Trusted relay address including peer ID")
    caller.add_argument("--owner", required=True, help="Direct multiaddress or relayed owner ID")
    caller.add_argument("--relay")
    caller.add_argument("--port", required=True, type=port)
    args = parser.parse_args()
    try:
        root, text = config(args)
        root.mkdir(mode=0o700, parents=True, exist_ok=False)
        destination = root / "node.toml"
        with destination.open("x", encoding="utf-8") as output:
            output.write(text)
        print(destination)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
