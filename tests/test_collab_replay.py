import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from zhongling.collab import CollabManager


class GuestReplayTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name)
        self.mgr = CollabManager(state_file=path / 'rooms.json', relay_cfg_path=path / 'relay.json')
        self.mgr.set_mode('room', mode='collab', host_name='Host', allowed_nodes=['guest'],
                          after_msg_id='old', after_msg_count=1, sync_relay=False)
        self.room = self.mgr._sessions['room']
        self.room['relay_synced'] = True
        self.switch = self.room['transitions'][-1]
        self.switch['ts'] = '2026-12-24T10:00:00Z'
        prompt, ids = self.mgr.prepare_outbound_prompt('room', 'shared')
        self.mgr.mark_transitions_injected('room', ids)
        self.messages = [
            dict(id='new', role='assistant', text='private', created_at='2026-12-24T09:00:00Z'),
            dict(id='u', role='user', text=prompt, created_at='2026-12-24T11:00:00Z'),
            dict(id='a', role='assistant', text='reply', created_at='2026-12-24T11:01:00Z', tools=['private']),
        ]

    def visible(self):
        return self.mgr.guest_messages('room', self.messages, complete_history=True)

    def test_replay_returns_only_shared_turns(self):
        result = self.visible()
        self.assertEqual([m['text'] for m in result], ['shared', 'reply'])
        self.assertEqual(result[0]['speaker'], 'Host')
        self.assertNotIn('tools', result[1])

    def test_missing_id_requires_complete_history_and_marker(self):
        self.assertEqual(self.mgr.guest_messages('room', self.messages), [])
        self.assertEqual(self.mgr.guest_messages('room', self.messages[1:], complete_history=True), [])
        self.messages[1]['text'] = 'Host: shared'
        self.assertEqual(self.visible(), [])

    def test_ambiguous_timestamps(self):
        for i, timestamp in [(0, self.switch['ts']), (0, '2026-12-24T10:01:00Z'),
                             (2, '2026-12-24T09:00:00Z'), (1, '2026-12-24T11:00:00'), (2, None)]:
            with self.subTest(index=i, timestamp=timestamp):
                old = self.messages[i]['created_at']
                self.messages[i]['created_at'] = timestamp
                self.assertEqual(self.visible(), [])
                self.messages[i]['created_at'] = old

    def test_stable_and_duplicate_anchors(self):
        self.messages[0]['id'] = 'old'
        self.assertEqual(len(self.mgr.guest_messages('room', self.messages)), 2)
        self.messages[1]['id'] = 'old'
        self.assertEqual(self.visible(), [])

    def test_unconfirmed_or_revoked(self):
        for record, key, value in [(self.switch, 'injected_into_llm', False), (self.switch, 'after_msg_count', 0),
                                   (self.room, 'allowed_nodes', []), (self.room, 'relay_synced', False),
                                   (self.room, 'mode', 'solo')]:
            with self.subTest(key=key):
                old = record[key]
                record[key] = value
                self.assertEqual(self.visible(), [])
                record[key] = old
