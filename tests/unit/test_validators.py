import unittest
from common.commands import ClientCommand,DiscoveryMessage
from common.error_codes import DraftErrorCode as E
from common.validators import (ValidationError,validate_client_payload,validate_discovery_payload,_CLIENT_SCHEMAS,_DISCOVERY_SCHEMAS)

# Literal examples from VTRP v1.0 tables C-01 through C-42.
# Placeholder content is accepted at schema level only.
CLIENT_EXAMPLES = [
    ('HELLO', {'req_id': 'q01', 'version': '1.0'}),
    ('REGISTER', {'req_id': 'q02', 'username': 'p01', 'password': 'Demo12345', 'display_name': 'An'}),
    ('LOGIN', {'req_id': 'q03', 'username': 'p01', 'password': 'Demo12345'}),
    ('GUEST', {'req_id': 'q04', 'nickname': 'Khach01'}),
    ('LOGOUT', {'req_id': 'q05'}),
    ('QUIT', {'req_id': 'q06'}),
    ('PONG', {'ping_id': 'p1'}),
    ('GET_PROFILE', {'req_id': 'q08'}),
    ('UPDATE_PROFILE', {'req_id': 'q09', 'display_name': 'An'}),
    ('CHANGE_PASSWORD', {'req_id': 'q10', 'current_password': 'Demo12345', 'new_password': 'Demo54321'}),
    ('LIST_ONLINE', {'req_id': 'q11'}),
    ('LIST_ROOMS', {'req_id': 'q12', 'page': 1, 'page_size': 20}),
    ('CREATE', {'req_id': 'q13', 'room_name': 'Đua LAN', 'capacity': 8, 'room_type': 'PUBLIC', 'difficulty': 'EASY'}),
    ('JOIN', {'req_id': 'q14', 'room_id': 'VN0001'}),
    ('LEAVE', {'req_id': 'q15', 'room_id': 'VN0001'}),
    ('GET_ROOM', {'req_id': 'q16', 'room_id': 'VN0001'}),
    ('SET_DIFFICULTY', {'req_id': 'q17', 'room_id': 'VN0001', 'difficulty': 'MEDIUM'}),
    ('READY', {'req_id': 'q18', 'room_id': 'VN0001'}),
    ('UNREADY', {'req_id': 'q19', 'room_id': 'VN0001'}),
    ('REPLAY', {'req_id': 'q20', 'room_id': 'VN0001'}),
    ('PROGRESS', {'race_id': 'R001', 'correct_chars': 45}),
    ('FINISH', {'req_id': 'q22', 'race_id': 'R001', 'content': '<văn bản đủ độ dài>'}),
    ('GET_RESULT', {'req_id': 'q23', 'race_id': 'R001'}),
    ('CHAT_ROOM', {'req_id': 'q24', 'room_id': 'VN0001', 'content': 'Chào bạn'}),
    ('CHAT_PRIVATE', {'req_id': 'q25', 'recipient_id': 'S002', 'content': 'Chào bạn'}),
    ('CHAT_GLOBAL', {'req_id': 'q43', 'content': 'Chào mọi người'}),
    ('GET_HISTORY', {'req_id': 'q26', 'page': 1, 'page_size': 20}),
    ('GET_RACE_DETAIL', {'req_id': 'q27', 'race_id': 'R001'}),
    ('GET_RECORDS', {'req_id': 'q28'}),
    ('GET_LEADERBOARD', {'req_id': 'q29', 'week_start': '2026-11-30', 'page': 1, 'page_size': 20}),
    ('GET_PERFORMANCE', {'req_id': 'q30', 'from_date': '2026-11-30', 'to_date': '2026-12-07'}),
    ('LIST_TEXTS', {'req_id': 'q31', 'page': 1, 'page_size': 20}),
    ('GET_TEXT', {'req_id': 'q32', 'text_id': 'TXT001', 'version': 1}),
    ('ADD_TEXT', {'req_id': 'q33', 'title': 'Quê hương', 'content': '<văn bản đủ độ dài>', 'difficulty': 'EASY'}),
    ('UPDATE_TEXT', {'req_id': 'q34', 'text_id': 'TXT001', 'expected_version': 1, 'title': 'Quê hương', 'content': '<văn bản đủ độ dài>', 'difficulty': 'EASY'}),
    ('SET_TEXT_STATUS', {'req_id': 'q35', 'text_id': 'TXT001', 'status': 'INACTIVE'}),
    ('GET_STATS', {'req_id': 'q36', 'section': 'NETWORK'}),
    ('LIST_ACCOUNTS', {'req_id': 'q37', 'page': 1, 'page_size': 20}),
    ('SET_ACCOUNT_STATUS', {'req_id': 'q38', 'player_id': 101, 'status': 'LOCKED'}),
    ('PRACTICE_START', {'req_id': 'q39', 'difficulty': 'EASY'}),
    ('PRACTICE_FINISH', {'req_id': 'q40', 'practice_id': 'P001', 'content': '<văn bản đủ độ dài>'}),
    ('PRACTICE_CANCEL', {'req_id': 'q41', 'practice_id': 'P001'}),
    ('GET_PRACTICE_HISTORY', {'req_id': 'q42', 'page': 1, 'page_size': 20}),
]

