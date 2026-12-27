"""Check Phase C capture metadata against the exact RGB samples used by the report."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from audit_arcade_quality import read_native_frames


class FrameRecords(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.csv = self.folder / 'frames.csv'
        self.header = 'id,phase,file,nonzero_channels\n'
        self.start = '1,start,001_start.rgb,0\n'
        self.play = '1,play,001_play.rgb,1\n'
        (self.folder / '001_start.rgb').write_bytes(bytes(768))
        (self.folder / '001_play.rgb').write_bytes(b'\x01' + bytes(767))

    def test_opening_and_later_play_are_distinct(self):
        self.csv.write_text(self.header + self.start + self.play)
        frames = read_native_frames(self.folder)
        self.assertEqual(set(frames), {(1, 'start'), (1, 'play')})

    def test_duplicate_keys_and_reused_files_are_rejected(self):
        for extra in (self.play, '1,start,001_play.rgb,1\n'):
            with self.subTest(extra=extra):
                self.csv.write_text(self.header + self.play + extra)
                with self.assertRaises(ValueError):
                    read_native_frames(self.folder)

    def test_missing_channels_and_replaced_pixels_are_rejected(self):
        self.csv.write_text(self.header + self.play)
        for data in (bytes(767), bytes(768)):
            with self.subTest(size=len(data)):
                (self.folder / '001_play.rgb').write_bytes(data)
                with self.assertRaises(ValueError):
                    read_native_frames(self.folder)
