"""Launch the VietType Race desktop client."""

import logging
import tkinter as tk

from client.features.connection.controller import ConnectionController
from client.features.connection.view import ConnectionView
from client.network.udp_discovery import UDPDiscoveryClient


DEFAULT_TCP_PORT = 9012
DEFAULT_UDP_PORT = 8012


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    root = tk.Tk()
    controller = ConnectionController(UDPDiscoveryClient(DEFAULT_UDP_PORT))
    ConnectionView(root, controller, default_port=DEFAULT_TCP_PORT)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
