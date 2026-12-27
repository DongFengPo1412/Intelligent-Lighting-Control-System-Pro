"""Synthetic local LBPH samples, no camera or speaker."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import numpy as np
import identity_store


class IdentityRefresh(unittest.TestCase):
    def test_atomic_labels_and_rollback(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(
            identity_store, "data_dir", return_value=Path(temp)
        ):
            store = identity_store.IdentityStore()
            rng = np.random.default_rng(29)
            old, new = rng.integers(0, 256, (2, 100, 100), dtype=np.uint8)
            store.enroll("Z", old)
            (store.root / "Z" / "empty.png").touch()
            with patch.object(store.cv2.face, "LBPHFaceRecognizer_create", side_effect=RuntimeError):
                with self.assertRaises(RuntimeError):
                    store.enroll("A", new)
            self.assertFalse(list((store.root / "A").glob("*.png")))
            self.assertEqual(store.predict(old)[0], "Z")
            store.enroll("A", new)
            self.assertEqual(store.predict(old)[0], "Z")
            self.assertEqual(identity_store.IdentityStore().predict(new)[0], "A")
            for sample in store.root.glob("*/*.png"):
                sample.unlink()
            store.train()
            self.assertEqual(store.predict(old), (None, None))
