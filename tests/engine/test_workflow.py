import json
import tempfile
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from tests.engine.legacy_server import server
from scriptcut.engine.caption_styler import pack_words_into_cues
from scriptcut.engine.drift_schema import DriftProjectModel


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.probe = patch('scriptcut.engine.drift_schema.probe_video', return_value={
            'duration': 10, 'fps': 30, 'width': 1920, 'height': 1080,
        })
        self.probe.start()
        self.directory = tempfile.TemporaryDirectory(dir=server.BASE_DIR / 'projects')
        self.addCleanup(self.directory.cleanup)
        self.addCleanup(self.probe.stop)
        self.addCleanup(self.clear_project)
        self.config_patch = patch.object(server.storage, 'CONFIG_FILE', Path(self.directory.name) / 'workspace.json')
        self.config_patch.start()
        self.addCleanup(self.config_patch.stop)
        self.temp_patch = patch.object(tempfile, 'tempdir', tempfile.tempdir)
        self.temp_patch.start()
        self.addCleanup(self.temp_patch.stop)
        server.storage.configure_storage(Path(self.directory.name) / 'workspace')
        self.file = Path(self.directory.name) / 'test.drift'
        self.project = DriftProjectModel(str(Path(self.directory.name) / 'video.mp4'), aspect_ratio='9:16')
        Path(self.project.video_path).write_bytes(b'test media')
        self.project.set_transcript([
            {'id': 1, 'start': 0., 'end': 1., 'word': 'Hello', 'is_deleted': False},
            {'id': 2, 'start': 3., 'end': 4., 'word': 'world.', 'is_deleted': False},
            {'id': 3, 'start': 6., 'end': 7., 'word': 'Again.', 'is_deleted': False},
        ], [{'start': 1., 'end': 3., 'is_deleted': False},
            {'start': 4., 'end': 6., 'is_deleted': False}])
        self.project.caption_style = 'neon_cyber'
        self.project.caption_cues = pack_words_into_cues(self.project.words, self.project.caption_style)
        self.project.save_to_drift_file(str(self.file))
        server.CURRENT_PROJECT = self.project
        server.CURRENT_DRIFT_FILE = str(self.file)
        self.client = TestClient(server.app)

    @staticmethod
    def clear_project():
        server.CURRENT_PROJECT = server.CURRENT_DRIFT_FILE = None

    def test_studio_round_trip_preserves_cuts_captions_and_canvas(self):
        self.project.cut_silences()
        self.project.cut_words([3])
        self.project.caption_cues = pack_words_into_cues(self.project.words, self.project.caption_style)
        self.project.save_to_drift_file(str(self.file))
        loaded = DriftProjectModel.load_from_drift_file(str(self.file))
        self.assertFalse(loaded.read_only)
        self.assertEqual(loaded.compute_keep_segments(), self.project.compute_keep_segments())
        self.assertEqual(loaded.caption_cues, self.project.caption_cues)
        self.assertEqual((loaded.width, loaded.height), (1080, 1920))
        self.assertEqual(loaded.caption_style, 'neon_cyber')
        self.assertEqual(loaded.asset_id, self.project.asset_id)
        self.assertEqual(loaded.to_drift_json()['tracks'][1]['clips'][0]['subtitleCues'],
                         self.project.to_drift_json()['tracks'][1]['clips'][0]['subtitleCues'])

    def test_desktop_edits_preserve_all_assets_and_are_read_only(self):
        document = json.loads(self.file.read_text())
        document['assets'].append({'id': 'music_asset', 'path': 'music.wav'})
        document['tracks'].append({'id': 'music', 'type': 'Audio', 'clips': [{'assetId': 'music_asset'}]})
        document['bookmarks'] = [{'time': 10, 'custom': 'keep'}]
        self.file.write_text(json.dumps(document))
        loaded = DriftProjectModel.load_from_drift_file(str(self.file))
        self.assertTrue(loaded.read_only)
        self.assertEqual(loaded.to_drift_json(), document)
        with self.assertRaises(ValueError):
            loaded.save_to_drift_file(str(self.file))
        server.CURRENT_PROJECT = loaded
        self.assertEqual(self.client.post('/api/cut_words', json={'word_ids': [1]}).status_code, 409)
        self.assertEqual(json.loads(self.file.read_text()), document)

    def test_individual_silence_restore_and_restore_all(self):
        response = self.client.post('/api/toggle_silence', json={'index': 0, 'should_delete': True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([s['is_deleted'] for s in response.json()['silences']], [True, False])
        response = self.client.post('/api/toggle_silence', json={'index': 0, 'should_delete': False})
        self.assertEqual([s['is_deleted'] for s in response.json()['silences']], [False, False])
        self.client.post('/api/cut_silences', json={})
        self.client.post('/api/cut_words', json={'word_ids': [1]})
        response = self.client.post('/api/restore_all').json()
        self.assertFalse(any(s['is_deleted'] for s in response['silences']))
        self.assertFalse(any(w['is_deleted'] for w in response['words']))
        response = self.client.post('/api/cut_words', json={'word_ids': [1]}).json()
        self.assertTrue(response['words'][0]['is_deleted'])
        self.assertFalse(any(s['is_deleted'] for s in response['silences']))

    def test_external_changes_block_edits_before_memory_changes(self):
        self.file.write_text('{"desktop": "changed"}')
        response = self.client.post('/api/cut_words', json={'word_ids': [1]})
        self.assertEqual(response.status_code, 409)
        self.assertFalse(server.CURRENT_PROJECT.words[0]['is_deleted'])
        self.assertEqual(json.loads(self.file.read_text()), {'desktop': 'changed'})

    def test_bulk_cut_and_restore_leave_unselected_words_unchanged(self):
        self.client.post('/api/cut_words', json={'word_ids': [2]})
        response = self.client.post('/api/cut_words', json={'word_ids': [1, 3], 'should_delete': True})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(all(w['is_deleted'] for w in response.json()['words']))
        response = self.client.post('/api/cut_words', json={'word_ids': [1, 3], 'should_delete': False})
        self.assertEqual([w['is_deleted'] for w in response.json()['words']], [False, True, False])
        saved = DriftProjectModel.load_from_drift_file(str(self.file))
        self.assertEqual([w['is_deleted'] for w in saved.words], [False, True, False])

    def test_word_correction_preserves_timing_cuts_and_updates_captions(self):
        before = dict(server.CURRENT_PROJECT.words[0])
        response = self.client.post('/api/update_word_text', json={'word_id': 1, 'text': '  नमस्ते  '})
        self.assertEqual(response.status_code, 200)
        word = response.json()['words'][0]
        self.assertEqual(word['word'], 'नमस्ते')
        self.assertEqual(word['original_word'], 'Hello')
        for key in ['id', 'start', 'end', 'is_deleted']:
            self.assertEqual(word[key], before[key])
        self.assertIn('नमस्ते', ' '.join(c['text'] for c in response.json()['caption_cues']))
        self.client.post('/api/cut_words', json={'word_ids': [1]})
        self.client.post('/api/update_word_text', json={'word_id': 1, 'text': 'Namaste'})
        loaded = DriftProjectModel.load_from_drift_file(str(self.file))
        self.assertEqual(loaded.words[0]['word'], 'Namaste')
        self.assertEqual(loaded.words[0]['original_word'], 'Hello')
        self.assertTrue(loaded.words[0]['is_deleted'])
        self.assertNotIn('Namaste', ' '.join(c['text'] for c in loaded.caption_cues))
        self.assertEqual(loaded.to_drift_json()['assets'][0]['transcript']['words'][0]['text'], 'Namaste')

    def test_invalid_word_corrections_are_rejected(self):
        before = self.file.read_bytes()
        for text in ['', '   ', 'a' * 501]:
            response = self.client.post('/api/update_word_text', json={'word_id': 1, 'text': text})
            self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.post('/api/update_word_text', json={'word_id': 999, 'text': 'test'}).status_code, 422)
        self.assertEqual(self.file.read_bytes(), before)

    def test_failed_correction_save_preserves_original_text(self):
        before = self.file.read_bytes()
        with patch('scriptcut.engine.drift_schema.os.replace', side_effect=OSError('disk failure')):
            response = self.client.post('/api/update_word_text', json={'word_id': 1, 'text': 'Corrected'})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(server.CURRENT_PROJECT.words[0]['word'], 'Hello')
        self.assertEqual(self.file.read_bytes(), before)

    def test_resume_project_after_restart_preserves_edits_without_transcription(self):
        self.client.post('/api/update_word_text', json={'word_id': 1, 'text': 'Namaste'})
        self.client.post('/api/cut_words', json={'word_ids': [2]})
        server.storage.remember_project(self.file)
        before = self.file.read_bytes()
        self.clear_project()
        with patch.object(server.TRANSCRIBER, 'transcribe') as transcribe:
            response = self.client.get('/api/session')
        self.assertEqual(response.status_code, 200)
        project = response.json()
        self.assertEqual(project['words'][0]['word'], 'Namaste')
        self.assertTrue(project['words'][1]['is_deleted'])
        self.assertFalse(project['read_only'])
        self.assertTrue(Path(project['drift_file']).is_relative_to(server.storage.directories()['projects']))
        self.assertEqual(self.file.read_bytes(), before)
        transcribe.assert_not_called()

    def test_storage_change_copies_active_project_media_and_processing_temp(self):
        folder = Path(self.directory.name) / 'external_drive_workspace'
        self.file.with_name(self.file.name + '.scenes.json').write_text(json.dumps({'scenes': [{'id': 'example_scene', 'status': 'completed'}]}))
        generated = self.file.parent / 'generated'
        generated.mkdir()
        (generated / 'example_scene.mp4').write_bytes(b'generated clip')
        before = self.file.read_bytes()
        response = self.client.post('/api/settings', json={'storage_root': str(folder)})
        self.assertEqual(response.status_code, 200)
        project = response.json()['project']
        imported = Path(project['drift_file'])
        self.assertTrue(imported.is_relative_to(folder / 'projects'))
        document = json.loads(imported.read_text(encoding='utf-8'))
        media = Path(document['assets'][0]['path'])
        self.assertTrue(media.is_relative_to(folder / 'uploads'))
        self.assertEqual(media.read_bytes(), b'test media')
        self.assertEqual(Path(tempfile.gettempdir()), folder / 'temp')
        self.assertEqual(self.file.read_bytes(), before)
        self.assertTrue(imported.with_name(imported.name + '.scenes.json').is_file())
        self.assertEqual((folder / 'projects/generated/example_scene.mp4').read_bytes(), b'generated clip')
        # Reopening the same original reuses the imported edit instead of replacing it.
        self.client.post('/api/update_word_text', json={'word_id': 1, 'text': 'Corrected'})
        response = self.client.post('/api/load_project', json={'filepath': str(self.file)})
        self.assertEqual(response.json()['drift_file'], str(imported))
        self.assertEqual(response.json()['words'][0]['word'], 'Corrected')

    def test_new_upload_uses_selected_workspace(self):
        folder = server.storage.directories()['root']
        transcript = {'words': self.project.words, 'silences': self.project.silences}
        with patch.object(server.TRANSCRIBER, 'transcribe', return_value=transcript), \
                patch.object(server.shutil, 'copyfileobj', wraps=shutil.copyfileobj) as copy:
            response = self.client.post('/api/upload', files={'file': ('new.mp4', b'x' * (2 * 1024 * 1024), 'video/mp4')})
        self.assertEqual(response.status_code, 200)
        project = Path(response.json()['drift_file'])
        media = Path(json.loads(project.read_text(encoding='utf-8'))['assets'][0]['path'])
        self.assertTrue(project.is_relative_to(folder / 'projects'))
        self.assertTrue(media.is_relative_to(folder / 'uploads'))
        self.assertEqual(server.storage.last_project(), project)
        # Multipart files larger than 1 MiB spill to disk before the endpoint.
        spooled = copy.call_args.args[0]
        self.assertTrue(Path(spooled.name).is_relative_to(folder / 'temp'))

    def test_invalid_storage_change_keeps_previous_settings(self):
        blocker = Path(self.directory.name) / 'file_not_folder'
        blocker.write_bytes(b'keep')
        before = server.storage.directories()['root']
        response = self.client.post('/api/settings', json={'storage_root': str(blocker / 'workspace')})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(server.storage.directories()['root'], before)
        self.assertEqual(blocker.read_bytes(), b'keep')

    def test_failed_save_keeps_previous_state_and_file(self):
        before = self.file.read_bytes()
        with patch('scriptcut.engine.drift_schema.os.replace', side_effect=OSError('disk failure')):
            response = self.client.post('/api/cut_words', json={'word_ids': [1]})
        self.assertEqual(response.status_code, 500)
        self.assertFalse(server.CURRENT_PROJECT.words[0]['is_deleted'])
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(list(self.file.parent.glob('*.tmp')), [])

    def test_successful_save_retains_previous_version(self):
        before = self.file.read_bytes()
        self.client.post('/api/cut_words', json={'word_ids': [1]})
        self.assertEqual(self.file.with_name(self.file.name + '.bak').read_bytes(), before)

    def test_launch_uses_separate_copy(self):
        with patch('web_server.launch_drift', return_value={'success': True}) as launch:
            response = self.client.post('/api/launch_drift')
        self.assertEqual(response.status_code, 200)
        handoff = Path(launch.call_args.args[0])
        self.addCleanup(handoff.unlink, missing_ok=True)
        self.assertNotEqual(handoff, self.file)
        self.assertTrue(handoff.exists())
        self.assertEqual(server.CURRENT_DRIFT_FILE, str(self.file))

    def test_network_and_file_access_restrictions(self):
        self.assertEqual(self.client.get('/api/video', params={'path': str(server.BASE_DIR / 'README.md')}).status_code, 403)
        self.assertEqual(self.client.get('/api/video', params={'path': self.project.video_path}).status_code, 200)
        self.assertEqual(self.client.post('/api/restore_all', headers={'Origin': 'https://example.com'}).status_code, 403)
        self.assertEqual(self.client.get('/api/health', headers={'Host': 'example.com'}).status_code, 400)
        self.assertEqual(self.client.post('/api/load_project', json={'filepath': str(server.BASE_DIR / 'README.md')}).status_code, 403)
        self.assertEqual(self.client.post('/api/toggle_silence', json={'index': 99, 'should_delete': True}).status_code, 422)

    def test_repeated_takes_are_suggestions(self):
        words = []
        for index, text in enumerate(['Today', 'we', 'learn.', 'Today', 'we', 'learn.']):
            words.append({'id': index, 'word': text, 'start': index, 'end': index + .8, 'is_deleted': False})
        self.project.set_transcript(words, [])
        result = self.project.apply_ai_smart_draft()
        self.assertEqual(len(result['repeated_takes']), 1)
        self.assertFalse(any(w['is_deleted'] for w in self.project.words))
        self.assertEqual(self.project.silences, [])

    def test_stale_browser_revision_is_rejected(self):
        revision = server.CURRENT_REVISION
        self.client.post('/api/cut_words', json={'word_ids': [1]}, headers={'X-Studio-Revision': revision})
        response = self.client.post('/api/restore_all', headers={'X-Studio-Revision': revision})
        self.assertEqual(response.status_code, 409)
        self.assertTrue(server.CURRENT_PROJECT.words[0]['is_deleted'])

    def test_bookmark_only_desktop_edits_are_protected(self):
        document = json.loads(self.file.read_text())
        document['bookmarks'] = [{'timeUs': 500_000, 'name': 'Keep this marker'}]
        self.file.write_text(json.dumps(document))
        loaded = DriftProjectModel.load_from_drift_file(str(self.file))
        self.assertTrue(loaded.read_only)
        self.assertEqual(loaded.to_drift_json(), document)

    def test_cuts_do_not_erase_short_kept_words(self):
        self.project.set_transcript([
            {'id': 1, 'word': 'cut', 'start': 0., 'end': 1., 'is_deleted': True},
            {'id': 2, 'word': 'I', 'start': 1., 'end': 1.05, 'is_deleted': False},
            {'id': 3, 'word': 'cut', 'start': 1.05, 'end': 2., 'is_deleted': True},
        ], [])
        self.assertIn({'start': 1., 'end': 1.05}, self.project.compute_keep_segments())

    def test_caption_boundary_inside_cut_is_clipped(self):
        self.project.cut_silences()
        self.project.caption_cues = [{'start': 2., 'end': 4., 'text': 'world'}]
        cue = self.project.to_drift_json()['tracks'][1]['clips'][0]['subtitleCues'][0]
        self.assertEqual((cue['startUs'], cue['endUs']), (1_000_000, 2_000_000))

    def test_scene_api_requires_both_approvals(self):
        from scriptcut.engine import scene_workflow as flow
        scene = {"id": "abc", "status": "proposed", "idea": "river"}
        state = {"model": "test/model:free", "fingerprint": flow.fingerprint(self.project), "scenes": [scene]}
        flow.save(str(self.file), state)
        with patch.object(flow, 'request') as remote:
            response = self.client.post('/api/scenes/generate', json={'scene_id': 'abc', 'prompt': 'A river sketch flowing across the paper.'})
            self.assertEqual(response.status_code, 422)
            response = self.client.post('/api/scenes/generate', json={'scene_id': 'abc', 'prompt': 'A river sketch flowing across the paper.', 'approve_paid_generation': True})
            self.assertEqual(response.status_code, 409)
            remote.assert_not_called()
        with patch.object(flow, 'chat', return_value={'prompt': 'A river sketch flowing across the paper.'}):
            response = self.client.post('/api/scenes/describe', json={'scene_id': 'abc'})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['scenes'][0]['status'], 'described')
        with patch.object(flow, 'capabilities', return_value={'supported_durations': [5], 'supported_resolutions': ['720p'], 'supported_aspect_ratios': ['16:9']}), patch.object(flow, 'request', return_value={'id': 'job123', 'status': 'pending'}) as remote:
            payload = {'scene_id': 'abc', 'prompt': 'A river sketch flowing across the paper.', 'approve_paid_generation': True}
            self.assertEqual(self.client.post('/api/scenes/generate', json=payload).status_code, 200)
            self.assertEqual(self.client.post('/api/scenes/generate', json=payload).status_code, 409)
            self.assertEqual(remote.call_count, 1)
        with patch.object(flow, 'request', return_value={'status': 'completed', 'usage': {'cost': .1}}):
            response = self.client.post('/api/scenes/poll', json={'scene_id': 'abc'})
            self.assertEqual(response.json()['scenes'][0]['status'], 'completed')
        self.assertEqual(self.client.get('/api/scenes').json()['scenes'][0]['job_id'], 'job123')

    def test_scene_sentence_edits_drive_description_and_reset_approval(self):
        from scriptcut.engine import scene_workflow as flow
        scene = {"id": "editable", "status": "proposed", "passage": "First. Second.", "idea": "sketch", "reason": "explain", "style": "pencil"}
        flow.save(str(self.file), {"model": "test/model:free", "fingerprint": flow.fingerprint(self.project), "scenes": [scene]})
        with patch.object(flow, 'chat', return_value={'prompt': 'Animate only the approved sentence with a pencil sketch.'}) as model:
            response = self.client.post('/api/scenes/describe', json={'scene_id': 'editable', 'passage': 'Second. Added sentence.'})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(model.call_args.args[2]['passage'], 'Second. Added sentence.')
        response = self.client.post('/api/scenes/save', json={'scene_id': 'editable', 'prompt': 'My edited scene description for the next step.'})
        self.assertEqual(response.json()['scenes'][0]['prompt'], 'My edited scene description for the next step.')
        response = self.client.post('/api/scenes/save', json={'scene_id': 'editable', 'passage': 'Second.'})
        updated = response.json()['scenes'][0]
        self.assertEqual(updated['status'], 'proposed')
        self.assertNotIn('prompt', updated)
        with patch.object(flow, 'request') as remote:
            response = self.client.post('/api/scenes/generate', json={'scene_id': 'editable', 'prompt': 'My edited scene description for the next step.', 'approve_paid_generation': True})
            self.assertEqual(response.status_code, 409)
            remote.assert_not_called()
        response = self.client.post('/api/scenes/describe', json={'scene_id': 'editable', 'passage': '   '})
        self.assertEqual(response.status_code, 422)


if __name__ == '__main__':
    unittest.main()
