import unittest
from common.commands import ClientCommand,ServerMessage,DiscoveryMessage
from common.constants import MAX_TCP_FRAME_BYTES,MAX_UDP_DATAGRAM_BYTES
from common.error_codes import ErrorCode as E
from common.protocol import ProtocolError,encode_message,decode_message,encode_error,encode_discovery,decode_discovery
from tests.unit.test_validators import CLIENT_EXAMPLES

# Literal examples from VTRP v1.0 tables S-01 through S-22.
SERVER_EXAMPLES = [
    ('OK', {'req_id': 'q1', 'cmd': 'READY', 'data': {'ready': True}}),
    ('ERR', {'req_id': 'q1', 'cmd': 'FINISH', 'message': 'Sai trạng thái'}),
    ('PING', {'ping_id': 'p1'}),
    ('SESSION_ENDED', {'reason': 'ACCOUNT_LOCKED'}),
    ('SERVER_SHUTDOWN', {'reason': 'OPERATOR'}),
    ('ONLINE_UPDATE', {'users': [{'session_id': 'S001', 'name': 'An', 'role': 'PLAYER', 'activity': 'LOBBY'}]}),
    ('ROOM_LIST_CHANGED', {'reason': 'CREATED'}),
    ('ROOM_UPDATE', {'room_id': 'VN0001', 'state': 'WAITING', 'members': [{'id': 'S001', 'name': 'An', 'ready': False}], 'host_id': 'S001', 'capacity': 8, 'difficulty': 'EASY', 'room_name': 'Đua LAN', 'wait_remaining_ms': None}),
    ('MEMBER_EVENT', {'room_id': 'VN0001', 'member': {'id': 'S002', 'name': 'Bình'}, 'action': 'JOIN'}),
    ('TEXT', {'race_id': 'R001', 'text_version_id': 'TXT001-V1', 'content': '<đoạn văn>', 'char_count': 50}),
    ('COUNTDOWN', {'race_id': 'R001', 'seconds': 3}),
    ('GO', {'race_id': 'R001', 'time_limit': 180}),
    ('RACE', {'race_id': 'R001', 'players': [{'id': 'S001', 'name': 'An', 'correct_chars': 25, 'progress': 50, 'status': 'RACING'}]}),
    ('RESULT', {'race_id': 'R001', 'state': 'FINISHED', 'results': [{'id': 'S001', 'name': 'An', 'rank': 1, 'wpm': 30, 'accuracy': 100, 'duration_ms': 20000, 'status': 'COMPLETED'}]}),
    ('RACE_CANCELLED', {'race_id': 'R001', 'reason': 'INSUFFICIENT_PLAYERS'}),
    ('SAVE_STATUS', {'race_id': 'R001', 'status': 'SAVED'}),
    ('CHAT_MESSAGE', {'room_id': 'VN0001', 'sender': {'id': 'S001', 'name': 'An'}, 'content': 'Chào', 'sent_at': '2026-11-30T02:00:00Z'}),
    ('PRIVATE_MESSAGE', {'sender': {'id': 'S001', 'name': 'An'}, 'content': 'Chào', 'sent_at': '2026-11-30T02:00:00Z'}),
    ('GLOBAL_MESSAGE', {'sender_id': 'S001', 'sender_name': 'An', 'content': 'Chào cả nhà', 'sent_at': '2026-11-30T02:00:00Z'}),
    ('PRACTICE_TEXT', {'practice_id': 'P001', 'text_version_id': 'TXT001-V1', 'content': '<đoạn văn>', 'char_count': 50}),
    ('PRACTICE_COUNTDOWN', {'practice_id': 'P001', 'seconds': 3}),
    ('PRACTICE_GO', {'practice_id': 'P001', 'time_limit': 180}),
    ('PRACTICE_TIMEOUT', {'practice_id': 'P001', 'reason': 'TIMEOUT'}),
]