class TestValidators(unittest.TestCase):
    def reject(self,command,payload,code):
        with self.assertRaises(ValidationError) as ctx: validate_client_payload(command,payload)
        self.assertEqual(ctx.exception.code,code)
    def test_schema_coverage(self):
        self.assertEqual(set(_CLIENT_SCHEMAS),set(ClientCommand))
        self.assertEqual(set(_DISCOVERY_SCHEMAS),set(DiscoveryMessage))
    def test_spec_examples(self):
        self.assertEqual({name for name,_ in CLIENT_EXAMPLES},{c.value for c in ClientCommand})
        for name,payload in CLIENT_EXAMPLES:
            with self.subTest(command=name): validate_client_payload(name,payload)
    def test_missing_and_unknown_fields(self):
        for name,payload in CLIENT_EXAMPLES:
            with self.subTest(command=name):
                self.reject(name,{**payload,'unexpected':True},E.INVALID_ARGUMENT)
                for field,_ in _CLIENT_SCHEMAS[ClientCommand(name)].required:
                    with self.subTest(field=field): self.reject(name,{k:v for k,v in payload.items() if k!=field},E.INVALID_ARGUMENT)
    def test_login(self):
        valid={'req_id':'q1','username':'an','password':'demo'}
        self.reject('LOGIN',{**valid,'role':'ADMIN'},E.INVALID_ARGUMENT)
        self.reject('LOGIN',{**valid,'username':'a'*25},E.INVALID_ARGUMENT)
        self.reject('LOGIN',{**valid,'req_id':'q|1'},E.INVALID_ARGUMENT)
        self.reject('PONG',{'ping_id':'p1','req_id':'q1'},E.INVALID_ARGUMENT)
    def test_room(self):
        room={'req_id':'q1','room_name':'LAN','capacity':8,'room_type':'PUBLIC','difficulty':'EASY'}
        validate_client_payload('CREATE',room)
        validate_client_payload('CREATE',{**room,'room_type':'PRIVATE','password':'demo'})
        self.reject('CREATE',{**room,'room_type':'PRIVATE'},E.INVALID_ARGUMENT)
        self.reject('CREATE',{**room,'password':'demo'},E.INVALID_ARGUMENT)
        for cap in (1,9,True,8.0,'8'):
            with self.subTest(capacity=cap): self.reject('CREATE',{**room,'capacity':cap},E.INVALID_CAPACITY)
        self.reject('CREATE',{**room,'difficulty':'EXTREME'},E.INVALID_DIFFICULTY)
    def test_progress(self):
        for value in (-1,501,True,'25',25.0):
            with self.subTest(value=value): self.reject('PROGRESS',{'race_id':'R001','correct_chars':value},E.INVALID_PROGRESS)
        for value in (0,500): validate_client_payload('PROGRESS',{'race_id':'R001','correct_chars':value})
    def test_finish(self):
        self.reject('FINISH',{'req_id':'q1','race_id':'R001','content':123},E.INVALID_ARGUMENT)
    def test_chat(self):
        for value in ('','   ','a'*501):
            with self.subTest(content_length=len(value)): self.reject('CHAT_ROOM',{'req_id':'q1','room_id':'VN0001','content':value},E.INVALID_ARGUMENT)
    def test_pagination_and_dates(self):
        for size in (0,21,True): self.reject('GET_HISTORY',{'req_id':'q1','page':1,'page_size':size},E.INVALID_PAGINATION)
        self.reject('GET_LEADERBOARD',{'req_id':'q1','week_start':'2026-02-30','page':1},E.INVALID_DATE_RANGE)
        self.reject('GET_PERFORMANCE',{'req_id':'q1','from_date':'2026-12-07','to_date':'2026-11-30'},E.INVALID_DATE_RANGE)
    def test_text(self):
        validate_client_payload('ADD_TEXT',{'req_id':'q1','title':'Sample','content':'ệ'*50,'difficulty':'EASY'})
        self.reject('ADD_TEXT',{'req_id':'q1','title':'Sample','content':'line1\nline2','difficulty':'EASY'},E.INVALID_TEXT_CONTENT)
        validate_client_payload('PRACTICE_START',{'req_id':'q39','difficulty':'EASY','with_ghost':True})
        validate_client_payload('PRACTICE_START',{'req_id':'q39','difficulty':'EASY','with_ghost':False})
        for bad_ghost in ('true', 1, None):
            with self.subTest(with_ghost=bad_ghost):
                self.reject('PRACTICE_START',{'req_id':'q39','difficulty':'EASY','with_ghost':bad_ghost},E.INVALID_ARGUMENT)
    def test_discovery(self):
        discover={'protocol':'VTRP','version':'1.0','nonce':'abc123'}
        validate_discovery_payload('DISCOVER',discover)
        here={**discover,'server_name':'VietType LAN','tcp_port':9012}
        validate_discovery_payload('HERE',here)
        for port in (0,65536,True):
            with self.subTest(port=port),self.assertRaises(ValidationError): validate_discovery_payload('HERE',{**here,'tcp_port':port})
    def test_bad_envelope(self):
        self.reject('UNKNOWN_COMMAND',{},E.UNKNOWN_COMMAND)
        for payload in ([],None): self.reject('LOGIN',payload,E.INVALID_MESSAGE)
