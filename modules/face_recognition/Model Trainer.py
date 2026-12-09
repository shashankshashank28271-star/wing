from pathlib import Path
import cv2
import numpy as np
from PIL import Image
import os

BASE_DIR = Path(__file__).resolve().parent
samples_dir = BASE_DIR / "samples"
cascade_path = BASE_DIR / "haarcascade_frontalface_default.xml"
trainer_dir = BASE_DIR / "trainer"
trainer_dir.mkdir(parents=True, exist_ok=True)

recognizer = cv2.face.LBPHFaceRecognizer_create()
detector = cv2.CascadeClassifier(str(cascade_path))


def Images_And_Labels(path):
    if not os.path.exists(path):
        return [], []
    imagePaths = [os.path.join(path, f) for f in os.listdir(path) if f.endswith((".jpg", ".png", ".jpeg"))]
    faceSamples = []
    ids = []

    for imagePath in imagePaths:
        try:
            gray_img = Image.open(imagePath).convert("L")
            img_arr = np.array(gray_img, "uint8")
            id = int(os.path.split(imagePath)[-1].split(".")[1])
            faces = detector.detectMultiScale(img_arr)
            for (x, y, w, h) in faces:
                faceSamples.append(img_arr[y : y + h, x : x + w])
                ids.append(id)
        except Exception as e:
            print("Error processing sample:", imagePath, e)

    return faceSamples, ids


def train():
    print("Training faces. It will take a few seconds. Wait ...")
    faces, ids = Images_And_Labels(str(samples_dir))
    if not faces:
        print("No samples found in samples/ directory to train. Run 'Sample generator.py' first.")
        return
    recognizer.train(faces, np.array(ids))
    recognizer.write(str(trainer_dir / "trainer.yml"))
    print("Model trained, Now we can recognize your face.")


if __name__ == "__main__":
    train()
