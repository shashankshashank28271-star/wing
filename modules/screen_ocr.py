from pathlib import Path
import cv2

try:
    import pytesseract
    default_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
    if Path(default_cmd).exists():
        pytesseract.pytesseract.tesseract_cmd = default_cmd
except Exception:
    pytesseract = None


def OCR():
    frameWidth = 640
    frameHeight = 480
    brightness = 180

    cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not cap.isOpened():
        cap = cv2.VideoCapture(0)
    if not cap.isOpened():
        print("Camera could not be opened.")
        return

    cap.set(3, frameWidth)
    cap.set(4, frameHeight)
    cap.set(10, brightness)

    while True:
        success, img = cap.read()
        if not success or img is None:
            break
        imgT = img.copy()
        textRecognized = ""
        if pytesseract:
            try:
                textRecognized = pytesseract.image_to_string(img, lang="eng").replace("\n\x0c", "").strip()
            except Exception:
                textRecognized = ""

        if textRecognized:
            print(textRecognized)
            imgT = cv2.putText(
                imgT,
                textRecognized[:30],
                (30, 40),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.9,
                (0, 255, 0),
                2,
                cv2.LINE_AA,
            )
        cv2.imshow("Image OCR (Press Q to quit)", imgT)

        if (cv2.waitKey(1) & 0xFF) == ord("q"):
            break

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    OCR()
