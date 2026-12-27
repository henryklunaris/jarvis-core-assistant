"""A click on Core cuts off the line being said, and half a line is never kept."""
import os
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from unittest import mock
import helpers  # noqa: F401
import voice


class Hush(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "line.wav")
        mock.patch.object(voice, "tts_path", return_value=self.path).start()
        mock.patch.object(voice, "speaker_now", return_value=0).start()
        self.addCleanup(mock.patch.stopall)
        voice.talking[:] = [False, 0.0]

    def test_nothing_to_stop(self):
        self.assertFalse(voice.hush())

    def test_cuts_off_a_new_line_without_saving_it(self):
        def pieces(_size):
            for _ in range(200):
                time.sleep(0.02)
                yield b"\0" * 4096
        out = mock.MagicMock()
        out.__enter__.return_value = out
        with mock.patch.object(voice, "ask_voice", return_value=nullcontext(mock.Mock(iter_content=pieces))), \
                mock.patch.object(voice.sd, "OutputStream", return_value=out):
            self.stops_quickly()
        out.abort.assert_called_once()
        self.assertFalse(os.path.exists(self.path))

    def test_cuts_off_a_saved_line(self):
        open(self.path, "w").close()
        real = voice.subprocess.Popen
        with mock.patch.object(voice.subprocess, "Popen", side_effect=lambda _cmd: real(["sleep", "4"])):
            self.stops_quickly()

    def stops_quickly(self):
        threading.Timer(0.4, voice.hush).start()
        start = time.time()
        voice.speak("hello")
        self.assertLess(time.time() - start, 1)
        self.assertFalse(voice.reading())
        self.assertTrue(voice.hush())  # a click just as it ends doesn't start a chat


if __name__ == "__main__":
    unittest.main()
