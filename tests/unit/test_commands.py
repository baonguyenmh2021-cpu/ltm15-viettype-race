import unittest
from common.commands import (ClientCommand, ServerMessage, DiscoveryMessage,
    ONE_WAY_COMMANDS, REQUEST_COMMANDS, RESPONSE_MESSAGES, EVENT_MESSAGES,
    requires_request_id, is_response, is_event)

CLIENT_NAMES = ['HELLO', 'REGISTER', 'LOGIN', 'GUEST', 'LOGOUT', 'QUIT', 'PONG', 'GET_PROFILE', 'UPDATE_PROFILE', 'CHANGE_PASSWORD', 'LIST_ONLINE', 'LIST_ROOMS', 'CREATE', 'JOIN', 'LEAVE', 'GET_ROOM', 'SET_DIFFICULTY', 'READY', 'UNREADY', 'REPLAY', 'PROGRESS', 'FINISH', 'GET_RESULT', 'CHAT_ROOM', 'CHAT_PRIVATE', 'CHAT_GLOBAL', 'GET_HISTORY', 'GET_RACE_DETAIL', 'GET_RECORDS', 'GET_LEADERBOARD', 'GET_PERFORMANCE', 'LIST_TEXTS', 'GET_TEXT', 'ADD_TEXT', 'UPDATE_TEXT', 'SET_TEXT_STATUS', 'GET_STATS', 'LIST_ACCOUNTS', 'SET_ACCOUNT_STATUS', 'PRACTICE_START', 'PRACTICE_FINISH', 'PRACTICE_CANCEL', 'GET_PRACTICE_HISTORY']
SERVER_NAMES = ['OK', 'ERR', 'PING', 'SESSION_ENDED', 'SERVER_SHUTDOWN', 'ONLINE_UPDATE', 'ROOM_LIST_CHANGED', 'ROOM_UPDATE', 'MEMBER_EVENT', 'TEXT', 'COUNTDOWN', 'GO', 'RACE', 'RESULT', 'RACE_CANCELLED', 'SAVE_STATUS', 'CHAT_MESSAGE', 'PRIVATE_MESSAGE', 'GLOBAL_MESSAGE', 'PRACTICE_TEXT', 'PRACTICE_COUNTDOWN', 'PRACTICE_GO', 'PRACTICE_TIMEOUT']

class TestCommands(unittest.TestCase):
    def test_client_catalog(self):
        self.assertEqual(set(c.value for c in ClientCommand),set(CLIENT_NAMES))
        self.assertEqual(len(ClientCommand),43)
    def test_server_catalog(self):
        self.assertEqual(set(c.value for c in ServerMessage),set(SERVER_NAMES))
        self.assertEqual(len(ServerMessage),23)
    def test_discovery_catalog(self):
        self.assertEqual({c.value for c in DiscoveryMessage},{'DISCOVER','HERE'})
    def test_request_partition(self):
        self.assertEqual(ONE_WAY_COMMANDS,{ClientCommand.PROGRESS,ClientCommand.PONG})
        self.assertEqual(REQUEST_COMMANDS,set(ClientCommand)-ONE_WAY_COMMANDS)
        for c in ClientCommand:
            with self.subTest(command=c):
                self.assertEqual(requires_request_id(c),c not in ONE_WAY_COMMANDS)
    def test_server_partition(self):
        self.assertEqual(RESPONSE_MESSAGES,{ServerMessage.OK,ServerMessage.ERR})
        self.assertEqual(EVENT_MESSAGES,set(ServerMessage)-RESPONSE_MESSAGES)
        for c in ServerMessage:
            with self.subTest(message=c):
                self.assertEqual(is_response(c),c in RESPONSE_MESSAGES)
                self.assertEqual(is_event(c),c in EVENT_MESSAGES)
    def test_unknown(self):
        with self.assertRaises(ValueError): ClientCommand('UNKNOWN_COMMAND')
