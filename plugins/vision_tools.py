import asyncio
from datetime import datetime
from pathlib import Path
import cv2
from config import BASE_DIR, settings
from core.schemas import ActionResult
from modules.plugin_loader import wing_tool

CASCADE_PATH = BASE_DIR / "modules" / "face_recognition" / "haarcascade_frontalface_default.xml"
TRAINER_PATH = BASE_DIR / "modules" / "face_recognition" / "trainer" / "trainer.yml"


@wing_tool(
    name="detect_user_presence",
    description="Check the webcam to see if Sir Shashank is present at the desk, recognize his face, and verify presence.",
    parameters={
        "type": "object",
        "properties": {
            "save_snapshot": {
                "type": "boolean",
                "description": "Whether to save the captured camera frame to screenshots folder (default: false)",
            }
        },
    },
)
async def detect_user_presence(save_snapshot: bool = False) -> dict:
    def _detect() -> dict:
        if not CASCADE_PATH.exists():
            return {"error": "Haar cascade model file not found."}

        face_cascade = cv2.CascadeClassifier(str(CASCADE_PATH))
        recognizer = cv2.face.LBPHFaceRecognizer_create()
        has_trainer = False
        if TRAINER_PATH.exists():
            try:
                recognizer.read(str(TRAINER_PATH))
                has_trainer = True
            except Exception:
                has_trainer = False

        cam = cv2.VideoCapture(0, cv2.CAP_DSHOW)
        if not cam.isOpened():
            cam = cv2.VideoCapture(0)
        if not cam.isOpened():
            return {"error": "Unable to access web camera."}

        try:
            for _ in range(3):
                cam.read()
            ret, frame = cam.read()
            if not ret or frame is None:
                return {"error": "Failed to read camera frame."}

            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = face_cascade.detectMultiScale(
                gray,
                scaleFactor=1.2,
                minNeighbors=5,
                minSize=(60, 60),
            )
            count = len(faces)
            recognized_as = "Unknown"
            confidence_score = 0

            if count > 0 and has_trainer:
                for (x, y, w, h) in faces:
                    try:
                        uid, conf = recognizer.predict(gray[y : y + h, x : x + w])
                        if conf < 100 and uid == 1:
                            recognized_as = "Sir Shashank"
                            confidence_score = round(100 - conf)
                            break
                    except Exception:
                        pass

            snapshot_path = None
            if save_snapshot:
                fname = f"face_presence_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
                out_file = settings.screenshots_dir / fname
                cv2.imwrite(str(out_file), frame)
                snapshot_path = str(out_file)

            if recognized_as == "Sir Shashank":
                status = f"Sir Shashank visually recognized at the desk ({confidence_score}% match)"
            elif count > 0:
                status = f"User detected in front of camera ({count} face(s) visible)"
            else:
                status = "No face detected in camera view"

            return {
                "detected": count > 0,
                "face_count": count,
                "recognized_user": recognized_as if count > 0 else None,
                "confidence": confidence_score,
                "snapshot_path": snapshot_path,
                "status": status,
            }
        finally:
            cam.release()

    try:
        data = await asyncio.to_thread(_detect)
        if "error" in data:
            return ActionResult(success=False, message=data["error"]).model_dump()
        return ActionResult(
            success=True,
            message=data["status"],
            data=data,
        ).model_dump()
    except Exception as exc:
        return ActionResult(success=False, message="Face detection error.", error=str(exc)).model_dump()
