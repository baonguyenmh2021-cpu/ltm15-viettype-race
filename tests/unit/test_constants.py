import unittest
from common import constants as c

class TestConstants(unittest.TestCase):
    def test_protocol(self):
        self.assertEqual((c.PROTOCOL_NAME,c.PROTOCOL_VERSION,c.ENCODING), ('VTRP','1.0','utf-8'))
        self.assertEqual((c.COMMAND_SEPARATOR,c.FRAME_DELIMITER), ('|',b'\n'))
    def test_network(self):
        self.assertEqual((c.MAX_TCP_FRAME_BYTES,c.MAX_UDP_DATAGRAM_BYTES), (16384,1024))
        self.assertEqual((c.TCP_PORT_BASE,c.UDP_PORT_BASE,c.DEFAULT_MAX_CLIENTS),(9000,8000,50))
    def test_discovery(self):
        self.assertEqual((c.DISCOVERY_TIMEOUT_SECONDS,c.DISCOVERY_MAX_RETRIES,c.DISCOVERY_MAX_ATTEMPTS),(2,3,4))
    def test_heartbeat(self):
        self.assertEqual((c.HEARTBEAT_INTERVAL_SECONDS,c.HEARTBEAT_TIMEOUT_SECONDS),(10,30))
    def test_race(self):
        self.assertEqual((c.MIN_ROOM_PLAYERS,c.MAX_ROOM_PLAYERS,c.READY_TIMEOUT_SECONDS,c.COUNTDOWN_SECONDS,c.RACE_TIMEOUT_SECONDS),(2,8,30,3,180))
    def test_progress(self):
        self.assertEqual(c.MAX_PROGRESS_PER_SECOND,5)
        self.assertAlmostEqual(c.PROGRESS_MIN_INTERVAL_SECONDS,0.2)
        self.assertAlmostEqual(c.RACE_SNAPSHOT_INTERVAL_SECONDS,0.2)
    def test_scoring(self):
        self.assertEqual((c.CHARS_PER_WORD,c.SECONDS_PER_MINUTE,c.MIN_RANKING_ACCURACY_PERCENT),(5,60,80))
    def test_difficulty(self):
        self.assertEqual((c.EASY_MIN_CHARS,c.EASY_MAX_CHARS,c.MEDIUM_MIN_CHARS,c.MEDIUM_MAX_CHARS,c.HARD_MIN_CHARS,c.HARD_MAX_CHARS),(50,100,101,250,251,500))
        self.assertEqual(c.UNICODE_NORMALIZATION_FORM,'NFC')
    def test_input_and_queue(self):
        self.assertEqual((c.MAX_USERNAME_LENGTH,c.MAX_ROOM_NAME_LENGTH,c.MAX_CHAT_LENGTH,c.DEFAULT_SEND_QUEUE_CAPACITY),(24,50,500,100))
