import socket
from contextlib import contextmanager
from dataclasses import replace
from threading import Event, Thread

import uvicorn

from app.main import create_app


@contextmanager
def live_server(config):
    ready = Event()

    class Server(uvicorn.Server):
        async def startup(self, sockets=None):
            try:
                await super().startup(sockets)
            finally:
                ready.set()

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = replace(
            config, trusted_hosts=config.trusted_hosts | {f"127.0.0.1:{port}"}
        )
        server = Server(
            uvicorn.Config(create_app(config), log_level="error", proxy_headers=False)
        )
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            if not ready.wait(10) or not server.started:
                raise RuntimeError("test server failed to start")
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(10)
            if thread.is_alive():
                raise RuntimeError("test server failed to stop")
