import os
import unittest
from pytest import MonkeyPatch
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scriptcut.engine.transcriber import AudioTranscriber


def segment(text):
    return SimpleNamespace(text=text, words=[SimpleNamespace(
        word=text, start=0., end=1., probability=.95)])


class TranscriberFallbackTests(unittest.TestCase):
    def run_fallback(self, lazy):
        with MonkeyPatch.context() as env:
            env.setenv('SCRIPTCUT_DEVICE', 'cuda')
            transcriber = AudioTranscriber(device='cuda')
        gpu, cpu = Mock(), Mock()
        info = SimpleNamespace(language='en', duration=2.)

        def broken_segments():
            yield segment('partial GPU result')
            raise RuntimeError('Library cublas64_12.dll is not found or cannot be loaded')

        if lazy:
            gpu.transcribe.return_value = (broken_segments(), info)
        else:
            gpu.transcribe.side_effect = RuntimeError('Library cublas64_12.dll is not found or cannot be loaded')
        cpu.transcribe.return_value = (iter([segment('CPU result')]), info)
        constructor = Mock(side_effect=[gpu, cpu])
        with patch.dict('sys.modules', {'faster_whisper': SimpleNamespace(WhisperModel=constructor)}), \
                patch.object(transcriber, 'extract_audio') as extract, \
                patch.object(transcriber, 'detect_acoustic_silences', return_value=[]) as silence, \
                self.assertLogs('scriptcut.engine.transcriber', level='WARNING') as logs:
            result = transcriber.transcribe('sample.mp4', language='en')
        self.assertEqual(result['text'], 'CPU result')
        self.assertEqual([w['id'] for w in result['words']], [1])
        self.assertEqual(transcriber.device, 'cpu')
        self.assertEqual(transcriber.compute_type, 'int8')
        self.assertEqual([c.kwargs['device'] for c in constructor.call_args_list], ['cuda', 'cpu'])
        self.assertIn('cublas64_12.dll', logs.output[0])
        extract.assert_called_once()
        silence.assert_called_once()
        self.assertEqual(cpu.transcribe.call_args.kwargs['language'], 'en')

    def test_cuda_error_when_inference_starts_retries_cpu(self):
        self.run_fallback(lazy=False)

    def test_cuda_error_during_iteration_discards_partial_results(self):
        self.run_fallback(lazy=True)

    def test_cpu_failure_is_not_retried_or_mislabeled_cuda(self):
        with MonkeyPatch.context() as env:
            env.setenv('SCRIPTCUT_DEVICE', 'cpu')
            transcriber = AudioTranscriber(device='cpu')
        constructor = Mock(side_effect=RuntimeError('CPU model is unavailable'))
        with patch.dict('sys.modules', {'faster_whisper': SimpleNamespace(WhisperModel=constructor)}), \
                patch.object(transcriber, 'extract_audio'):
            with self.assertRaisesRegex(RuntimeError, 'CPU model is unavailable'):
                transcriber.transcribe('sample.mp4')
        constructor.assert_called_once()


FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures', 'zoom')


class TranscriberReanchorTests(unittest.TestCase):
    def test_transcribe_reanchors_words(self):
        import json
        words = json.load(open(os.path.join(FIX, 'i_wish.words.json'), encoding='utf-8'))
        info = SimpleNamespace(language='en', duration=4.5)
        transcriber = AudioTranscriber(device='cpu')
        with patch.object(transcriber, '_run_transcription', return_value=(info, words, ['i wish'])), \
                patch.object(transcriber, 'extract_audio'), \
                patch.object(transcriber, 'detect_acoustic_silences', return_value=[]):
            result = transcriber.transcribe(os.path.join(FIX, 'i_wish.wav'))
        i_word = next(w for w in result['words'] if w['word'] == 'i')
        self.assertGreaterEqual(i_word['start'], 2.40)
        self.assertIn('events', result)

    def test_transcribe_range_filters_and_offsets(self):
        info = SimpleNamespace(language='en', duration=3.5)
        rel = [{'id': 1, 'word': 'a', 'start': 0.2, 'end': 0.4, 'confidence': 1.0, 'is_deleted': False},
               {'id': 2, 'word': 'b', 'start': 1.2, 'end': 1.5, 'confidence': 1.0, 'is_deleted': False},
               {'id': 3, 'word': 'c', 'start': 3.0, 'end': 3.3, 'confidence': 1.0, 'is_deleted': False}]
        transcriber = AudioTranscriber(device='cpu')
        with patch.object(transcriber, '_run_transcription', return_value=(info, rel, ['a b c'])) as run:
            out = transcriber.transcribe_range(os.path.join(FIX, 'company.wav'), 1.5, 3.0, context=1.0)
        run.assert_called_once()
        self.assertEqual([w['word'] for w in out], ['b'])
        self.assertAlmostEqual(out[0]['start'], 1.7, delta=0.1)


if __name__ == '__main__':
    unittest.main()
