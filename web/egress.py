"""read_page's only way out: a CONNECT proxy to public addresses on 443.

The platform's sources service has the same proxy (almanac sources/egress.py),
with a list of hosts.  The web service reads the open web, so it has no list:
EGRESS_ALLOW=* opens a tunnel to any host whose every address is public.  That
check is the whole SSRF wall, and it lives here, not in the web service,
because a proxy resolves the name itself: a check made before the proxy would
be on a different answer than the one it connects to.  The proxy resolves
once, checks every address (ipaddress's is_global, so 10/8, 100.64/10,
169.254/16, ::ffff:169.254.169.254, 0.0.0.0 and the compose network's names
are all refused), and connects to the address it checked.  It never sees the
traffic: TLS runs end to end between the web service and the site.

The web service sits on an internal network with no route out, so a bug in it
still reaches nothing but this proxy and the search engine.

Nothing but the standard library, one line of log per tunnel (host, allowed or
refused, bytes, seconds): never a URL path, a query, or who asked.
"""

import asyncio
import ipaddress
import os
import socket
import sys
import time

ALLOW = {h.strip().lower() for h in os.environ.get("EGRESS_ALLOW", "").split(",") if h.strip()}
ANY = ALLOW == {"*"}     # the open web: any host, if every address it has is public
PORT = int(os.environ.get("EGRESS_PORT", "3128"))
UPSTREAM_PORT = 443     # a constant, so a test can point a tunnel at a local server
IDLE = 60.0
HEAD_MAX = 4096
TUNNELS_MAX = int(os.environ.get("EGRESS_TUNNELS_MAX", "64"))
_open = 0


def log(*parts):
    sys.stdout.write(" ".join(str(p) for p in parts) + "\n")
    sys.stdout.flush()


def public(addr):
    ip = ipaddress.ip_address(addr)
    return ip.is_global and not ip.is_multicast


async def resolve(host):
    infos = await asyncio.get_running_loop().getaddrinfo(host, UPSTREAM_PORT, type=socket.SOCK_STREAM)
    addrs = [i[4][0] for i in infos]
    if not addrs or not all(public(a) for a in addrs):
        raise PermissionError("not a public address")
    return addrs[0]


async def pipe(src, dst, count):
    try:
        while True:
            data = await asyncio.wait_for(src.read(65536), IDLE)
            if not data:
                break
            count[0] += len(data)
            dst.write(data)
            await dst.drain()
    except (asyncio.TimeoutError, ConnectionError, OSError):
        pass
    finally:
        try:
            dst.close()
        except Exception:
            pass


async def refuse(writer, code, why, host="-"):
    log("refused", host, why)
    writer.write(f"HTTP/1.1 {code}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
    try:
        await writer.drain()
    finally:
        writer.close()


async def handle(reader, writer):
    global _open
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
        writer.close()
        return
    line = head.split(b"\r\n", 1)[0].decode("latin-1")
    parts = line.split()
    if len(parts) != 3 or parts[0] != "CONNECT":
        return await refuse(writer, "405 Method Not Allowed", "not CONNECT")
    host, _, port = parts[1].rpartition(":")
    host = host.strip("[]").lower()
    if port != "443":
        return await refuse(writer, "403 Forbidden", "port", host)
    if not ANY and host not in ALLOW:
        return await refuse(writer, "403 Forbidden", "host", host)
    if _open >= TUNNELS_MAX:
        return await refuse(writer, "503 Service Unavailable", "busy", host)
    try:
        addr = await resolve(host)
        up_r, up_w = await asyncio.wait_for(asyncio.open_connection(addr, UPSTREAM_PORT), 10)
    except PermissionError:
        return await refuse(writer, "403 Forbidden", "address", host)
    except (OSError, asyncio.TimeoutError):
        return await refuse(writer, "502 Bad Gateway", "unreachable", host)
    _open += 1
    t0, sent, got = time.monotonic(), [0], [0]
    try:
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await writer.drain()
        await asyncio.gather(pipe(reader, up_w, sent), pipe(up_r, writer, got))
    finally:
        _open -= 1
        log("tunnel", host, f"out={sent[0]}", f"in={got[0]}", f"{time.monotonic() - t0:.1f}s")


async def main():
    if not ALLOW:
        log("egress: EGRESS_ALLOW is empty; every tunnel is refused")
    server = await asyncio.start_server(handle, "0.0.0.0", PORT, limit=HEAD_MAX)
    log("egress: allowing", "any public host" if ANY else ",".join(sorted(ALLOW)) or "nothing", "on", PORT)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
