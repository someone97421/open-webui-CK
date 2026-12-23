import importlib.util
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    'audio_probe', Path(__file__).resolve().parents[1] / 'open_webui/utils/audio_probe.py'
)
audio_probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audio_probe)


class AudioProbeTests(unittest.TestCase):
    @patch.object(subprocess, 'run')
    def test_local_audio(self, run):
        run.return_value.stdout = (
            b'{"streams":[{"duration":"2.125","sample_rate":"44100","channels":2}],"format":{"duration":"3"}}'
        )
        path = Path(__file__)
        self.assertEqual(
            audio_probe.probe_audio(path), {'duration_s': 2.125, 'sample_rate': 44100, 'channels': 2}
        )
        args = run.call_args.args[0]
        self.assertEqual(args[args.index('-i') + 1], str(path.absolute()))
        self.assertEqual(args[args.index('-protocol_whitelist') + 1], 'file')
        formats = set(args[args.index('-format_whitelist') + 1].split(','))
        self.assertTrue({'mp3', 'wav'} <= formats)
        self.assertFalse({'hls', 'concat', 'dash'} & formats)
        self.assertGreater(run.call_args.kwargs['timeout'], 0)

    def test_partial_info(self):
        result = {'streams': [{'duration': 'N/A', 'sample_rate': 0, 'channels': 1.5}], 'format': {'duration': '0.25'}}
        self.assertEqual(audio_probe._audio_info(result), {'duration_s': 0.25})
        self.assertEqual(audio_probe._audio_info({'streams': [], 'format': {'duration': '1'}}), {})
        for duration in ('NaN', 'inf', '0', '-1'):
            result = {'streams': [{'duration': duration, 'channels': 1}]}
            self.assertEqual(audio_probe._audio_info(result), {'channels': 1})

    @patch.object(subprocess, 'run')
    def test_unavailable_or_failed_probe(self, run):
        path = Path(__file__)
        self.assertEqual(audio_probe.probe_audio(path / 'absent'), {})
        run.assert_not_called()
        run.return_value.stdout = b'invalid json'
        self.assertEqual(audio_probe.probe_audio(path), {})
        for error in (
            FileNotFoundError(),
            subprocess.TimeoutExpired('ffprobe', 5),
            subprocess.CalledProcessError(1, 'ffprobe'),
        ):
            run.side_effect = error
            self.assertEqual(audio_probe.probe_audio(path), {})
