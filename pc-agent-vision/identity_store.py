"""Local LBPH enrollment, not a security/biometric authentication mechanism."""

import re
import threading
import numpy as np
from uuid import uuid4
from pro_paths import data_dir


class IdentityStore:
    def __init__(self):
        import cv2

        self.cv2 = cv2
        self.root = data_dir() / "faces"
        self.root.mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self.model = None
        self.names = []
        self.ready = False
        self.train()

    def train(self):
        # Never mutate an active label map until the replacement model is usable.
        with self.lock:
            images, labels, names = [], [], []
            for folder in sorted(self.root.iterdir()):
                if not folder.is_dir():
                    continue
                label = len(names)
                for path in sorted(folder.glob("*.png")):
                    raw = np.fromfile(path, dtype=np.uint8)
                    if not raw.size:
                        continue
                    try:
                        gray = self.cv2.imdecode(raw, self.cv2.IMREAD_GRAYSCALE)
                    except self.cv2.error:
                        continue
                    if gray is None or min(gray.shape) < 10:
                        continue
                    if len(names) == label:
                        names.append(folder.name)
                    images.append(gray)
                    labels.append(label)
            candidate = None
            if images:
                candidate = self.cv2.face.LBPHFaceRecognizer_create()
                candidate.train(images, np.asarray(labels, dtype=np.int32))
            self.model, self.names, self.ready = candidate, names, bool(images)

    def enroll(self, name, image):
        if not isinstance(name, str) or not re.fullmatch(r"[\w -]{1,40}", name):
            raise ValueError("Invalid identity name")
        if image is None or min(image.shape[:2]) < 10:
            raise ValueError("Invalid identity crop")
        ok, encoded = self.cv2.imencode(".png", image)
        if not ok:
            raise OSError("Cannot encode enrollment")
        with self.lock:
            folder = self.root / name
            folder.mkdir(exist_ok=True)
            path = folder / (uuid4().hex + ".png")
            try:
                encoded.tofile(path)
                self.train()
            except Exception:
                path.unlink(missing_ok=True)
                raise
            return dict(name=name, samples=len(list(folder.glob("*.png"))))

    def predict(self, image):
        with self.lock:
            if not self.ready or image is None:
                return None, None
            label, distance = self.model.predict(image)
            if distance < 65 and 0 <= label < len(self.names):
                return self.names[label], float(distance)
            return None, float(distance)
