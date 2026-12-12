"""Serve an offline clear TS fixture using Phoenix-style loopback URLs."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import time
from urllib.parse import urlsplit

from tools.check_recording_ts import inspect


def playlist(port, multiplexes):
    lines = ["#EXTM3U"]
    for frequency, bandwidth in multiplexes:
        lines.extend((f'#EXTINF:-1 tvg-id="mux-{frequency}",Fixture {frequency // 1000} kHz',
                      f"http://127.0.0.1:{port}/mux/{frequency}/{bandwidth}"))
    return ("\n".join(lines) + "\n").encode()


def multiplex_handler(multiplexes, bitrate=0):
    routes = {route: path for (frequency, bandwidth), path in multiplexes.items()
              for route in (f"/mux/{frequency}", f"/mux/{frequency}/{bandwidth}")}

    class FixtureHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            target = urlsplit(self.path).path
            if target == "/muxes.m3u":
                body = playlist(self.server.server_port, multiplexes)
                self.send_response(200)
                self.send_header("Content-Type", "audio/x-mpegurl")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif target in routes:
                path = routes[target]
                with path.open("rb") as stream:
                    self.send_response(200)
                    self.send_header("Content-Type", "video/MP2T")
                    self.send_header("Content-Length", str(path.stat().st_size))
                    self.end_headers()
                    start = time.monotonic()
                    try:
                        while chunk := stream.read(188 * 32):
                            self.wfile.write(chunk)
                            if bitrate:
                                time.sleep(max(0, start + stream.tell() * 8 / bitrate - time.monotonic()))
                    except (BrokenPipeError, ConnectionResetError):
                        return
            else:
                self.send_error(404)

    return FixtureHandler


def handler(path, frequency, bandwidth, bitrate=0):
    return multiplex_handler({(frequency, bandwidth): path}, bitrate)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--frequency", type=int, default=177500000)
    parser.add_argument("--bandwidth", type=int, choices=(6, 7, 8), default=7)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--bitrate", type=int, default=0, help="pace a constant-rate TS in bits per second")
    args = parser.parse_args()
    if not 45000000 <= args.frequency <= 870000000 or args.frequency % 1000:
        parser.error("Frequency must be a whole kHz within the terrestrial tuner range")
    if args.bitrate < 0:
        parser.error("Bitrate cannot be negative")
    if not args.fixture.is_file() or args.fixture.is_symlink():
        parser.error("Expected a regular offline fixture")
    try:
        with args.fixture.open("rb") as source:
            inspect(source)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    with ThreadingHTTPServer(("127.0.0.1", args.port),
                             handler(args.fixture, args.frequency, args.bandwidth, args.bitrate)) as server:
        print(f"http://127.0.0.1:{server.server_port}/muxes.m3u", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
