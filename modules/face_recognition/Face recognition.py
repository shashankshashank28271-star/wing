from pathlib import Path
import cv2

BASE_DIR = Path(__file__).resolve().parent
trainer_path = BASE_DIR / "trainer" / "trainer.yml"
cascade_path = BASE_DIR / "haarcascade_frontalface_default.xml"

recognizer = cv2.face.LBPHFaceRecognizer_create()
if trainer_path.exists():
    try:
        recognizer.read(str(trainer_path))
    except Exception as e:
        print("[Face Recognition] Warning loading trainer:", e)

faceCascade = cv2.CascadeClassifier(str(cascade_path))
font = cv2.FONT_HERSHEY_SIMPLEX

names = ["", "Shashank"]


def recognize_faces():
    cam = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not cam.isOpened():
        cam = cv2.VideoCapture(0)
    if not cam.isOpened():
        print("Camera could not be opened.")
        return

    cam.set(3, 640)
    cam.set(4, 480)
    minW = 0.1 * cam.get(3)
    minH = 0.1 * cam.get(4)

    print("Starting face recognition. Press ESC or Q to exit.")
    while True:
        ret, img = cam.read()
        if not ret or img is None:
            break

        converted_image = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        faces = faceCascade.detectMultiScale(
            converted_image,
            scaleFactor=1.2,
            minNeighbors=5,
            minSize=(int(minW), int(minH)),
        )

        for (x, y, w, h) in faces:
            cv2.rectangle(img, (x, y), (x + w, y + h), (0, 255, 0), 2)
            try:
                user_id, confidence = recognizer.predict(converted_image[y : y + h, x : x + w])
                if confidence < 100 and user_id < len(names):
                    name_str = names[user_id]
                    acc_str = f"  {round(100 - confidence)}%"
                else:
                    name_str = "unknown"
                    acc_str = f"  {round(100 - confidence)}%"
            except Exception:
                name_str = "Detected"
                acc_str = ""

            cv2.putText(img, str(name_str), (x + 5, y - 5), font, 1, (255, 255, 255), 2)
            if acc_str:
                cv2.putText(img, str(acc_str), (x + 5, y + h - 5), font, 1, (255, 255, 0), 1)

        cv2.imshow("Face Recognition (Press ESC/Q to quit)", img)
        k = cv2.waitKey(10) & 0xFF
        if k in (27, ord("q")):
            break

    cam.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    recognize_faces()
