import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from zhongling.collab import CollabManager


class GuestReplayTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name)
        self.mgr = CollabManager(state_file=path / 'rooms.json', relay_cfg_path=path / 'relay.json')
        self.mgr.set_mode('room', mode='collab', host_name='Host', allowed_nodes=['guest@example.com'],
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

    def test_english_locale_replay_extracts_halfwidth_colon_speaker(self):
        with TemporaryDirectory() as td:
            path = Path(td)
            mgr = CollabManager(state_file=path / 'rooms_en.json', relay_cfg_path=path / 'relay.json')
            mgr.set_mode('room', mode='collab', host_name='Host', allowed_nodes=['guest@example.com'],
                         after_msg_id='old', after_msg_count=1, sync_relay=False)
            room = mgr._sessions['room']
            room['relay_synced'] = True
            room['transitions'][-1]['ts'] = '2026-12-24T10:00:00Z'
            with patch('zhongling.collab.is_english', return_value=True):
                prompt, ids = mgr.prepare_outbound_prompt('room', 'shared')
            self.assertIn('Host: shared', prompt)
            mgr.mark_transitions_injected('room', ids)
            messages = [
                dict(id='new', role='assistant', text='private', created_at='2026-12-24T09:00:00Z'),
                dict(id='u', role='user', text=prompt, created_at='2026-12-24T11:00:00Z'),
                dict(id='a', role='assistant', text='reply', created_at='2026-12-24T11:01:00Z', tools=['private']),
            ]
            # Replay must work identically regardless of whether current UI language is English or Chinese
            for replay_en in (True, False):
                with self.subTest(replay_en=replay_en), patch('zhongling.collab.is_english', return_value=replay_en):
                    result = mgr.guest_messages('room', messages, complete_history=True)
                    self.assertEqual([m['text'] for m in result], ['shared', 'reply'])
                    self.assertEqual(result[0]['speaker'], 'Host')
                    self.assertNotIn('tools', result[1])

    def test_mixed_zh_en_speakers_and_non_speaker_colons_in_same_room(self):
        with TemporaryDirectory() as td:
            path = Path(td)
            mgr = CollabManager(state_file=path / 'rooms_mix.json', relay_cfg_path=path / 'relay.json')
            mgr.set_mode('room', mode='collab', host_name='Host', allowed_nodes=['guest@example.com'],
                         after_msg_id='pre', after_msg_count=1, sync_relay=False)
            room = mgr._sessions['room']
            room['relay_synced'] = True
            room['transitions'][-1]['ts'] = '2026-12-24T10:00:00Z'

            with patch('zhongling.collab.is_english', return_value=True):
                p_en_zh_colon, ids = mgr.prepare_outbound_prompt('room', '注意：先看 https://example.com')
            mgr.mark_transitions_injected('room', ids)
            with patch('zhongling.collab.is_english', return_value=False):
                p_zh_en_colon, _ = mgr.prepare_outbound_prompt('room', 'check C:\\logs: 12:30', sender_name='戴玮轩', is_host=False)

            messages = [
                dict(id='pre', role='user', text='私聊：不可泄露', created_at='2026-12-24T09:00:00Z'),
                dict(id='u1', role='user', text=p_en_zh_colon, created_at='2026-12-24T11:00:00Z'),
                dict(id='u2', role='user', text=p_zh_en_colon, created_at='2026-12-24T11:01:00Z'),
                # Unprefixed ordinary content containing colons must NOT be falsely split into speakers
                dict(id='u3', role='user', text='https://example.com/a:b', created_at='2026-12-24T11:02:00Z'),
                dict(id='u4', role='user', text='C:\\Users\\alice\\note.txt', created_at='2026-12-24T11:03:00Z'),
                dict(id='u5', role='user', text='12:30 碰一下', created_at='2026-12-24T11:04:00Z'),
                dict(id='u6', role='user', text='{"key": "value"}', created_at='2026-12-24T11:05:00Z'),
                dict(id='a1', role='assistant', text='ok', created_at='2026-12-24T11:06:00Z', tools=['secret_tool']),
            ]
            for replay_en in (True, False):
                with self.subTest(replay_en=replay_en), patch('zhongling.collab.is_english', return_value=replay_en):
                    result = mgr.guest_messages('room', messages, complete_history=True)
                    self.assertEqual(len(result), 7)
                    self.assertEqual(result[0]['speaker'], 'Host')
                    self.assertEqual(result[0]['text'], '注意：先看 https://example.com')
                    self.assertEqual(result[1]['speaker'], '戴玮轩')
                    self.assertEqual(result[1]['text'], 'check C:\\logs: 12:30')
                    for idx, raw_body in (
                        (2, 'https://example.com/a:b'),
                        (3, 'C:\\Users\\alice\\note.txt'),
                        (4, '12:30 碰一下'),
                        (5, '{"key": "value"}'),
                    ):
                        self.assertNotIn('speaker', result[idx])
                        self.assertEqual(result[idx]['text'], raw_body)
                    self.assertNotIn('tools', result[6])
