"""Loopback coverage for the actions exposed by the Tkinter Connection screen."""

import threading
import unittest
from queue import Queue

from client.features.connection.controller import ConnectionController
from client.network.udp_discovery import UDPDiscoveryClient
from common.constants import PROTOCOL_VERSION
from server.config import ServerConfig
from server.runtime import ServerRuntime


class TestConnectionController(unittest.TestCase):
    def start_runtime(self, *, udp_port=None):
        runtimes, results = Queue(), Queue()

        def serve():
            runtime = ServerRuntime(ServerConfig(
                "127.0.0.1", 0, 4, udp_port=udp_port, server_name="VietType Test",
                enable_guest=True,
            ))
            runtimes.put(runtime)
            results.put((runtime.run(), runtime.lifecycle.report))

        supervisor = threading.Thread(target=serve, daemon=True)
        supervisor.start()
        runtime = runtimes.get(timeout=5)

        def stop():
            runtime.request_shutdown()
            supervisor.join(12)
            self.assertFalse(supervisor.is_alive())
            success, report = results.get_nowait()
            self.assertTrue(success, report)
            self.assertEqual(runtime.network.server.manager.count, 0)

        self.addCleanup(stop)
        self.assertTrue(runtime.ready.wait(5))
        return runtime

    def create_controller(self, discovery):
        controller = ConnectionController(discovery)
        self.addCleanup(controller.disconnect)
        return controller

    def test_manual_connect_negotiates_and_disconnect_allows_reconnect(self):
        runtime = self.start_runtime()
        host, port = runtime.network.server.bound_address
        controller = self.create_controller(UDPDiscoveryClient(8012))

        info = controller.connect(host, str(port))
        self.assertEqual((info.host, info.port), (host, port))
        self.assertEqual(info.server_name, "VietType Test")
        self.assertEqual(info.protocol_version, PROTOCOL_VERSION)
        self.assertTrue(controller.is_connected)
        with self.assertRaises(RuntimeError):
            controller.connect(host, str(port))

        controller.disconnect()
        self.assertIsNone(controller.session)
        self.assertFalse(controller.is_connected)
        self.assertEqual(controller.connect(host, str(port)), info)

    def test_discovered_endpoint_can_be_used_for_tcp_handshake(self):
        runtime = self.start_runtime(udp_port=0)
        _, udp_port = runtime._discovery.bound_address
        controller = self.create_controller(
            UDPDiscoveryClient(udp_port, broadcast_address="127.0.0.1", timeout=0.25),
        )

        servers = controller.discover()
        self.assertEqual(len(servers), 1)
        server = servers[0]
        self.assertEqual(server.endpoint, runtime.network.server.bound_address)
        info = controller.connect(server.host, str(server.tcp_port))
        self.assertEqual(info.server_name, server.server_name)
        self.assertTrue(controller.is_connected)

    def test_invalid_destination_leaves_controller_disconnected(self):
        controller = self.create_controller(UDPDiscoveryClient(8012))
        for host, port in (("not-an-ip", "9012"), ("127.0.0.1", "70000")):
            with self.subTest(host=host, port=port):
                with self.assertRaises(ValueError):
                    controller.connect(host, port)
                self.assertFalse(controller.is_connected)
                self.assertIsNone(controller.session)
