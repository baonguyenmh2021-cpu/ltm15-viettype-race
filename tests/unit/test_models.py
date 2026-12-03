import json
import unittest
from dataclasses import FrozenInstanceError
from common.enums import Role,ActivityState,Difficulty,RoomState,RaceState,ParticipantState
from common.models import OnlineUser,RoomMember,RoomSnapshot,RacePlayerProgress,RaceSnapshot,RaceResultItem,RaceResultSnapshot

class TestModels(unittest.TestCase):
    def setUp(self):
        self.user=OnlineUser('S001','An',Role.PLAYER,ActivityState.LOBBY)
        self.member=RoomMember('S001','An',False)
        self.room=RoomSnapshot('VN0001',RoomState.WAITING,(self.member,),'S001',8,Difficulty.EASY,'Đua LAN')
        self.progress=RacePlayerProgress('S001','An',25,50.0,ParticipantState.RACING)
        self.race=RaceSnapshot('R001',(self.progress,))
        self.completed=RaceResultItem('S001','An',1,30.0,100.0,20000,ParticipantState.COMPLETED)
        self.dnf=RaceResultItem('S002','Bình',None,None,None,None,ParticipantState.DNF)
        self.result=RaceResultSnapshot('R001',RaceState.FINISHED,(self.completed,self.dnf))
    def test_online_user(self):
        self.assertEqual(self.user.to_payload(),{'session_id':'S001','name':'An','role':'PLAYER','activity':'LOBBY'})
    def test_room_member(self):
        self.assertEqual(self.member.to_payload(),{'id':'S001','name':'An','ready':False})
    def test_room_snapshot(self):
        self.assertEqual(self.room.to_payload(),{'room_id':'VN0001','state':'WAITING','members':[self.member.to_payload()],'host_id':'S001','capacity':8,'difficulty':'EASY','room_name':'Đua LAN','wait_remaining_ms':None})
    def test_race_progress(self):
        self.assertEqual(self.progress.to_payload(),{'id':'S001','name':'An','correct_chars':25,'progress':50.0,'status':'RACING'})
        self.assertEqual(self.race.to_payload(),{'race_id':'R001','players':[self.progress.to_payload()]})
    def test_race_results(self):
        self.assertEqual(self.completed.to_payload(),{'id':'S001','name':'An','rank':1,'wpm':30.0,'accuracy':100.0,'duration_ms':20000,'status':'COMPLETED'})
        self.assertEqual(self.dnf.to_payload(),{'id':'S002','name':'Bình','rank':None,'wpm':None,'accuracy':None,'duration_ms':None,'status':'DNF'})
        self.assertEqual(self.result.to_payload(),{'race_id':'R001','state':'FINISHED','results':[self.completed.to_payload(),self.dnf.to_payload()]})
    def test_json_roundtrip(self):
        for obj in (self.user,self.member,self.room,self.progress,self.race,self.completed,self.dnf,self.result):
            with self.subTest(model=type(obj).__name__):
                payload=obj.to_payload()
                self.assertEqual(json.loads(json.dumps(payload,ensure_ascii=False,allow_nan=False)),payload)
    def test_frozen_and_payload_isolation(self):
        with self.assertRaises(FrozenInstanceError): self.member.ready=True
        payload=self.room.to_payload()
        payload['members'][0]['ready']=True
        self.assertFalse(self.room.members[0].ready)
        self.assertFalse(self.room.to_payload()['members'][0]['ready'])
