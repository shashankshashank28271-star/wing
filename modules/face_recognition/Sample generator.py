from pathlib import Path
import cv2

BASE_DIR = Path(__file__).resolve().parent
samples_dir = BASE_DIR / "samples"
samples_dir.mkdir(parents=True, exist_ok=True)
cascade_path = BASE_DIR / "haarcascade_frontalface_default.xml"

detector = cv2.CascadeClassifier(str(cascade_path))


def generate_samples(face_id: int = 1):
    cam = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not cam.isOpened():
        cam = cv2.VideoCapture(0)
    if not cam.isOpened():
        print("Camera could not be opened.")
        return

    cam.set(3, 640)
    cam.set(4, 480)

    print("Taking samples, look at camera ....... ")
    count = 0

    while True:
        ret, img = cam.read()
        if not ret or img is None:
            break
        converted_image = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        faces = detector.detectMultiScale(converted_image, 1.3, 5)

        for (x, y, w, h) in faces:
            cv2.rectangle(img, (x, y), (x + w, y + h), (255, 0, 0), 2)
            count += 1
            out_file = samples_dir / f"face.{face_id}.{count}.jpg"
            cv2.imwrite(str(out_file), converted_image[y : y + h, x : x + w])
            cv2.imshow("image", img)

        k = cv2.waitKey(100) & 0xFF
        if k == 27 or count >= 30:
            break

    print(f"Captured {count} samples. Closing camera.")
    cam.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    try:
        fid = int(input("Enter Numeric User ID (e.g. 1): ") or 1)
    except Exception:
        fid = 1
    generate_samples(fid)
