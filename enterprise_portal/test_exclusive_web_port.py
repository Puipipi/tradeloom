import os
import socket
import unittest

from enterprise_portal.management.commands.serve_enterprise import create_server


@unittest.skipUnless(os.name == "nt", "Windows-specific port sharing")
class ExclusiveWebPortTests(unittest.TestCase):
    def test_second_waitress_instance_cannot_share_the_same_address(self):
        first = create_server(object(), listen="127.0.0.1:0")
        self.addCleanup(first.close)
        self.addCleanup(first.task_dispatcher.shutdown)
        addr = first.socket.getsockname()
        self.assertTrue(first.socket.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE))
        with self.assertRaises(OSError):
            create_server(object(), listen=f"127.0.0.1:{addr[1]}")
        with socket.socket() as second:
            second.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with self.assertRaises(OSError):
                second.bind(addr)
