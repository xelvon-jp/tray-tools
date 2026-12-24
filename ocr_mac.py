# ocr_mac.py
# Mac 内蔵の文字認識(Vision)で画像から文字を読む。ocr_win.py の Mac 版で、組み立ては共通の
# layout_text を使う。pyobjc-framework-Vision が無ければ available() が False になり、入口が出ない。
import importlib.util


def available() -> bool:
    return importlib.util.find_spec("Vision") is not None


def recognize_lines(png_bytes: bytes) -> list:
    """行ごとの [(文字列, x, y, 幅, 高さ)](左上原点、画像のピクセル)。layout_text へ渡す形。"""
    import Vision
    from Foundation import NSData
    from Quartz import CGImageSourceCreateImageAtIndex, CGImageSourceCreateWithData
    from Quartz import CGImageGetHeight, CGImageGetWidth

    data = NSData.dataWithBytes_length_(png_bytes, len(png_bytes))
    source = CGImageSourceCreateWithData(data, None)
    image = CGImageSourceCreateImageAtIndex(source, 0, None) if source else None
    if image is None:
        raise ValueError("画像を読めません")
    width, height = CGImageGetWidth(image), CGImageGetHeight(image)

    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setRecognitionLanguages_(["ja-JP", "en-US"])
    request.setUsesLanguageCorrection_(True)
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(image, None)
    ok, error = handler.performRequests_error_([request], None)
    if not ok:
        raise RuntimeError(f"文字認識に失敗しました: {error}")
    lines = []
    for observation in request.results() or ():
        candidates = observation.topCandidates_(1)
        if not candidates:
            continue
        box = observation.boundingBox()  # 0〜1、左下原点
        lines.append([(str(candidates[0].string()), box.origin.x * width,
                       (1 - box.origin.y - box.size.height) * height,
                       box.size.width * width, box.size.height * height)])
    return lines
