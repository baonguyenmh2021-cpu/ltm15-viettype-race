import json
import unittest
from common import enums as e

class TestEnums(unittest.TestCase):
    def test_catalogs(self):
        catalogs={e.Role:'GUEST PLAYER ADMIN',e.RoomType:'PUBLIC PRIVATE',e.Difficulty:'EASY MEDIUM HARD',
          e.ConnectionState:'DISCONNECTED NEGOTIATING CONNECTED AUTHENTICATED',
          e.ActivityState:'LOBBY IN_ROOM IN_PRACTICE ADMIN_DASHBOARD',
          e.RoomState:'WAITING COUNTDOWN RACING FINISHED',e.RaceState:'COUNTDOWN RACING FINISHED CANCELLED',
          e.ParticipantState:'PENDING_START RACING COMPLETED DNF',
          e.PracticeState:'IDLE COUNTDOWN PRACTICING COMPLETED CANCELLED EXPIRED',
          e.PersistenceState:'PENDING SAVED FAILED'}
        for cls,values in catalogs.items():
            with self.subTest(enum=cls.__name__):
                self.assertEqual({v.value for v in cls},set(values.split()))
    def test_participant_roles(self):
        self.assertEqual(e.PARTICIPANT_ROLES,{e.Role.GUEST,e.Role.PLAYER})
        self.assertNotIn(e.Role.ADMIN,e.PARTICIPANT_ROLES)
    def test_terminal_states(self):
        self.assertEqual(e.TERMINAL_RACE_STATES,{e.RaceState.FINISHED,e.RaceState.CANCELLED})
        self.assertEqual(e.TERMINAL_PARTICIPANT_STATES,{e.ParticipantState.COMPLETED,e.ParticipantState.DNF})
        self.assertEqual(e.TERMINAL_PRACTICE_STATES,{e.PracticeState.COMPLETED,e.PracticeState.CANCELLED,e.PracticeState.EXPIRED})
        self.assertEqual(e.TERMINAL_PERSISTENCE_STATES,{e.PersistenceState.SAVED,e.PersistenceState.FAILED})
    def test_wire_values(self):
        self.assertEqual(json.loads(json.dumps({'role':e.Role.PLAYER,'state':e.RoomState.WAITING})),{'role':'PLAYER','state':'WAITING'})
        self.assertIs(e.RoomState('WAITING'),e.RoomState.WAITING)
        with self.assertRaises(ValueError): e.Role('HOST')
        with self.assertRaises(ValueError): e.RoomState('UNKNOWN')
