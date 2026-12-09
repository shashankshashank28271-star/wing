from pathlib import Path
import cv2
import numpy as np
from PIL import Image
import os

BASE_DIR = Path(__file__).resolve().parent / "modules" / "face_recognition"
samples_dir = BASE_DIR / "samples"
samples_dir.mkdir(parents=True, exist_ok=True)
trainer_dir = BASE_DIR / "trainer"
trainer_dir.mkdir(parents=True, exist_ok=True)
cascade_path = BASE_DIR / "haarcascade_frontalface_default.xml"


def capture_and_train():
    print("==================================================")
    print("      WING FACE ENROLLMENT: SIR SHASHANK")
    print("==================================================")
    print("1. Look directly into the laptop webcam.")
    print("2. Move your head slightly (left, right, smile) while frames are captured.")
    print("3. Press 'ESC' or 'Q' if you wish to cancel early.")
    print("--------------------------------------------------")

    detector = cv2.CascadeClassifier(str(cascade_path))
    cam = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not cam.isOpened():
        cam = cv2.VideoCapture(0)
    if not cam.isOpened():
        print("Error: Could not open laptop webcam.")
        return

    cam.set(3, 640)
    cam.set(4, 480)

    count = 0
    face_id = 1  # 1 = Sir Shashank

    while True:
        ret, img = cam.read()
        if not ret or img is None:
            break

        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        faces = detector.detectMultiScale(gray, scaleFactor=1.2, minNeighbors=5, minSize=(70, 70))

        for (x, y, w, h) in faces:
            cv2.rectangle(img, (x, y), (x + w, y + h), (0, 255, 163), 2)
            count += 1
            sample_path = samples_dir / f"face.{face_id}.{count}.jpg"
            cv2.imwrite(str(sample_path), gray[y : y + h, x : x + w])
            cv2.putText(img, f"Capturing: {count}/35", (30, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 229, 255), 2)

        cv2.imshow("WING Biometric Enrollment (Look at Camera)", img)
        k = cv2.waitKey(100) & 0xFF
        if k in (27, ord("q")) or count >= 35:
            break

    cam.release()
    cv2.destroyAllWindows()

    if count < 5:
        print("Not enough face frames captured. Please ensure lighting is adequate.")
        return

    print(f"\n[+] Successfully captured {count} facial frames for Sir Shashank.")
    print("[*] Training neural LBPH face recognizer...")

    recognizer = cv2.face.LBPHFaceRecognizer_create()
    image_paths = [os.path.join(samples_dir, f) for f in os.listdir(samples_dir) if f.endswith((".jpg", ".png"))]
    face_samples = []
    ids = []

    for path in image_paths:
        try:
            gray_img = Image.open(path).convert("L")
            img_arr = np.array(gray_img, "uint8")
            fid = int(os.path.split(path)[-1].split(".")[1])
            detected = detector.detectMultiScale(img_arr)
            for (x, y, w, h) in detected:
                face_samples.append(img_arr[y : y + h, x : x + w])
                ids.append(fid)
        except Exception:
            pass

    if face_samples:
        recognizer.train(face_samples, np.array(ids))
        trainer_file = trainer_dir / "trainer.yml"
        recognizer.write(str(trainer_file))
        print(f"[SUCCESS] Biometric model trained and saved to: {trainer_file}")
        print("[WING] I can now see and recognize you as Sir Shashank!")


if __name__ == "__main__":
    capture_and_train()
