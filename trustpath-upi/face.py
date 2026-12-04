"""Face checks on this computer, no network: OpenCV's YuNet finds a face, SFace compares two faces.

shortcut: no depth or deepfake detection. The random head turns stop a flat photo or an old video, not a
determined attacker with a virtual camera. A real app needs a certified liveness check on the phone.
"""
import threading
from pathlib import Path

MODELS = Path(__file__).parent / "models"
DETECTOR = MODELS / "face_detection_yunet_2023mar.onnx"
RECOGNIZER = MODELS / "face_recognition_sface_2021dec.onnx"

# Cosine similarity. SFace's published same-person line is 0.363; the band around it goes to a human.
# shortcut: not measured on Aadhaar/PAN photos; tune these after trying real faces.
MATCH, NO_MATCH = 0.40, 0.25
SAME_HEAD = 0.20  # a turned face scores lower than a front one, so this line is looser
FRONT, TURNED = 0.15, 0.35  # how far the nose sits from between the eyes, in eye-widths

_lock = threading.Lock()  # the OpenCV objects are shared and not thread-safe
_engine = None


def _load():
    global _engine
    if _engine is None:
        _engine = False
        if DETECTOR.is_file() and RECOGNIZER.is_file():
            try:
                import cv2
                import numpy
                _engine = (cv2, numpy, cv2.FaceDetectorYN.create(str(DETECTOR), "", (320, 320), 0.8),
                           cv2.FaceRecognizerSF.create(str(RECOGNIZER), ""))
            except Exception as e:  # no engine means every check goes to a human, never a free pass
                print("Face AI not available:", e)
    return _engine


def ready():
    return bool(_load())


def analyse(data):
    """Look at one JPEG or PNG. Returns None if it is not a picture, else
    {"count", "width" (face width as a share of the picture), "yaw", "feature"} for the largest face."""
    with _lock:
        cv2, np, detector, recognizer = _load()
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return None
        h, w = img.shape[:2]
        if max(h, w) > 1024:
            scale = 1024 / max(h, w)
            img = cv2.resize(img, (int(w * scale), int(h * scale)))
            h, w = img.shape[:2]
        detector.setInputSize((w, h))
        found = detector.detect(img)[1]
        if found is None:
            return {"count": 0}
        f = max(found, key=lambda r: r[2] * r[3])
        # f: box x, y, w, h, then right eye, left eye, nose, mouth corners (x, y each)
        eye_gap = abs(float(f[6] - f[4])) or 1.0
        yaw = float(f[8] - (f[4] + f[6]) / 2) / eye_gap
        return {"count": len(found), "width": float(f[2]) / w, "yaw": yaw,
                "feature": recognizer.feature(recognizer.alignCrop(img, f)).copy()}


def similarity(a, b):
    with _lock:
        cv2, _, _, recognizer = _load()
        return float(recognizer.match(a, b, cv2.FaceRecognizerSF_FR_COSINE))


def pose(yaw):
    """Which way the person's head is turned, from their own point of view, in an unmirrored picture.
    None while it is in between."""
    if abs(yaw) <= FRONT:
        return "center"
    if yaw >= TURNED:
        return "left"  # their left is on the right side of the picture
    if yaw <= -TURNED:
        return "right"
    return None


def verdict(score):
    return "match" if score >= MATCH else "no_match" if score < NO_MATCH else "unsure"