class TestProtocol(unittest.TestCase):
    def reject(self,fn,code):
        with self.assertRaises(ProtocolError) as ctx: fn()
        self.assertEqual(ctx.exception.code,code)
    def test_all_client_roundtrips(self):
        for name,payload in CLIENT_EXAMPLES:
            with self.subTest(command=name):
                cmd=ClientCommand(name)
                raw=encode_message(cmd,payload)
                self.assertTrue(raw.endswith(b'\n'))
                obj=decode_message(raw[:-1],from_client=True)
                self.assertIs(obj.command,cmd)
                self.assertEqual(obj.payload,payload)
    def test_all_server_roundtrips(self):
        self.assertEqual({name for name,_ in SERVER_EXAMPLES},{c.value for c in ServerMessage})
        for name,payload in SERVER_EXAMPLES:
            with self.subTest(message=name):
                cmd=ServerMessage(name)
                raw=encode_error(E.INVALID_STATE,**payload) if cmd is ServerMessage.ERR else encode_message(cmd,payload)
                self.assertTrue(raw.endswith(b'\n'))
                obj=decode_message(raw[:-1],from_client=False)
                self.assertIs(obj.command,cmd)
                self.assertEqual(obj.payload,payload)
                self.assertEqual(obj.error_code,3 if cmd is ServerMessage.ERR else None)
    def test_unicode_separator(self):
        payload={'content':'Tiếng Việt | Hello'}
        raw=encode_message(ClientCommand.CHAT_ROOM,payload)
        self.assertIn(payload['content'].encode('utf-8'),raw)
        self.assertEqual(decode_message(raw[:-1],from_client=True).payload,payload)
    def test_all_error_codes_roundtrip_without_opt_in(self):
        payload = {"req_id": "q1", "cmd": "LOGIN", "message": "Yêu cầu bị từ chối"}
        for code in E:
            with self.subTest(code=code):
                raw = encode_error(code, **payload)
                self.assertTrue(raw.startswith(f"ERR|{int(code)}|".encode("ascii")))
                self.assertTrue(raw.endswith(b"\n"))
                decoded = decode_message(raw[:-1], from_client=False)
                self.assertIs(decoded.command, ServerMessage.ERR)
                self.assertEqual(decoded.error_code, int(code))
                self.assertEqual(decoded.payload, payload)

    def test_error_without_request_context(self):
        raw = encode_error(E.INVALID_UTF8, None, None, "Invalid UTF-8")
        self.assertEqual(raw, b'ERR|6|{"req_id":null,"cmd":null,"message":"Invalid UTF-8"}\n')
        self.assertEqual(
            raw,
            encode_error(E.INVALID_UTF8, None, None, "Invalid UTF-8", allow_draft=True),
        )

    def test_decode_preserves_unknown_positive_error_number(self):
        raw = b'ERR|9999|{"req_id":null,"cmd":null,"message":"Unknown error"}'
        self.assertEqual(decode_message(raw, from_client=False).error_code, 9999)
        with self.assertRaises(TypeError):
            encode_error(9999, None, None, "Unknown error")
    def test_invalid_json(self):
        for body in (b'{',b'[]',b'null',b'{"a":1,"a":2}',b'{"a":{"b":1,"b":2}}',b'{"a":NaN}',b'{"a":Infinity}',b'{"a":-Infinity}',b'{"a":1e999}',br'{"a":"\ud800"}'):
            with self.subTest(body=body): self.reject(lambda:decode_message(b'LOGIN|'+body,from_client=True),E.INVALID_MESSAGE)
    def test_bad_frame(self):
        for raw in (b'',b'LOGIN',b'|{}',b'LOGIN|{}\n',b'LOGIN|{}\r'):
            with self.subTest(raw=raw): self.reject(lambda:decode_message(raw,from_client=True),E.INVALID_MESSAGE)
    def test_wrong_direction(self):
        for raw,direction in ((b'UNKNOWN|{}',True),(b'RESULT|{}',True),(b'LOGIN|{}',False)):
            with self.subTest(raw=raw): self.reject(lambda:decode_message(raw,from_client=direction),E.UNKNOWN_COMMAND)
    def test_error_format(self):
        for raw in (b'ERR|abc|{}',b'ERR|-3|{}',b'ERR|03|{}',b'ERR|3'):
            with self.subTest(raw=raw): self.reject(lambda:decode_message(raw,from_client=False),E.INVALID_MESSAGE)
    def test_invalid_utf8(self):
        self.reject(lambda:decode_message(b'LOGIN|{"x":"\xff"}',from_client=True),E.INVALID_UTF8)
    def test_tcp_size(self):
        size=MAX_TCP_FRAME_BYTES-len(b'FINISH|{"content":""}')
        raw=encode_message(ClientCommand.FINISH,{'content':'a'*size})
        self.assertEqual(len(raw),MAX_TCP_FRAME_BYTES+1)
        self.assertEqual(decode_message(raw[:-1],from_client=True).payload['content'],'a'*size)
        self.reject(lambda:encode_message(ClientCommand.FINISH,{'content':'a'*(size+1)}),E.MESSAGE_TOO_LARGE)
        self.reject(lambda:decode_message(b'a'*(MAX_TCP_FRAME_BYTES+1),from_client=True),E.MESSAGE_TOO_LARGE)
    def test_udp(self):
        base={'protocol':'VTRP','version':'1.0','nonce':'abc123'}
        for cmd,payload in ((DiscoveryMessage.DISCOVER,base),(DiscoveryMessage.HERE,{**base,'server_name':'VietType LAN','tcp_port':9012})):
            with self.subTest(command=cmd):
                raw=encode_discovery(cmd,payload)
                self.assertFalse(raw.endswith(b'\n'))
                decoded=decode_discovery(raw)
                self.assertIs(decoded.command,cmd)
                self.assertEqual(decoded.payload,payload)
        self.reject(lambda:decode_discovery(b'a'*(MAX_UDP_DATAGRAM_BYTES+1)),E.MESSAGE_TOO_LARGE)
    def test_invalid_encoder_payload(self):
        for payload in ([],{'value':float('nan')},{'value':float('inf')},{1:'invalid key'},{'value':'\ud800'}):
            with self.subTest(payload=repr(payload)): self.reject(lambda:encode_message(ClientCommand.LOGIN,payload),E.INVALID_MESSAGE)
    def test_json_depth(self):
        payload={'leaf':0}
        for _ in range(40): payload={'nested':payload}
        self.reject(lambda:encode_message(ClientCommand.LOGIN,payload),E.INVALID_MESSAGE)
